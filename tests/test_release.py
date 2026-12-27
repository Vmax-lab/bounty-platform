import io
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import tempfile
import unittest
from contextlib import closing
from unittest.mock import patch

from deploy import release


class ReleaseTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.addCleanup(os.chdir, Path.cwd())
        os.chdir(temp.name)
        self.run_dir = Path('private')
        self.run_dir.mkdir()
        db = Path.cwd() / 'mission.sqlite3'
        change = patch.object(release, 'DB', db)
        change.start()
        self.addCleanup(change.stop)
        with sqlite3.connect(db) as conn:
            conn.executescript('CREATE TABLE tasks(id); INSERT INTO tasks VALUES(1); CREATE TABLE honors(id);')
        self.old = 'bounty-platform:' + 'a' * 40
        self.new = 'bounty-platform:' + 'b' * 40
        for path in release.CONFIG:
            Path(path).write_text(self.old)

    def test_stream_length(self):
        for i, payload in enumerate((b'abc', b'abcde')):
            with self.assertRaises(RuntimeError):
                release.receive(io.BytesIO(payload), Path(str(i)), 4)

    @patch('deploy.release.time.sleep')
    def test_resource_limits(self, sleep):
        for samples in [[(180000, 0)], [(500000, i) for i in range(3)]]:
            with patch.object(release, 'resources', side_effect=samples), self.assertRaises(RuntimeError):
                release.guard()

    def container(self, identity, network, tag=None):
        return {'Id': identity, 'Image': 'old' if tag == self.old else 'new',
                'Config': {'Image': tag or self.new}, 'State': {'Running': True},
                'HostConfig': {'NetworkMode': network},
                'NetworkSettings': {'Networks': {network: {}}}}

    def migrate(self):
        with closing(sqlite3.connect(release.DB)) as db:
            db.executescript('ALTER TABLE honors ADD COLUMN stage; CREATE TABLE deliveries(id);'
                             'CREATE TABLE delivery_people(id);')

    def write(self, sql='INSERT INTO tasks VALUES(3)'):
        with closing(sqlite3.connect(release.DB)) as db, db:
            db.execute(sql)

    def engine(self):
        # Exercise main/switch, Compose arguments, local readiness and real SQLite.
        # Only the host, Docker and public HTTP are simulated.
        self.current = self.container('previous', 'proxy', self.old)
        self.isolated = self.container('candidate', 'mission-check-private')
        self.live = self.container('live', 'proxy')
        self.events = []
        self.starts = []
        self.fail_migration = False
        self.on_probe = None
        self.on_live = None
        self.on_stop = None
        self.inspect_error = None
        self.cold = False

        def docker(*args):
            if args[0] == 'inspect':
                if self.inspect_error:
                    raise self.inspect_error
                return json.dumps([self.current])
            if args[:2] == ('image', 'inspect'):
                self.assertEqual(args[-1], self.new)
                return 'new'
            if args[0] == 'compose' and 'config' in args:
                image = Path('compose.yml').read_text()
                if args[-1] == '--images':
                    return image
                return json.dumps({'services': {'web': {'image': image, 'networks': {'proxy': {}},
                                   'environment': {'BOUNTY_DOMAIN': 'test.invalid'}}},
                                   'networks': {'proxy': {'name': 'proxy'}}})
            if args[:2] == ('network', 'create'):
                return ''
            if args[0] == 'stop':
                stopped = self.current
                if stopped['Id'] == 'candidate':
                    self.assertEqual(args[-1], stopped['Id'])
                    if self.on_stop:
                        self.on_stop()
                stopped['State']['Running'] = False
                return ''
            if args[0] == 'compose' and 'up' in args:
                self.assertIn('--force-recreate', args)
                self.assertEqual(args[-1], 'web')
                self.starts.append(args[1:args.index('up')])
                if args.count('-f') == 2:
                    self.current = self.isolated
                    self.migrate()
                    if self.fail_migration:
                        self.write('DELETE FROM tasks')
                elif Path('compose.yml').read_text() == self.old:
                    self.current = self.container('rollback', 'proxy', self.old)
                elif self.on_live:
                    self.on_live()
                else:
                    self.current = self.live
                    self.write()
                self.events.append('up-' + self.current['Id'])
                return ''
            if args[0] == 'exec':
                self.events.append('probe-' + self.current['Id'])
                if self.current is self.isolated and self.on_probe:
                    self.on_probe()
                if self.current is self.live and self.cold:
                    self.cold = False
                    raise subprocess.CalledProcessError(1, 'exec')
                return ''
            self.fail(f'Unexpected Docker operation: {args[:2]}')

        def public(domain):
            self.assertEqual(domain, 'test.invalid')
            self.events.append('public')
            if self.cold:
                raise RuntimeError('not ready')

        def mock(obj, name, **options):
            change = patch.object(obj, name, **options)
            self.addCleanup(change.stop)
            return change.start()

        mock(release, 'docker', side_effect=docker)
        mock(release, 'guard')
        mock(release.time, 'sleep')
        self.public = mock(release, 'check_public', side_effect=public)
        self.cleanup = mock(release.subprocess, 'run', return_value=subprocess.CompletedProcess([], 0))
        self.restore = mock(release, 'restore', wraps=release.restore)

    def switch(self):
        release.switch(self.run_dir, self.old, self.new, 'new')

    def test_the_live_container_comes_from_the_plain_configuration(self):
        self.engine()
        self.current['HostConfig']['NetworkMode'] = 'mission-check-removed'
        self.cold = True
        self.switch()
        checked, live = self.starts
        self.assertTrue(checked[-1].endswith('quarantine.yml'))
        self.assertEqual(live, ('-f', 'compose.yml'))
        self.assertEqual(self.events, ['up-candidate', 'probe-candidate', 'up-live',
                                       'probe-live', 'probe-live', 'public'])
        self.assertEqual(release.verify_db(release.DB, migrated=True)['tasks'], 2)
        self.cleanup.assert_called_once_with(['docker', 'network', 'rm', 'mission-check-private'],
                                             capture_output=True, timeout=20, check=True)

    def assert_restored(self):
        self.restore.assert_called_once()
        self.assertEqual(release.verify_db(release.DB)['tasks'], 1)
        with closing(sqlite3.connect(release.DB)) as db:
            self.assertEqual(len(db.execute('PRAGMA table_info(honors)').fetchall()), 1)
        for path in release.CONFIG:
            self.assertEqual(Path(path).read_text(), self.old)
        self.assertEqual(self.events[-3:], ['up-rollback', 'probe-rollback', 'public'])

    def test_bad_migration_restores_database_and_config(self):
        self.engine()
        self.fail_migration = True
        with self.assertRaisesRegex(RuntimeError, 'count changed'):
            self.switch()
        self.assert_restored()

    def fail_start(self):
        raise subprocess.CalledProcessError(1, 'up')

    def notifications(self):
        self.write("CREATE TABLE dingtalk_events(task_id,kind,event_id,state,attempts,"
                   "PRIMARY KEY(task_id,kind,event_id))")
        self.write("INSERT INTO dingtalk_events VALUES(1,'published',7,'queued',0)")
        self.write("CREATE TABLE daily_issues(day TEXT PRIMARY KEY,push,attempts)")
        self.write("INSERT INTO daily_issues VALUES('2026-12-28','queued',0)")

    def assert_preserved(self, query, before, after):
        self.restore.assert_not_called()
        self.assertFalse(self.isolated['State']['Running'])
        self.assertIs(self.current, self.isolated)
        self.assertNotIn('up-rollback', self.events)
        self.assertEqual(Path('compose.yml').read_text(), self.new)
        self.public.assert_not_called()
        for path, expected in ((self.run_dir / release.DB.name, before), (release.DB, after)):
            with closing(sqlite3.connect(path)) as db:
                self.assertEqual(db.execute(query).fetchall(), expected)

    def test_task_sent_during_probe_before_monitor_prevents_restore(self):
        self.engine()
        self.notifications()
        self.write('PRAGMA journal_mode=WAL')
        self.on_probe = lambda: self.write("UPDATE dingtalk_events SET state='sent',attempts=attempts+1")
        self.on_live = self.fail_start
        with self.assertRaises(subprocess.CalledProcessError):
            self.switch()
        self.assert_preserved('SELECT state,attempts FROM dingtalk_events', [('queued', 0)], [('sent', 1)])

    def test_daily_unknown_during_probe_survives_migration_failure(self):
        self.engine()
        self.notifications()
        self.fail_migration = True
        self.on_probe = lambda: self.write("UPDATE daily_issues SET push='unknown',attempts=attempts+1")
        with self.assertRaisesRegex(RuntimeError, 'count changed'):
            self.switch()
        self.assert_preserved('SELECT push,attempts FROM daily_issues', [('queued', 0)], [('unknown', 1)])

    def test_failed_isolated_start_checks_new_table_after_stop(self):
        self.engine()

        def failed_start():
            self.notifications()
            self.fail_start()

        self.migrate = failed_start
        self.on_stop = lambda: self.write("UPDATE dingtalk_events SET state='unknown',attempts=1")
        with self.assertRaises(subprocess.CalledProcessError):
            self.switch()
        self.restore.assert_not_called()
        self.assertFalse(self.isolated['State']['Running'])
        self.assertEqual(len(self.starts), 1)
        with closing(sqlite3.connect(release.DB)) as db:
            self.assertEqual(db.execute('SELECT state,attempts FROM dingtalk_events').fetchone(), ('unknown', 1))

    def test_same_total_does_not_hide_a_different_task_event_attempt(self):
        self.engine()
        self.notifications()
        self.write("UPDATE dingtalk_events SET state='sent',attempts=1")
        self.on_probe = lambda: self.write("UPDATE dingtalk_events SET event_id=8,state='queued'")
        self.on_live = self.fail_start
        with self.assertRaises(subprocess.CalledProcessError):
            self.switch()
        self.assert_preserved('SELECT event_id FROM dingtalk_events WHERE attempts>0', [(7,)], [(8,)])

    def test_past_attempts_and_unsent_rows_allow_rollback(self):
        self.engine()
        self.notifications()
        self.write("INSERT INTO dingtalk_events VALUES(1,'published',8,'unknown',1)")
        self.write("INSERT INTO daily_issues VALUES('2026-12-27','sent',2)")
        self.on_probe = lambda: self.write("UPDATE dingtalk_events SET state='cancelled' WHERE attempts=0")
        self.on_live = self.fail_start
        with self.assertRaises(subprocess.CalledProcessError):
            self.switch()
        self.assert_restored()

    def test_old_backup_without_notification_tables_restores_if_no_attempt(self):
        self.engine()
        self.on_probe = self.notifications
        self.on_live = self.fail_start
        with self.assertRaises(subprocess.CalledProcessError):
            self.switch()
        self.assert_restored()

    def test_plain_start_failed_with_unchanged_isolated_candidate_restores_once(self):
        self.engine()
        self.write('PRAGMA journal_mode=WAL')
        self.on_live = self.fail_start
        with self.assertRaises(subprocess.CalledProcessError):
            self.switch()
        self.assert_restored()

    def test_same_version_still_checks_the_migrated_schema(self):
        self.engine()
        self.current = self.live
        with self.assertRaises(sqlite3.OperationalError):
            self.retry()
        self.assertFalse(self.starts)

    def test_uncertain_plain_start_keeps_the_migrated_database(self):
        self.engine()

        def timeout():
            raise subprocess.TimeoutExpired('up', 60)

        self.on_live = timeout
        with self.assertRaises(subprocess.TimeoutExpired):
            self.switch()
        self.restore.assert_not_called()
        self.assertEqual(release.verify_db(release.DB, migrated=True)['tasks'], 1)
        self.assertEqual(Path('compose.yml').read_text(), self.new)

    def test_unknown_container_after_start_failure_prevents_restore(self):
        self.engine()

        def lost():
            self.inspect_error = subprocess.CalledProcessError(1, 'inspect')
            self.fail_start()

        self.on_live = lost
        with self.assertRaises(subprocess.CalledProcessError):
            self.switch()
        self.restore.assert_not_called()
        self.assertEqual(Path('compose.yml').read_text(), self.new)

    def test_isolated_container_replaced_while_stopping_prevents_restore(self):
        self.engine()
        self.on_live = self.fail_start

        def replaced():
            self.current = self.live

        self.on_stop = replaced
        with self.assertRaises((subprocess.CalledProcessError, RuntimeError)):
            self.switch()
        self.restore.assert_not_called()
        self.assertEqual(Path('compose.yml').read_text(), self.new)

    def test_write_during_isolated_shutdown_prevents_restore_even_when_counts_match(self):
        self.engine()
        self.write('PRAGMA journal_mode=WAL')
        self.on_live = self.fail_start
        self.on_stop = lambda: self.write('UPDATE tasks SET id=9')
        with self.assertRaises(subprocess.CalledProcessError):
            self.switch()
        self.restore.assert_not_called()
        with closing(sqlite3.connect(release.DB)) as db:
            self.assertEqual(db.execute('SELECT id FROM tasks').fetchall(), [(9,)])

    def test_replaced_database_cannot_be_checked_by_an_old_connection(self):
        self.engine()
        self.on_live = self.fail_start

        def replace_database():
            copy = release.DB.with_suffix('.copy')
            with closing(sqlite3.connect(release.DB)) as source, closing(sqlite3.connect(copy)) as target:
                source.backup(target)
            copy.replace(release.DB)
            self.write('UPDATE tasks SET id=8')

        self.on_stop = replace_database
        with self.assertRaises(subprocess.CalledProcessError):
            self.switch()
        self.restore.assert_not_called()
        with closing(sqlite3.connect(release.DB)) as db:
            self.assertEqual(db.execute('SELECT id FROM tasks').fetchone(), (8,))

    def test_replaced_container_on_same_network_cannot_prove_isolation(self):
        self.engine()

        def replaced():
            self.current = self.container('replacement', 'mission-check-private')
            self.fail_start()

        self.on_live = replaced
        with self.assertRaises(subprocess.CalledProcessError):
            self.switch()
        self.restore.assert_not_called()

    def test_start_lost_ack_after_live_write_preserves_database_and_config(self):
        self.engine()

        def lost():
            self.current = self.live
            self.write()
            self.fail_start()

        self.on_live = lost
        with self.assertRaises(subprocess.CalledProcessError):
            self.switch()
        self.restore.assert_not_called()
        self.assertEqual(release.verify_db(release.DB, migrated=True)['tasks'], 2)
        self.assertEqual(Path('compose.yml').read_text(), self.new)

    def test_unexpected_public_candidate_cannot_restore(self):
        self.engine()
        self.isolated = self.container('candidate', 'proxy')
        with self.assertRaises(RuntimeError):
            self.switch()
        self.restore.assert_not_called()

    def test_public_failure_preserves_new_writes(self):
        self.engine()
        self.public.side_effect = RuntimeError('public')
        self.cleanup.side_effect = subprocess.TimeoutExpired('network rm', 20)
        with self.assertRaisesRegex(RuntimeError, 'public'):
            self.switch()
        self.restore.assert_not_called()
        self.assertEqual(release.verify_db(release.DB, migrated=True)['tasks'], 2)
        self.assertEqual(Path('compose.yml').read_text(), self.new)

    def test_rebuilt_live_with_stale_start_network_is_rejected_without_restore(self):
        self.engine()
        self.live['HostConfig']['NetworkMode'] = 'mission-check-private'
        with self.assertRaises(RuntimeError):
            self.switch()
        self.restore.assert_not_called()
        self.assertEqual(release.verify_db(release.DB, migrated=True)['tasks'], 2)

    def retry(self):
        root = Path.cwd()
        (root / 'releases').mkdir(exist_ok=True)
        for path in release.CONFIG:
            Path(path).write_text(self.new)
        with patch.object(release, 'ROOT', root), patch.object(release.os, 'umask'), \
                patch.object(release.signal, 'signal'), patch.object(release.signal, 'alarm'), \
                patch.dict(os.environ, {'SSH_ORIGINAL_COMMAND': 'b' * 40 + ' 1'}, clear=True), \
                patch.object(release.sys, 'stdin', buffer=io.BytesIO(b'x')):
            release.main()

    def test_same_version_rechecks_public_route_without_switching(self):
        self.engine()
        self.live['NetworkSettings']['Networks']['proxy']['NetworkID'] = 'network-id'
        self.live['HostConfig']['NetworkMode'] = 'network-id'
        self.current = self.live
        self.migrate()
        self.retry()
        self.assertEqual(self.events, ['probe-live', 'public'])
        self.assertFalse(self.starts)
        self.public.side_effect = RuntimeError('public')
        with self.assertRaisesRegex(RuntimeError, 'public'):
            self.retry()
        self.restore.assert_not_called()

    def test_same_version_rejects_isolation_stale_start_network_or_wrong_image(self):
        self.engine()
        self.migrate()
        stale = self.container('stale', 'proxy')
        stale['HostConfig']['NetworkMode'] = 'mission-check-removed'
        wrong = self.container('wrong', 'proxy')
        wrong['Image'] = 'different'
        dual = self.container('dual', 'proxy')
        dual['NetworkSettings']['Networks']['mission-check-private'] = {}
        for item in [self.isolated, stale, wrong, dual]:
            with self.subTest(container=item['Id']):
                self.current = item
                with self.assertRaises(RuntimeError):
                    self.retry()
        self.assertFalse(self.starts)
        self.restore.assert_not_called()

    def test_fetch_uses_only_expected_image(self):
        from zipfile import ZipFile
        url = b'https://productionresultssa8.blob.core.windows.net/a'
        data = io.BytesIO()
        with ZipFile(data, 'w') as z:
            z.writestr('revision', 'abc\n')
            z.writestr('image.tar.gz', b'mission')
            z.writestr('../other', b'never extract this')
        payload = data.getvalue()

        def response(*args, **kwargs):
            result = io.BytesIO(payload)
            result.headers = {'Content-Length': len(payload)}
            return result

        with patch('urllib.request.OpenerDirector.open', side_effect=response) as opened:
            with self.assertRaises(release.FetchFailed):
                release.fetch_image(io.BytesIO(b'https://not-github.invalid/a'), Path('wrong'), 'abc', 7)
            opened.assert_not_called()
            with self.assertRaisesRegex(RuntimeError, 'wrong revision'):
                release.fetch_image(io.BytesIO(url), Path('wrong'), 'def', 7)
            path = self.run_dir / 'image.tar.gz'
            release.fetch_image(io.BytesIO(url), path, 'abc', 7)
            self.assertEqual(path.read_bytes(), b'mission')
            self.assertFalse(Path('other').exists())
            self.assertFalse(path.with_suffix('.zip').exists())

    def test_fetch_timeout_allows_fallback_before_switch(self):
        url = b'https://productionresultssa8.blob.core.windows.net/a'
        with patch('urllib.request.OpenerDirector.open', side_effect=TimeoutError), self.assertRaises(release.FetchFailed):
            release.fetch_image(io.BytesIO(url), Path('wrong'), 'abc', 7)
