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

    def test_full_papers_do_not_starve_other_sections_before_review(self):
        self.seed(114)
        papers = [dict(kind='paper', title='Research', url=f'https://arxiv.org/abs/2612.{i:05}')
                  for i in range(1, 146)]
        news = [dict(kind='news', title=f'New model {i}', url=f'https://openai.com/index/model-{i}')
                for i in range(3)]
        with self.db:
            daily.ingest(None, '2026-12-26', papers + news, connection=self.db)
            self.db.execute("UPDATE daily_items SET stage='read',review_order=1000000 WHERE kind='paper'")
            self.db.execute("UPDATE daily_items SET review_order=0 WHERE original_title='Research' AND source_key='2612.00145'")
        seen = []

        def evidence(item):
            self.assertFalse(self.db.in_transaction)
            seen.append((item['kind'], item['url']))
            item.update(text='Verified technical evidence. ' * 10, files=['src/'])

        collector = daily_sources.Collector(None)
        collector.evidence = evidence
        for _ in range(9):
            self.assertTrue(daily_review.prepare(None, collector))
        self.assertEqual([kind for kind, _ in seen], ['news', 'github', 'paper'] * 3)
        self.assertTrue(seen[2][1].endswith('2612.00145'))
        self.assertEqual(len(set(seen)), 9)
        with self.db:
            self.db.execute("UPDATE daily_items SET due=? WHERE kind='github'", (self.now+300,))
        for _ in range(2):
            self.assertTrue(daily_review.prepare(None, collector))
        self.assertEqual([kind for kind, _ in seen[-2:]], ['paper', 'paper'])

    def test_deferred_projects_do_not_wait_for_more_papers_to_start_comparison(self):
        self.seed(32)
        with self.db:
            daily.ingest(None, '2026-12-26', [
                dict(kind='paper', title='Study', url=f'https://arxiv.org/abs/2612.{i:05}')
                for i in range(1, 40)], connection=self.db)
            self.db.execute("UPDATE daily_items SET stage='read' WHERE kind='paper'")
        projects = 0

        def evidence(item):
            nonlocal projects
            if item['kind'] == 'github':
                if projects == 27:
                    raise daily_sources.LocalWait(900)
                projects += 1
            item.update(text='Verified article. ' * 15, files=['src/'])

        collector = daily_sources.Collector(None)
        collector.evidence = evidence
        for _ in range(27 * 2 + 5):
            self.assertTrue(daily_review.prepare(None, collector))
        waiting = self.db.execute("""SELECT count(*),sum(due>?),max(tries) FROM daily_items
                                     WHERE kind='github' AND stage='source'""", (self.now,)).fetchone()
        self.assertEqual(tuple(waiting), (5, 5, 0))
        with self.db:
            job = daily_review.lease(self.db, self.now, 600)
        self.assertEqual((job['phase'], job['items'][0]['kind'], len(job['items'])), ('compare', 'github', 27))

    @patch.dict(daily_review.daily_digest.POLICY, projects=108)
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
