"""Online SQLite backup plus session secret. Run as root on the host."""
import argparse
import fcntl
import os
import shutil
import sqlite3
import stat
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path


STAMP = '%Y%m%dT%H%M%S%fZ'
KEEP = 30
FILES = {'bounty.sqlite3', 'secret.key'}
STAGING_FILES = FILES | {'bounty.sqlite3-journal', 'bounty.sqlite3-wal', 'bounty.sqlite3-shm'}


def is_complete(path):
    """Recognize legacy snapshots without modifying them or following links."""
    try:
        if len(path.name) != 22 or datetime.strptime(path.name, STAMP).strftime(STAMP) != path.name:
            return False
    except ValueError:
        return False
    if not stat.S_ISDIR(path.lstat().st_mode) or {p.name for p in path.iterdir()} != FILES:
        return False
    for name in FILES:
        info = (path / name).lstat()
        if not stat.S_ISREG(info.st_mode) or not info.st_size:
            return False
    # The closed snapshot is standalone. Do not create WAL sidecars in old backups.
    uri = (path / 'bounty.sqlite3').absolute().as_uri() + '?mode=ro&immutable=1'
    try:
        with closing(sqlite3.connect(uri, uri=True)) as db:
            return db.execute('PRAGMA quick_check').fetchone() == ('ok',)
    except sqlite3.DatabaseError:
        return False


def clear_staging(stage):
    """Only the lock holder may reclaim the script's one reserved staging directory."""
    if not os.path.lexists(stage):
        return
    if not stat.S_ISDIR(stage.lstat().st_mode) or any(
        p.name not in STAGING_FILES or not stat.S_ISREG(p.lstat().st_mode) for p in stage.iterdir()
    ):
        raise RuntimeError(f'Unexpected backup staging contents, left untouched: {stage}')
    shutil.rmtree(stage)


def publish(data, backups):
    stage = backups / '.bounty-backup.tmp'
    clear_staging(stage)
    target = backups / datetime.now(timezone.utc).strftime(STAMP)
    if os.path.lexists(target):
        raise FileExistsError(target)
    stage.mkdir()
    try:
        database = data / 'bounty.sqlite3'
        # SQLite can turn a zero-byte source into an empty, structurally valid database.
        if not database.stat().st_size:
            raise RuntimeError('Empty bounty.sqlite3')
        uri = database.resolve().as_uri() + '?mode=ro'
        with closing(sqlite3.connect(uri, uri=True)) as source, \
                closing(sqlite3.connect(stage / 'bounty.sqlite3')) as dest:
            source.backup(dest)
            if dest.execute('PRAGMA integrity_check').fetchone() != ('ok',):
                raise RuntimeError('Backup integrity check failed')
        key = stage / 'secret.key'
        shutil.copy2(data / 'secret.key', key)
        key.chmod(0o600)  # copy2 preserves the source mode regardless of umask.
        size = key.stat().st_size
        if not size or size != (data / 'secret.key').stat().st_size:
            raise RuntimeError('Incomplete secret.key copy')
        stage.rename(target)
    finally:
        clear_staging(stage)
    return target


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--root', type=Path, default=Path('/opt/bounty-platform'))
    args = parser.parse_args()
    os.umask(0o077)
    backups = args.root / 'backups'
    backups.mkdir(parents=True, exist_ok=True)
    fd = os.open(backups, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise SystemExit('Another backup is running') from None
        target = publish(args.root / 'data', backups)
        print(target, flush=True)
        try:
            previous = sorted((p for p in backups.iterdir() if p != target and is_complete(p)), reverse=True)
            for old in previous[KEEP - 1:]:
                shutil.rmtree(old)
        except OSError as exc:
            raise SystemExit(f'Backup published at {target}, rotation failed: {exc}') from exc
    finally:
        os.close(fd)


if __name__ == '__main__':
    main()
