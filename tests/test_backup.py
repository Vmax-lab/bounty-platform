"""Exercise the host backup command with synthetic data, including the exit status."""
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing
from functools import partial
from unittest.mock import patch

from deploy import backup


ROOT = Path(__file__).resolve().parents[1]
COMMAND = [sys.executable, '-B', 'deploy/backup.py']


def inject(step):
    """Run in a child so the script's umask, locks and abrupt exit are real."""
    class Connection(sqlite3.Connection):
        def backup(self, dest):
            if step == 'database':
                raise sqlite3.OperationalError('database copy failed')
            return super().backup(dest)

        def execute(self, sql, *args):
            if step == 'integrity' and sql.lower() == 'pragma integrity_check':
                return super().execute("SELECT 'corrupt'")
            return super().execute(sql, *args)

    def before_publish(stage, target):
        assert stage.parent == target.parent and stage.name.startswith('.') and not target.exists()
        assert {p.name for p in stage.iterdir()} == {'bounty.sqlite3', 'secret.key'}
        if step == 'publish':
            raise OSError('publish failed')
        # A competing command must leave the paused writer alone.
        other = subprocess.run(COMMAND + sys.argv[1:], capture_output=True, timeout=5)
        assert other.returncode != 0 and b'Another backup is running' in other.stderr
        assert (stage / 'secret.key').is_file()
        os._exit(23)  # No finally blocks, just like an interrupted host.

    if step in ('database', 'integrity'):
        fault = patch('sqlite3.connect', partial(sqlite3.connect, factory=Connection))
    elif step in ('publish', 'interrupt'):
        # Python 3.10's pathlib caches os.rename at import time.
        fault = patch.object(Path, 'rename', before_publish)
    else:
        target = {'key': 'shutil.copy2', 'rotate': 'shutil.rmtree'}[step]
        fault = patch(target, side_effect=OSError(f'{step} failed'))
    with fault:
        backup.main()


class BackupTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.data = self.root / 'data'
        self.data.mkdir()
        self.backups = self.root / 'backups'
        self.backups.mkdir()
        with closing(sqlite3.connect(self.data / 'bounty.sqlite3')) as db:
            db.executescript('CREATE TABLE tasks(id INTEGER); INSERT INTO tasks VALUES (121);')
        (self.data / 'secret.key').write_bytes(b'synthetic key')

    def run_backup(self, step=None):
        command = COMMAND if not step else [
            sys.executable, '-B', '-c', f'from tests.test_backup import inject; inject({step!r})']
        return subprocess.run(command + ['--root', str(self.root)], cwd=ROOT, text=True,
                              capture_output=True, timeout=15)

    def seed(self):
        return [shutil.copytree(self.data, self.backups / f'202501{day:02d}T120000000000Z')
                for day in range(1, 31)]

    def assert_failure(self, step):
        original = self.seed()
        result = self.run_backup(step)
        self.assertNotEqual(result.returncode, 0)
        message = {'database': 'database copy failed', 'integrity': 'integrity check failed'}
        self.assertIn(message.get(step, f'{step} failed'), result.stderr.lower())
        self.assertEqual(result.stdout, '')
        self.assertEqual(sorted(self.backups.iterdir()), original)
        self.assertTrue(all(backup.is_complete(p) for p in original))

    def test_database_copy_failure(self):
        self.assert_failure('database')

    def test_integrity_failure(self):
        self.assert_failure('integrity')

    def test_key_copy_failure(self):
        self.assert_failure('key')

    def test_publish_failure(self):
        self.assert_failure('publish')

    def test_empty_source_cannot_displace_valid_history(self):
        original = self.seed()
        for name in ('bounty.sqlite3', 'secret.key'):
            with self.subTest(name=name):
                source = self.data / name
                content = source.read_bytes()
                source.write_bytes(b'')
                result = self.run_backup()
                source.write_bytes(content)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(sorted(self.backups.iterdir()), original)

    def test_only_complete_snapshots_rotate(self):
        original = self.seed()
        protected = []

        def fixture(name):
            path = shutil.copytree(self.data, self.backups / name)
            protected.append(path)
            return path

        fixture('notes')
        fixture('mission-release-example')
        fixture('20241301T120000000000Z')  # Invalid month, although the length matches.
        (fixture('20250201T120000000000Z') / 'secret.key').unlink()
        (fixture('20240101T120000000000Z') / 'notes').write_bytes(b'keep')
        (fixture('20240102T120000000000Z') / 'bounty.sqlite3').write_bytes(b'truncated')
        (fixture('20240103T120000000000Z') / 'secret.key').write_bytes(b'')
        for day, name in enumerate(('secret.key', 'bounty.sqlite3'), start=4):
            member = fixture(f'2024010{day}T120000000000Z') / name
            member.unlink()
            member.symlink_to(self.data / name)
        link = self.backups / '20240106T120000000000Z'
        link.symlink_to(self.data, target_is_directory=True)
        before = self.contents(protected)
        result = self.run_backup()
        self.assertEqual(result.returncode, 0, result.stderr)
        new = Path(result.stdout.strip())
        self.assertEqual(sorted(self.backups.iterdir()), sorted([*original[1:], new, *protected, link]))
        self.assertEqual(self.contents(protected), before)
        self.assertEqual(link.readlink(), self.data)
        self.assertEqual(sorted(p for p in self.backups.iterdir() if backup.is_complete(p)),
                         original[1:] + [new])

    @staticmethod
    def contents(paths):
        return {p: p.readlink() if p.is_symlink() else p.read_bytes()
                for directory in paths for p in directory.iterdir()}

    def test_interrupted_backup_is_reclaimed_under_lock(self):
        result = self.run_backup('interrupt')
        self.assertEqual(result.returncode, 23, result.stderr)
        stage, = self.backups.iterdir()
        self.assertTrue(stage.name.startswith('.'))
        self.assertFalse(backup.is_complete(stage))
        result = self.run_backup()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(list(self.backups.iterdir()), [Path(result.stdout.strip())])

    def test_foreign_staging_contents_are_not_deleted(self):
        stage = self.backups / '.bounty-backup.tmp'
        stage.symlink_to(self.data, target_is_directory=True)
        self.assertNotEqual(self.run_backup().returncode, 0)
        self.assertEqual(stage.readlink(), self.data)
        stage.unlink()
        stage.mkdir()
        (stage / 'notes').write_bytes(b'keep')
        self.assertNotEqual(self.run_backup().returncode, 0)
        self.assertEqual((stage / 'notes').read_bytes(), b'keep')
        self.assertEqual(list(self.backups.iterdir()), [stage])

    def test_restore_published_backup_including_wal_rows(self):
        with closing(sqlite3.connect(self.data / 'bounty.sqlite3')) as live:
            live.execute('PRAGMA journal_mode=WAL')
            live.execute('INSERT INTO tasks VALUES (122)')
            live.commit()
            result = self.run_backup()
        self.assertEqual(result.returncode, 0, result.stderr)
        target = Path(result.stdout.strip())
        self.assertEqual(target.parent, self.backups)
        self.assertRegex(target.name, r'^[0-9]{8}T[0-9]{12}Z$')
        self.assertTrue(backup.is_complete(target))
        for item in (target, target / 'secret.key', target / 'bounty.sqlite3'):
            self.assertEqual(item.stat().st_mode & 0o077, 0)
        restored = shutil.copytree(target, self.root / 'restored')
        self.assertEqual((restored / 'secret.key').read_bytes(), b'synthetic key')
        with closing(sqlite3.connect(restored / 'bounty.sqlite3')) as db:
            self.assertEqual(db.execute('PRAGMA integrity_check').fetchone(), ('ok',))
            self.assertEqual(db.execute('SELECT id FROM tasks ORDER BY id').fetchall(), [(121,), (122,)])

    def test_rotation_error_reports_published_backup_and_retries_next_run(self):
        original = self.seed()
        result = self.run_backup('rotate')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('rotate failed', result.stderr)
        self.assertIn('rotation failed', result.stderr)
        published = Path(result.stdout.strip())
        self.assertEqual(published.parent, self.backups)
        self.assertTrue(backup.is_complete(published))
        self.assertEqual(sorted(self.backups.iterdir()), original + [published])
        retry = self.run_backup()
        self.assertEqual(retry.returncode, 0, retry.stderr)
        self.assertEqual(sorted(self.backups.iterdir()), original[2:] + [published, Path(retry.stdout.strip())])
