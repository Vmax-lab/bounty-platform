"""Repository evidence, with a fake clock, in-memory SQLite and no external requests."""
from functools import partial
import sqlite3
from unittest import TestCase
from unittest.mock import Mock, patch

from bounty import daily, daily_evidence, daily_review, daily_sources, db


class Pacing(TestCase):
    def setUp(self):
        self.now = 1_800_000_000
        self.db = sqlite3.connect(':memory:')
        self.addCleanup(self.db.close)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(db.SCHEMA)
        for module in (daily_sources, daily_review):
            self.replace(module, 'connect', self.connect)
        for module in (daily_sources, daily_review, daily_evidence):
            self.replace(module, 'time', self)
        self.replace(daily_evidence, 'Evidence', partial(daily_evidence.Evidence, sleep=self.sleep))

    def replace(self, module, name, value):
        change = patch.object(module, name, value)
        change.start()
        self.addCleanup(change.stop)

    def connect(self, path, write=False):
        if write:
            self.db.execute('BEGIN IMMEDIATE')
        return self.db

    def time(self):
        return self.now

    monotonic = time

    def sleep(self, seconds):
        self.assertFalse(self.db.in_transaction)
        self.assertTrue(0 < seconds <= 7)
        self.now += seconds

    def seed(self, size):
        rows = [dict(kind='github', source='GitHub', title=f'Robot {i}',
                     url=f'https://github.com/example/demo{i}') for i in range(size)]
        with self.db:
            self.assertEqual(len(daily.ingest(None, '2026-12-26', rows, connection=self.db)), size)

    def test_repositories_progress_across_windows_without_repeating_a_readme(self):
        self.seed(108)
        calls = []

        def get(host, path, limit):
            self.assertFalse(self.db.in_transaction)
            calls.append((self.now, path))
            if path.endswith('/readme'):
                return b'An example robotics project. ' * 10
            return b'[{"name":"src","type":"dir"}]'

        for remaining in (108, 81, 54, 27):
            collector = daily_sources.Collector(None, get)
            for _ in range(remaining):
                self.assertTrue(daily_review.prepare(None, collector))
            self.assertFalse(daily_review.prepare(None, collector))
            row = self.db.execute("""SELECT count(*),max(tries),min(due) FROM daily_items
                                     WHERE stage='source'""").fetchone()
            self.assertEqual(row[0], remaining - 27)
            if row[0]:
                self.assertEqual(row[1], 0)
                self.assertGreater(row[2], self.now)
                self.now = row[2]
        self.assertEqual(self.db.execute("""SELECT count(*) FROM daily_items WHERE stage='compare'
                                          AND material='full' AND body LIKE '%src/%'""").fetchone()[0], 108)
        self.assertCountEqual([path for _, path in calls],
                              [f'/repos/example/demo{i}/{part}' for i in range(108) for part in ('readme', 'contents')])
        for first, later in zip(calls, calls[55:]):
            self.assertGreaterEqual(later[0] - first[0], 3600)

    def test_restart_keeps_the_last_single_read_and_the_hourly_limit(self):
        self.now = 110.1
        with self.db:
            daily_sources.record(self.db, 'api.github.com', dict(reads=[i + 0.1 for i in range(0, 108, 2)]))
        read = Mock(return_value=b'One file')
        self.assertEqual(daily_sources.Collector(None, read).read('github', 'example/repo'), 'One file')
        again = daily_sources.Collector(None, read)
        self.assertEqual(again.read('github', 'example/other'), '')
        read.assert_called_once()
        self.now = 3600.1  # Exactly the first timestamp's expiry, including the fractional second.
        self.assertEqual(again.read('github', 'example/other'), 'One file')
        self.assertEqual(len(daily_sources.previous(self.db, 'api.github.com')['reads']), 55)

    def test_inherited_pause_neither_spends_nor_resets_a_real_failure(self):
        self.seed(1)
        with patch.object(daily_sources.http.client, 'HTTPSConnection') as client:
            reply = client.return_value.getresponse.return_value
            reply.status = 429
            reply.getheader.side_effect = {'Retry-After': '7200'}.get
            for _ in range(2):  # First rejection, then a local wait during its Retry-After.
                self.assertTrue(daily_review.prepare(None, daily_sources.Collector(None)))
                self.assertEqual(client.call_count, 1)
                row = self.db.execute("SELECT stage,tries,due FROM daily_items").fetchone()
                self.assertEqual(row[:2], ('source', 1))
                self.assertGreater(row['due'], self.now)
                self.now = row['due']
            self.assertTrue(daily_review.prepare(None, daily_sources.Collector(None)))
            self.assertEqual(client.call_count, 2)
            self.assertEqual(self.db.execute("SELECT stage FROM daily_items").fetchone()[0], 'failed')
            self.assertFalse(daily_review.prepare(None, daily_sources.Collector(None)))

    def test_root_timeouts_still_fail_after_two_attempts(self):
        self.seed(1)
        get = Mock(side_effect=[b'An example robotics project. ' * 10, TimeoutError()] * 2)
        collector = daily_sources.Collector(None, get)
        self.assertTrue(daily_review.prepare(None, collector))
        self.assertFalse(daily_review.prepare(None, collector))
        self.now += 61
        self.assertTrue(daily_review.prepare(None, collector))
        self.assertFalse(daily_review.prepare(None, collector))
        self.assertEqual(get.call_count, 4)
        self.assertEqual(self.db.execute('SELECT stage FROM daily_items').fetchone()[0], 'failed')
