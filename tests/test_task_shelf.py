"""收起只改变浏览列表，任务和分工仍按实际状态流转。"""
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout
from io import StringIO
from threading import Barrier
from unittest.mock import Mock

import mission_cli
from bounty import alerts, archive, projects, teams
from bounty.db import connect, initialize
from bounty.service import act
from tests.test_api_cli import Fixture


class TaskShelf(Fixture):
    def make(self, **options):
        return self.call('/tasks', data=dict(self.data, project='试验项目', **options), status=201)['id']

    def set_shelf(self, tid, move='shelve', **options):
        return self.call(f'/tasks/{tid}/{move}', data={}, **options)

    def test_web_browse_search_archive_and_put_back(self):
        tid = self.make(kind='team')
        with self.browser.session_transaction() as session:
            session['user_id'], csrf = 1, session['csrf']
        path = f'/tasks/{tid}'
        title = self.data['title']
        self.assertIn(path + '/shelve', self.browser.get(path).text)
        self.assertEqual(self.browser.post(path + '/shelve', data=dict(csrf=csrf)).status_code, 302)
        for url in ('/', '/?status=open', '/project?name=试验项目', '/big'):
            page = self.browser.get(url)
            self.assertEqual(page.status_code, 200)
            self.assertNotIn(title, page.text, url)
        self.assertIn(title, self.browser.get('/?q=' + title).text)
        self.assertIn(title, self.browser.get(path).text)
        page = self.browser.get('/tasks/archive?kind=team').text
        for word in (title, '已收起', 'owner', path + '/unshelve'):
            self.assertIn(word, page)
        self.assertEqual(self.browser.post(path + '/unshelve', data=dict(csrf=csrf)).status_code, 302)
        self.assertIn(title, self.browser.get('/big').text)
        self.assertNotIn(title, self.browser.get('/tasks/archive').text)
        events = self.call(path)['events']
        self.assertEqual([(e['kind'], e['user_name']) for e in events[-2:]], [('shelve', 'owner'), ('unshelve', 'owner')])

    def test_solo_api_cli_permissions_and_expiry_are_independent(self):
        tid = self.make()
        before = self.call(f'/tasks/{tid}')
        self.set_shelf(tid, uid=2, status=400)
        result = self.set_shelf(tid)
        self.assertNotIn('shelved', result)  # 旧版 CLI 用这个字段识别资料。
        self.assertTrue(result['is_shelved'])
        with redirect_stdout(StringIO()) as text:
            mission_cli.display(dict(ok=True, data=result), False)
        self.assertIn(self.data['title'], text.getvalue())
        self.assertIn('已收起', text.getvalue())
        self.assertTrue(self.call('/mine')['unclaimed'][0]['is_shelved'])
        self.set_shelf(tid, 'unshelve', uid=3, status=400)
        self.assertEqual(self.call('/tasks')['total'], 0)
        self.assertEqual(self.call('/project?name=试验项目')['tasks'], [])
        for query in ('archived=1', 'archived=all', 'q=分享'):
            row, = self.call('/tasks?' + query)['items']
            self.assertTrue(row['is_shelved'])
            self.assertFalse(row['overdue'])
            for key in ('id', 'status', 'deadline', 'members'):
                self.assertEqual(row[key], before[key])
        with self.browser.session_transaction() as session:
            session['user_id'] = 2
        self.assertNotIn(self.data['title'], self.browser.get('/').text)
        self.assertNotIn(f'/tasks/{tid}/unshelve', self.browser.get('/tasks/archive').text)
        with connect(self.path, write=True) as db:
            db.execute("UPDATE tasks SET deadline='2000-01-01T00:00:00+00:00' WHERE id=?", (tid,))
            self.assertEqual(archive.archived_count(db, 2), 1)
        self.assertFalse(self.set_shelf(tid, 'unshelve')['is_shelved'])
        self.assertTrue(self.call(f'/tasks/{tid}')['overdue'])
        self.assertEqual(self.call('/tasks?archived=1')['total'], 1)
        for move in ('shelve', 'unshelve'):
            client = Mock()
            args = mission_cli.build_parser()[1].parse_args(['task', move, str(tid)])
            mission_cli.on_task(args, client)
            client.call.assert_called_once_with('POST', f'/tasks/{tid}/{move}', {})

    def test_shelving_during_review_keeps_work_reminders_calendar_and_credit(self):
        root = self.make(kind='team')
        review, active, free = teams.split_many(self.path, root, 1, ['等检查', '在推进', '待领取'],
                                               dict(kind='light-normal', tag='实验'))
        for tid in (review, active):
            act(self.path, tid, 2, 'join')
        act(self.path, review, 2, 'submit', '第一份交付')
        with connect(self.path) as db:
            before = projects.board(db, 1, '试验项目')[0]
        self.set_shelf(root)
        self.set_shelf(review, status=400)
        with connect(self.path) as db:
            after = projects.board(db, 1, '试验项目')[0]
            self.assertEqual(after['branches'], [])
            for key in ('done', 'percent', 'waiting', 'pieces', 'available'):
                self.assertEqual(before[key], after[key])
            self.assertEqual(alerts.counts(db, 1)['tasks'], 1)
        with self.browser.session_transaction() as session:
            session['user_id'] = 2
        self.assertIn('在推进', self.browser.get('/mine').text)
        self.assertNotIn(self.data['title'], self.browser.get('/').text)
        self.assertEqual(self.call(f'/tasks?parent_id={root}')['total'], 3)
        self.assertTrue(all(not p['is_shelved'] for p in self.call(f'/tasks/{root}')['pieces']))
        self.assertFalse(self.call(f'/tasks/{review}')['is_shelved'])
        self.call(f'/tasks/{review}/actions', data=dict(action='accept', body='通过'))
        self.call(f'/tasks/{free}/actions', uid=3, data=dict(action='claim'))
        with connect(self.path, write=True) as db:
            db.execute("UPDATE tasks SET deadline='2000-01-01T00:00:00+00:00' WHERE id=?", (active,))
        day = self.call('/tasks/calendar?date=2000-01-01&view=day&tz=UTC', uid=2)
        self.assertEqual([(t['id'], t['overdue']) for t in day['items']], [(active, True)])
        self.call(f'/tasks/{active}/actions', uid=2, data=dict(action='comment', body='继续更新'))
        self.call(f'/tasks/{active}/actions', uid=2, data=dict(action='submit', body='第二份交付'))
        self.call(f'/tasks/{active}/actions', data=dict(action='accept', body='通过'))
        with connect(self.path) as db:
            awards = [tuple(r) for r in db.execute('SELECT * FROM honors ORDER BY task_id')]
            self.assertTrue(awards)
        self.set_shelf(root, 'unshelve')
        with connect(self.path) as db:
            self.assertEqual([tuple(r) for r in db.execute('SELECT * FROM honors ORDER BY task_id')], awards)

    def test_old_database_and_concurrent_requests_keep_one_event_per_transition(self):
        tid = self.make()
        with connect(self.path) as db:
            if 'shelved_by' in {r['name'] for r in db.execute('PRAGMA table_info(tasks)')}:
                db.execute('ALTER TABLE tasks DROP COLUMN shelved_by')
        initialize(self.path)
        self.assertFalse(self.call(f'/tasks/{tid}')['is_shelved'])
        for away in (True, False):
            ready = Barrier(2)
            def change(_):
                ready.wait()
                archive.shelve(self.path, tid, 1, away)
            with ThreadPoolExecutor(max_workers=2) as pool:
                list(pool.map(change, range(2)))
            initialize(self.path)
            self.assertEqual(self.call(f'/tasks/{tid}')['is_shelved'], away)
        with connect(self.path) as db:
            self.assertEqual([r[0] for r in db.execute("SELECT kind FROM events WHERE kind IN ('shelve','unshelve') ORDER BY id")],
                             ['shelve', 'unshelve'])
            self.assertFalse(db.execute('PRAGMA foreign_key_check').fetchall())

    def test_private_and_trashed_tasks_stay_hidden_and_completed_tasks_keep_credit(self):
        tid = self.make(private=True, viewers=[2], members=[2])
        self.set_shelf(tid, uid=3, status=404)
        act(self.path, tid, 2, 'submit', '完成')
        act(self.path, tid, 1, 'accept', '通过')
        self.set_shelf(tid)
        self.assertEqual(self.call('/tasks?archived=1', uid=3)['total'], 0)
        self.assertEqual(self.call(f'/tasks/{tid}')['status'], 'done')
        with connect(self.path) as db:
            self.assertEqual(archive.archived_count(db, 3), 0)
            self.assertEqual(archive.archived_count(db, 2), 1)
            self.assertEqual(db.execute('SELECT user_id FROM honors WHERE task_id=?', (tid,)).fetchone()[0], 2)
        archive.soft_delete(self.path, tid, 1)
        self.set_shelf(tid, 'unshelve', status=400)
        archive.restore(self.path, tid, 1)
        self.assertTrue(self.call(f'/tasks/{tid}')['is_shelved'])
