import io
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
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

    def simulate(self, fail_before, public=None):
        def docker(*args):
            if args[:2] == ('compose', 'config'):
                if args[-1] == '--images':
                    return Path('compose.yml').read_text()
                return json.dumps({'services': {'web': {'image': self.old, 'environment': {'BOUNTY_DOMAIN': 'test'}}}})
            return ''

        def start(*options):
            if options:
                with sqlite3.connect(release.DB) as db:
                    db.executescript('ALTER TABLE honors ADD COLUMN stage; CREATE TABLE deliveries(id);'
                                     'CREATE TABLE delivery_people(id);')
                    if fail_before:
                        db.execute('DELETE FROM tasks')
            elif not fail_before:
                with sqlite3.connect(release.DB) as db:
                    db.execute('INSERT INTO tasks VALUES(3)')

        def state(net):
            return {'Image': 'new', 'NetworkSettings': {'Networks': {net: {}}}}

        with patch.object(release, 'docker', side_effect=docker), \
                patch.object(release, 'inspect', side_effect=[state('proxy'), state('mission-check-private'), state('proxy')]), \
                patch.object(release, 'guard'), patch.object(release, 'check_web'), \
                patch.object(release, 'web_up', side_effect=start) as web_up, \
                patch.object(release, 'check_public', side_effect=public), \
                patch.object(release.subprocess, 'run'):
            release.switch(self.run_dir, self.old, self.new, 'new')
        return web_up

    def test_the_live_container_comes_from_the_plain_configuration(self):
        # Otherwise it names a check network that is removed, and cannot start again after a host restart.
        checked, live = self.simulate(False).call_args_list
        self.assertTrue(checked.args[1].endswith('quarantine.yml'))
        self.assertEqual(live.args, ())
        self.assertEqual(release.verify_db(release.DB, migrated=True)['tasks'], 2)

    def test_bad_migration_restores_database_and_config(self):
        with self.assertRaisesRegex(RuntimeError, 'count changed'):
            self.simulate(True)
        self.assertEqual(release.verify_db(release.DB)['tasks'], 1)
        with sqlite3.connect(release.DB) as db:
            self.assertEqual(len(db.execute('PRAGMA table_info(honors)').fetchall()), 1)
        for path in release.CONFIG:
            self.assertEqual(Path(path).read_text(), self.old)

    def test_public_failure_preserves_new_writes(self):
        with self.assertRaisesRegex(RuntimeError, 'public'):
            self.simulate(False, RuntimeError('public'))
        self.assertEqual(release.verify_db(release.DB, migrated=True)['tasks'], 2)
        self.assertEqual(Path('compose.yml').read_text(), self.new)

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
