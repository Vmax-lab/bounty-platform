"""Synthetic accounts and a recording robot only. No real HTTP, credentials or business data."""
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timedelta, timezone
import io
import json
from pathlib import Path
import sqlite3
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from werkzeug.exceptions import ServiceUnavailable

from app import create_app
from bounty import alerts, archive, dingtalk, dingtalk_tasks as notices, private, service, stages, teams
from bounty.db import connect, initialize
from deploy import backup
import mission_cli
from tests.test_central_auth import directory

ORIGIN = 'https://mission.example.test'
NUMBERS = {i: '+0000000000' + str(i) for i in (1, 2, 3)}
PAGE, API = '/me/dingtalk', '/api/v1/me/dingtalk'
CONFIG = dict(origin=ORIGIN, accessToken='X' * 36, secret='SEC' + 'Y' * 32,
              events=dict.fromkeys(dingtalk.KINDS, True))


class DirectoryFixture(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.directory = root / 'directory.sqlite'
        self.shared = root / 'dingtalk-contacts.sqlite'
        self.key = root / 'dingtalk-contacts.key'
        directory(self.directory)
        with sqlite3.connect(self.directory) as db:
            db.execute("UPDATE accounts SET name='发起人'")
            for uid, name in [(2, '协作人'), (3, '拆分人')]:
                db.execute("INSERT INTO accounts VALUES (?,?,?,'member',1,X'',X'',0)", (str(uid), f'login{uid}', name))
                db.execute("INSERT INTO identity_users VALUES (?,?,'first')", (str(uid), uid))
                db.execute("INSERT INTO identity_access VALUES (?,'mission',1,NULL)", (str(uid),))
        cfg = root / 'oidc.json'
        cfg.write_text(json.dumps(dict(origin=ORIGIN, issuer='https://auth.example.test',
                                       clientId='fixture', clientSecret='fixture')))
        self.root = root / 'data'
        self.settings = dict(DATA_DIR=str(self.root), TEAM_ACCOUNTS_DATABASE=str(self.directory),
                             TEAM_IDENTITY_CONFIG=str(cfg))
        self.app = create_app(dict(self.settings, TESTING=True))
        self.path = self.app.config['DATABASE']
        self.accounts = self.app.extensions['team_accounts']
        with connect(self.path, write=True) as db:
            db.executemany("INSERT INTO users(name,password,identity_id) VALUES(?,'!',?)",
                           [('发起人', 'member'), ('协作人', '2'), ('拆分人', '3')])
        self.api, self.browser = self.app.test_client(), self.app.test_client()
        with self.app.test_request_context():
            self.headers = {i: {'Authorization': 'Bearer ' + self.accounts.cli_login(key)[1]}
                            for i, key in enumerate(('member', '2', '3'), 1)}
            token = self.accounts.oidc_login(dict(team_id='member', portal_pk=10, sid='test', auth_time=int(time.time())))[1]
            self.browser.set_cookie('__Host-mission_session', token)
        self.now = time.time_ns() // 1_000_000
        self.sent = []
        self.start()
        self.data = dict(title='整理材料', description='不放任务说明', requirements='不放交付要求', tags=['实验'],
                         deadline=(datetime.now(timezone.utc) + timedelta(days=3)).isoformat())

    def start(self, kinds=dingtalk.KINDS, result='sent'):
        self.channel = notices.Channel(self.path, self.app.extensions['ding_contacts'], ORIGIN,
                                       self.accounts.notice_members, kinds,
                                       lambda message: self.sent.append(message) or result)
        self.channel.clock = lambda: self.now
        self.app.extensions['dingtalk'] = self.channel

    def tick(self, seconds=60):
        self.now += seconds * 1000
        self.channel.tick()

    def publish(self, **fields):
        response = self.api.post('/api/v1/tasks', headers=self.headers[1], json=dict(self.data, **fields))
        self.assertEqual(response.status_code, 201, response.text)
        return response.json['data']['id']

    def act(self, task, uid, action, body='不放正文'):
        with self.app.app_context():
            service.act(self.path, task, uid, action, body)

    def bind(self, uid):
        result = self.api.post(API, headers=self.headers[uid], json=dict(mobile=NUMBERS[uid]))
        self.assertEqual(result.status_code, 200)
        self.assertNotIn(NUMBERS[uid], result.text)

    def states(self):
        with connect(self.path) as db:
            return [tuple(r) for r in db.execute('SELECT kind,state,attempts FROM dingtalk_events ORDER BY rowid')]

    def check(self, ids, *words):
        last = self.sent[-1]
        self.assertEqual(last['msgtype'], 'text')
        self.assertEqual(last['at'], dict(isAtAll=False, atMobiles=[NUMBERS[i] for i in ids]))
        body = last['text']['content']
        for word in words:
            self.assertIn(word, body)
        heading, details = body.split('\n', 1)
        self.assertEqual([part[1:] for part in heading.split() if part.startswith('@')], [NUMBERS[i] for i in ids])
        for uid in ids:
            self.assertEqual(body.count(NUMBERS[uid]), 1)
            body = body.replace('@' + NUMBERS[uid], '')
        self.assertNotIn('@', details)
        for secret in ['不放', 'alice', 'login2', '@', '【結 YUI】', ' 件）', ' 发布 ', *NUMBERS.values()]:
            self.assertNotIn(secret, body)


class Notices(DirectoryFixture):
    def test_publication_once_with_and_without_assignment(self):
        self.bind(2)
        first = self.publish()
        second = self.publish(title='已指定', members=[3, 2, 2], join_self=True)
        self.tick(59)
        self.assertFalse(self.sent)
        self.tick(1)
        self.check([], '新任务，大家可以加入', f'{ORIGIN}/tasks/{first}')
        self.tick(20)
        self.check([2], '@' + NUMBERS[2] + ' 拆分人 有新任务给你', '已指定', f'{ORIGIN}/tasks/{second}')
        self.assertEqual(self.states(), [('published', 'sent', 1)] * 2)

    def test_daily_and_tasks_share_a_slot_but_only_tasks_read_and_mention_contacts(self):
        from bounty import daily, daily_run
        self.now = int(datetime(2026, 12, 25, 4, tzinfo=timezone.utc).timestamp() * 1000)
        self.channel.daily = daily_run.deliver
        self.bind(2)
        task = self.publish(members=[2])
        day = '2026-12-25'
        daily.ingest(self.path, day, [dict(kind='paper', title='Synthetic',
                                         url='https://arxiv.org/abs/2612.00001', source='arXiv')])
        with connect(self.path, write=True) as db:
            db.execute("""UPDATE daily_items SET title_zh='实验：验证对照 @全员', summary='合成数据。',
                          stage='selected',brief_state='ready',featured=1""")
            db.execute("""UPDATE daily_issues SET state='published',paper_state='ready',
                          published_at='2026-12-25T09:10:00+08:00',push='queued'""")
        contacts = self.app.extensions['ding_contacts']
        with patch.object(contacts, 'read', wraps=contacts.read) as read, \
                patch.object(self.channel, 'members', wraps=self.channel.members) as members:
            self.tick(60)
            self.assertEqual(len(self.sent), 1)
            self.assertEqual(self.sent[0]['msgtype'], 'markdown')
            self.assertEqual(self.sent[0]['at'], dict(isAtAll=False, atMobiles=[]))
            self.assertIn('实验：验证对照', self.sent[0]['markdown']['text'])
            self.assertNotIn('@', self.sent[0]['markdown']['text'])
            self.assertNotIn(NUMBERS[2], str(self.sent[0]))
            read.assert_not_called()
            members.assert_not_called()
            # A change in the shared store before the task gets its turn must take effect.
            contacts.save('2', NUMBERS[3])
            self.tick(19)
            self.assertEqual(len(self.sent), 1)
            self.tick(1)
            read.assert_called_once_with('2')
        self.assertEqual(len(self.sent), 2)
        self.check([3], '@' + NUMBERS[3] + ' 有新任务给你', f'{ORIGIN}/tasks/{task}')
        self.assertEqual(self.states(), [('published', 'sent', 1)])

    def test_daily_alone_does_not_enable_contact_registration_or_restore_local_storage(self):
        self.start(('daily',))
        user = self.headers[2]
        self.assertFalse(self.api.get(API, headers=user).json['data']['available'])
        self.assertEqual(self.api.post(API, json=dict(mobile=NUMBERS[2]), headers=user).status_code, 409)
        self.app.extensions['ding_contacts'].save('2', NUMBERS[3])
        self.assertEqual(self.api.get(API, headers=user).json['data'], dict(available=False, masked='•••• 0003'))
        self.assertFalse((self.root / 'dingtalk.key').exists())
        self.assertTrue(self.shared.exists())

    def test_current_deadlines_and_display_name_matching_login(self):
        with sqlite3.connect(self.directory) as db:
            db.execute("UPDATE accounts SET username=name WHERE id='2'")
        first = self.publish(members=[2])
        with connect(self.path, write=True) as db:
            db.execute("UPDATE tasks SET deadline='2099-12-30T14:00:00+00:00' WHERE id=?", (first,))
        self.tick()
        self.assertEqual(self.sent[-1]['text']['content'],
                         f'协作人 有新任务给你\n「整理材料」\n12 月 30 日 22:00 前完成\n{ORIGIN}/tasks/{first}')
        self.bind(2)
        ids = [self.publish(members=[2], title=title) for title in ('甲', '乙', '丙')]
        with connect(self.path, write=True) as db:
            db.execute("UPDATE tasks SET deadline='' WHERE id IN (?,?,?)", ids)
        self.tick()
        self.assertEqual(self.sent[-1]['text']['content'].splitlines(), [f'@{NUMBERS[2]} 有 3 个新任务给你',
                         '「甲」', f'{ORIGIN}/tasks/{ids[0]}', '「乙」', f'{ORIGIN}/tasks/{ids[1]}',
                         '「丙」', f'{ORIGIN}/tasks/{ids[2]}'])

    def test_archiving_parent_keeps_piece_notices(self):
        root = self.publish(kind='team', members=[2])
        self.tick()
        self.sent.clear()
        with self.app.app_context():
            piece = teams.split(self.path, root, 1, dict(title='继续交付', kind='light-normal', tag='实验', members=[2]))
        archive.set_archived(self.path, root, 1, True)
        self.tick()
        self.check([], '有任务指定给你', '继续交付')
        self.act(piece, 2, 'submit')
        self.tick()
        self.check([], '有任务等你验收', '继续交付')
        self.assertEqual(len(self.sent), 2)

    def test_split_review_and_return_merge_by_handler(self):
        root = self.publish(kind='team', members=[2, 3])
        for uid in NUMBERS:
            self.bind(uid)
        self.tick()
        self.sent.clear()
        with self.app.app_context():
            pieces = teams.split_many(self.path, root, 3, ['甲分工', '乙分工'],
                                      dict(kind='light-normal', tag='实验', members=[2], note='不放说明'))
            teams.split(self.path, root, 3, dict(title='无人指定', kind='light-normal', tag='实验'))
        self.tick()
        self.check([2], '有 2 个任务指定给你', '甲分工', '乙分工')
        for task in pieces:
            self.act(task, 2, 'submit')
            self.now += 5000
        self.tick(55)
        self.check([1, 3], f'@{NUMBERS[1]} @{NUMBERS[3]} 有 2 个任务等你验收', '甲分工', '乙分工')
        for task in pieces:
            self.act(task, 1, 'return', '不放退回原因')
        self.tick()
        self.check([2], '有 2 个任务被退回，请看修改意见', '甲分工', '乙分工')
        self.assertEqual(len(self.sent), 3)

    def test_piece_review_matches_alerts_except_for_submitter(self):
        self.start(['review'])
        root = self.publish(kind='team', members=[2, 3])
        for uid in NUMBERS:
            self.bind(uid)
        for splitter, submitter in [(3, 1), (3, 2), (3, 3), (1, 2)]:
            with self.subTest(splitter=splitter, submitter=submitter):
                with self.app.app_context():
                    piece = teams.split(self.path, root, splitter, dict(title='交付', kind='light-normal', tag='实验'))
                self.act(piece, submitter, 'submit')
                with connect(self.path) as db:
                    expected = [uid for uid in NUMBERS if uid != submitter and any(
                        item['kind'] == 'review' and item['task_id'] == piece for item in alerts.task_items(db, uid))]
                    row = db.execute("SELECT recipients FROM dingtalk_events WHERE kind='review' AND task_id=?",
                                     (piece,)).fetchone()
                self.tick()
                self.assertEqual(json.loads(row[0]) if row else [], expected)
                self.check(expected, '等你验收', f'/tasks/{piece}')

    def test_review_refreshes_roles_and_grants_before_retry(self):
        self.start(['review'], result='rejected')
        for uid in NUMBERS:
            self.bind(uid)
        root = self.publish(kind='team', members=[2, 3])
        with self.app.app_context():
            piece = teams.split(self.path, root, 1, dict(title='重查', kind='light-normal', tag='实验'))
        self.act(piece, 2, 'submit')
        self.tick()
        self.check([1], '等你验收')
        # Stored recipients alone are insufficient when a pending share has a different reviewer now.
        with connect(self.path, write=True) as db:
            db.execute('UPDATE tasks SET owner_id=3 WHERE id=?', (piece,))
        with sqlite3.connect(self.directory) as db:
            db.execute("UPDATE identity_access SET allowed=0 WHERE user_id='member'")
        self.start(['review'])
        self.tick(30)
        self.assertEqual(len(self.sent), 2)
        self.check([3], '有任务等你验收')
        self.assertNotIn('一位成员', self.sent[-1]['text']['content'])

    def test_self_joined_team_with_room_only(self):
        self.publish(title='仍有空位', kind='team', join_self=True, team_size=2)
        full = self.publish(title='已经满员', kind='team', join_self=True, team_size=2)
        self.act(full, 2, 'join')
        self.publish(title='个人自办', join_self=True)
        self.tick()
        self.assertEqual(len(self.sent), 1)
        self.check([], '新任务，大家可以加入', '仍有空位')
        self.assertNotIn('已经满员', self.sent[0]['text']['content'])
        self.assertNotIn('个人自办', self.sent[0]['text']['content'])

    def test_no_active_handlers_cancel_assignment_review_and_return(self):
        self.start(['assigned', 'review', 'returned'])
        root = self.publish(kind='team', members=[2, 3])
        with self.app.app_context():
            teams.split(self.path, root, 1, dict(title='分工', kind='light-normal', tag='实验', members=[2]))
        other = self.publish(members=[3])
        self.act(other, 3, 'submit')
        back = self.publish(members=[2])
        self.act(back, 2, 'submit')
        self.act(back, 1, 'return')
        with sqlite3.connect(self.directory) as db:
            db.execute("UPDATE accounts SET enabled=0 WHERE id='2'")
            db.execute("UPDATE identity_access SET allowed=0 WHERE user_id='member'")
        self.tick()
        self.assertFalse(self.sent)
        self.assertEqual(self.states(), [(kind, 'cancelled', 0) for kind in ('assigned', 'review', 'review', 'returned')])

    def test_filter_inactive_before_batching_and_fallback_only_when_joinable(self):
        self.bind(3)
        self.publish(title='还有位置', kind='team', members=[2], join_self=True, team_size=3)
        self.publish(title='满员不招', kind='team', members=[2], join_self=True, team_size=2)
        self.publish(title='两人中剩一人', members=[2, 3])
        self.publish(title='原来就一人', members=[3])
        with sqlite3.connect(self.directory) as db:
            db.execute("UPDATE identity_access SET expires=1 WHERE user_id='2'")
        self.tick()
        self.check([], '还有位置', '新任务，大家可以加入')
        self.tick(20)
        self.check([3], '两人中剩一人', '原来就一人', '有 2 个新任务给你')
        self.tick(20)
        self.assertEqual(len(self.sent), 2)
        for word in ('一位成员', '满员不招', '协作人'):
            self.assertNotIn(word, str(self.sent))

    def test_titles_keep_counts_dates_codes_and_other_members_login_words(self):
        self.publish(title='2026-12-26 清洗 100000 条 AI 评测数据', members=[2])
        self.publish(title='码130101限流任务，编号123456789012', members=[2])
        self.publish(title='2026-12-26 1000000 条', members=[2])
        self.publish(title='批次 1 2026-12-27 10:00', members=[2])
        with sqlite3.connect(self.directory) as db:
            db.execute("UPDATE accounts SET username='ai' WHERE id='3'")
            db.execute("UPDATE accounts SET name='Ai Lin' WHERE id='2'")
        self.tick()
        self.check([], '2026-12-26 清洗 100000 条 AI 评测数据', '码130101限流任务', '123456789012', 'Ai Lin',
                   '2026-12-26 1000000 条', '批次 1 2026-12-27 10:00')

    def test_phone_shapes_in_titles(self):
        for number in ('+44 0000-000000', '10000000000', '100 0000-0000', '100-0000 0000'):
            self.publish(title='联系 ' + number + ' 完成核对')
        self.tick()
        self.assertEqual(self.sent[0]['text']['content'].count('联系 … 完成核对'), 4)

    def test_no_private_self_phase_comment_or_historical_push(self):
        self.start([])
        old = self.publish()
        self.act(old, 2, 'join')
        self.start()
        self.act(old, 2, 'comment')
        with self.app.app_context():
            stages.deliver(self.path, old, 2, '不放阶段成果')
        solo = self.publish(join_self=True)
        self.act(solo, 1, 'submit')
        closed = self.publish(private=True, kind='team', project='封闭组', members=[2])
        with self.app.app_context():
            piece = teams.split(self.path, closed, 1, dict(title='私密分工', kind='light-normal', tag='实验', members=[2]))
        self.act(piece, 2, 'submit')
        self.act(piece, 1, 'return')
        self.publish(project='封闭组')
        self.start(['review'])
        both = self.publish(join_self=True, members=[2])
        self.act(both, 1, 'submit')
        self.tick()
        self.assertEqual(self.states(), [])
        self.assertFalse(self.sent)

    def test_recheck_visibility_membership_and_latest_review(self):
        gone = self.publish()
        archive.soft_delete(self.path, gone, 1)
        hidden = self.publish()
        with connect(self.path, write=True) as db:
            private.choose(db, hidden, True)
        own = self.publish()
        self.act(own, 1, 'join')  # became self-only while waiting in the batch
        cancelled = self.publish()
        self.act(cancelled, 1, 'comment', '请勿认领')
        left = self.publish(members=[2])
        self.act(left, 2, 'leave')
        self.act(left, 2, 'join')
        done = self.publish(members=[2])
        self.act(done, 2, 'submit')
        self.act(done, 1, 'accept')
        current = self.publish(title='再交一次', members=[2])
        for move in ('submit', 'return', 'submit'):
            self.act(current, 1 if move == 'return' else 2, move)
        self.tick()
        self.tick()
        self.assertEqual(len(self.sent), 1)
        self.check([], '再交一次', '有任务等你验收')
        self.assertEqual([r for r in self.states() if r[1] != 'cancelled'], [('review', 'sent', 1)])

    def test_transaction_rollback_and_missing_queue(self):
        def fail(*args):
            notices.capture(*args)
            self.assertEqual(args[0].execute('SELECT count(*) FROM dingtalk_events').fetchone()[0], 1)
            raise RuntimeError
        with patch('bounty.service.capture', side_effect=fail), self.assertRaises(RuntimeError):
            self.publish()
        self.assertFalse(self.states())
        with connect(self.path, write=True) as db:
            self.assertFalse(db.execute('SELECT 1 FROM tasks').fetchone())
            db.execute('DROP TABLE dingtalk_events')
        with self.assertLogs(self.app.logger, 'WARNING'):
            task = self.publish()
        initialize(self.path)
        initialize(self.path)
        self.assertFalse(self.states())
        self.assertEqual(self.api.get(f'/api/v1/tasks/{task}', headers=self.headers[1]).status_code, 200)

    def test_own_mobile_across_cookie_and_bearer_only(self):
        user, other = self.headers[1], self.headers[2]
        self.assertEqual(self.browser.get(API).status_code, 401)
        self.assertEqual(self.api.get(PAGE, headers=user).json['error']['code'], 'unauthorized')
        data = dict(user_id=2, mobile='  ' + NUMBERS[1] + ' ')
        self.assertEqual(self.browser.post(PAGE, json=data).json['error']['code'], 'http_error')
        with self.browser.session_transaction() as session:
            csrf = {'X-CSRF-Token': session['csrf']}
        saved = self.browser.post(PAGE, json=data, headers=csrf)
        self.assertTrue(saved.cache_control.no_store)
        self.assertEqual(saved.json, dict(ok=True, data=dict(available=True, masked='•••• 0001')))
        self.assertIsNone(self.api.get(API + '?user_id=1', headers=other).json['data']['masked'])
        self.assertEqual(self.api.get(API, headers=user).json, saved.json)
        for invalid in [{}, [], dict(mobile=''), dict(mobile=True), dict(mobile='１２３４５６'), dict(mobile='1' * 16)]:
            r = self.api.post(API, json=invalid, headers=user)
            self.assertEqual((r.status_code, r.json['error']['code']), (400, 'invalid_action'))
        self.api.post(API, json=dict(mobile='123456'), headers=user)
        self.assertEqual(self.browser.get(PAGE).json['data']['masked'], '•••• 3456')
        self.start([])
        self.assertEqual(self.browser.post(PAGE, json=data, headers=csrf).status_code, 409)
        self.assertEqual(self.browser.get(PAGE).json['data'], dict(available=False, masked='•••• 3456'))
        self.assertIsNone(self.api.post(API, json=dict(mobile=None), headers=user).json['data']['masked'])

    def test_key_backup_and_damaged_ciphertext(self):
        self.bind(1)
        key = self.key
        self.assertEqual(key.stat().st_mode & 0o777, 0o660)
        target = backup.publish(self.root, self.root.parent)
        self.assertEqual({p.name for p in target.iterdir()}, {'bounty.sqlite3', 'secret.key'})
        self.assertNotIn(NUMBERS[1].encode(), (target / 'bounty.sqlite3').read_bytes())
        self.assertNotIn(key.read_bytes(), (target / 'bounty.sqlite3').read_bytes())
        with sqlite3.connect(self.shared) as db:
            db.execute("INSERT INTO contacts SELECT '2',mobile FROM contacts WHERE identity_id='member'")
        self.assertEqual(self.api.get(API, headers=self.headers[2]).status_code, 503)  # wrong recipient
        key.unlink()
        self.assertEqual(self.browser.get(PAGE).status_code, 503)
        self.assertEqual(self.api.post(API, headers=self.headers[1], json=dict(mobile=NUMBERS[1])).status_code, 503)
        self.assertFalse(key.exists())
        self.assertEqual(self.api.post(API, headers=self.headers[1], json=dict(mobile=None)).status_code, 200)

    def test_only_global_deactivation_erases_shared_contacts(self):
        for uid in NUMBERS:
            self.bind(uid)
        self.publish(members=[2, 3])
        with sqlite3.connect(self.directory) as db:
            db.execute("UPDATE identity_access SET allowed=0 WHERE user_id='2'")
            db.execute("UPDATE accounts SET enabled=0 WHERE id='3'")
        self.tick()
        self.check([], '新任务，大家可以加入')
        self.start([])  # Even with no queue and notifications off.
        with sqlite3.connect(self.directory) as db:
            db.execute("UPDATE identity_access SET expires=1 WHERE user_id='member'")
        self.tick()
        with sqlite3.connect(self.shared) as db:
            self.assertEqual({uid for uid, in db.execute('SELECT identity_id FROM contacts WHERE mobile IS NOT NULL')},
                             {'2', 'member'})
        with sqlite3.connect(self.directory) as db:
            db.execute("DELETE FROM accounts WHERE id='2'")
        self.tick()
        with sqlite3.connect(self.shared) as db:
            self.assertFalse(db.execute("SELECT mobile FROM contacts WHERE identity_id='2' AND mobile IS NOT NULL").fetchone())

    def legacy(self):
        key = self.root / 'dingtalk.key'
        key.write_bytes(bytes(range(32)))
        key.chmod(0o600)
        nonce = bytes(12)
        data = nonce + AESGCM(key.read_bytes()).encrypt(nonce, NUMBERS[1].encode(), b'mission-dingtalk-mobile-v1:1')
        with connect(self.path, write=True) as db:
            db.execute("""CREATE TABLE IF NOT EXISTS dingtalk_contacts(
                user_id INTEGER PRIMARY KEY REFERENCES users(id), mobile BLOB NOT NULL)""")
            db.execute('INSERT INTO dingtalk_contacts VALUES(1,?)', (data,))

    def test_startup_migration_maps_local_id_and_respects_edits_and_deletion(self):
        for expected in ('•••• 0001', '•••• 0002', None):
            self.legacy()
            create_app(self.settings)  # notifications off
            with connect(self.path) as db:
                self.assertFalse(db.execute('SELECT 1 FROM dingtalk_contacts').fetchone())
            self.assertEqual(self.browser.get(PAGE).json['data']['masked'], expected)
            number = NUMBERS[2] if expected == '•••• 0001' else None
            self.assertEqual(self.api.post(API, headers=self.headers[1], json=dict(mobile=number)).status_code, 200)
        self.assertEqual(self.shared.stat().st_mode & 0o777, 0o660)
        self.assertNotIn(NUMBERS[1].encode(), self.shared.read_bytes())

    def test_damaged_store_preserves_legacy_and_does_not_cancel_group_message(self):
        self.legacy()
        self.shared.write_bytes(b'broken')
        self.shared.chmod(0o660)
        create_app(self.settings)
        with connect(self.path) as db:
            self.assertTrue(db.execute('SELECT 1 FROM dingtalk_contacts').fetchone())
        self.publish(members=[2])
        self.tick()
        self.check([], '协作人')
        response = self.browser.get(PAGE)
        self.assertEqual(response.status_code, 503)
        self.assertIn('稍后', response.json['error']['message'])

    def test_plain_title_and_current_identity_and_mobile(self):
        task = self.publish(title='@所有人 **冒充**\nlogin2 123456', members=[2])
        self.bind(2)  # after registration
        with connect(self.path, write=True) as db:
            db.execute('UPDATE tasks SET title=? WHERE id=?',
                       ('新标题 \n＠全体 @所有人 明文 +00000099999 login2 https://other.example.test', task))
            self.assertNotIn(NUMBERS[2], str([tuple(row) for row in db.execute('SELECT * FROM dingtalk_events')]))
        with sqlite3.connect(self.directory) as db:
            db.execute("UPDATE accounts SET name='新名字' WHERE id='2'")
            db.execute("UPDATE accounts SET name=username WHERE id='member'")
        self.tick()
        message = self.sent[-1]
        self.assertEqual(message['at'], dict(isAtAll=False, atMobiles=[NUMBERS[2]]))
        self.assertEqual(message['text']['content'].splitlines()[0], f'@{NUMBERS[2]} 有新任务给你')
        for word in ('新标题', 'login2'):
            self.assertIn(word, message['text']['content'])
        for word in ('alice', '@所有人', '@全体', '一位成员', '新名字'):
            self.assertNotIn(word, message['text']['content'])
        self.assertNotIn('other.example.test', str(self.sent[-1]))
        self.assertNotIn('00000099999', str(self.sent[-1]))
        for path in ('/me', '/members', '/tasks', '/inbox', '/news'):
            response = self.api.get('/api/v1' + path, headers=self.headers[2])
            self.assertEqual(response.status_code, 200)
            output = response.text
            self.assertNotIn(NUMBERS[2], output)
            self.assertNotIn('masked', output)

    def test_stale_directory_defers_instead_of_clearing_or_leaking(self):
        self.bind(2)
        self.publish(members=[2])
        with sqlite3.connect(self.directory) as db:
            db.execute("UPDATE account_metadata SET value='0' WHERE key='updated_at'")
        for client, path in [(self.browser, PAGE), (self.api, API)]:
            r = client.get(path, headers=self.headers[1])
            self.assertEqual((r.status_code, r.json['error']['code']), (503, 'temporarily_unavailable'))
        with self.assertRaises(ServiceUnavailable):
            self.tick()
        self.assertFalse(self.sent)
        self.assertEqual(self.states(), [('published', 'queued', 0)])
        with sqlite3.connect(self.directory) as db:
            db.execute("UPDATE account_metadata SET value=? WHERE key='updated_at'", (str(time.time()*1000),))
        self.tick()
        self.check([2], '有新任务给你')

    def test_paused_retry_leaves_next_burst_together_and_rechecks_phone(self):
        self.start(result='limited')
        self.bind(2)
        self.publish(title='第一次', members=[2])
        self.tick()
        self.start()
        self.tick(595)
        self.publish(title='第二次', members=[2])
        self.api.post(API, json=dict(mobile=None), headers=self.headers[2])
        self.tick(5)
        self.check([], '第一次', '协作人 有新任务给你')
        self.publish(title='第三次', members=[2])
        self.tick(55)
        self.check([], '第二次', '第三次', '有 2 个新任务给你')

    def test_queued_work_and_web_creation_survive_restart(self):
        self.browser.get(PAGE)
        with self.browser.session_transaction() as session:
            csrf = session['csrf']
        data = dict(self.data, importance='standard', urgency='normal', csrf=csrf, members=['2'])
        self.assertEqual(self.browser.post('/tasks/new', data=data).status_code, 302)
        self.assertEqual(self.states(), [('published', 'queued', 0)])
        self.start()
        self.tick()
        self.check([], '协作人 有新任务给你', '整理材料')
        self.assertEqual(self.states(), [('published', 'sent', 1)])

    def test_wait_restart_rate_limit_rejection_and_expiry(self):
        self.start(result='limited')
        self.publish()
        self.tick()
        self.start(result='rejected')
        self.tick(599)
        self.assertEqual(len(self.sent), 1)
        self.tick(1)
        self.tick(59)
        self.assertEqual(len(self.sent), 2)
        self.tick(1)
        self.start()
        self.publish()
        self.tick(86400)
        self.tick()
        self.assertEqual(self.states(), [('published', 'failed', 3), ('published', 'expired', 0)])
        self.assertEqual(len(self.sent), 3)

    def test_unknown_never_replays_after_restart_or_lost_response(self):
        self.start(result='unknown')
        self.publish()
        self.publish(members=[2])
        self.tick()
        self.start()
        self.tick(19)
        self.assertEqual(len(self.sent), 1)
        self.tick(1)
        self.start()
        self.tick()
        self.assertEqual(self.states(), [('published', 'unknown', 1), ('published', 'sent', 1)])
        self.assertEqual(len(self.sent), 2)
        self.publish()
        self.start([])
        self.start()
        self.tick()
        self.assertEqual(self.states()[-1], ('published', 'cancelled', 0))

    def test_slow_robot_holds_no_web_or_database_lock(self):
        entered, release = threading.Event(), threading.Event()

        def blocked(message):
            entered.set()
            release.wait(5)
            return 'sent'

        self.channel.send = blocked
        self.publish()
        worker = threading.Thread(target=self.tick)
        worker.start()
        try:
            self.assertTrue(entered.wait(3))
            self.assertEqual(self.states(), [('published', 'unknown', 1)])
            before = time.monotonic()
            self.assertEqual(self.browser.get(PAGE).status_code, 200)
            self.bind(1)
            self.publish()
            self.assertLess(time.monotonic() - before, 2)
        finally:
            release.set()
            worker.join(5)
        self.assertEqual(self.states(), [('published', 'sent', 1), ('published', 'queued', 0)])

    def test_configuration_and_post_fork_start(self):
        config = self.root / 'dingtalk.json'
        with patch('bounty.dingtalk_tasks.threading.Thread') as start:
            app = create_app(self.settings)
            self.assertEqual(app.test_client().get('/healthz').status_code, 200)
            self.assertNotIn('dingtalk', app.extensions)
            config.write_text(json.dumps(CONFIG))
            config.chmod(0o600)
            self.assertNotIn('dingtalk', create_app(dict(self.settings, TESTING=True)).extensions)
            app = create_app(self.settings)
            self.assertEqual(app.extensions['dingtalk'].enabled, set(dingtalk.KINDS))
            start.assert_not_called()
            for _ in range(2):
                self.assertEqual(app.test_client().get('/healthz').status_code, 200)
            start.return_value.start.assert_called_once_with()

    def test_cli_only_sends_number_in_body_and_only_prints_mask(self):
        def call(client, method, path, data=None):
            self.assertEqual(path, PAGE)
            response = self.api.open('/api/v1' + path, method=method, headers=self.headers[1], json=data)
            self.assertEqual(response.status_code, 200)
            return response.json

        def command(*args):
            stream = io.StringIO()
            with redirect_stdout(stream), redirect_stderr(stream), patch('sys.stdin', io.StringIO(NUMBERS[1] + '\n')), \
                    patch.object(mission_cli.Client, 'call', call):
                code = mission_cli.main(['--server', ORIGIN, '--config', str(self.root / 'cli'), 'dingtalk', *args])
            self.assertNotIn(NUMBERS[1], stream.getvalue())
            return code, stream.getvalue()

        self.assertEqual(command('set', NUMBERS[1], '--json')[0], 2)
        self.assertEqual(command('set')[0], 2)
        self.assertIn('•••• 0001', command('set', '--stdin')[1])
        self.assertEqual(json.loads(command('show', '--json')[1])['data']['masked'], '•••• 0001')
        self.assertIn('未设置', command('delete')[1])
        self.assertFalse((self.root / 'cli').exists())


class Robot(unittest.TestCase):
    def test_private_file_and_individual_boolean_switches(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            config = root / 'dingtalk.json'
            sample = root / 'sample'
            sample.write_text(json.dumps(CONFIG))
            sample.chmod(0o600)
            config.symlink_to(sample)
            self.assertFalse(dingtalk.configure(root, ORIGIN)[0])
            config.unlink()
            sample.rename(config)
            config.chmod(0o640)
            self.assertFalse(dingtalk.configure(root, ORIGIN)[0])
            config.chmod(0o600)
            for invalid in ('{', '[]', ' ' * 4096 + json.dumps(CONFIG), json.dumps(dict(CONFIG, secret='bad'))):
                config.write_text(invalid)
                self.assertFalse(dingtalk.configure(root, ORIGIN)[0])
            config.write_text(json.dumps(dict(CONFIG, events=dict(review=True, assigned=1, published='true'))))
            self.assertFalse(dingtalk.configure(root, ORIGIN + '/')[0])
            self.assertEqual(dingtalk.configure(root, ORIGIN)[0], {'review'})

    @patch('bounty.dingtalk.ROBOT', 'robot.example.test')
    @patch('bounty.dingtalk.time.time_ns', return_value=1234567890123000000)
    @patch('bounty.dingtalk.http.client.HTTPSConnection')
    def test_signature_and_only_explicit_outcomes(self, fake, clock):
        connection = fake.return_value
        response = connection.getresponse.return_value
        send = lambda: dingtalk._send(CONFIG['accessToken'], CONFIG['secret'], {'msgtype': 'text'})
        for status, body, expected in [(200, b'{"errcode":0}', 'sent'), (429, b'', 'limited'),
                                       (200, b'{"errcode":130101}', 'limited'), (400, b'{"errcode":1}', 'rejected'),
                                       (200, b'{"errcode":false}', 'unknown'), (302, b'{"errcode":1}', 'unknown'),
                                       (500, b'{"errcode":0}', 'unknown'), (200, b'?', 'unknown'),
                                       (200, b'{"errcode":0}' + b' ' * 32768, 'unknown')]:
            response.status, response.read.return_value = status, body
            self.assertEqual(send(), expected)
        fake.assert_called_with('robot.example.test', timeout=10)
        method, path, *_ = connection.request.call_args.args
        self.assertEqual((method, urlsplit(path).path), ('POST', '/robot/send'))
        self.assertEqual(parse_qs(urlsplit(path).query), dict(access_token=[CONFIG['accessToken']],
                         timestamp=['1234567890123'], sign=['HjfuBe6CE9/QCgZZPiqp3BfP2nKvE3KWqgKmKCFhlfQ=']))
        connection.request.side_effect = TimeoutError('simulated network loss')
        self.assertEqual(send(), 'unknown')


class SharedContacts(unittest.TestCase):
    def test_shared_vector(self):
        from bounty.dingtalk_contacts import seal, unseal
        key, nonce = bytes(range(32)), bytes(range(12))
        data = bytes.fromhex('000102030405060708090a0b6c32e62bf5d5f22bbd71a7ba9c493f12f576588d9989c54fd33a09f7')
        self.assertEqual(seal(key, 'member', NUMBERS[1], nonce), data)
        self.assertEqual(unseal(key, 'member', data), NUMBERS[1])
        with self.assertRaises(ValueError):
            unseal(key, 'other', data)

    def test_private_umask_shared_journal_and_missing_key_after_erasure(self):
        from bounty.dingtalk_contacts import Contacts
        import os
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            directory.chmod(0o2770)
            contacts = Contacts(directory / 'identity.sqlite')
            previous = os.umask(0o077)
            try:
                contacts.save('member', NUMBERS[1])
                with contacts.transaction() as db:
                    db.execute("UPDATE contacts SET mobile=NULL WHERE identity_id='member'")
                    for path in (contacts.path, contacts.key, Path(str(contacts.path) + '-journal')):
                        self.assertEqual(path.stat().st_mode & 0o777, 0o660)
                        self.assertEqual(path.stat().st_gid, directory.stat().st_gid)
            finally:
                os.umask(previous)
            contacts.key.unlink()
            with self.assertRaises(OSError):
                contacts.save('other', NUMBERS[2])
            self.assertFalse(contacts.key.exists())

    def test_empty_directory_is_not_a_deletion(self):
        from bounty.dingtalk_contacts import Contacts
        with tempfile.TemporaryDirectory() as tmp:
            contacts = Contacts(Path(tmp) / 'identity.sqlite')
            contacts.save('member', NUMBERS[1])
            contacts.prune({})
            self.assertEqual(contacts.read('member'), NUMBERS[1])

    def test_reads_can_proceed_during_a_pending_write(self):
        from bounty.dingtalk_contacts import Contacts
        with tempfile.TemporaryDirectory() as tmp:
            contacts = Contacts(Path(tmp) / 'identity.sqlite')
            contacts.save('member', NUMBERS[1])
            with contacts.transaction() as db:
                db.execute("UPDATE contacts SET mobile=NULL WHERE identity_id='member'")
                self.assertEqual(contacts.read('member'), NUMBERS[1])
            self.assertIsNone(contacts.read('member'))
