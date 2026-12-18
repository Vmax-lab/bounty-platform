from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
from pathlib import Path
import re
import tempfile
import unittest

from app import create_app
from bounty import alerts, archive, cleanup, discover, notes, progress, shame, talk, teams
from bounty.db import connect, initialize
from bounty.service import InvalidAction, act, create_task


class FormDepthParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.depth = 0
        self.max_depth = 0

    def handle_starttag(self, tag, attrs):
        if tag == 'form':
            self.depth += 1
            self.max_depth = max(self.max_depth, self.depth)

    def handle_endtag(self, tag):
        if tag == 'form':
            self.depth = max(0, self.depth - 1)


class ArchiveDeleteTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = str(Path(self.temp.name) / 'archive.sqlite3')
        self.app = create_app({'TESTING': True, 'DATABASE': self.path, 'SECRET_KEY': 'test-only'})
        self.clients = [self.app.test_client() for _ in range(3)]
        for client, name in zip(self.clients, ('owner', 'worker', 'other')):
            self.post(client, '/auth/register', {'name': name, 'password': 'password123'})
        self.data = dict(
            title='测试发布任务',
            description='验证删除与归档流程',
            requirements='完成即可',
            category='代码',
            importance='standard',
            urgency='normal',
            deadline=self.future(3),
        )

    def tearDown(self):
        self.temp.cleanup()

    def future(self, days):
        return (datetime.now(timezone.utc) + timedelta(days=days)).isoformat(timespec='seconds')

    def post(self, client, url, data):
        with client.session_transaction() as session:
            csrf = session.get('csrf')
        if not csrf:
            client.get('/auth/login')
            with client.session_transaction() as session:
                csrf = session['csrf']
        return client.post(url, data={**data, 'csrf': csrf}, follow_redirects=True)

    def issue_token(self, client):
        client.get('/cli')
        with client.session_transaction() as session:
            csrf = session['csrf']
        resp = client.post('/cli', data={'csrf': csrf})
        self.assertEqual(resp.status_code, 200)
        return re.search(r'<textarea[^>]*>([^<]+)</textarea>', resp.text).group(1)

    def test_only_publisher_can_delete_and_soft_delete_hides_task_everywhere(self):
        owner, worker, other = self.clients
        tid = create_task(self.path, 1, {**self.data, 'title': 'test 删除验证任务', 'members': ['2']})
        act(self.path, tid, 2, 'submit', '已完成测试')
        act(self.path, tid, 1, 'accept', '验收通过')
        shame.pin(self.path, tid, 1, 2, '', 'overdue')

        # 非发布人看不到删除入口，也无法通过接口删除
        self.assertNotIn(f'/tasks/{tid}/delete', worker.get(f'/tasks/{tid}').text)
        self.assertIn('只有任务发布人才能删除这个任务', self.post(worker, f'/tasks/{tid}/delete', {}).text)
        self.assertIn('只有任务发布人才能删除这个任务', self.post(other, f'/tasks/{tid}/delete', {}).text)
        with self.assertRaises(InvalidAction):
            archive.soft_delete(self.path, tid, 2)

        # 发布人看到删除入口且无嵌套表单
        detail_html = owner.get(f'/tasks/{tid}').text
        self.assertIn(f'/tasks/{tid}/delete', detail_html)
        parser = FormDepthParser()
        parser.feed(detail_html)
        self.assertLessEqual(parser.max_depth, 1)

        # 发布人删除（即使是已完成 + 上了耻辱柱的测试任务也能直接删除，不堆多层拒删）
        resp = self.post(owner, f'/tasks/{tid}/delete', {})
        self.assertIn('已移入回收站', resp.text)

        # 立即从所有正常视图、统计、荣誉、耻辱柱隐藏
        self.assertNotIn('test 删除验证任务', owner.get('/?status=done').text)
        self.assertNotIn('test 删除验证任务', owner.get('/mine').text)
        self.assertNotIn('test 删除验证任务', worker.get('/mine').text)
        self.assertNotIn('test 删除验证任务', owner.get('/shame').text)
        self.assertIn('test 删除验证任务', worker.get('/honors').text)   # 做过的事留着，只是点不开
        self.assertNotIn(f'/tasks/{tid}"', worker.get('/honors').text)
        self.assertEqual(worker.get(f'/tasks/{tid}').status_code, 404)
        self.assertEqual(other.get(f'/tasks/{tid}').status_code, 404)
        with connect(self.path) as db:
            self.assertEqual(progress.person_progress(db, 2)['total'], 1)
            self.assertEqual(shame.active_count(db), 0)
            kinds = [r['kind'] for r in db.execute('SELECT kind FROM events WHERE task_id=? ORDER BY id', (tid,))]
            self.assertEqual(kinds[-1], 'delete')

        # 发布人可以在回收站看到并恢复；非发布人不能恢复或彻底删除
        trash_html = owner.get('/tasks/trash').text
        self.assertIn('test 删除验证任务', trash_html)
        self.assertNotIn('test 删除验证任务', worker.get('/tasks/trash').text)
        self.assertIn('只有任务发布人才能恢复', self.post(worker, f'/tasks/{tid}/restore', {}).text)
        self.assertIn('只有任务发布人才能彻底删除', self.post(worker, f'/tasks/{tid}/purge', {}).text)

        # 发布人访问已删除任务详情页看到恢复提示且无嵌套表单
        trashed_detail = owner.get(f'/tasks/{tid}').text
        self.assertIn('这个任务已移入回收站', trashed_detail)
        parser = FormDepthParser()
        parser.feed(trashed_detail)
        self.assertLessEqual(parser.max_depth, 1)

        # 恢复后一切完整回来
        restored = self.post(owner, f'/tasks/{tid}/restore', {})
        self.assertIn('已恢复', restored.text)
        self.assertEqual(worker.get(f'/tasks/{tid}').status_code, 200)
        with connect(self.path) as db:
            self.assertEqual(progress.person_progress(db, 2)['total'], 1)
            self.assertEqual(shame.active_count(db), 1)
            kinds = [r['kind'] for r in db.execute('SELECT kind FROM events WHERE task_id=? ORDER BY id', (tid,))]
            self.assertEqual(kinds[-1], 'restore')

    def test_big_task_cascade_delete_restore_and_purge_preserves_talk_and_notes(self):
        owner, worker, _ = self.clients
        big = create_task(self.path, 1, {**self.data, 'title': '大任务测试', 'kind': 'team', 'members': ['2']})
        piece = teams.split(self.path, big, 2, dict(title='拆出的分工', tag='代码', kind='standard-normal'))
        act(self.path, big, 2, 'submit', '大任务提交')
        act(self.path, big, 1, 'accept', '通过')
        # worker 把获得的勋章挂到名牌，同时写一条关联该任务的寄合话题、手帳记录和待办
        self.post(worker, '/honors/featured', {'medals': ['standard-normal']})
        topic_id, _ = talk.start(self.path, 2, '测试关联话题', '讨论细节', task_id=big)
        note_id, _ = notes.write(self.path, 2, '记录一条进展', 'progress', task_id=big)
        todo_id = notes.add_todo(self.path, 2, '跟进一项待办', task_id=big)

        # 删除大任务时，子分工一起进回收站
        archive.soft_delete(self.path, big, 1)
        with connect(self.path) as db:
            self.assertIsNotNone(db.execute('SELECT deleted_at FROM tasks WHERE id=?', (piece,)).fetchone()[0])
            # 不能在父任务还在回收站时单独恢复分工
        with self.assertRaises(InvalidAction):
            archive.restore(self.path, piece, 2)

        # 恢复大任务时，分工一起恢复
        archive.restore(self.path, big, 1)
        with connect(self.path) as db:
            self.assertIsNone(db.execute('SELECT deleted_at FROM tasks WHERE id=?', (piece,)).fetchone()[0])

        # 再次删除并立即彻底删除
        archive.soft_delete(self.path, big, 1)
        resp = self.post(owner, f'/tasks/{big}/purge', {})
        self.assertIn('已彻底删除', resp.text)

        with connect(self.path) as db:
            self.assertFalse(db.execute('SELECT 1 FROM tasks WHERE id IN (?,?) AND purged=0', (big, piece)).fetchone())
            self.assertEqual([tuple(row) for row in db.execute('SELECT description,requirements FROM tasks WHERE id IN (?,?)', (big, piece))], [('', '')] * 2)
            self.assertFalse(db.execute('PRAGMA foreign_key_check').fetchall())
            # 队友的话题、手帳记录、待办完整保留，仅 task_id 置空
            topic = db.execute('SELECT id,task_id FROM topics WHERE id=?', (topic_id,)).fetchone()
            note = db.execute('SELECT id,task_id FROM notes WHERE id=?', (note_id,)).fetchone()
            todo = db.execute('SELECT id,task_id FROM todos WHERE id=?', (todo_id,)).fetchone()
            self.assertEqual((topic['id'], topic['task_id']), (topic_id, None))
            self.assertEqual((note['id'], note['task_id']), (note_id, None))
            self.assertEqual((todo['id'], todo['task_id']), (todo_id, None))
            # 勋章还在，名牌上的也还在
            self.assertEqual(progress.person_progress(db, 2)['total'], 1)
            self.assertEqual(db.execute('SELECT COUNT(*) FROM featured_honors WHERE user_id=2').fetchone()[0], 1)
        self.assertEqual([owner.get(f'/tasks/{task_id}').status_code for task_id in (big, piece)], [404, 404])
        self.assertNotIn('大任务测试', owner.get('/tasks/trash').text)
        # 队友访问手帳和寄合完全正常，不报错
        self.assertEqual(worker.get('/notes').status_code, 200)
        self.assertEqual(worker.get(f'/talk/{topic_id}').status_code, 200)

    def test_cleanup_purges_only_trash_older_than_7_days_and_keeps_archived(self):
        old_trashed = create_task(self.path, 1, {**self.data, 'title': '8天前删除的任务'})
        recent_trashed = create_task(self.path, 1, {**self.data, 'title': '2天前删除的任务'})
        expired_archived = create_task(self.path, 1, {**self.data, 'title': '过期但未删的归档任务'})
        archive.soft_delete(self.path, old_trashed, 1)
        archive.soft_delete(self.path, recent_trashed, 1)
        with connect(self.path, write=True) as db:
            db.execute('UPDATE tasks SET deleted_at=? WHERE id=?', (self.future(-8), old_trashed))
            db.execute('UPDATE tasks SET deleted_at=? WHERE id=?', (self.future(-2), recent_trashed))
            db.execute('UPDATE tasks SET deadline=? WHERE id=?', (self.future(-30), expired_archived))
        removed = cleanup.run(self.path, force=True)
        self.assertEqual(removed.get('purged_tasks'), 1)
        with connect(self.path) as db:
            ids = {row[0] for row in db.execute('SELECT id FROM tasks')}
            self.assertEqual(ids, {recent_trashed, expired_archived})
            self.assertFalse(db.execute('PRAGMA foreign_key_check').fetchall())

    def test_expired_tasks_move_to_archive_and_do_not_scatter(self):
        owner, worker, other = self.clients
        live_open = create_task(self.path, 1, {**self.data, 'title': '进行中的新鲜任务'})
        exp_open = create_task(self.path, 1, {**self.data, 'title': '过期的待认领任务'})
        exp_active = create_task(self.path, 1, {**self.data, 'title': '过期的进行中任务', 'members': ['2']})
        exp_big = create_task(self.path, 1, {**self.data, 'title': '过期联合攻关项目', 'kind': 'team'})
        done_old = create_task(self.path, 1, {**self.data, 'title': '已完成的老任务', 'members': ['2']})
        act(self.path, done_old, 2, 'submit', '交了')
        act(self.path, done_old, 1, 'accept', '过了')

        with connect(self.path, write=True) as db:
            past = self.future(-2)
            for tid in (exp_open, exp_active, exp_big, done_old):
                db.execute('UPDATE tasks SET deadline=? WHERE id=?', (past, tid))

        # 发现页各状态、大任务页、我的任务都不散落过期任务
        for url in ('/', '/?status=open', '/?status=active', '/?status=', '/big'):
            html = other.get(url).text
            self.assertNotIn('过期的待认领任务', html)
            self.assertNotIn('过期的进行中任务', html)
            self.assertNotIn('过期联合攻关项目', html)
        self.assertIn('进行中的新鲜任务', other.get('/').text)
        self.assertIn('归档任务 3', other.get('/').text)

        # 我的任务里不散落过期任务，但显示归档任务入口
        owner_mine = owner.get('/mine').text
        worker_mine = worker.get('/mine').text
        self.assertNotIn('过期的待认领任务', owner_mine)
        self.assertNotIn('过期的进行中任务', worker_mine)
        self.assertIn('归档任务', owner_mine)
        self.assertIn('已完成的老任务', owner.get('/?status=done').text)

        # 点进「归档任务」才能看到过期任务；已完成的老任务不进归档
        arch_html = other.get('/tasks/archive').text
        self.assertIn('过期的待认领任务', arch_html)
        self.assertIn('过期的进行中任务', arch_html)
        self.assertIn('过期联合攻关项目', arch_html)
        self.assertNotIn('进行中的新鲜任务', arch_html)
        self.assertNotIn('已完成的老任务', arch_html)

        # 归档页筛选：只看大任务 / 我参与的
        self.assertIn('过期联合攻关项目', other.get('/tasks/archive?kind=team').text)
        self.assertNotIn('过期的待认领任务', other.get('/tasks/archive?kind=team').text)
        self.assertIn('过期的进行中任务', worker.get('/tasks/archive?scope=claimed').text)
        self.assertNotIn('过期的待认领任务', worker.get('/tasks/archive?scope=claimed').text)

        # 归档任务详情页显示「已归档」「回到归档任务」；发布者延期到未来后自动恢复到发现页
        exp_detail = owner.get(f'/tasks/{exp_open}').text
        self.assertIn('已归档', exp_detail)
        self.assertIn('归档任务</a>', exp_detail)
        self.post(owner, f'/tasks/{exp_open}/extend/push', {'deadline': self.future(5)})
        self.assertIn('过期的待认领任务', other.get('/').text)
        self.assertNotIn('过期的待认领任务', other.get('/tasks/archive').text)

        # 删除任务从 alerts 消失
        pending_review = create_task(self.path, 1, {**self.data, 'title': '待验收测试任务', 'members': ['2']})
        act(self.path, pending_review, 2, 'submit', '请验收')
        with connect(self.path) as db:
            self.assertEqual(alerts.counts(db, 1)['tasks'], 1)
        archive.soft_delete(self.path, pending_review, 1)
        with connect(self.path) as db:
            self.assertEqual(alerts.counts(db, 1)['tasks'], 0)

    def test_api_filters_archived_and_supports_delete_permission(self):
        owner, worker, _ = self.clients
        owner_token = self.issue_token(owner)
        worker_token = self.issue_token(worker)
        live = create_task(self.path, 1, {**self.data, 'title': 'API新鲜任务'})
        expired = create_task(self.path, 1, {**self.data, 'title': 'API过期任务'})
        with connect(self.path, write=True) as db:
            db.execute('UPDATE tasks SET deadline=? WHERE id=?', (self.future(-1), expired))

        api = self.app.test_client()
        h_owner = {'Authorization': 'Bearer ' + owner_token}
        h_worker = {'Authorization': 'Bearer ' + worker_token}

        listed = [item['id'] for item in api.get('/api/v1/tasks', headers=h_owner).json['data']['items']]
        self.assertIn(live, listed)
        self.assertNotIn(expired, listed)

        archived = [item['id'] for item in api.get('/api/v1/tasks?archived=1', headers=h_owner).json['data']['items']]
        self.assertEqual(archived, [expired])

        self.assertEqual(api.delete(f'/api/v1/tasks/{live}', headers=h_worker).status_code, 400)
        self.assertEqual(api.delete(f'/api/v1/tasks/{live}', headers=h_owner).status_code, 200)
        self.assertEqual(api.get(f'/api/v1/tasks/{live}', headers=h_owner).status_code, 404)

    def test_migration_is_idempotent_on_legacy_db(self):
        legacy = str(Path(self.temp.name) / 'legacy.sqlite3')
        initialize(legacy)
        initialize(legacy)
        with connect(legacy) as db:
            cols = {row['name'] for row in db.execute('PRAGMA table_info(tasks)')}
            self.assertIn('deleted_at', cols)
            self.assertIn('deleted_by', cols)


if __name__ == '__main__':
    unittest.main()
