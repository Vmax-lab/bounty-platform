"""A second feed must not turn a replay into a new paid request."""
import json
from unittest.mock import Mock, patch

from bounty import daily, daily_work
from bounty.db import connect
from daily_writer.writer import Editor
from tests.test_daily import DAY, paper, send
from tests.test_daily_paper import sample
from tests.test_daily_reading import QUOTE, review
from tests.test_daily_review import examined, verdict
from tests.test_daily_writer import WritingFixture, completion


class LateEvidence(WritingFixture):
    def setUp(self):
        super().setUp()
        self.now = 1000
        clock = patch.object(daily_work,'time',Mock(time=lambda:self.now))
        clock.start()
        self.addCleanup(clock.stop)
        self.editor.evidence = Mock()

    def stage(self, phase):
        daily.ingest(self.path,DAY,[dict(paper(),hf_upvotes=12)])
        with connect(self.path,write=True) as db:
            db.execute('UPDATE daily_issues SET final_window=2')
            info = json.loads(db.execute('SELECT assessment FROM daily_items').fetchone()[0])
            if phase in ('decide','edit'):
                info.update(examined())
            db.execute("UPDATE daily_items SET stage=?,material='full',body=?,assessment=?,grade='必看'",
                       (phase,QUOTE+' before 25, after 22',daily.encode(info)))

    def restart(self):
        self.editor.pool.close()
        self.editor = Editor(self.profile,self.transport,self.provider)
        self.addCleanup(self.editor.pool.close)
        self.editor.evidence = Mock()

    def charges(self):
        return self.editor.pool.db.execute('SELECT count(*) FROM calls WHERE inputs IS NOT NULL').fetchone()[0]

    def held(self):
        with connect(self.path) as db:
            return db.execute("SELECT count(*) FROM daily_items WHERE json_extract(assessment,'$.hold') IS NOT NULL").fetchone()[0]

    def metered_error(self, phase):
        self.stage(phase)
        self.model.return_value = 503,dict(usage=dict(prompt_tokens=1250,completion_tokens=700))
        self.assertEqual(self.editor.turn(),0)
        self.assertEqual(self.charges(),1)

    def check_replay(self, phase, **changes):
        self.metered_error(phase)
        daily.ingest(self.path,DAY,[dict(paper(),source='HF Papers',**changes)])
        self.restart()
        self.now += 1801
        self.assertEqual(self.editor.turn(),0)
        self.assertEqual(self.charges(),1)
        self.model.assert_called_once()
        self.assertTrue(self.held())

    def test_increased_votes_do_not_rebill_review(self):
        self.check_replay('review',hf_upvotes=13)

    def test_unchanged_votes_do_not_rebill_review(self):
        self.check_replay('review',hf_upvotes=12)

    def test_lower_votes_do_not_rebill_review(self):
        self.check_replay('review',hf_upvotes=11)

    def test_increased_votes_do_not_rebill_screen(self):
        self.check_replay('screen',hf_upvotes=13)

    def test_new_signals_do_not_rebill_compare(self):
        self.check_replay('compare',signals='新线索')

    def test_new_code_does_not_rebill_vote(self):
        self.check_replay('decide',code_urls=['https://github.com/example/demo'])

    def test_comment_and_code_do_not_rebill_edit(self):
        self.check_replay('edit',comment='新增实验。',code_urls=['https://github.com/example/demo'])

    def test_held_review_cannot_be_bought_from_screen_again_tomorrow(self):
        self.metered_error('review')
        self.assertEqual(daily.ingest(self.path,'2026-12-26',[dict(paper(),hf_upvotes=42)]),[])

    def test_a_later_rejection_does_not_hide_an_older_hold(self):
        self.stage('review')
        daily.ingest(self.path,'2026-12-26',[dict(paper(),hf_upvotes=42)])
        newer = daily_work.next_one(self.path)
        self.assertEqual(send(self.path,newer,[dict(id=2,grade='一般',reason='改进有限。',score=58)]),[2])
        self.model.return_value = 503,dict(usage=dict(prompt_tokens=1250,completion_tokens=700))
        self.assertEqual(self.editor.turn(),0)
        self.assertTrue(self.held())
        self.assertEqual(daily.ingest(self.path,'2026-12-27',[dict(paper(),hf_upvotes=100)]),[])

    def test_review_recovery_keeps_late_evidence_for_the_next_stage(self):
        self.stage('review')
        self.model.return_value = completion(examined())
        # The reply was charged, but saving it failed before the site got it.
        with patch('daily_writer.judge.write_json',side_effect=OSError()), self.assertRaises(OSError):
            self.editor.turn()
        daily.ingest(self.path,DAY,[dict(paper(),hf_upvotes=13,signals='新信号')])
        self.now += 61
        self.restart()
        self.assertEqual(self.editor.turn(),0)
        self.assertEqual(self.charges(),1)
        self.assertTrue(self.held())
        url = 'https://github.com/example/demo'
        daily.ingest(self.path,DAY,[dict(paper(),hf_upvotes=14,comment='新增实验。',code_urls=[url])])
        step, = self.editor.pool.db.execute('SELECT step FROM paid_steps').fetchone()
        (self.editor.drafts/step).write_text(json.dumps(self.model.return_value[1]))
        self.now += 1801
        self.assertIsNone(self.editor.turn())
        self.now += 61
        self.assertEqual(self.editor.turn(),1)
        self.model.assert_called_once()
        self.assertFalse(self.held())
        vote = daily_work.next_one(self.path)
        self.assertEqual(vote['phase'],'decide')
        self.assertEqual(send(self.path,vote,[verdict(1)]),[1])
        job = daily_work.next_one(self.path)
        self.assertEqual(job['phase'],'edit')
        row, = job['items']
        self.assertEqual((row['hf_upvotes'],row['signals'],row['comment'],row['code_urls']),
                         (14,'新信号','新增实验。',[url]))

    def test_old_edit_lease_survives_disconnect_and_member_detail_remains_separate(self):
        self.stage('edit')
        self.model.return_value = completion(review())
        original = self.editor.exchange
        def disconnect(route, data):
            if route=='done':
                raise ConnectionError()
            return original(route,data)
        with patch.object(self.editor,'exchange',disconnect), self.assertRaises(ConnectionError):
            self.editor.turn()
        with connect(self.path,write=True) as db:
            db.execute("UPDATE daily_items SET assessment=json_remove(assessment,'$.batch_hints','$.comparison_batch')")
        daily.ingest(self.path,DAY,[dict(paper(),signals='新线索')])
        self.now += 601
        self.assertIsNone(daily_work.next_one(self.path))
        self.now += 61
        self.restart()
        self.assertEqual(self.editor.turn(),1)
        self.assertEqual(self.charges(),1)
        self.assertEqual(self.card(1)['brief_state'],'ready')
        self.assertIsNone(self.editor.turn(demand_only=True))
        self.assertEqual(self.post('/daily/item/1/detail').status_code,200)
        daily.ingest(self.path,DAY,[dict(paper(),hf_upvotes=20)])
        self.model.return_value = completion(sample())
        self.assertEqual(self.editor.turn(demand_only=True),1)
        self.assertEqual(self.card(1)['detail_state'],'ready')
        self.assertEqual(self.charges(),3)

    def test_unclaimed_review_uses_latest_hints_and_rejection_can_reopen(self):
        self.stage('review')
        with connect(self.path,write=True) as db:
            db.execute('UPDATE daily_items SET turn=3')
        daily.ingest(self.path,DAY,[dict(paper(),hf_upvotes=13)])
        job = daily_work.next_one(self.path)
        self.assertEqual(job['items'][0]['hf_upvotes'],13)
        result = dict(id=1,manuscript=examined(defect='对比不公'))
        self.assertEqual(send(self.path,job,[result]),[1])
        self.assertEqual(daily.ingest(self.path,'2026-12-26',[dict(paper(),hf_upvotes=14)]),[])
        self.assertEqual(daily.ingest(self.path,'2026-12-26',[dict(paper(),hf_upvotes=33)]),[2])
