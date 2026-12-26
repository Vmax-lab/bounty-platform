"""归档只改变浏览列表，任务和分工仍按实际状态流转。"""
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


class TaskArchive(Fixture):
    def make(self, **options):
        return self.call('/tasks', data=dict(self.data, project='试验项目', **options), status=201)['id']

    def set_archive(self, tid, move='archive', **options):
        return self.call(f'/tasks/{tid}/{move}', data={}, **options)

    def test_web_browse_search_archive_and_unarchive(self):
        tid = self.make(kind='team')
        with self.browser.session_transaction() as session:
            session['user_id'], csrf = 1, session['csrf']
        path = f'/tasks/{tid}'
        title = self.data['title']
        self.assertIn(path + '/archive', self.browser.get(path).text)
        self.assertEqual(self.browser.post(path + '/archive', data=dict(csrf=csrf)).status_code, 302)
        for url in ('/', '/?status=open', '/project?name=试验项目', '/big'):
            page = self.browser.get(url)
            self.assertEqual(page.status_code, 200)
            self.assertNotIn(title, page.text, url)
        self.assertIn(title, self.browser.get('/?q=' + title).text)
        self.assertIn(title, self.browser.get(path).text)
        page = self.browser.get('/tasks/archive?kind=team').text
        for word in (title, 'owner归档', '取消归档', path + '/unarchive'):
            self.assertIn(word, page)
        self.assertEqual(self.browser.post(path + '/unarchive', data=dict(csrf=csrf)).status_code, 302)
        self.assertIn(title, self.browser.get('/big').text)
        self.assertNotIn(title, self.browser.get('/tasks/archive').text)
        events = self.call(path)['events']
        self.assertEqual([(e['kind'], e['user_name']) for e in events[-2:]], [('archive', 'owner'), ('unarchive', 'owner')])

    def test_solo_api_cli_permissions_and_expiry_are_independent(self):
        tid = self.make()
        before = self.call(f'/tasks/{tid}')
        self.set_archive(tid, uid=2, status=400)
        result = self.set_archive(tid)
        self.assertEqual(result['archived_by'], 1)
        self.assertTrue(result['archived'])
        with redirect_stdout(StringIO()) as text:
            mission_cli.display(dict(ok=True, data=result), False)
        self.assertIn(self.data['title'], text.getvalue())
        self.assertIn('已归档', text.getvalue())
        mine = self.call('/mine')['unclaimed'][0]
        self.assertIs(mine['archived'], True)
        self.assertEqual(mine['archived_by'], 1)
        self.set_archive(tid, 'unarchive', uid=3, status=400)
        self.assertEqual(self.call('/tasks')['total'], 0)
        self.assertEqual(self.call('/project?name=试验项目')['tasks'], [])
        for query in ('archived=1', 'archived=all', 'q=分享'):
            row, = self.call('/tasks?' + query)['items']
            self.assertTrue(row['archived'])
            self.assertEqual(row['archived_by'], 1)
            self.assertFalse(row['overdue'])
            for key in ('id', 'status', 'deadline', 'members'):
                self.assertEqual(row[key], before[key])
        with self.browser.session_transaction() as session:
            session['user_id'] = 2
        self.assertNotIn(self.data['title'], self.browser.get('/').text)
        self.assertNotIn(f'/tasks/{tid}/unarchive', self.browser.get('/tasks/archive').text)
        with connect(self.path, write=True) as db:
            db.execute("UPDATE tasks SET deadline='2000-01-01T00:00:00+00:00' WHERE id=?", (tid,))
            self.assertEqual(archive.archived_count(db, 2), 1)
        after = self.set_archive(tid, 'unarchive')
        self.assertTrue(after['archived'])
        self.assertIsNone(after['archived_by'])
        self.assertTrue(self.call(f'/tasks/{tid}')['overdue'])
        self.assertEqual(self.call('/tasks?archived=1')['total'], 1)
        for move in ('archive', 'unarchive'):
            client = Mock()
            args = mission_cli.build_parser()[1].parse_args(['task', move, str(tid)])
            mission_cli.on_task(args, client)
            client.call.assert_called_once_with('POST', f'/tasks/{tid}/{move}', {})

    def test_one_list_for_expired_and_finished_tasks_and_one_reason_each(self):
        late = self.make(title='检查到期')
        done = self.make(title='检查结题', kind='team', members=[2])
        act(self.path, done, 2, 'submit', '交付')
        act(self.path, done, 1, 'accept', '通过')
        with self.browser.session_transaction() as session:
            session['user_id'] = 1
        with connect(self.path, write=True) as db:
            db.execute("UPDATE tasks SET deadline='2000-01-01T00:00:00+00:00' WHERE id=?", (late,))
        pages = ['/?status=done', '/big', '/project?name=试验项目&view=done']
        for page in pages:
            self.assertIn('检查结题', self.browser.get(page).text, page)
        self.set_archive(done)
        for page in pages:
            self.assertNotIn('检查结题', self.browser.get(page).text, page)
        for page in ('/mine?view=done', '/?status=done&q=检查结题', f'/tasks/{done}'):
            self.assertIn('检查结题', self.browser.get(page).text, page)
        url = '/tasks/archive?scope=published&q=检查'
        both = self.browser.get(url).text
        for word in ('检查到期', '检查结题', '过期未完成', 'owner归档'):
            self.assertIn(word, both)
        self.assertNotIn('检查到期', self.browser.get(url + '&status=done').text)
        self.assertNotIn('检查结题', self.browser.get(url + '&status=open').text)
        self.assertNotIn('检查结题', self.browser.get('/tasks/archive?q=不匹配').text)
        self.assertEqual(self.call('/tasks?archived=1')['total'], 2)
        auto = self.call(f'/tasks/{late}')
        self.assertTrue(auto['archived'])
        self.assertIsNone(auto['archived_by'])
        self.assertIn('已归档', self.browser.get(f'/tasks/{done}').text)
        self.assertEqual(self.call('/mine')['done'][0]['archived_by'], 1)
        day = self.call('/tasks/calendar?view=day&tz=UTC&date=' + self.data['deadline'][:10])
        self.assertEqual([(r['id'], r['archived'], r['archived_by']) for r in day['items']], [(done, True, 1)])
        self.set_archive(late)
        both = self.browser.get(url).text
        self.assertEqual(both.count('owner归档'), 2)
        self.assertNotIn('过期未完成', both)
        self.assertEqual(self.call('/tasks?archived=1')['total'], 2)
        self.set_archive(late, 'unarchive')
        self.assertIn('过期未完成', self.browser.get(url).text)

    def test_previous_release_migrates_history_and_restarts_after_rollback(self):
        task, other = self.make(), self.make()
        with connect(self.path, write=True) as db:
            db.execute('ALTER TABLE tasks RENAME COLUMN archived_by TO shelved_by')
            db.execute('UPDATE tasks SET shelved_by=1 WHERE id=?', (task,))
            db.executemany("""INSERT INTO events(task_id,user_id,kind,body,created_at)
                VALUES(?,1,?,?,?)""", [
                    (task, 'shelve', '收起了任务。', self.data['deadline']),
                    (other, 'shelve', '收起了任务。', self.data['deadline']),
                    (other, 'unshelve', '放回了任务。', self.data['deadline']),
                    (task, 'comment', '收起了任务。', self.data['deadline'])])
            before = [tuple(row) for row in db.execute('SELECT id,task_id,user_id,created_at FROM events ORDER BY id')]
        initialize(self.path)
        initialize(self.path)
        record = self.call(f'/tasks/{task}')
        self.assertEqual((record['archived'], record['archived_by']), (True, 1))
        self.assertNotIn('shelved_by', record)
        self.assertNotIn('is_shelved', record)
        self.assertEqual([(e['kind'], e['body']) for e in record['events'][-2:]],
                         [('archive', '归档了任务。'), ('comment', '收起了任务。')])
        self.assertEqual(self.call(f'/tasks/{other}')['events'][-1]['kind'], 'unarchive')
        with connect(self.path, write=True) as db:
            self.assertEqual([tuple(row) for row in db.execute('SELECT id,task_id,user_id,created_at FROM events ORDER BY id')], before)
            # 上一版启动时会自动补列。模拟回退期间在旧版归档另一条任务。
            db.execute('ALTER TABLE tasks ADD COLUMN shelved_by INTEGER REFERENCES users(id)')
            db.execute('UPDATE tasks SET shelved_by=1 WHERE id=?', (other,))
        initialize(self.path)
        with connect(self.path) as db:
            self.assertNotIn('shelved_by', [r['name'] for r in db.execute('PRAGMA table_info(tasks)')])
            self.assertEqual(dict(db.execute('SELECT id,archived_by FROM tasks')), {task: 1, other: 1})
            self.assertEqual(db.execute('PRAGMA integrity_check').fetchone()[0], 'ok')
            self.assertFalse(db.execute('PRAGMA foreign_key_check').fetchall())

    def test_old_task_commands_and_routes_are_removed(self):
        tid = self.make()
        for command in ('shelve', 'unshelve'):
            with self.assertRaises(mission_cli.CLIError):
                mission_cli.build_parser()[1].parse_args(['task', command, str(tid)])
            self.assertFalse(any(r.rule.endswith('/' + command) and '/tasks/' in r.rule
                                 for r in self.app.url_map.iter_rules()))

    def test_archiving_during_review_keeps_work_reminders_calendar_and_credit(self):
        root = self.make(kind='team')
        review, active, free = teams.split_many(self.path, root, 1, ['等检查', '在推进', '待领取'],
                                               dict(kind='light-normal', tag='实验'))
        for tid in (review, active):
            act(self.path, tid, 2, 'join')
        act(self.path, review, 2, 'submit', '第一份交付')
        with connect(self.path) as db:
            before = projects.board(db, 1, '试验项目')[0]
        self.set_archive(root)
        self.set_archive(review, status=400)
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
        self.assertTrue(all(not p['archived'] and p['archived_by'] is None for p in self.call(f'/tasks/{root}')['pieces']))
        self.assertFalse(self.call(f'/tasks/{review}')['archived'])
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
        self.set_archive(root, 'unarchive')
        with connect(self.path) as db:
            self.assertEqual([tuple(r) for r in db.execute('SELECT * FROM honors ORDER BY task_id')], awards)

    def test_old_database_and_concurrent_requests_keep_one_event_per_transition(self):
        tid = self.make()
        with connect(self.path) as db:
            if 'archived_by' in {r['name'] for r in db.execute('PRAGMA table_info(tasks)')}:
                db.execute('ALTER TABLE tasks DROP COLUMN archived_by')
        initialize(self.path)
        self.assertFalse(self.call(f'/tasks/{tid}')['archived'])
        for away in (True, False):
            ready = Barrier(2)
            def change(_):
                ready.wait()
                archive.set_archived(self.path, tid, 1, away)
            with ThreadPoolExecutor(max_workers=2) as pool:
                list(pool.map(change, range(2)))
            initialize(self.path)
            self.assertEqual(self.call(f'/tasks/{tid}')['archived'], away)
        with connect(self.path) as db:
            self.assertEqual([r[0] for r in db.execute("SELECT kind FROM events WHERE kind IN ('archive','unarchive') ORDER BY id")],
                             ['archive', 'unarchive'])
            self.assertFalse(db.execute('PRAGMA foreign_key_check').fetchall())

    def test_private_and_trashed_tasks_stay_hidden_and_completed_tasks_keep_credit(self):
        tid = self.make(private=True, viewers=[2], members=[2])
        self.set_archive(tid, uid=3, status=404)
        act(self.path, tid, 2, 'submit', '完成')
        act(self.path, tid, 1, 'accept', '通过')
        self.set_archive(tid)
        self.assertEqual(self.call('/tasks?archived=1', uid=3)['total'], 0)
        self.assertEqual(self.call(f'/tasks/{tid}')['status'], 'done')
        with connect(self.path) as db:
            self.assertEqual(archive.archived_count(db, 3), 0)
            self.assertEqual(archive.archived_count(db, 2), 1)
            self.assertEqual(db.execute('SELECT user_id FROM honors WHERE task_id=?', (tid,)).fetchone()[0], 2)
        archive.soft_delete(self.path, tid, 1)
        self.set_archive(tid, 'unarchive', status=400)
        archive.restore(self.path, tid, 1)
        self.assertTrue(self.call(f'/tasks/{tid}')['archived'])
