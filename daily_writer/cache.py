"""Process-independent checkpoints for verified public reviews in the private draft directory."""
from contextlib import contextmanager
import fcntl
from functools import lru_cache
import hashlib
import json
import os
from pathlib import Path

from daily_writer.paper import write_json
from daily_writer.pool import Unavailable


class LostLease(Exception):
    """A replacement writer owns the batch. Do not release it or start another charge."""


def digest(data):
    raw = json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)
    return hashlib.blake2b(raw.encode(), digest_size=24).hexdigest()


@lru_cache(maxsize=1)
def program():
    # Use the running editorial code as a cache namespace, even in an unpacked release.
    root = Path(__file__).resolve().parent.parent
    modules = ('daily_writer/writer', 'daily_writer/cache', 'daily_writer/vote', 'daily_writer/judge',
               'daily_writer/schema', 'daily_writer/paper', 'daily_writer/pool', 'bounty/daily_review',
               'bounty/daily_copy', 'bounty/daily_digest', 'bounty/daily_text', 'bounty/daily_links', 'bounty/daily_figures',
               'bounty/daily_evidence', 'daily_writer/edit', 'bounty/daily_paper', 'bounty/daily_math')
    return digest({name: (root / (name+'.py')).read_text(encoding='utf8') for name in modules})


def identity(origin, job, policies, models):
    # Neither the lease turn nor the wall clock is part of the editorial input.
    rows = job['items']
    if job['phase'] == 'detail':
        # Late selections can change the page ranking during a paid detail request.
        rows = [{k:v for k,v in row.items() if k!='featured'} for row in rows]
    return digest(dict(origin=origin, day=job['day'], phase=job['phase'], rows=rows,
                       requested_day=job.get('requested_day'), sources=job.get('source_digest'),
                       rules=policies, models=models, program=program()))


class Checkpoints:
    def __init__(self, drafts, key, pool):
        self.key, self.pool = key, pool
        self.current = self.replaying = None
        self.root = drafts / ('checked-' + key)

    def track(self, path):
        self.current = path.relative_to(self.root.parent).as_posix()
        self.replaying = path.exists()
        return self.current

    def invalid_replay(self, correction=None):
        # A paid correction already on disk must get its own validation before we pause.
        if self.replaying and not (correction and correction.is_file()):
            self.pool.check_step(self.current)

    @contextmanager
    def locked(self):
        self.root.mkdir(mode=0o700, exist_ok=True)
        if self.root.is_symlink():
            raise ValueError('请使用独立的草稿目录。')
        # Never hold a budget or server transaction while waiting on a second local writer.
        fd = os.open(self.root / 'lock', os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, 'r+b') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            try:
                yield
            except (ValueError, KeyError, TypeError, IndexError, AttributeError, Unavailable):
                self.invalid_replay()
                raise

    def read(self, name):
        path = self.root / (name + '.json')
        if not path.exists():
            return None
        try:
            return json.loads(path.read_bytes())
        except (UnicodeError, json.JSONDecodeError):
            return None  # Recheck the raw response. The ledger still gates any new charge.

    def save(self, name, value):
        # The validators run before this atomic replacement. Keep the original reply for replay.
        write_json(self.root, name + '.json', value)

    def run(self, name, checked):
        result = self.read(name)
        if result is None:
            result = checked()
            self.save(name, result)
        return result
