"""Synthetic clock, model, account and ledger. Real job transitions and independent writer processes."""
from concurrent.futures import ThreadPoolExecutor
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from unittest.mock import Mock, patch

from bounty import daily, daily_work
from bounty.db import connect
import mission_daily as writer
import mission_daily_cache as checkpoints
from tests.test_daily import DAY, brief, paper
from tests.test_daily_paper import sample
from tests.test_daily_reading import QUOTE, review
from tests.test_daily_review import examined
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
        self.model.side_effect = [completion({}), completion(examined())]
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

    def test_paid_screen_without_usable_rows_does_not_start_a_new_attempt_on_replay(self):
        self.stage('screen')
        self.model.return_value = completion([])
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
        for step, reply in enumerate(([dict(id=1, grade='值得看', reason='有强基线。')],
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
