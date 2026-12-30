"""Synthetic clock, model, account and ledger. Real job transitions and independent writer processes."""
from concurrent.futures import ThreadPoolExecutor
import io
import json
import os
from pathlib import Path
import subprocess
import sys
from threading import Event
import time
from unittest.mock import Mock, patch

from bounty import daily, daily_rehearsal, daily_run, daily_work
from tests.test_daily_sources import at
from bounty.db import connect
import mission_daily as writer
import mission_daily_cache as checkpoints
from tests.test_daily import DAY, brief, paper
from tests.test_daily_paper import sample
from tests.test_daily_reading import QUOTE, review
from tests.test_daily_review import article, examined, verdict
from tests.test_daily_selection import answer
from tests.test_daily_writer import WritingFixture, completion


class Interrupted(Exception):
    pass


def ballot(body):
    return [answer(row['id'], True) for row in json.loads(body['messages'][1]['content'])]


def same_batch():
    """Two separate clients received the same successful /next response."""
    profile, path, job, other = json.load(sys.stdin)
    def request(endpoint, token, route, data, timeout):
        if route.endswith('/next'):
            result = dict(next=job)
        elif route.endswith('/renew'):
            result = daily_work.renew(path, data)
        else:
            result = daily_work.finish(path, data)
        return 200, dict(ok=True, data=result)

    def fake(key, path, body):
        time.sleep(0.05)
        status, result = completion(ballot(body))
        return status, {}, result

    editor = writer.Editor(profile, request, fake)
    try:
        ready = Path(profile['draft_dir'])
        (ready / str(1-other)).touch()
        until = time.monotonic() + 25
        while not (ready / str(other)).exists():
            if time.monotonic() > until:
                raise RuntimeError('second writer did not start')
            time.sleep(0.02)
        print(editor.turn())
    finally:
        editor.pool.close()


class Reuse(WritingFixture):
    def setUp(self):
        super().setUp()
        self.now = int(time.time())
        clock = patch.object(daily_work, 'time', Mock(time=lambda: self.now))
        clock.start()
        self.addCleanup(clock.stop)
        self.votes = []
        self.editor.evidence = Mock()

    def stage(self, phase='decide', count=1):
        daily.ingest(self.path, DAY, [paper(i+1) for i in range(count)])
        with connect(self.path, write=True) as db:
            db.execute('UPDATE daily_issues SET final_window=2')
            db.execute("""UPDATE daily_items SET stage=?,material='full',body=?,assessment=?,grade='必看'""",
                       (phase, QUOTE, daily.encode(examined())))

    def restart(self):
        self.editor.pool.close()
        self.editor = writer.Editor(self.profile, self.transport, self.provider)
        self.addCleanup(self.editor.pool.close)
        self.editor.evidence = Mock()

    def charges(self):
        return self.editor.pool.db.execute('SELECT count(*) FROM calls WHERE inputs IS NOT NULL').fetchone()[0]

    def vote(self, body):
        rows = ballot(body)
        self.votes.append([r['id'] for r in rows])
        self.now += 310
        return completion(rows)

    def reclaim(self):
        # A server-side requeue while the previous provider request is still in flight.
        with connect(self.path, write=True) as db:
            db.execute("UPDATE daily_items SET turn=turn+1,due=0,brief_state='queued'")

    def test_four_dollar_edition_keeps_funds_for_voting_and_writing(self):
        self.stage('review', count=2)
        with connect(self.path, write=True) as db:
            db.execute("UPDATE daily_items SET stage='decide' WHERE id=2")
            db.execute("UPDATE daily_issues SET final_window=1")
        pool = self.editor.pool
        name, _, cap = pool.keys[0]
        pool._reserve(name, cap, pool.models['standard'], writer.amount(3.55), DAY, False, '')
        self.model.return_value = completion(examined())
        # A new review would spend the existing ballot and edit allowance.
        self.assertEqual(self.editor.turn(),1)
        self.model.assert_not_called()
        self.assertEqual(pool.limits['issue'], writer.amount(4))
        self.model.side_effect = self.vote
        self.assertEqual(self.editor.turn(), 1)
        self.assertEqual(self.charges(), 2)
        with connect(self.path) as db:
            states = db.execute("SELECT stage,budget FROM daily_items ORDER BY id").fetchall()
            self.assertEqual([tuple(r) for r in states], [('rejected',''), ('edit','')])

    def test_mismatched_project_evidence_and_bad_reason_do_not_hold_the_issue(self):
        self.stage(count=3)
        with connect(self.path, write=True) as db:
            db.execute("UPDATE daily_items SET kind='github' WHERE id=2")
            db.execute("UPDATE daily_items SET kind='news' WHERE id=3")
        replies = [completion([answer(1, True),
                               dict(answer(2, True), change='实用项目', proof='官方模型卡', reason=reason),
                               dict(answer(3, True), change='研究进展', proof='机构原文',
                                    reason='发布方说明了试验范围。')])
                   for reason in ('创新的方法可以帮助创作者。', '')]
        self.model.side_effect = replies
        self.assertEqual(self.editor.turn(), 3)
        self.assertEqual(self.charges(), 2)
        with connect(self.path) as db:
            rows = db.execute("SELECT id,stage,assessment FROM daily_items ORDER BY id").fetchall()
        self.assertEqual([r['stage'] for r in rows], ['edit','rejected','edit'])
        self.assertIn('本栏', json.loads(rows[1]['assessment'])['reason'])
        self.assertFalse(any(json.loads(r['assessment']).get('hold') for r in rows))

    def test_json_server_error_without_output_retains_budget_but_allows_bounded_retry(self):
        self.stage(count=3)
        error = dict(error=dict(type='server_error'))
        self.model.return_value = (503, error)
        with self.assertRaises(OSError):
            self.editor.turn()
        db = self.editor.pool.db
        self.assertGreater(db.execute('SELECT cost FROM calls WHERE inputs IS NULL').fetchone()[0], 0)
        self.assertEqual(db.execute('SELECT count(*) FROM paid_steps').fetchone()[0], 0)
        self.restart()
        self.model.side_effect = self.vote
        self.assertIsNone(self.editor.turn())
        self.now += 61
        self.assertEqual(self.editor.turn(), 3)
        self.assertEqual(self.charges(), 2)
        self.assertEqual(self.model.call_count, 3)
        with connect(self.path) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM daily_items WHERE stage='edit'").fetchone()[0], 3)

    def test_repeated_server_errors_stop_at_the_existing_attempt_limit(self):
        self.stage(count=1)
        self.model.return_value = (500, dict(error=dict(type='server_error')))
        for attempt in range(1, daily_work.MAX_TRIES + 1):
            with self.assertRaises(OSError):
                self.editor.turn()
            self.now += 60 * attempt + 1
        self.assertIsNone(self.editor.turn())
        self.assertEqual(self.model.call_count, daily_work.MAX_TRIES)
        with connect(self.path) as db:
            self.assertEqual(db.execute('SELECT stage FROM daily_items').fetchone()[0], 'failed')

    def test_empty_replies_never_become_drafts_and_the_same_input_recovers(self):
        def empty(text):
            return 200, dict(choices=[dict(finish_reason='stop', message=dict(content=text))])

        for n, bad in enumerate(((500, {}), (503, {}), (504, {}), (502, dict(error='unavailable')),
                                 (503, None), (200, {}), (200, dict(choices=[])), (200, None),
                                 empty('{}'), empty('{"items":[]}'), empty('{"items":[{"id":11}]}'),
                                 empty(json.dumps(dict(items=[answer(12, False)] * 2)))), 1):
            with self.subTest(code=bad[0], case=n):
                item, = daily.ingest(self.path, DAY, [paper(n)])
                with connect(self.path, write=True) as db:
                    db.execute('UPDATE daily_issues SET final_window=2')
                    db.execute("""UPDATE daily_items SET stage='decide',material='full',body=?,assessment=?
                                  WHERE id=?""", (QUOTE, daily.encode(examined()), item))
                self.model.side_effect = [bad, completion([answer(item, False)]), completion([answer(item, False)])]
                before = set(self.editor.drafts.rglob('vote.json'))
                with self.assertRaises(OSError):
                    self.editor.turn()
                self.assertEqual(set(self.editor.drafts.rglob('vote.json')), before)
                self.restart()
                self.now += 61
                self.assertEqual(self.editor.turn(), 1)
                self.assertEqual(self.charges(), n * 2)

    def test_unmetered_errors_and_invalid_replies_do_not_leave_paid_steps(self):
        db = self.editor.pool.db
        payload = dict(messages=[dict(role='system'), dict(role='user')], max_completion_tokens=40)
        for status, reply in ((500, {}), (502, []), (503, dict(error={})), (504, completion([])[1] | {'usage':None}),
                              (200, []), (200, {}), (200, dict(error='unavailable')),
                              (200, dict(choices=[dict(finish_reason='stop', message=dict(content='{'))]))):
            with self.subTest(status=status):
                self.model.return_value = status, reply
                with self.assertRaises(writer.Unavailable):
                    self.editor.pool.call('fast', payload, issue=DAY, step='temporary')
                self.assertEqual(db.execute('SELECT count(*) FROM paid_steps').fetchone()[0], 0)
        self.assertEqual(db.execute('SELECT count(*) FROM calls WHERE cost>0').fetchone()[0], 8)

    def test_valid_unmetered_or_metered_error_response_cannot_be_bought_twice(self):
        payload = dict(messages=[dict(role='system'), dict(role='user')], max_completion_tokens=40)
        for n, response in enumerate(((502, dict(usage=dict(prompt_tokens=20, completion_tokens=1))),
                                      (200, dict(choices=completion([answer(1, True)])[1]['choices'])))):
            step = 'synthetic-' + str(n)
            self.model.return_value = response
            if response[0] == 200:
                self.editor.pool.call('fast', payload, issue=DAY, step=step)
            else:
                with self.assertRaises(writer.PaidStep):
                    self.editor.pool.call('fast', payload, issue=DAY, step=step)
            with self.assertRaises(writer.PaidStep):
                self.editor.pool.call('fast', payload, issue=DAY, step=step)
            self.assertEqual(self.model.call_count, n + 1)

    def fail_first_checkpoint(self):
        self.stage(count=5)
        self.model.side_effect = self.vote
        with patch.object(checkpoints.Checkpoints, 'save', side_effect=OSError('disk full')), self.assertRaises(OSError):
            self.editor.turn()
        self.assertEqual(self.charges(), 1)
        self.restart()
        self.now += 61

    def test_recheck_original_vote_after_checkpoint_disk_failure(self):
        self.fail_first_checkpoint()
        self.assertEqual(self.editor.turn(), 5)
        self.assertEqual(self.charges(), 2)
        self.assertEqual(len(self.votes), 2)
        self.assertNotEqual(self.votes[0], self.votes[1])

    def assert_paused(self):
        with patch('sys.stderr', new_callable=io.StringIO) as log:
            self.assertEqual(self.editor.turn(), 0)
        self.assertIn('已暂停', log.getvalue())
        self.assertNotIn(self.api_key, log.getvalue())
        self.assertEqual((self.charges(), len(self.votes)), (1, 1))

    def test_late_edit_settles_before_next_budget_check(self):
        self.stage('edit', count=2)
        started, finish = Event(), Event()
        pool = self.editor.pool

        def model(body):
            if not started.is_set():
                started.set()
                self.assertTrue(finish.wait(10))
            return completion(review())

        def transport(endpoint, token, route, data, timeout):
            result = self.transport(endpoint, token, route, data, timeout)
            if route.endswith('/next') and not started.is_set():
                self.now += 5
            if route.endswith('/renew') and data.get('waiting') and not finish.is_set():
                self.now += 3
                finish.set()
            return result

        def turn():
            editor = writer.Editor(self.profile, transport, self.provider, pool.gate)
            try:
                return editor.turn()
            finally:
                editor.pool.close()

        self.model.side_effect = model
        self.editor.request = transport
        with patch.object(writer, 'EDIT_RENEW_SECONDS', .01, create=True), ThreadPoolExecutor(1) as workers:
            first = workers.submit(turn)
            try:
                self.assertTrue(started.wait(5))
                reserved, = pool.db.execute('SELECT cost FROM calls').fetchone()
                alias, _, cap = pool.keys[0]
                # The next reservation fits after settlement, never alongside the first.
                pool._reserve(alias, cap, pool.models['standard'],
                              pool.limits['issue'] - reserved - writer.amount(.02), DAY, False, '')
                self.now += daily_work.LEASE - 5
                self.assertEqual(self.editor.turn(), 1)
                self.assertTrue(finish.is_set())
            finally:
                finish.set()
            self.assertEqual(first.result(timeout=5), 0)
        self.now += 61
        self.restart()
        self.assertEqual(self.editor.turn(), 1)
        self.assertIsNone(self.editor.turn())
        self.assertEqual((self.model.call_count, self.charges()), (2, 2))

    def test_only_current_edit_waiter_can_extend_its_lease(self):
        self.stage('edit', count=2)
        job = daily_work.next_one(self.path)
        claim = dict(day=DAY, phase='edit', turn=job['turn'], ids=[1], waiting=True)
        for _ in range(3):
            self.now += daily_work.LEASE // 2
            self.assertTrue(daily_work.renew(self.path, claim)['active'])
            self.assertIsNone(daily_work.next_one(self.path))
        self.now += daily_work.LEASE
        self.assertFalse(daily_work.renew(self.path, claim)['active'])
        self.assertEqual(daily_work.next_one(self.path)['items'][0]['id'], 2)

    def test_metered_empty_edit_is_locatable_and_does_not_hold_the_push(self):
        with connect(self.path, write=True) as db:
            db.execute("INSERT INTO sqlite_sequence(name,seq) VALUES('daily_items',40)")
        self.stage('edit', count=2)
        self.model.side_effect = [(503, dict(usage=dict(prompt_tokens=31, completion_tokens=0))), completion(review())]
        with patch('sys.stderr', new_callable=io.StringIO) as log:
            self.assertEqual(self.editor.turn(), 0)
        self.assertFalse(list(self.editor.drafts.rglob('edit-1.json')))
        self.assertEqual(self.editor.turn(), 1)
        self.assertIsNone(self.editor.turn())
        self.assertEqual(self.model.call_count, 2)
        daily_run.publish_reviewed(self.path, DAY, at(9, 41), at(), {}, True, False)
        status = daily_rehearsal.status(Path(self.path), DAY)
        for output in (log.getvalue(), status):
            self.assertIn('edit', output)
            self.assertIn('条目 41', output)
            self.assertNotIn('条目 42', output)
            self.assertNotIn(self.key, output)
            self.assertNotIn('checked-', output)
        self.assertIn('账目 1', log.getvalue())
        with connect(self.path) as db:
            report = daily.issue(db, DAY)
            self.assertEqual(report['state'], 'partial')
            self.assertIn('1 篇还没定稿', report['notice'])
            for value in ('41', '账目', 'edit', '核对'):
                self.assertNotIn(value, report['notice'])
            self.assertEqual([r['id'] for r in daily.edition(db, 1, DAY)['entries']], [42])
            self.assertEqual(db.execute('SELECT push FROM daily_issues').fetchone()[0], 'queued')

    def test_held_decision_does_not_block_or_join_an_independent_lease(self):
        self.fail_first_checkpoint()
        next(self.editor.drafts.rglob('vote.json')).unlink()
        self.assert_paused()
        ident, = daily.ingest(self.path, DAY, [paper(99)])
        with connect(self.path, write=True) as db:
            db.execute("UPDATE daily_items SET stage='decide',body=?,assessment=? WHERE id=?",
                       (QUOTE, daily.encode(examined()), ident))
        self.assertEqual(self.editor.turn(), 1)
        self.assertEqual(self.votes[-2:], [[ident], [ident]])
        self.assertEqual(self.charges(), 3)
        self.assertIn('条目 1', daily_rehearsal.status(Path(self.path), DAY))

    def test_missing_paid_vote_stops_until_operator_restores_original_raw_reply(self):
        self.fail_first_checkpoint()
        raw, = self.editor.drafts.rglob('vote.json')
        saved = raw.read_bytes()
        raw.unlink()
        self.assert_paused()
        self.restart()
        self.reclaim()
        self.assert_paused()
        raw.write_bytes(saved)
        self.reclaim()
        self.assertEqual(self.editor.turn(), 5)
        self.assertEqual(self.charges(), 2)

    def test_invalid_paid_vote_cannot_be_used_or_bought_again(self):
        self.fail_first_checkpoint()
        raw, = self.editor.drafts.rglob('vote.json')
        raw.write_text(json.dumps(completion([answer(1, True)])[1]))
        self.assert_paused()

    def test_no_raw_file_after_paid_response_stops_even_with_a_new_draft_directory(self):
        self.stage(count=5)
        self.model.side_effect = self.vote
        with patch('mission_daily_judge.write_json', side_effect=OSError('disk full')), self.assertRaises(OSError):
            self.editor.turn()
        self.assertFalse(list(self.editor.drafts.rglob('vote.json')))
        self.profile['draft_dir'] = str(self.root/'replacement')
        self.restart()
        self.now += 61
        self.assert_paused()

    def test_cache_namespace_tracks_identity_but_not_turn(self):
        self.stage(count=2)
        job = daily_work.next_one(self.path)
        def key(payload, rules='current', model='current'):
            return checkpoints.identity('example', payload, rules, model)
        original = key(job)
        self.assertEqual(original, key(dict(job, turn=job['turn'] + 1)))
        for changed in (dict(day='2026-12-27'), dict(phase='review'), dict(items=job['items'][1:]),
                        dict(source_digest='new text'), dict(requested_day=DAY)):
            self.assertNotEqual(original, key(dict(job, **changed)))
        self.assertNotEqual(original, key(job, model='next'))
        self.assertNotEqual(original, key(job, rules='next'))
        with patch.object(checkpoints, 'program', return_value='another release'):
            self.assertNotEqual(original, key(job))

    def test_first_bad_review_does_not_block_rechecking_an_already_paid_correction(self):
        self.stage('review')
        # A complete but misquoted draft goes to correction. Empty replies stop before disk.
        bad = examined()
        bad['strength']['quote'] = 'This sentence does not occur in the paper.'
        self.model.side_effect = [completion(bad), completion(examined())]
        with patch.object(checkpoints.Checkpoints, 'save', side_effect=OSError('disk full')), self.assertRaises(OSError):
            self.editor.turn()
        self.assertEqual(self.charges(), 2)
        self.restart()
        self.now += 61
        self.assertEqual(self.editor.turn(), 1)
        self.assertEqual(self.charges(), 2)

    def test_hold_preserves_job_across_multiple_expiries_without_repeat_charges(self):
        self.fail_first_checkpoint()
        raw, = self.editor.drafts.rglob('vote.json')
        saved = raw.read_bytes()
        raw.unlink()
        for _ in range(4):
            self.assert_paused()
            with connect(self.path) as db:
                state, tries, due = db.execute('SELECT brief_state,tries,due FROM daily_items LIMIT 1').fetchone()
                self.assertEqual((state, tries, due), ('writing', 1, self.now+1800))
            self.assertIsNone(self.editor.turn())
            self.now += 1801
            self.assertIsNone(self.editor.turn())
            self.now += 61
        raw.write_bytes(saved)
        self.assertEqual(self.editor.turn(), 5)
        self.assertEqual(self.charges(), 2)

    def test_paid_detail_replays_search_and_composition_after_losing_done(self):
        self.legacy(DAY, [dict(paper(), text='before 25, after 22')])
        self.model.return_value = completion([brief(1)])
        self.assertEqual(self.editor.turn(), 1)
        self.assertEqual(self.post('/daily/item/1/detail').status_code, 200)
        before = self.charges()
        self.model.return_value = completion(sample())
        self.interrupt_done()
        self.assertEqual(self.charges() - before, 2)
        self.restart()
        self.now += 1801
        self.assertIsNone(self.editor.turn())
        self.now += 61
        self.assertEqual(self.editor.turn(demand_only=True), 1)
        self.assertEqual(self.card(1)['detail_state'], 'ready')
        self.assertEqual(self.actions.count('/responses'), 1)
        self.assertEqual(self.charges() - before, 2)

    def test_late_selections_do_not_rebill_a_paid_detail_after_disconnect(self):
        with patch('tests.test_daily_review.verdict',return_value=verdict(1,'值得看')):
            article(self.path)
        with connect(self.path,write=True) as db:
            db.execute("UPDATE daily_items SET body='before 25, after 22' WHERE id=1")
        self.assertTrue(self.card(1)['featured'])
        self.assertEqual(self.post('/daily/item/1/detail').status_code,200)
        self.model.return_value = completion(sample())
        self.interrupt_done()
        self.assertEqual(self.charges(),2)
        for n in range(2,7):
            article(self.path,n)
            self.assertEqual(self.card(1)['featured'],n<6)
        self.restart()
        self.now += 1801
        self.assertIsNone(self.editor.turn(demand_only=True))
        self.now += 61
        self.assertEqual(self.editor.turn(demand_only=True),1)
        self.assertEqual(self.card(1)['detail_state'],'ready')
        self.assertFalse(self.card(1)['featured'])
        self.assertEqual(self.charges(),2)
        self.assertEqual(self.actions.count('/responses'),1)

    def test_only_detail_ignores_the_featured_flag(self):
        def key(row, phase='detail', requested=DAY):
            job = dict(day=DAY,phase=phase,requested_day=requested,items=[row])
            return checkpoints.identity('example',job,'current','current')
        row = dict(id=1,text=QUOTE,featured=True)
        other = dict(row,featured=False)
        self.assertEqual(key(row),key(other))
        self.assertTrue(row['featured'])
        self.assertNotEqual(key(row),key(dict(row,text='new text')))
        self.assertNotEqual(key(row),key(row,requested='2026-12-26'))
        self.assertNotEqual(key(row,'review'),key(other,'review'))

    def test_paid_screen_without_usable_rows_does_not_start_a_new_attempt_on_replay(self):
        self.stage('screen')
        self.model.return_value = 503,dict(usage=dict(prompt_tokens=31,completion_tokens=0))
        def stop(route, data):
            if route == 'renew' and self.charges():
                raise Interrupted
            return writer.Editor.exchange(self.editor, route, data)
        with patch.object(self.editor, 'exchange', stop), self.assertRaises(Interrupted):
            self.editor.turn()
        self.assertEqual(self.charges(), 1)
        self.reclaim()
        self.restart()
        with patch('sys.stderr', new_callable=io.StringIO) as log:
            self.assertEqual(self.editor.turn(), 0)
        self.assertIn('已暂停', log.getvalue())
        self.assertEqual(self.charges(), 1)

    def test_partial_screen_keeps_valid_decisions_and_never_buys_missing_rows_again(self):
        self.stage('screen', 36)
        def judged(n):
            return dict(id=n, grade='值得看', reason='有对照实验。', score=80)
        # Bad row in the middle, duplicate ID and an omission. Only unresolved IDs go to round two.
        first = [judged(i) for i in range(1, 27)]
        first.insert(5,dict(judged(33),reason='no evidence'))
        first.append(judged(1))
        self.model.side_effect = [completion(first), completion([judged(i) for i in range(27,31)]),
                                  completion([judged(27)])]
        self.interrupt_done()
        self.assertEqual(self.charges(), 3)
        self.assertEqual([[d['id'] for d in json.loads(c.args[0]['messages'][1]['content'])]
                          for c in self.model.call_args_list[1:]], [list(range(27,35)),[35,36]])
        self.reclaim()
        self.restart()
        with patch('sys.stderr', new_callable=io.StringIO) as log:
            self.assertEqual(self.editor.turn(), 30)
        self.assertIn('31,32,33,34,35,36', log.getvalue())
        with connect(self.path) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM daily_items WHERE stage='compare'").fetchone()[0],36)
            self.assertFalse(daily.unfinished_notice(db,DAY))
        self.assertNotIn('等人核对',daily_rehearsal.status(Path(self.path),DAY))
        self.now += 3600
        group = daily_work.next_one(self.path)
        self.assertEqual(group['phase'],'compare')
        self.assertCountEqual([r['id'] for r in group['items']],range(1,37))
        self.assertIsNone(daily_work.next_one(self.path))
        self.assertEqual(self.charges(), 3)
        self.assertEqual(self.model.call_count, 3)

    def test_partial_comparison_does_not_invent_a_grade_or_hold_other_rows(self):
        self.stage('compare', 3)
        self.model.side_effect = [completion([dict(id=n,grade='必看',reason='有实测结果。')]) for n in (1,3)]
        with patch('sys.stderr',new_callable=io.StringIO):
            self.assertEqual(self.editor.turn(),2)
        with connect(self.path) as db:
            rows = db.execute('SELECT stage FROM daily_items ORDER BY id')
            self.assertEqual([r[0] for r in rows],['read','rejected','read'])
        self.assertNotIn('等人核对 compare 条目 2',daily_rehearsal.status(Path(self.path),DAY))
        self.now += 86400
        self.assertIsNone(self.editor.turn())
        self.assertEqual(self.charges(),2)

    def test_new_arrivals_and_extra_signals_do_not_rebill_a_lost_screen(self):
        self.stage('screen',2)
        one = dict(id=1,grade='值得看',reason='实测对照。',score=80)
        self.model.side_effect = [completion([one]),completion([one])]
        self.interrupt_done()
        self.assertEqual(self.charges(),2)
        self.restart()
        self.now += 601
        self.assertIsNone(daily_work.next_one(self.path))
        daily.ingest(self.path,DAY,[dict(paper(1),hf_upvotes=18),paper(3)])
        self.now += 61
        with patch('sys.stderr',new_callable=io.StringIO):
            self.assertEqual(self.editor.turn(),1)
        self.assertEqual(self.charges(),2)
        self.assertEqual(self.model.call_count,2)
        fresh = daily_work.next_one(self.path)
        self.assertEqual(fresh['phase'],'screen')
        self.assertEqual([r['id'] for r in fresh['items']],[3])
        with connect(self.path) as db:
            states = db.execute('SELECT stage,assessment FROM daily_items ORDER BY id').fetchall()
        self.assertEqual([r[0] for r in states],['compare','compare','screen'])
        self.assertEqual(json.loads(states[0][1])['hf_upvotes'],18)
        self.assertNotIn('comparison_batch',json.loads(states[0][1]))
        self.assertNotIn('batch_hints',json.loads(states[0][1]))

    def test_metered_empty_correction_parks_only_unresolved_item_even_on_redelivery(self):
        self.stage('screen',2)
        one = dict(id=1,grade='值得看',reason='实测对照。',score=80)
        self.model.side_effect = [completion([one]),(503,dict(usage=dict(prompt_tokens=31,completion_tokens=0)))]
        with patch('sys.stderr',new_callable=io.StringIO) as log:
            self.interrupt_done()
        self.assertIn('screen 条目 2 已暂停',log.getvalue())
        self.assertIn('本机账目 2',log.getvalue())
        self.reclaim()
        self.restart()
        with patch('sys.stderr',new_callable=io.StringIO):
            self.assertEqual(self.editor.turn(),1)
        self.now += 3600
        job = daily_work.next_one(self.path)
        self.assertEqual((job['phase'],[r['id'] for r in job['items']]),('compare',[1]))
        self.assertIn('等人核对 screen 条目 2',daily_rehearsal.status(Path(self.path),DAY))
        self.assertEqual(self.model.call_count,2)
        self.assertEqual(self.charges(),2)
        self.assertIsNone(daily_work.next_one(self.path))

    def close_to_daily_limit(self, issue=2.76, earlier=1.10):
        self.stage(count=41)
        pool = self.editor.pool
        with pool.db:
            pool.db.executemany("INSERT INTO calls(day,alias,issue,demand,cost) VALUES(?,?,?,?,?)", [
                (DAY,'fixture',DAY,'',writer.amount(issue)),
                (DAY,'other','',DAY,writer.amount(5)),
                (DAY,'fixture','',DAY,writer.amount(1)),
                (DAY,'fixture','earlier','',writer.amount(earlier))])
        self.model.side_effect = self.disputed_vote

    def disputed_vote(self, body):
        ids = sorted(r['id'] for r in ballot(body))
        self.votes.append(ids)
        # Each call settles at $0.02. Only the second group needs a third pass.
        yes = ids[0] != 2 or self.votes.count(ids) != 2
        status, reply = completion([answer(n,yes) for n in ids])
        reply['usage'] = dict(prompt_tokens=3500,completion_tokens=1300)
        return status, reply

    def test_daily_limit_on_third_vote_keeps_completed_group(self):
        with patch('mission_daily_pool.day',return_value=DAY):
            self.close_to_daily_limit()
            self.assertEqual(self.editor.turn(),21)
            self.assertEqual(self.editor.pool._bucket('day',DAY)[0],writer.amount(9.94))
            self.assertEqual([len(ids) for ids in self.votes],[21,20,21,20])
            self.assertEqual(self.actions.count('/api/v1/daily/done'),1)
            self.assertNotIn('/api/v1/daily/release',self.actions)
            with connect(self.path) as db:
                states = {r[0]:tuple(r[1:]) for r in db.execute(
                    'SELECT id,stage,brief_state,budget FROM daily_items')}
            self.assertEqual(states,{n:('edit','queued','') if n%2 else ('failed','failed','key')
                                     for n in range(1,42)})
            # The remaining balance really does admit a short brief.
            self.model.side_effect = None
            self.model.return_value = completion(review())
            self.assertEqual(self.editor.turn(),1)
            self.assertEqual(self.charges(),5)

    def test_issue_limit_before_another_group_yields_its_result_preserves_hold(self):
        self.stage(count=81)
        pool = self.editor.pool
        with pool.db:
            pool.db.execute("INSERT INTO calls(issue,cost) VALUES(?,?)",(DAY,writer.amount(3.838)))

        def respond(body):
            group = min(r['id'] for r in ballot(body))
            if group == 1:
                return 503, dict(usage=dict(prompt_tokens=31,completion_tokens=0))
            return self.disputed_vote(body)

        self.model.side_effect = respond
        with patch('sys.stderr',new_callable=io.StringIO):
            self.assertEqual(self.editor.turn(),27)
        self.assertEqual(self.model.call_count,5)
        with connect(self.path) as db:
            states = {r[0]:tuple(r[1:]) for r in db.execute(
                "SELECT id,stage,budget,json_extract(assessment,'$.hold') FROM daily_items")}
        expected = [('edit','',None), ('decide','',1), ('failed','issue',None)]
        self.assertEqual(states,{n:expected[n%3] for n in range(1,82)})
        self.assertEqual(daily_rehearsal.status(Path(self.path),DAY).count('等人核对 decide 条目 '),27)

    def test_lost_mixed_vote_before_commit_reclaims_only_unpaid_pass_next_day(self):
        with patch('mission_daily_pool.day',return_value=DAY):
            self.close_to_daily_limit()
            self.interrupt_done()
        self.assertEqual(self.charges(),4)
        self.restart()
        self.now += 86400
        with patch('mission_daily_pool.day',return_value='2026-12-26'):
            self.assertIsNone(self.editor.turn())
            self.now += 61
            self.assertEqual(self.editor.turn(),41)
            self.assertEqual(self.charges(),5)
            self.assertEqual(self.votes[-1],list(range(2,42,2)))
            self.assertEqual(self.editor.pool._bucket('day','2026-12-26')[0],writer.amount(.02))
            self.assertEqual(self.editor.pool._bucket('issue',DAY)[0],writer.amount(2.86))

    def test_reclaimed_budget_group_does_not_rebuy_votes_or_include_late_arrival(self):
        with patch('mission_daily_pool.day',return_value=DAY):
            self.close_to_daily_limit()
            self.interrupt_done()
            self.restart_with_late_candidate(42)
            self.assertEqual(self.editor.turn(),21)
        self.assertEqual(self.charges(),4)
        with connect(self.path) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM daily_items WHERE stage='edit'").fetchone()[0],21)
            self.assertEqual(db.execute("SELECT count(*) FROM daily_items WHERE budget='key'").fetchone()[0],20)
            self.assertEqual(db.execute("SELECT stage FROM daily_items WHERE id=42").fetchone()[0],'decide')

    def test_budget_result_cannot_split_a_lease_or_override_a_decision(self):
        self.stage(count=41)
        job = daily_work.next_one(self.path)
        items = [answer(n,True) if n%2 else dict(id=n,budget='issue') for n in range(1,42)]
        def finish(rows):
            return self.worker('daily/done',dict(phase='decide',turn=job['turn'],items=rows))
        self.assertEqual(finish(items[:-1]).status_code,400)
        for invalid in (dict(budget='paper'),dict(budget='demand'),dict(budget='issue',hold=40),
                        dict(budget='issue',retry=40),dict(answer(40,True),budget='issue')):
            self.assertEqual(finish(items[:-2]+[dict(invalid,id=40),items[-1]]).status_code,400)
        with connect(self.path) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM daily_items WHERE stage='decide' AND brief_state='writing'").fetchone()[0],41)
        response = finish(items)
        self.assertEqual(response.status_code,200)
        self.assertEqual(len(response.json['data']['accepted']),21)
        self.assertEqual(finish(items).json['data']['accepted'],[])

    def test_single_vote_budget_still_releases_the_lease_without_buying(self):
        self.stage(count=2)
        self.editor.pool.limits['issue'] = 0
        with self.assertRaisesRegex(writer.Budget,'issue'):
            self.editor.turn()
        self.assertEqual(self.actions.count('/api/v1/daily/release'),1)
        self.assertEqual(self.charges(),0)
        with connect(self.path) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM daily_items WHERE stage='failed' AND budget='issue'").fetchone()[0],2)

    def test_all_groups_stopped_keep_their_actual_limits(self):
        # The 21-item request exceeds the issue balance. The 20-item request
        # fits the issue but exceeds the daily balance shared with older issues.
        with patch('mission_daily_pool.day',return_value=DAY):
            self.close_to_daily_limit(issue=3.927,earlier=.013)
            self.assertEqual(self.editor.turn(),0)
        self.model.assert_not_called()
        with connect(self.path) as db:
            states = {r[0]:tuple(r[1:]) for r in db.execute('SELECT id,stage,budget FROM daily_items')}
        self.assertEqual(states,{n:('failed','issue' if n%2 else 'key') for n in range(1,42)})

    def test_entire_vote_over_one_limit_keeps_single_release(self):
        self.stage(count=41)
        self.editor.pool.limits['issue'] = 0
        with self.assertRaisesRegex(writer.Budget,'issue'):
            self.editor.turn()
        self.model.assert_not_called()
        self.assertEqual(self.actions.count('/api/v1/daily/release'),1)
        self.assertNotIn('/api/v1/daily/done',self.actions)

    def test_first_budget_refusal_does_not_buy_a_cheaper_first_vote(self):
        self.stage(count=41)
        pool = self.editor.pool
        with pool.db:
            pool.db.execute("INSERT INTO calls(issue,cost) VALUES(?,?)",(DAY,writer.amount(3.927)))
        self.model.side_effect = self.disputed_vote
        with self.assertRaisesRegex(writer.Budget,'issue'):
            self.editor.turn()
        self.assertEqual(pool.limits['issue'],writer.amount(4))
        self.model.assert_not_called()
        self.assertEqual(pool._bucket('issue',DAY)[0],writer.amount(3.927))

    def test_full_budget_still_replays_later_groups_after_a_lost_receipt(self):
        self.stage(count=41)
        self.model.side_effect = lambda body: ((503,{}) if len(ballot(body)) == 21 else completion(ballot(body)))
        self.interrupt_done()
        self.assertEqual(self.charges(),2)
        self.restart()
        self.reclaim()
        pool = self.editor.pool
        with pool.db:
            pool.db.execute("INSERT INTO calls(issue,cost) VALUES(?,?)",(DAY,pool.remaining(issue=DAY)))
        self.assertEqual(self.editor.turn(),20)
        self.assertEqual(self.model.call_count,3)
        with connect(self.path) as db:
            states = {r[0]:tuple(r[1:]) for r in db.execute('SELECT id,stage,budget FROM daily_items')}
        self.assertEqual(states,{n:('failed','issue') if n%2 else ('edit','') for n in range(1,42)})

    def test_transient_vote_only_exhausts_its_group_and_preserves_paid_holds(self):
        self.stage(count=120)
        attempts = {1: 0, 2: 0, 3: 0}

        def respond(body):
            rows = ballot(body)
            group = min(row['id'] for row in rows)
            attempts[group] += 1
            if group == 2:
                return 503, dict(usage=dict(prompt_tokens=31, completion_tokens=0))
            if group == 3 and attempts[group] > 1:
                return 503, {}
            return completion(rows)

        self.model.side_effect = respond
        with patch('sys.stderr', new_callable=io.StringIO):
            self.assertEqual(self.editor.turn(), 40)
        for delay in (61, 121):
            self.restart()
            self.now += delay
            with self.assertRaises(OSError):
                self.editor.turn()
        with connect(self.path) as db:
            states = {r[0]: r[1] for r in db.execute('SELECT id,stage FROM daily_items')}
        self.assertEqual(states, {i: ('failed', 'edit', 'decide')[i % 3] for i in range(1, 121)})
        status = daily_rehearsal.status(Path(self.path), DAY)
        self.assertEqual(status.count('等人核对 decide 条目 '), 40)
        self.assertIn('等人核对 decide 条目 2', status.splitlines())
        self.assertEqual(attempts, {1: 2, 2: 1, 3: 4})
        self.assertEqual(self.charges(), 4)

    def test_only_admitted_article_on_hold_is_not_announced_as_rejected(self):
        with connect(self.path, write=True) as db:
            db.execute("INSERT INTO sqlite_sequence(name,seq) VALUES('daily_items',40)")
        self.stage(count=1)
        self.model.side_effect = [completion([answer(41, True)]), completion([answer(41, True)]),
                                  (503, dict(usage=dict(prompt_tokens=31, completion_tokens=0)))]
        self.assertEqual(self.editor.turn(), 1)
        with patch('sys.stderr', new_callable=io.StringIO):
            self.assertEqual(self.editor.turn(), 0)
        feeds = {'feed/paper/test': dict(state='ready')}
        daily_run.publish_reviewed(self.path, DAY, at(9, 41), at(), feeds, True, False)
        channel = Mock(path=self.path, origin='https://example.org')
        channel.clock.return_value = int(at(9, 42).timestamp() * 1000)
        channel.send.return_value = 'sent'
        self.assertTrue(daily_run.deliver(channel))
        self.assertFalse(daily_run.deliver(channel))
        channel.send.assert_called_once()
        message = channel.send.call_args.args[0]
        self.assertEqual(message['at'], dict(isAtAll=False, atMobiles=[]))
        with connect(self.path) as db:
            notice = daily.issue(db, DAY)['notice']
        self.assertEqual(notice, '1 篇还没定稿。')
        text = message['markdown']['text']
        self.assertIn(notice, text)
        for private in ('今天没有特别值得看的', '条目', '账目', 'edit', '核对'):
            self.assertNotIn(private, text)

    def test_held_vote_isolated_to_one_comparison_group_and_recovers_without_rebuy(self):
        self.stage(count=120)
        problem = []
        def missing(body):
            problem.extend(r['id'] for r in ballot(body))
            return 503, dict(usage=dict(prompt_tokens=1, completion_tokens=0))
        initial = True
        def respond(body):
            nonlocal initial
            if initial:
                initial = False
                return missing(body)
            return completion([answer(r['id'], False) for r in ballot(body)])
        self.model.side_effect = respond
        with patch('sys.stderr', new_callable=io.StringIO):
            self.assertEqual(self.editor.turn(), 80)
        self.assertEqual(len(problem), 40)
        self.assertEqual(self.charges(), 5)
        with connect(self.path) as db:
            self.assertEqual(set(problem), {r[0] for r in db.execute("SELECT id FROM daily_items WHERE stage='decide'")})
        # Restore the original first round. Only the second round for this group is still missing.
        step = self.editor.pool.db.execute('SELECT step FROM paid_steps WHERE call_id=1').fetchone()[0]
        (self.editor.drafts / step).write_text(json.dumps(completion([answer(i, False) for i in problem])[1]))
        self.restart()
        self.now += 1799
        self.assertIsNone(self.editor.turn())
        self.now += 2
        self.assertEqual(self.editor.turn(), 40)
        self.assertEqual(self.charges(), 6)

    def test_two_slow_rounds_still_finish_once(self):
        self.stage()
        self.model.side_effect = self.vote
        self.assertEqual(self.editor.turn(), 1)
        self.assertEqual(self.charges(), 2)
        self.assertEqual(self.votes, [[1], [1]])

    def test_120_candidates_six_calls_renew_the_entire_edition(self):
        self.stage(count=120)
        def slow(body):
            with connect(self.path) as db:
                self.assertEqual([r[0] for r in db.execute('SELECT DISTINCT due FROM daily_items')],
                                 [self.now + 1800])
            return self.vote(body)
        self.model.side_effect = slow
        self.assertEqual(self.editor.turn(), 120)
        self.assertEqual(self.charges(), 6)
        self.assertEqual([len(ids) for ids in self.votes], [40]*6)
        self.assertNotEqual(self.votes[:3], self.votes[3:])
        for groups in (self.votes[:3], self.votes[3:]):
            self.assertEqual(sorted(sum(groups, [])), list(range(1,121)))

    def restart_with_late_candidate(self, number):
        self.restart()
        self.now += 1900
        self.assertIsNone(self.editor.turn())  # Expire the lost lease, starting the retry delay.
        self.now += 30
        n, = daily.ingest(self.path, DAY, [paper(number)])
        with connect(self.path, write=True) as db:
            db.execute("""UPDATE daily_items SET stage='decide',material='full',body=?,assessment=?,grade='必看'
                          WHERE id=?""", (QUOTE, daily.encode(examined()), n))
        self.now += 31  # Both the old batch and the new arrival are now eligible.

    def test_paid_final_vote_survives_expiry_and_a_late_41st_candidate(self):
        self.stage(count=40)
        self.model.side_effect = lambda body: completion([answer(r['id'], r['id'] == 41) for r in ballot(body)])
        self.interrupt_done()
        self.assertEqual(self.charges(), 2)
        self.restart_with_late_candidate(41)
        accepted = self.editor.turn()
        self.assertEqual(self.charges(), 2)
        self.assertEqual((accepted, self.model.call_count), (40, 2))
        self.assertEqual(self.editor.turn(), 1)
        self.assertEqual((self.charges(), self.model.call_count), (4, 4))
        with connect(self.path) as db:
            rows = db.execute("SELECT stage,assessment FROM daily_items ORDER BY id").fetchall()
        self.assertEqual([r['stage'] for r in rows], ['rejected'] * 40 + ['edit'])
        self.assertFalse(any('comparison_batch' in json.loads(r['assessment']) for r in rows))

    def test_late_arrival_does_not_reshuffle_three_groups_after_one_failed_vote(self):
        self.stage(count=81)

        def respond(body):
            ids = sorted(r['id'] for r in ballot(body))
            self.votes.append(ids)
            if len(self.votes) == 6:  # Third group's second ballot, no usage.
                return 503, {}
            return completion([answer(n, False) for n in ids])

        self.model.side_effect = respond
        self.interrupt_done()
        self.assertEqual(self.charges(), 5)
        self.restart_with_late_candidate(82)
        accepted = self.editor.turn()
        self.assertEqual(self.charges(), 6)
        self.assertEqual(accepted, 81)
        self.assertEqual(self.votes[6:], [self.votes[5]])
        self.assertEqual(self.editor.turn(), 1)
        self.assertEqual(self.votes[7:], [[82], [82]])
        self.assertEqual(self.charges(), 8)

    def test_restart_after_two_groups_pays_for_only_the_other_four(self):
        self.stage(count=120)
        self.model.side_effect = self.vote
        def interrupted(route, data):
            if route == 'renew' and len(self.votes) == 2:
                raise Interrupted
            return writer.Editor.exchange(self.editor, route, data)
        with patch.object(self.editor, 'exchange', interrupted), self.assertRaises(Interrupted):
            self.editor.turn()
        self.assertEqual(self.charges(), 2)
        self.restart()
        self.now += 1900
        self.assertIsNone(self.editor.turn())  # expired, waiting for retry delay
        self.now += 61
        self.assertEqual(self.editor.turn(), 120)
        self.assertEqual(self.charges(), 6)
        self.assertEqual(sorted(sum(self.votes[:3], [])), list(range(1,121)))

    def test_lost_turn_saves_last_reply_and_stops_before_another_charge(self):
        self.stage()
        def revoke(body):
            self.reclaim()
            return self.vote(body)
        self.model.side_effect = revoke
        self.assertEqual(self.editor.turn(), 0)
        self.assertEqual(self.charges(), 1)
        self.assertNotIn('/api/v1/daily/done', self.actions)
        self.assertNotIn('/api/v1/daily/release', self.actions)
        self.model.side_effect = self.vote
        self.restart()
        self.assertEqual(self.editor.turn(), 1)
        self.assertEqual(self.charges(), 2)

    def test_changed_article_body_invalidates_ballots_even_for_identical_excerpts(self):
        self.stage()
        self.model.side_effect = self.vote
        self.interrupt_done()
        self.assertEqual(self.charges(), 2)
        self.reclaim()
        with connect(self.path, write=True) as db:
            db.execute("UPDATE daily_items SET body=body||' Additional material.'")
        self.restart()
        self.assertEqual(self.editor.turn(), 1)
        self.assertEqual(self.charges(), 4)

    def interrupt_done(self):
        def interrupt(route, data):
            if route == 'done':
                raise Interrupted
            return writer.Editor.exchange(self.editor, route, data)
        with patch.object(self.editor, 'exchange', interrupt), self.assertRaises(Interrupted):
            self.editor.turn()

    def test_all_review_stages_reuse_verified_results_after_lost_delivery(self):
        self.stage('screen')
        for step, reply in enumerate(([dict(id=1, grade='值得看', reason='有强基线。', score=81)],
                                      [dict(id=1, grade='必看', reason='有新数据。')], examined(), review()), 1):
            with self.subTest(step=step):
                if step in (3,4):
                    with connect(self.path, write=True) as db:
                        db.execute("UPDATE daily_items SET stage=?,grade='必看'", ('review' if step==3 else 'edit',))
                self.model.return_value = completion(reply)
                self.interrupt_done()
                self.reclaim()
                self.restart()
                self.assertEqual(self.editor.turn(), 1)
                self.assertEqual(self.charges(), step)
        self.assertEqual(self.card(1)['brief_state'], 'ready')

    def test_concurrent_processes_sharing_the_same_job_pay_only_once_per_round(self):
        self.stage()
        job = daily_work.next_one(self.path)
        def run(i):
            result = subprocess.run([sys.executable, '-B', '-c', 'from tests.test_daily_cache import same_batch; same_batch()'],
                                    input=json.dumps([self.profile, str(self.path), job, i]), text=True, timeout=50,
                                    env=dict(os.environ, HOME=str(self.root)), capture_output=True)
            self.assertEqual(result.returncode, 0, result.stderr[-500:])
            return int(result.stdout.strip())
        with ThreadPoolExecutor(max_workers=2) as executor:
            self.assertEqual(sorted(executor.map(run, (0,1))), [0,1])
        self.assertEqual(self.charges(), 2)

    def test_renew_requires_writer_exact_ids_unexpired_turn_and_same_day(self):
        self.stage(count=2)
        job = daily_work.next_one(self.path)
        data = dict(phase=job['phase'], day=DAY, turn=job['turn'], ids=[1,2])
        route = 'daily/renew'
        self.assertEqual(self.client.post('/api/v1/'+route, json=data).status_code, 401)
        for bad in ([1], [1,1], [1,3], [1,True], [], None):
            res = self.worker(route, dict(data, ids=bad))
            self.assertTrue(res.status_code == 400 or res.json['data']['active'] is False)
        self.assertFalse(self.worker(route,dict(data,day='2026-12-24')).json['data']['active'])
        self.assertFalse(self.worker(route,dict(data,turn=job['turn']+1)).json['data']['active'])
        self.now += 100
        self.assertTrue(self.worker(route, data).json['data']['active'])
        with connect(self.path) as db:
            self.assertEqual([r[0] for r in db.execute('SELECT due FROM daily_items')], [self.now+1800]*2)
        self.now += 1800
        self.assertFalse(self.worker(route, data).json['data']['active'])
        self.assertIsNone(self.editor.turn())
        self.now += 61
        self.assertGreater(daily_work.next_one(self.path)['turn'], job['turn'])
        self.assertFalse(self.worker(route, data).json['data']['active'])


class ReviewRoom(WritingFixture):
    def test_other_unsettled_manuscripts_keep_their_vote_and_edit_money(self):
        daily.ingest(self.path, DAY, [paper(i+1) for i in range(21)])
        with connect(self.path, write=True) as db:
            db.execute("UPDATE daily_issues SET final_window=1")
            db.execute("""UPDATE daily_items SET stage='decide',material='full',body=?,assessment=?""",
                       (QUOTE, daily.encode(examined())))
            db.execute("UPDATE daily_items SET due=? WHERE id<=20",(int(time.time())+300,))
            db.execute("UPDATE daily_items SET stage='review',assessment='{}' WHERE id=21")
        pool = self.editor.pool
        name, _, cap = pool.keys[0]
        pool._reserve(name, cap, pool.models['standard'], writer.amount(2.40), DAY, False, '')
        self.model.return_value = completion(examined())
        self.editor.turn()
        self.model.assert_not_called()
        with connect(self.path) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM daily_items WHERE stage='decide'").fetchone()[0],20)
            self.assertEqual(db.execute("SELECT stage FROM daily_items WHERE id=21").fetchone()[0],'rejected')
        self.assertEqual(pool.limits['issue'],writer.amount(4))

    def test_review_excerpt_keeps_four_sections_and_checks_the_original(self):
        daily.ingest(self.path,DAY,[paper()])
        headings = ['Introduction','Method','Results','Limitations']
        text = ''.join('## '+h+'\n'+(QUOTE+'\n')*900 for h in headings)
        with connect(self.path,write=True) as db:
            db.execute("UPDATE daily_items SET stage='review',material='full',body=?",(text,))
        self.model.return_value = completion(examined())
        self.assertEqual(self.editor.turn(),1)
        data = json.loads(self.model.call_args.args[-1]['messages'][1]['content'])
        self.assertTrue(data['abridged'])
        self.assertLessEqual(len(data['text'].encode()),32000)
        for h in headings:
            self.assertIn('## '+h,data['text'])
        with connect(self.path) as db:
            self.assertEqual(db.execute("SELECT body FROM daily_items").fetchone()[0],text)

    def test_full_issue_settles_in_time_to_review_the_remaining_places(self):
        daily.ingest(self.path,DAY,[paper(i+1) for i in range(24)])
        with connect(self.path,write=True) as db:
            db.execute("UPDATE daily_issues SET final_window=1,paper_state='ready'")
            db.execute("""UPDATE daily_items SET stage='review',material='full',body=?""",(QUOTE,))
        def answer_all(body):
            name = body['response_format']['json_schema']['name']
            if name=='referee':
                return completion(examined())
            if name=='selection':
                return completion(ballot(body))
            return completion(review())
        self.model.side_effect = answer_all
        for _ in range(60):
            if self.editor.turn() is None:
                break
        with connect(self.path) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM daily_items WHERE stage='selected'").fetchone()[0],24)
        self.assertLess(self.editor.pool._bucket('issue',DAY)[0],writer.amount(2))

    def test_one_more_review_must_also_fit_the_shared_day_and_channel(self):
        daily.ingest(self.path, DAY, [paper()])
        with connect(self.path,write=True) as db:
            db.execute("UPDATE daily_items SET stage='review',material='full',body=?",(QUOTE,))
        pool = self.editor.pool
        with pool.db as ledger, patch('mission_daily_pool.day',return_value=DAY):
            ledger.executemany('INSERT INTO calls(day,alias,issue,cost) VALUES(?,?,?,?)',
                [(DAY,'other','old',writer.amount(5)),(DAY,'fixture','earlier',writer.amount(4.8))])
            ledger.commit()
            self.model.return_value = completion(examined())
            self.editor.turn()
        self.model.assert_not_called()
        self.assertEqual(pool._bucket('issue',DAY)[0],0)

    def test_compact_edit_near_limit_uses_one_charge_and_keeps_original(self):
        daily.ingest(self.path, DAY, [paper()])
        long_text = (QUOTE+'\n')*2700
        with connect(self.path,write=True) as db:
            db.execute("""UPDATE daily_items SET stage='edit',material='full',body=?,assessment=?,grade='必看'""",
                       (long_text,daily.encode(examined())))
        pool = self.editor.pool
        name, _, cap = pool.keys[0]
        pool._reserve(name,cap,pool.models['standard'],writer.amount(3.88),DAY,False,'')
        self.model.return_value = completion(review())
        self.assertEqual(self.editor.turn(),1)
        self.model.assert_called_once()
        self.assertLessEqual(len(writer.encode(self.model.call_args.args[0]))+1024,32768)
        with connect(self.path) as db:
            self.assertEqual(tuple(db.execute("SELECT stage,body FROM daily_items").fetchone()),('selected',long_text))
