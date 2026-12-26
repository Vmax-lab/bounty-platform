"""只用临时统一账号、模拟请求和临时数据目录。"""
from concurrent.futures import ThreadPoolExecutor
import json
import sqlite3
from threading import Barrier
from unittest.mock import Mock, patch

import mission_cli
from bounty import news
from bounty.db import connect
from tests.test_dingtalk import DirectoryFixture


class TaskAdmins(DirectoryFixture):
    def setUp(self):
        super().setUp()
        self.config = self.root / 'admins.json'
        with connect(self.path) as db:
            self.keys = dict(db.execute('SELECT id,identity_id FROM users'))
            self.label = '管理员' + db.execute('SELECT name FROM users WHERE id=1').fetchone()[0]
        self.allow(1)

    def allow(self, *users):
        self.config.write_text(json.dumps([self.keys[uid] for uid in users]))
        self.config.chmod(0o600)

    def make(self, **options):
        response = self.api.post('/api/v1/tasks', headers=self.headers[2], json=dict(self.data, **options))
        self.assertEqual(response.status_code, 201, response.text)
        return response.json['data']['id']

    def move(self, tid, action, uid=1, client=None, **data):
        path = f'/api/v1/tasks/{tid}'
        url, method = (path, 'DELETE') if action == 'delete' else (path + '/' + action, 'POST')
        return (client or self.api).open(url, method=method, headers=self.headers[uid], json=data)

    def post(self, path):
        with self.browser.session_transaction() as session:
            csrf = session['csrf']
        return self.browser.post(path, data=dict(csrf=csrf))

    def test_web_admin_controls_and_owner_only_purge(self):
        tid = self.make(kind='team')
        path = f'/tasks/{tid}'
        page = self.browser.get(path).text
        for op in ('archive', 'delete'):
            self.assertIn(path + '/' + op, page)
        self.post(path + '/archive')
        self.assertIn(path + '/unarchive', self.browser.get('/tasks/archive').text)
        self.post(path + '/unarchive')
        self.assertNotIn(path + '/unarchive', self.browser.get('/tasks/archive').text)
        self.post(path + '/delete')
        for url in ('/tasks/trash', path):
            html = self.browser.get(url).text
            self.assertIn(path + '/restore', html)
            self.assertNotIn(path + '/purge', html)
            self.assertIn(self.label, html)
        self.post(path + '/purge')
        self.assertIn(path + '/restore', self.browser.get(path).text)
        self.post(path + '/restore')
        self.assertIn(path + '/delete', self.browser.get(path).text)

    def test_owner_recovers_admin_deletion_with_audit_and_awards(self):
        tid = self.publish(members=[2])
        self.act(tid, 2, 'submit', '交付')
        self.act(tid, 1, 'accept', '通过')
        with connect(self.path) as db:
            before = [tuple(r) for r in db.execute('SELECT * FROM honors')]
            self.assertTrue(before)
        self.allow(3)
        result = self.move(tid, 'delete', 3)
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual(result.json['data']['trash_days'], 7)
        with connect(self.path) as db:
            actor, when = db.execute('SELECT deleted_by,deleted_at FROM tasks WHERE id=?', (tid,)).fetchone()
            self.assertEqual(actor, 3)
            label = '管理员' + db.execute('SELECT name FROM users WHERE id=?', (actor,)).fetchone()[0]
            event = db.execute("SELECT user_id,created_at FROM events WHERE kind='delete'").fetchone()
            self.assertEqual(tuple(event), (actor, when))
            notice = next(n for n in news._events(db, 1, 0, 100) if n['kind'] == 'delete')
            self.assertIn(label, notice['text'])
            self.assertEqual(notice['at'], when)
            self.assertEqual([tuple(r) for r in db.execute('SELECT * FROM honors')], before)
        self.allow()
        path = f'/tasks/{tid}'
        html = self.browser.get('/tasks/trash').text
        for word in (path + '/purge', path + '/restore', label, self.data['title']):
            self.assertIn(word, html)
        self.post(path + '/restore')
        html = self.browser.get(path).text
        self.assertIn(label, html)
        self.assertIn(path + '/delete', html)

    def test_cli_routes_all_four_operations_without_editing_or_accepting(self):
        tid = self.make(members=[3])
        self.act(tid, 3, 'submit', '待验收')
        url = f'/tasks/{tid}'
        for method, path, body in [('PATCH', url, dict(title='改标题')),
                                   ('POST', url + '/actions', dict(action='accept', body='通过'))]:
            response = self.api.open('/api/v1' + path, method=method, headers=self.headers[1], json=body)
            self.assertEqual(response.status_code, 400)
        client = Mock()
        client.call.side_effect = lambda method, path, data=None: self.api.open(
            '/api/v1' + path, method=method, headers=self.headers[1], json=data)
        for action in ('archive', 'unarchive', 'delete', 'restore'):
            args = mission_cli.build_parser()[1].parse_args(['task', action, str(tid)])
            result = mission_cli.on_task(args, client)
            self.assertEqual(result.status_code, 200, result.text)
            if action in ('archive', 'unarchive'):
                self.assertEqual(result.json['data']['archived'], action == 'archive')
                self.assertEqual(result.json['data']['archived_by'], 1 if action == 'archive' else None)
        row = result.json['data']
        self.assertEqual((row['status'], row['title']), ('review', self.data['title']))
        self.assertEqual([e['kind'] for e in row['events'][-4:]], ['archive', 'unarchive', 'delete', 'restore'])
        self.assertTrue(all(e['user_id'] == 1 and e['via'] == 'admin' for e in row['events'][-4:]))

    def test_bad_file_and_local_id_are_ignored_and_changes_take_effect_without_restart(self):
        tid = self.make()

        def denied():
            self.assertEqual(self.move(tid, 'archive').status_code, 400)

        self.config.unlink()
        denied()
        self.config.mkdir()
        denied()
        self.config.rmdir()
        self.allow(1)
        real = self.config.rename(self.root / 'other.json')
        self.config.symlink_to(real)
        denied()
        self.config.unlink()
        real.rename(self.config)
        self.config.chmod(0o644)
        denied()
        self.config.chmod(0o600)
        valid = self.config.read_text()
        for invalid in ('[', '{}', json.dumps([str(1)]), valid + ' ' * 16384):
            self.config.write_text(invalid)
            denied()
        for other in (None, 1, '', ' ', True, {}, []):
            self.config.write_text(json.dumps([self.keys[1], other]))
            denied()
        self.allow(1, 3)
        self.assertEqual(self.move(tid, 'archive').status_code, 200)
        self.allow(3)
        self.assertEqual(self.move(tid, 'unarchive').status_code, 400)
        self.assertEqual(self.move(tid, 'unarchive', 3).status_code, 200)

    def test_private_file_checks_unavailable_leave_normal_access(self):
        tid = self.make()
        with patch('bounty.config.read_private', side_effect=AttributeError):
            self.assertEqual(self.move(tid, 'delete').status_code, 400)
            self.assertEqual(self.move(tid, 'delete', 2).status_code, 200)

    def test_no_admin_by_post_fields_or_another_browser_session(self):
        tid = self.make()
        for action in ('archive', 'unarchive', 'delete'):
            response = self.move(tid, action, 3, self.browser, admin=True, user_id=1, owner_id=3)
            self.assertEqual(response.status_code, 400)
        self.assertEqual(self.move(tid, 'delete', 2).status_code, 200)
        self.assertEqual(self.move(tid, 'restore', 3, admin=True).status_code, 400)
        self.assertEqual(self.move(tid, 'restore', 2).status_code, 200)

    def test_disabled_removed_or_revoked_identity_loses_both_routes(self):
        tid = self.make()
        path = f'/tasks/{tid}'
        self.assertIn(path + '/delete', self.browser.get(path).text)
        for revoke, undo in [('UPDATE accounts SET enabled=0 WHERE id=?', 'UPDATE accounts SET enabled=1 WHERE id=?'),
                             ('UPDATE identity_access SET allowed=0 WHERE user_id=?', 'UPDATE identity_access SET allowed=1 WHERE user_id=?'),
                             ('UPDATE identity_access SET expires=0 WHERE user_id=?', 'UPDATE identity_access SET expires=NULL WHERE user_id=?'),
                             ('DELETE FROM identity_users WHERE id=?', None)]:
            with sqlite3.connect(self.directory) as db:
                db.execute(revoke, (self.keys[1],))
            self.assertEqual(self.move(tid, 'delete').status_code, 401)
            self.assertNotIn(path + '/delete', self.browser.get(path).text)
            if undo:
                with sqlite3.connect(self.directory) as db:
                    db.execute(undo, (self.keys[1],))

    def test_unseen_private_task_returns_the_same_as_missing_even_in_trash(self):
        tid = self.make(private=True)
        missing = tid + 1
        path = f'/tasks/{tid}'
        self.browser.get('/tasks/trash')
        for action in ('archive', 'unarchive', 'delete', 'restore'):
            hidden, absent = (self.move(key, action) for key in (tid, missing))
            self.assertEqual((hidden.status_code, hidden.json), (404, absent.json))
            self.assertEqual(self.post(path + '/' + action).status_code, 404)
        self.assertEqual(self.move(tid, 'delete', 2).status_code, 200)
        self.assertNotIn(self.data['title'], self.browser.get('/tasks/trash').text)
        self.assertNotIn('回收站 (1)', self.browser.get('/tasks/archive').text)
        self.assertEqual(self.browser.get(path).status_code, 404)
        self.assertEqual(self.move(tid, 'restore').status_code, 404)
        visible = self.make(private=True, viewers=[1])
        self.assertEqual(self.move(visible, 'delete').status_code, 200)
        self.assertEqual(self.move(visible, 'restore').status_code, 200)

    def test_bulk_delete_rolls_back_if_one_is_hidden(self):
        visible, hidden = self.make(), self.make(private=True)
        self.browser.get('/tasks/trash')
        with self.browser.session_transaction() as session:
            csrf = session['csrf']
        self.browser.post('/tasks/delete-many', data=dict(ids=[visible, hidden], csrf=csrf))
        with connect(self.path) as db:
            self.assertFalse(db.execute('SELECT 1 FROM tasks WHERE deleted_at IS NOT NULL').fetchone())
            self.assertFalse(db.execute("SELECT 1 FROM events WHERE kind='delete'").fetchone())

    def test_two_admins_one_transition_per_task(self):
        tid = self.make()
        self.allow(1, 3)
        for action in ('archive', 'delete', 'restore', 'unarchive'):
            ready = Barrier(2)

            def change(uid):
                client = self.app.test_client()
                ready.wait(timeout=10)
                return self.move(tid, action, uid, client).status_code

            with ThreadPoolExecutor(2) as pool:
                codes = sorted(pool.map(change, (1, 3)))
            self.assertEqual(codes, [200, 400] if action in ('delete', 'restore') else [200, 200])
            with connect(self.path) as db:
                actors = [r[0] for r in db.execute('SELECT user_id FROM events WHERE kind=?', (action,))]
                self.assertEqual(len(actors), 1)
                self.assertIn(actors[0], (1, 3))
