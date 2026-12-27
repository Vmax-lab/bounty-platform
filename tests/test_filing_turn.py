"""附件整理让路时只归还本次尝试。走真实接口和临时库，时间不随重领推进。"""
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

import mission_priority
from bounty import archive, attach, librarian, library
from bounty.db import connect, initialize
from bounty.service import InvalidAction
from tests.test_attachments import Fixture, HOURS


class FilingTurnTest(Fixture):
    def claim(self, file_id):
        item = self.machine('/filing/next', dict(interruptible=True))['next']
        self.assertEqual(item['id'], file_id)
        self.assertIsInstance(item.get('turn'), str)
        self.assertTrue(item['turn'])
        return item['turn']

    def reject(self, file_id, data, status=400):
        before = self.row(file_id)
        for action, body in (('text', dict(text='迟到', total=2)), ('done', dict(title='迟到')),
                             ('release', {}), ('release', dict(transient=True))):
            self.machine(f'/filing/{file_id}/{action}', {**body, **data}, status=status)
            self.assertEqual(self.row(file_id), before, action)

    def test_three_interruptions_then_finish_in_the_same_second(self):
        _, n = self.sent()
        turns = set()
        with patch.object(attach, 'now', return_value=HOURS(0)):
            for _ in range(3):
                turn = self.claim(n)
                self.assertNotIn(turn, turns)
                turns.add(turn)
                self.machine(f'/filing/{n}/text', dict(turn=turn, text='托盘', total=2))
                result = self.machine(f'/filing/{n}/release', dict(turn=turn, transient=True))
                row = self.row(n)
                self.assertEqual((result['filing'], row['tries'], row['taken_at'], row['filing_turn'], row['text'], row['doc_id']),
                                 ('waiting', 0, None, None, '', None))
                self.machine(f'/filing/{n}/release', dict(turn=turn, transient=True), status=400)
            current = self.claim(n)
            self.assertNotIn(current, turns)
            self.machine(f'/filing/{n}/done', dict(turn=current, title='缺了原文'), status=400)
            self.machine(f'/filing/{n}/text', dict(turn=current, text='托盘 42 厘米', total=8))
            for old in turns:
                self.reject(n, dict(turn=old))
            self.reject(n, {})
            answer = dict(turn=current, title='托盘尺寸')
            saved = self.machine(f'/filing/{n}/done', answer)
            self.assertEqual(self.machine(f'/filing/{n}/done', answer), saved)
            self.assertEqual((saved['filing'], self.row(n)['tries']), ('done', 1))
            with connect(self.path) as db:
                self.assertIn('托盘 42 厘米', library.get(db, saved['doc_id'], 1)['body'])
            self.reject(n, {})
            self.reject(n, dict(turn=turns.pop()))
            self.machine(f'/filing/{n}/release', dict(turn=current, transient=True), status=400)
            self.machine(f'/filing/{n}/text', dict(turn=current, text='', total=0), status=400)
            self.assertIsNone(self.machine('/filing/next')['next'])

    def test_true_failures_still_count_even_if_the_third_attempt_yields(self):
        _, n = self.sent()
        for flags, tries, state in (({}, 1, 'waiting'), (dict(transient=False), 2, 'waiting'),
                                    (dict(transient=True), 2, 'waiting'), ({}, 3, 'failed')):
            turn = self.claim(n)
            result = self.machine(f'/filing/{n}/release', dict(turn=turn, **flags))
            self.assertEqual((self.row(n)['tries'], result['filing']), (tries, state))
        self.assertIsNone(self.machine('/filing/next', dict(interruptible=True))['next'])
        self.reject(n, dict(turn=turn))

    def test_claim_refunds_third_filing_even_if_no_other_request_arrives(self):
        _, n = self.sent()
        self.set(n, tries=2)
        turn = self.claim(n)
        self.machine(f'/filing/{n}/text', dict(turn=turn, text='步骤', total=2))
        take = dict(vault=1, handoff=dict(kind='filing', id=n, turn=turn))
        before = self.row(n)
        self.assertIsNone(self.machine('/asks/next', take)['next'])
        self.assertEqual(self.row(n), before)
        asked = librarian.ask(self.path, 1, '先答这个')
        found = self.machine('/asks/next', take)
        self.assertEqual(found['next']['id'], asked)
        self.assertTrue(found['handoff_checked'])
        # 领题后即使断线或重启，也不依赖另一次暂退请求。
        initialize(self.path)
        row = self.row(n)
        self.assertEqual((row['tries'], row['taken_at'], row['text'], row['filing_turn']), (2, None, '', None))
        later = self.claim(n)
        self.assertNotEqual(later, turn)
        librarian.ask(self.path, 1, '再问一个')
        self.assertIsNotNone(self.machine('/asks/next', take)['next'])
        self.assertEqual(self.row(n)['filing_turn'], later)
        self.assertEqual(self.row(n)['tries'], 3)

    def test_pause_and_question_claim_rollback_together(self):
        _, n = self.sent()
        turn = self.claim(n)
        ask_id = librarian.ask(self.path, 1, '什么尺寸')
        before = self.row(n)
        with connect(self.path, write=True) as db:
            db.execute("""CREATE TRIGGER do_not_pause BEFORE UPDATE OF taken_at ON attachments
                          WHEN NEW.taken_at IS NULL BEGIN SELECT RAISE(ABORT, 'injected'); END""")
        with self.assertRaisesRegex(sqlite3.IntegrityError, 'injected'):
            librarian.next_ask(self.path, lambda db: attach.pause_filing(db, n, turn))
        self.assertEqual(self.row(n), before)
        asked = self.machine('/asks/next', dict(vault=1))['next']
        self.assertEqual((asked['id'], asked['turn']), (ask_id, 1))

    def test_lost_claim_response_reuses_only_current_unstarted_question(self):
        _, n = self.sent()
        job = dict(kind='filing', id=n, turn=self.claim(n))
        first, second = (librarian.ask(self.path, 1, q) for q in ('第一个', '第二个'))
        polls = []
        def lost(method, path, data):
            polls.append(data)
            out = self.machine(path, data)
            if len(polls) <= 3:
                raise TimeoutError('站点已提交，回执丢失')
            return dict(data=out)
        worker = mission_priority.Questions(lost, str, 10, False)
        for _ in range(3):
            with self.assertRaises(TimeoutError):
                worker._poll(job)
        self.assertEqual(self.row(n)['tries'], 0)
        item = worker.next()
        self.assertEqual((item['id'], item['turn']), (first, 1))
        self.assertEqual(len({x['poll'] for x in polls}), 1)
        self.machine(f'/asks/{first}/step', dict(turn=1, did=[dict(say='开始看', refs=[])]))
        self.assertIsNone(self.machine('/asks/next', polls[0])['next'])
        item = worker.next()
        self.assertEqual((item['id'], item['turn']), (second, 1))
        self.assertNotEqual(polls[-1]['poll'], polls[0]['poll'])

    def test_ended_or_expired_claim_wont_reappear_on_same_poll(self):
        for state in ('released', 'answered', 'expired'):
            with self.subTest(state=state):
                number = librarian.ask(self.path, 1, '核对领取')
                data = dict(vault=1, poll=f'{number:032x}')
                item = self.machine('/asks/next', data)['next']
                self.assertEqual(item['id'], number)
                if state == 'released':
                    librarian.release(self.path, number, 1)
                elif state == 'answered':
                    librarian.answer(self.path, number, '完成', turn=1)
                else:
                    with connect(self.path, write=True) as db:
                        db.execute('UPDATE asks SET taken_at=? WHERE id=?', (HOURS(-1), number))
                self.assertIsNone(self.machine('/asks/next', data)['next'])
                if state != 'answered':
                    fresh = self.machine('/asks/next', dict(vault=1, poll=f'{number+100:032x}'))['next']
                    self.assertEqual((fresh['id'], fresh['turn']), (number, 2))
                    librarian.answer(self.path, number, '完成', turn=2)

    def test_handoff_cannot_change_a_hidden_or_legacy_attachment(self):
        task, n = self.sent()
        turn = self.claim(n)
        self.make_private(task)
        before = self.row(n)
        librarian.ask(self.path, 1, '先回答')
        self.machine('/asks/next', dict(vault=1, handoff=dict(kind='filing', id=n, turn=turn)))
        self.assertEqual(self.row(n), before)
        _, other = self.sent()
        self.machine('/filing/next')
        before = self.row(other)
        librarian.ask(self.path, 1, '接着问')
        for bad in (True, {}, dict(kind='filing', id=other, turn=''), dict(kind='other', turn=turn)):
            self.machine('/asks/next', dict(vault=1, handoff=bad), status=400)
        self.machine('/asks/next', dict(vault=1, handoff=dict(kind='filing', id=other, turn=turn)))
        self.assertEqual(self.row(other), before)

    def test_expiry_and_legacy_clients(self):
        _, n = self.sent()
        old = self.claim(n)
        self.set(n, taken_at=HOURS(-1))
        self.reject(n, dict(turn=old))
        item = self.ask('POST', '/filing/next', 'machine')['next']
        self.assertNotIn('turn', item)
        self.machine(f'/filing/{n}/text', dict(text='托盘', total=2))
        self.reject(n, dict(turn=old))
        self.machine(f'/filing/{n}/release', dict(transient=True), status=400)
        self.ask('POST', f'/filing/{n}/release', 'machine')
        current = self.claim(n)
        self.assertEqual(self.row(n)['tries'], 3)
        self.machine(f'/filing/{n}/text', dict(turn=current, text='尺寸', total=2))
        self.reject(n, {})
        self.set(n, taken_at=HOURS(-1))
        self.assertIsNone(self.machine('/filing/next')['next'])
        self.assertEqual(self.state(n), 'failed')

    def test_flags_and_machine_permissions(self):
        _, n = self.sent()
        self.ask('POST', '/filing/next', 1, dict(interruptible=True), status=401)
        for bad in (1, 'true', None):
            self.machine('/filing/next', dict(interruptible=bad), status=400)
        turn = self.claim(n)
        self.assertNotIn(turn, str(self.ask('GET', f'/attachments/{n}')))
        for bad in (1, 'true', None):
            self.machine(f'/filing/{n}/release', dict(turn=turn, transient=bad), status=400)
        self.reject(n, dict(turn=True))
        _, other = self.sent()
        self.reject(n, dict(turn=self.claim(other)))
        self.ask('POST', f'/filing/{n}/release', 1, dict(turn=turn, transient=True), status=401)
        self.assertEqual(self.row(n)['tries'], 1)

    def test_no_writes_after_privacy_deletion_or_loss(self):
        hidden = {}
        for change in (lambda t, n: self.make_private(t), lambda t, n: self.ask('DELETE', f'/attachments/{n}'),
                       lambda t, n: archive.soft_delete(self.path, t, 1), lambda t, n: self.machine(f'/keeper/{n}/gone')):
            task, n = self.sent()
            self.set(n, tries=2)
            turn = self.claim(n)
            self.machine(f'/filing/{n}/text', dict(turn=turn, text='托盘', total=2))
            change(task, n)
            self.reject(n, dict(turn=turn), status=404)
            self.set(n, taken_at=HOURS(-1))
            hidden[n] = self.row(n)
            self.assertIsNone(self.machine('/filing/next', dict(interruptible=True))['next'])
        _, public = self.sent()
        self.claim(public)  # 领别的附件时，超时清理也不能改写这些已经不能碰的行
        self.assertEqual({n: self.row(n) for n in hidden}, hidden)

    def test_two_releases_refund_only_once(self):
        _, n = self.sent()
        self.machine(f'/filing/{n}/release', dict(turn=self.claim(n)))
        turn = self.claim(n)

        def release(_):
            try:
                attach.filing_release(self.path, n, turn=turn, transient=True)
                return True
            except InvalidAction:
                return False

        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(sum(pool.map(release, range(2))), 1)
        self.assertEqual(self.row(n)['tries'], 1)

    def test_failed_release_rolls_back_refund_and_text(self):
        _, n = self.sent()
        turn = self.claim(n)
        self.machine(f'/filing/{n}/text', dict(turn=turn, text='托盘', total=2))
        before = self.row(n)
        with connect(self.path, write=True) as db:
            db.execute("""CREATE TRIGGER stop_release BEFORE UPDATE OF taken_at ON attachments
                          WHEN NEW.taken_at IS NULL BEGIN SELECT RAISE(ABORT, 'injected'); END""")
        with self.assertRaisesRegex(sqlite3.IntegrityError, 'injected'):
            attach.filing_release(self.path, n, turn=turn, transient=True)
        self.assertEqual(self.row(n), before)

    def test_original_and_finished_extraction_survive_yield(self):
        text = '托盘 42 厘米'
        n = self.upload(text.encode())
        doc = self.ask('POST', '/docs', 1, dict(file=n, project='仓库'), status=201)['doc']['id']
        self.assertEqual(self.take(n), text.encode())
        turn = self.claim(n)
        self.machine(f'/filing/{n}/text', dict(turn=turn, text=text, total=len(text)))
        before = self.row(n)
        self.machine(f'/filing/{n}/release', dict(turn=turn, transient=True))
        after = self.row(n)
        for key in ('sent_at', 'size', 'chars', 'wrote', 'doc_id'):
            self.assertEqual(after[key], before[key])
        self.assertEqual(after['text'], '')
        with connect(self.path) as db:
            self.assertIn(text, library.get(db, doc, 1)['body'])
        current = self.claim(n)
        self.machine(f'/filing/{n}/text', dict(turn=current, text=text, total=len(text)))
        self.assertEqual(self.machine(f'/filing/{n}/done', dict(turn=current, title='尺寸'))['doc_id'], doc)

    def test_upgrade_preserves_inflight_work_and_restart_preserves_turn(self):
        _, n = self.sent()
        self.machine('/filing/next')
        self.machine(f'/filing/{n}/text', dict(text='托盘', total=2))
        with connect(self.path, write=True) as db:
            db.execute('ALTER TABLE attachments DROP COLUMN filing_turn')
        before = self.row(n)
        initialize(self.path)
        self.assertEqual(self.row(n), dict(before, filing_turn=None))
        self.machine(f'/filing/{n}/release')
        turn = self.claim(n)
        initialize(self.path)
        self.machine(f'/filing/{n}/release', dict(turn=turn, transient=True))
        self.assertEqual(self.row(n)['tries'], 1)
