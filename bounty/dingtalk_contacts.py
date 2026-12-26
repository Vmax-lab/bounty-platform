"""Shared with STARGATE. The identity projection and the task database contain no new contacts."""
from contextlib import closing, contextmanager
import os
from pathlib import Path
import sqlite3
import stat

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from .db import connect
from .config import read_private

UNAVAILABLE = (OSError, ValueError, sqlite3.Error)


def seal(key, identity, mobile, nonce=None):
    nonce = nonce or os.urandom(12)
    return nonce + AESGCM(key).encrypt(nonce, mobile.encode(), f'dingtalk-contact-v1:{identity}'.encode())


def unseal(key, identity, data):
    if not isinstance(data, bytes) or len(data) < 28:
        raise ValueError
    try:
        return AESGCM(key).decrypt(data[:12], data[12:], f'dingtalk-contact-v1:{identity}'.encode()).decode('ascii')
    except InvalidTag:
        raise ValueError from None


def _shared_file(path, create=None):
    # The setgid directory supplies the shared group. Only chmod our own new files.
    parent = path.parent.stat()
    if path.parent == Path('/accounts') and (parent.st_gid != 20001 or not parent.st_mode & stat.S_ISGID):
        raise ValueError
    try:
        info = path.lstat()
    except FileNotFoundError:
        if create is None:
            raise
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o660)
        except FileExistsError:
            pass
        else:
            with os.fdopen(fd, 'wb') as file:
                os.fchmod(fd, 0o660)
                if create:
                    file.write(create)
                    file.flush()
                    os.fsync(fd)
        info = path.lstat()
    if (not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o660
            or parent.st_mode & stat.S_ISGID and info.st_gid != parent.st_gid):
        raise ValueError


class Contacts:
    def __init__(self, accounts_path):
        directory = Path(accounts_path).parent
        self.path = directory / 'dingtalk-contacts.sqlite'
        self.key = directory / 'dingtalk-contacts.key'

    @contextmanager
    def transaction(self, *, write=True):
        # SQLite creates its rollback journal with the database mode.
        _shared_file(self.path, b'')
        with closing(sqlite3.connect(self.path, timeout=5 if write else 0.25)) as db, db:
            db.execute('BEGIN IMMEDIATE' if write else 'BEGIN')
            db.execute('CREATE TABLE IF NOT EXISTS contacts(identity_id TEXT PRIMARY KEY,mobile BLOB)')
            yield db

    def _key(self, db, create=False):
        # Both writers serialize first use. Keep the marker even after the last deletion.
        if (create and not db.execute('PRAGMA user_version').fetchone()[0]
                and not db.execute('SELECT 1 FROM contacts WHERE mobile IS NOT NULL LIMIT 1').fetchone()):
            _shared_file(self.key, os.urandom(32))
            db.execute('PRAGMA user_version=1')
        else:
            _shared_file(self.key)
        with self.key.open('rb') as file:
            key = file.read(33)
        if len(key) != 32:
            raise ValueError
        return key

    def read(self, identity):
        with self.transaction(write=False) as db:
            row = db.execute('SELECT mobile FROM contacts WHERE identity_id=?', (identity,)).fetchone()
            if row and row[0] is not None:
                return unseal(self._key(db), identity, row[0])

    def save(self, identity, mobile, *, migrating=False):
        with self.transaction() as db:
            if migrating:
                row = db.execute('SELECT mobile FROM contacts WHERE identity_id=?', (identity,)).fetchone()
                if row:
                    if row[0] is not None:
                        unseal(self._key(db), identity, row[0])
                    return
            # A deletion must win over a delayed import from either site.
            data = None if mobile is None else seal(self._key(db, create=True), identity, mobile)
            db.execute('INSERT OR REPLACE INTO contacts VALUES(?,?)', (identity, data))

    def prune(self, accounts):
        if not accounts or not self.path.exists():
            return
        with self.transaction(write=False) as db:
            removed = [(key,) for key, in db.execute('SELECT identity_id FROM contacts WHERE mobile IS NOT NULL')
                       if not accounts.get(key)]
            db.executemany('UPDATE contacts SET mobile=NULL WHERE identity_id=?', removed)

    def migrate(self, path, root):
        """Commit the destination first. Preserve a failed row for the next startup."""
        with connect(path) as db:
            if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='dingtalk_contacts'").fetchone():
                return
            rows = db.execute('''SELECT c.user_id,u.identity_id,c.mobile FROM dingtalk_contacts c
                                 JOIN users u ON u.id=c.user_id''').fetchall()
            failed = False
            for uid, identity, data in rows:
                try:
                    if not identity or not isinstance(data, bytes) or len(data) < 28:
                        raise ValueError
                    cipher = AESGCM(read_private(root / 'dingtalk.key', 32))
                    mobile = cipher.decrypt(data[:12], data[12:], f'mission-dingtalk-mobile-v1:{uid}'.encode())
                    self.save(identity, mobile.decode('ascii'), migrating=True)
                    db.execute('DELETE FROM dingtalk_contacts WHERE user_id=?', (uid,))
                except (*UNAVAILABLE, InvalidTag):
                    failed = True
        if failed:
            raise ValueError
