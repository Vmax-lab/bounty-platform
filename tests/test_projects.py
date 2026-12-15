"""项目归属、分工、筛选和权限，只用临时业务库。"""
from datetime import datetime, timedelta, timezone
from pathlib import Path
import tempfile
import unittest

from app import create_app
from bounty import archive, projects, teams
from bounty.db import connect
from bounty.service import act, create_task, edit_task


class ProjectTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = str(Path(tmp.name) / 'tasks.sqlite3')
        self.app = create_app(dict(TESTING=True, DATABASE=self.path, SECRET_KEY='test'))
        self.client = self.app.test_client()
        with connect(self.path, write=True) as db:
            db.executemany("INSERT INTO users(name,password) VALUES (?, '!')", [('发布者',), ('队员',), ('旁观者',)])
        with self.client.session_transaction() as session:
            session['user_id'] = 2
        self.data = dict(project='青屿', title='上岛准备', tags='实验', requirements='记录结果',
                         importance='standard', urgency='normal',
                         deadline=(datetime.now(timezone.utc) + timedelta(days=5)).isoformat())
        self.big = self.task(kind='team')
        self.a, self.b, self.c = self.split(self.big, ['校准仪器', '准备清单', '登记样本'])

    def task(self, **kw):
        return create_task(self.path, 1, {**self.data, **kw})

    def split(self, root, titles):
        return teams.split_many(self.path, root, 1, titles, dict(tag='实验', kind='light-normal'))

    def board(self, viewer=2, **kw):
        with connect(self.path) as db:
            return projects.board(db, viewer, '青屿', **kw)[0]

    def test_one_project_and_no_double_counting(self):
        self.task(title='备份照片')
        self.task(title='第二阶段', kind='team')
        act(self.path, self.a, 2, 'join')
        act(self.path, self.a, 2, 'submit', '第一份')
        act(self.path, self.a, 1, 'accept')
        act(self.path, self.b, 2, 'join')
        act(self.path, self.b, 2, 'submit', '第二份')
        board = self.board()
        self.assertEqual((board['teams'], board['singles'], board['pieces']), (2, 1, 3))
        self.assertEqual((len(board['units']), board['done'], board['percent']), (5, 1, 20))
        self.assertEqual((len(board['members']), board['waiting']), (1, 1))
        only_review = self.board(mode='review')
        self.assertEqual(only_review['percent'], 20)
        self.assertEqual([t['id'] for t in only_review['branches'][0]['tasks']], [self.b])
        html = self.client.get('/').text
        self.assertEqual(html.count('class="project-card"'), 1)
        self.assertIn('2 个大任务 · 3 份分工 · 1 件独立任务', html)
        self.assertIn('已完成', self.client.get('/project?name=青屿&view=done').text)
        self.assertIn('去验收', self.page_as(1, '/project?name=青屿&view=review'))

    def page_as(self, uid, path):
        with self.client.session_transaction() as session:
            session['user_id'] = uid
        return self.client.get(path).text

    def test_parent_name_wins_even_when_only_one_share_matches(self):
        act(self.path, self.a, 2, 'join')
        edit_task(self.path, self.big, 1, dict(project='新站'))
        self.assertEqual(self.client.get('/project?name=青屿').status_code, 404)
        for path in ('/mine?view=yours', '/?status=active&q=校准&project=新站', f'/tasks/{self.a}'):
            html = self.client.get(path).text
            self.assertIn('新站', html)
            self.assertIn('上岛准备', html)
            self.assertIn('校准仪器', html)
            self.assertIn(f'href="/tasks/{self.big}"', html)
        self.assertNotIn('登记样本', self.client.get('/?status=active&q=校准').text)
        self.assertIn('登记样本', self.client.get(f'/tasks/{self.a}').text)
        self.assertNotIn('校准仪器', self.client.get('/?status=active&project=青屿').text)

    def test_private_roots_and_shares_never_change_an_outsiders_totals(self):
        before = self.board()
        hidden = self.task(kind='team', title='保密流程', private=True, viewers=['3'])
        self.split(hidden, ['保密样本'])
        self.task(title='保密照片', private=True, viewers=['3'])
        self.task(title='保密会议', private=True, project='秘密站', viewers=['3'])
        after = self.board()
        for key in ('done', 'units', 'pieces', 'available', 'members', 'teams', 'singles'):
            self.assertEqual(before[key], after[key])
        for url in ('/', '/project?name=青屿', '/project?name=青屿&view=open', '/?status=open',
                    '/mine', '/big', '/tasks/archive', f'/tasks/{self.a}'):
            self.assertNotIn('保密', self.client.get(url).text)
        self.assertEqual(self.client.get('/project?name=秘密站').status_code, 404)
        self.assertIn('保密样本', self.page_as(3, '/project?name=青屿'))

    def test_archive_and_trash_are_separate(self):
        archive.soft_delete(self.path, self.a, 1)
        self.assertEqual(self.board()['pieces'], 2)
        self.assertNotIn('校准仪器', self.client.get(f'/tasks/{self.b}').text)
        with connect(self.path, write=True) as db:
            db.execute("UPDATE tasks SET deadline='2020-01-01' WHERE id=?", (self.big,))
        self.assertNotIn('上岛准备', self.client.get('/').text)
        self.assertNotIn('准备清单', self.client.get('/?status=open').text)
        self.assertFalse(self.board()['units'])
        self.assertEqual(self.board(mode='archive')['archived'], 3)
        self.assertIn('准备清单', self.client.get('/project?name=青屿&view=archive').text)
        archive.soft_delete(self.path, self.big, 1)
        self.assertEqual(self.client.get('/project?name=青屿').status_code, 404)

    def test_large_group_paging_and_unnamed_projects(self):
        self.split(self.big, [f'样本分支{i}' for i in range(20)])
        self.task(title='独立事务', project='')
        self.assertIn('独立事务', self.client.get('/project?name=').text)
        self.assertEqual(self.client.get('/project?name=青屿&view=nope').status_code, 400)
        self.assertEqual(self.app.test_client().get('/project?name=青屿').status_code, 302)
        pages = [self.client.get(f'/?q=样本分支&page={page}').text for page in (1, 2)]
        for page in pages:
            self.assertIn('上岛准备', page)
            self.assertIn('青屿', page)
        self.assertEqual([s.count('data-task="') for s in pages], [12, 8])
        self.assertIn('23 份分工', self.client.get('/project?name=青屿').text)

    def test_direct_split_link_follows_existing_roles(self):
        url = f'/tasks/{self.big}?split=1#split'
        self.assertNotIn(url, self.client.get('/project?name=青屿').text)
        act(self.path, self.a, 2, 'join')
        self.assertIn(url, self.client.get('/project?name=青屿').text)
        self.assertIn(url, self.page_as(1, '/project?name=青屿'))
        self.assertNotIn(url, self.page_as(3, '/project?name=青屿'))

    def test_completed_team_does_not_offer_spare_shares(self):
        act(self.path, self.a, 2, 'join')
        act(self.path, self.a, 2, 'submit', '记录')
        act(self.path, self.a, 1, 'accept')
        act(self.path, self.big, 2, 'submit', '收尾')
        act(self.path, self.big, 1, 'accept')
        board = self.board()
        self.assertEqual((board['done'], len(board['units']), board['available']), (1, 1, 0))
        self.assertFalse(self.board(mode='open')['branches'])
        page = self.client.get('/project?name=青屿').text
        self.assertIn('已收尾', page)
        self.assertNotIn('data-quick-claim', page)
