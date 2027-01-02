"""A leased comparison can run out of funds between its two passes."""
import json
from unittest.mock import Mock, patch

from bounty import daily, daily_digest, daily_work
from bounty.db import connect
from daily_writer.writer import Editor
from daily_writer.judge import compare
from daily_writer.pool import Budget, amount
from tests.test_daily import DAY, paper
from tests.test_daily_reading import QUOTE
from tests.test_daily_writer import WritingFixture, completion


def decision(n):
    return dict(id=n, grade='必看', reason='贡献明确。',score=94)


class ComparisonBudget(WritingFixture):
    def setUp(self):
        super().setUp()
        self.now = 1000
        for clock in (patch('bounty.daily_work.time', Mock(time=lambda: self.now)),
                      patch('daily_writer.pool.day', return_value=DAY)):
            clock.start()
            self.addCleanup(clock.stop)
        self.model.return_value = completion([decision(1)])

    def projects(self):
        rows = [dict(kind='github', title=f'Example {n}', url=f'https://github.com/example/repo{n}',
                     source='GitHub') for n in (1,2)]
        daily.ingest(self.path,DAY,rows)
        with connect(self.path,write=True) as db:
            db.execute("UPDATE daily_items SET stage='compare',body=?,material='full',assessment=?",
                       (QUOTE,daily.encode(dict(files=['src/']))))

    def spend(self, issue=0, channel=0, previous=0):
        with self.editor.pool.db as db:
            rows = [('fixture',DAY,issue),('fixture','other',channel),('older','earlier',previous)]
            db.executemany("INSERT INTO calls(day,alias,issue,cost) VALUES(?,?,?,?)",
                           [(DAY,alias,edition,amount(cost)) for alias,edition,cost in rows if cost])

    def states(self):
        with connect(self.path) as db:
            return [tuple(r) for r in db.execute('SELECT stage,budget FROM daily_items ORDER BY id')]

    def interrupt_and_reclaim(self):
        original = self.editor.exchange
        def interrupt(route, data):
            if route == 'done':
                raise ConnectionError()
            return original(route, data)
        with patch.object(self.editor,'exchange',interrupt), self.assertRaises(ConnectionError):
            self.editor.turn()
        self.editor.pool.close()
        self.editor = Editor(self.profile,self.transport,self.provider)
        self.addCleanup(self.editor.pool.close)
        self.now += 601
        self.assertIsNone(self.editor.turn())
        self.now += 61

    def test_compare_only_missing_project_hits_issue_limit(self):
        self.projects()
        self.spend(issue=3.90)
        self.assertEqual(self.editor.turn(),1)
        self.assertEqual(self.states(),[('review',''),('failed','issue')])
        self.assertEqual(self.actions.count('/api/v1/daily/done'),1)
        self.assertNotIn('/api/v1/daily/release',self.actions)
        self.model.assert_called_once()
        self.assertEqual(self.editor.pool._bucket('issue',DAY)[0],amount(3.9095))

    def test_screen_reclaim_next_day_keeps_issue_cap_and_late_arrival_separate(self):
        daily.ingest(self.path,DAY,[paper(1),paper(2)])
        # A nearly full first response fits. Even the smaller fast correction does not.
        self.model.return_value[1]['usage'].update(prompt_tokens=3550,completion_tokens=7550)
        self.spend(issue=3.9953)
        self.interrupt_and_reclaim()
        daily.ingest(self.path,DAY,[paper(3)])
        with patch('daily_writer.pool.day',return_value='2026-12-26'):
            self.assertEqual(self.editor.turn(),1)
        self.model.assert_called_once()
        self.assertEqual(self.editor.pool._bucket('day','2026-12-26')[0],0)
        self.assertEqual(self.states(),[('compare',''),('failed','issue'),('screen','')])
        self.assertEqual([r['id'] for r in daily_work.next_one(self.path)['items']],[3])

    def test_screen_day_limit_preserves_both_grades_and_only_flags_unresolved_ids(self):
        daily.ingest(self.path,DAY,[paper(n) for n in range(1,5)])
        self.model.return_value = completion([dict(decision(2),grade='不上'),decision(1),dict(decision(3),reason='')])
        self.model.return_value[1]['usage'].update(prompt_tokens=3550,completion_tokens=7550)
        self.spend(channel=4,previous=5.9953)
        self.assertEqual(self.editor.turn(),2)
        self.assertEqual(self.states(),[('compare',''),('rejected',''),('failed','key'),('failed','key')])
        with connect(self.path) as db:
            self.assertFalse(daily.unfinished_notice(db,DAY))
        self.model.assert_called_once()

    def test_lost_key_limit_receipt_next_day_only_buys_unpaid_correction(self):
        self.projects()
        self.spend(channel=4.90)
        self.interrupt_and_reclaim()
        self.model.return_value = completion([decision(2)])
        with patch('daily_writer.pool.day',return_value='2026-12-26'):
            self.assertEqual(self.editor.turn(),2)
        batches = [json.loads(c.args[0]['messages'][1]['content']) for c in self.model.call_args_list]
        self.assertEqual([[r['id'] for r in batch] for batch in batches],[[1,2],[2]])
        self.assertEqual(self.states(),[('review',''),('review','')])
        self.assertEqual(self.editor.pool._bucket('issue',DAY)[0],amount(.019))
        self.assertEqual(self.editor.pool._bucket('day','2026-12-26')[0],amount(.0095))

    def test_budget_without_a_valid_first_pass_keeps_whole_lease_release(self):
        self.projects()
        self.spend(issue=3.90)
        self.model.return_value = completion([decision(99)])
        with self.assertRaisesRegex(Budget,'issue'):
            self.editor.turn()
        self.assertEqual(self.states(),[('failed','issue')]*2)
        self.assertNotIn('/api/v1/daily/done',self.actions)
        self.model.assert_called_once()

    def test_offline_compare_still_requires_a_complete_answer(self):
        self.projects()
        self.editor.pool.limits['issue'] = amount(4)
        self.spend(issue=3.90)
        job = daily_work.next_one(self.path)
        with self.assertRaisesRegex(Budget,'issue'):
            compare(self.editor.pool,job['items'],dict(issue=DAY),self.root/'standalone',daily_digest.POLICY)
        self.model.assert_called_once()

    def test_lost_lease_during_correction_never_submits_old_results(self):
        self.projects()
        self.spend(issue=3.90)
        def expire(body):
            self.now += 601
            return completion([decision(1)])
        self.model.side_effect = expire
        self.assertEqual(self.editor.turn(),0)
        self.assertNotIn('/api/v1/daily/done',self.actions)
        self.assertNotIn('/api/v1/daily/release',self.actions)
        self.model.assert_called_once()

    def test_mixed_receipt_is_atomic_and_cannot_join_batches_with_the_same_turn(self):
        daily.ingest(self.path,DAY,[paper(1),paper(2)])
        job = daily_work.next_one(self.path)
        daily.ingest(self.path,DAY,[paper(3),paper(4)])
        second = daily_work.next_one(self.path)
        self.assertEqual(job['turn'],second['turn'])

        def finish(items):
            return self.worker('daily/done',dict(phase='screen',turn=job['turn'],items=items))

        short = dict(id=2,budget='issue')
        for rows in ([short], [decision(1),dict(short,id=3)], [short,dict(decision(1),grade='invalid')],
                     [decision(1),dict(short,budget='demand')], [decision(1),dict(short,missing_decision=True)],
                     [decision(1),dict(short,hold=2)], [decision(1),dict(decision(2),budget='issue')]):
            with self.subTest(rows=rows):
                self.assertEqual(finish(rows).status_code,400)
                self.assertEqual(self.states(),[('screen','')]*4)
        self.assertEqual(finish([decision(1),short]).json['data']['accepted'],[1])
        self.assertEqual(finish([decision(1),short]).json['data']['accepted'],[])
        # An omitted fast judgement joins the shortlist, without a reader warning.
        self.assertEqual(finish([decision(3),dict(id=4,missing_decision=True)]).json['data']['accepted'],[3])
        with connect(self.path) as db:
            self.assertFalse(daily.unfinished_notice(db,DAY))
            self.assertEqual(db.execute("SELECT stage FROM daily_items WHERE id=4").fetchone()[0],'compare')

    def test_old_turn_cannot_close_a_reclaimed_comparison(self):
        self.projects()
        first = daily_work.next_one(self.path)
        self.now += 601
        self.assertIsNone(daily_work.next_one(self.path))
        self.now += 61
        second = daily_work.next_one(self.path)
        self.assertGreater(second['turn'],first['turn'])
        stale = dict(phase='compare',turn=first['turn'],items=[decision(1),dict(id=2,budget='key')])
        self.assertEqual(daily_work.finish(self.path,stale)['accepted'],[])
        current = dict(phase='compare',turn=second['turn'],items=[decision(1),decision(2)])
        self.assertEqual(daily_work.finish(self.path,current)['accepted'],[1,2])
        self.assertEqual(self.states(),[('review','')]*2)

    def test_paid_missing_correction_stays_on_hold_when_reclaimed_with_no_budget(self):
        self.projects()
        self.model.side_effect = [completion([decision(1)]),(503,dict(usage=dict(prompt_tokens=31,completion_tokens=0)))]
        self.interrupt_and_reclaim()
        self.spend(issue=3.99)
        self.assertEqual(self.editor.turn(),1)
        self.assertEqual(self.model.call_count,2)
        self.assertEqual(self.states(),[('review',''),('compare','')])
        with connect(self.path) as db:
            self.assertFalse(daily.unfinished_notice(db,DAY))
