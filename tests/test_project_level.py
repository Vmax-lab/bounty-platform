"""整个项目谁能看：大任务定一次，任务、分工、讨论、资料都跟着走。"""
import re
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from app import create_app
from bounty import archive, library, private, projects, stages, talk, teams, vault
from bounty.db import connect, initialize
from bounty.service import InvalidAction, act, create_task, edit_task

LEAD, ANN, BOB, EVE = 1, 2, 3, 4   # 阿青是主负责人，小满发大任务，老周在项目里，eve 是外面的人


def soon(days=9):
    return (datetime.now(timezone.utc) + timedelta(days=days)).isoformat()


class ProjectLevelTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = str(Path(self.temp.name) / 'test.sqlite3')
        self.app = create_app({'TESTING': True, 'DATABASE': self.path, 'SECRET_KEY': 'test'})
        self.app.extensions['mission_cli_auth'] = dict(authenticate=lambda token: self.one('SELECT id,name FROM users WHERE name=?', token), revoke=lambda token: None)
        with connect(self.path, write=True) as db:
            db.executemany("INSERT INTO users (id,name,password) VALUES (?,?,'x')", [(LEAD, '阿青'), (ANN, '小满'), (BOB, '老周'), (EVE, 'eve')])
        library.set_leads(self.path, None, [LEAD])

    def tearDown(self):
        self.temp.cleanup()

    def one(self, sql, *values):
        with connect(self.path) as db:
            return db.execute(sql, values).fetchone()

    def task(self, who=ANN, project='巡检小车', **more):
        return create_task(self.path, who, {**dict(title='做一件事', requirements='能用', tags='代码', importance='standard', urgency='normal', deadline=soon(),
                                                   kind='team', project=project), **more})

    def doc(self, who=ANN, title='尺寸', project='巡检小车', **more):
        return library.save(self.path, who, f'{title}的正文', title, project, **more)

    def sees(self, task_id):
        with connect(self.path) as db:
            return [uid for uid in (LEAD, ANN, BOB, EVE) if private.can_see(db, uid, task_id)]

    def reads(self, doc_id):
        """谁读得到这篇；顺便对一遍机器那边给它分的房间，一个人都不能差。"""
        with connect(self.path) as db:
            got = [uid for uid in (LEAD, ANN, BOB, EVE) if library.get(db, doc_id, uid)]
            room = {number: room for kind, number, room, *_ in vault.entries(db) if kind == 'doc'}.get(doc_id)
            self.assertEqual([uid for uid in (LEAD, ANN, BOB, EVE) if room in vault.rooms(db, uid)], got)
            return got

    def level(self, who, shut=True, viewers=(), name='巡检小车'):
        return projects.set_level(self.path, who, name, shut, viewers)

    # ---- 大任务定了，项目跟着
    def test_first_big_task_decides_for_the_whole_project(self):
        big = self.task(private='1', viewers=[BOB])
        self.assertEqual(self.sees(big), [LEAD, ANN, BOB])
        later, small = self.task(title='后来的'), self.task(BOB, kind='solo', title='小的')
        with connect(self.path, write=True) as db:
            db.execute("INSERT OR IGNORE INTO org_tags (name,note,position,created_at) VALUES ('代码','',9,'2026-01-01')")
        piece = teams.split(self.path, big, ANN, dict(title='一份分工', tag='代码', kind='light-normal'))
        note, context = self.doc(), library.save(self.path, ANN, '现在做到哪', task_id=big)
        for task_id in (later, small, piece):
            self.assertEqual(self.sees(task_id), [LEAD, ANN, BOB])
        for doc_id in (note, context):
            self.assertEqual(self.reads(doc_id), [LEAD, ANN, BOB] if doc_id == note else [LEAD, ANN, BOB])
        topic, _ = talk.start(self.path, ANN, '说说', '第一帖', later)
        with connect(self.path) as db:
            self.assertEqual([bool(talk.topic(db, topic, uid)) for uid in (BOB, EVE)], [True, False])
            self.assertEqual([item['name'] for item in projects.names(db, EVE)], [])
            self.assertIsNone(projects.about(db, EVE, '巡检小车'))

    def test_existing_project_turns_as_a_whole_and_back(self):
        big, other = self.task(), self.task(BOB, title='老周发的')
        mine, his = self.doc(), self.doc(BOB, '接线')
        shut = self.doc(title='只给主负责人', closed=True, people=[])
        self.assertEqual(self.level(ANN, viewers=[]), dict(tasks=2, docs=2))
        for task_id in (big, other):
            self.assertEqual(self.sees(task_id), [LEAD, ANN, BOB])   # 老周发过任务，自然在里面
        self.assertEqual([self.reads(doc_id) for doc_id in (mine, his, shut)], [[LEAD, ANN, BOB], [LEAD, ANN, BOB], [LEAD, ANN]])
        self.assertEqual(self.level(ANN, viewers=[]), dict(tasks=0, docs=0))   # 没变化就不动
        self.assertEqual(self.level(LEAD, False), dict(tasks=2, docs=2))
        self.assertEqual([self.sees(big), self.reads(his), self.reads(shut)], [[LEAD, ANN, BOB, EVE], [LEAD, ANN, BOB, EVE], [LEAD, ANN]])

    def test_lone_big_task_takes_its_project_along_but_not_a_shared_one(self):
        big, note = self.task(), self.doc()
        edit_task(self.path, big, ANN, dict(private=True, viewers=[]))
        self.assertEqual(self.reads(note), [LEAD, ANN])
        self.assertEqual(self.sees(self.task(title='再发一个')), [LEAD, ANN])
        first, second = self.task(BOB, '仓库盘点'), self.task(BOB, '仓库盘点', title='另一个')
        edit_task(self.path, second, BOB, dict(private=True, viewers=[]))   # 项目里还有别的：只改这一个
        self.assertEqual([self.sees(first), self.sees(second)], [[LEAD, ANN, BOB, EVE], [BOB]])
        edit_task(self.path, first, BOB, dict(private=True, viewers=[], whole_project=True))
        self.assertEqual([self.sees(first), self.sees(second)], [[LEAD, BOB], [BOB]])

    # ---- 谁能定
    def test_only_leads_and_the_one_who_started_it_decide(self):
        self.task(), self.doc(BOB)
        for who in (BOB, EVE):
            with self.assertRaisesRegex(InvalidAction, '只有主负责人'):
                self.level(who)
        sneaky = self.task(EVE, title='混进来', private='1')   # 给别人的项目发一个私密大任务，收不走整个项目
        self.assertEqual(self.sees(sneaky), [EVE])
        with self.assertRaisesRegex(InvalidAction, '只有主负责人'):
            edit_task(self.path, self.task(EVE, title='再来'), EVE, dict(private=True, viewers=[], whole_project=True))
        self.assertIsNone(self.one("SELECT 1 FROM projects WHERE private=1"))
        self.doc(BOB, project='只有资料')
        self.assertEqual(self.sees(self.task(EVE, '只有资料', private='1')), [EVE])
        self.assertEqual(self.one("SELECT closed FROM docs WHERE project='只有资料'")[0], 0)

    # ---- 外面的人进不来
    def test_nobody_outside_can_write_their_way_in(self):
        self.task(private='1')
        loose, elsewhere = self.doc(EVE, project='仓库盘点'), self.task(EVE, '仓库盘点')
        for tryit in (lambda: self.task(EVE), lambda: self.task(EVE, '巡检小车', private='1'), lambda: self.doc(EVE), lambda: self.doc(EVE, project=' 巡检小车 '),
                      lambda: library.move(self.path, EVE, loose, project='巡检小车'), lambda: edit_task(self.path, elsewhere, EVE, dict(project='巡检小车')),
                      lambda: self.level(EVE), lambda: self.level(EVE, False)):
            with self.assertRaisesRegex(InvalidAction, '没有开放给你'):
                tryit()
        self.task(project='Robot Car', private='1')
        with self.assertRaisesRegex(InvalidAction, '没有开放给你'):
            self.task(EVE, 'robot car')
        self.assertEqual(self.one('SELECT project FROM tasks WHERE id=?', self.task(project='ROBOT car'))[0], 'Robot Car')

    def test_outsiders_are_not_pulled_in_by_a_task(self):
        big = self.task(private='1')
        for tryit in (lambda: self.task(members=[EVE]), lambda: self.task(kind='solo', private='1', viewers=[EVE]), lambda: self.doc(closed=True, people=[EVE]),
                      lambda: edit_task(self.path, big, ANN, dict(private=True, viewers=[EVE]))):
            with self.assertRaisesRegex(InvalidAction, 'eve 还不在「巡检小车」里'):
                tryit()
        self.assertEqual(self.one('SELECT COUNT(*) FROM tasks')[0], 1)
        self.level(ANN, viewers=[EVE])
        self.assertEqual(self.sees(self.task(members=[EVE])), [LEAD, ANN, EVE])
        self.level(ANN, viewers=[])            # 在做的人拿不掉
        self.assertEqual(self.sees(big), [LEAD, ANN, EVE])

    # ---- 比项目更窄的照旧，放宽不了
    def test_narrower_choices_stay_and_everyone_means_the_project(self):
        self.task(private='1', viewers=[BOB])
        own = self.task(kind='solo', title='只给自己', private='1')
        self.assertEqual(self.sees(own), [ANN])
        edit_task(self.path, own, ANN, dict(private=False))
        self.assertEqual(self.sees(own), [LEAD, ANN, BOB])
        edit_task(self.path, own, ANN, dict(private=True, viewers=[]))
        self.assertEqual(self.sees(own), [ANN])
        note = self.doc(closed=False)
        self.assertEqual(self.reads(note), [LEAD, ANN, BOB])
        library.share(self.path, ANN, [note], True, [])
        self.assertEqual(self.reads(note), [LEAD, ANN])
        self.level(ANN, viewers=[BOB, EVE])
        self.assertEqual(self.reads(note), [LEAD, ANN])
        library.share(self.path, ANN, [note], False)
        self.assertEqual(self.reads(note), [LEAD, ANN, BOB, EVE])

    # ---- 挪进挪出
    def test_moving_in_follows_and_moving_out_does_not_open(self):
        self.task(private='1')
        task, note = self.task(project='仓库盘点', kind='solo'), self.doc(project='仓库盘点')
        edit_task(self.path, task, ANN, dict(project='巡检小车'))
        library.move(self.path, ANN, note, project='巡检小车')
        self.assertEqual([self.sees(task), self.reads(note)], [[LEAD, ANN], [LEAD, ANN]])
        edit_task(self.path, task, ANN, dict(project='仓库盘点'))
        library.move(self.path, ANN, note, project='仓库盘点')
        self.assertEqual([self.sees(task), self.reads(note)], [[LEAD, ANN], [LEAD, ANN]])
        self.level(LEAD, False)                # 已经挪走的，不跟着原来的项目公开
        self.assertEqual([self.sees(task), self.reads(note)], [[LEAD, ANN], [LEAD, ANN]])
        theirs = self.doc(BOB, project='仓库盘点', title='老周的')
        self.level(ANN, viewers=[BOB])
        with self.assertRaisesRegex(InvalidAction, '只有写它的人和主负责人能挪'):
            library.move(self.path, ANN, theirs, project='巡检小车')

    def test_next_phase_and_new_lead_keep_up(self):
        big = self.task(private='1', viewers=[BOB], join_self='1')
        note = self.doc()
        stages.deliver(self.path, big, ANN, '做出来一部分')
        follow = stages.settle(self.path, big, ANN, '收一期', soon(20))
        self.assertEqual([self.sees(follow), self.one('SELECT by_project FROM tasks WHERE id=?', follow)[0]], [[LEAD, ANN, BOB], 1])
        library.set_leads(self.path, LEAD, [LEAD, EVE])
        self.assertEqual([self.sees(follow), self.reads(note)], [[LEAD, ANN, BOB, EVE]] * 2)

    def test_purged_tasks_leave_the_project_closed(self):
        big, note = self.task(private='1'), self.doc()
        archive.soft_delete(self.path, big, ANN)
        archive.purge_one(self.path, big, ANN)
        self.assertEqual(self.reads(note), [LEAD, ANN])
        self.assertEqual(self.reads(self.doc(title='后写的')), [LEAD, ANN])
        with self.assertRaisesRegex(InvalidAction, '没有开放给你'):
            self.task(EVE)

    def test_saving_again_collects_what_an_older_version_left_open(self):
        self.task(private='1')
        stray = self.task(title='旧版里发的')
        with connect(self.path, write=True) as db:   # 退回旧版那阵子发的：公开的
            db.execute('UPDATE tasks SET private=0,by_project=0 WHERE id=?', (stray,))
            db.execute('DELETE FROM task_viewers WHERE task_id=?', (stray,))
        self.assertEqual(len(self.sees(stray)), 4)
        self.level(ANN)
        self.assertEqual(self.sees(stray), [LEAD, ANN])

    def test_old_library_upgrades_without_changing_who_sees_what(self):
        shut, open_ = self.task(BOB, private='1', kind='solo'), self.task(title='公开的')
        with connect(self.path, write=True) as db:
            db.executescript('DROP TABLE project_people; DROP TABLE projects; ALTER TABLE tasks DROP COLUMN by_project; ALTER TABLE docs DROP COLUMN by_project')
        for _ in range(2):
            initialize(self.path)
        self.assertEqual([self.sees(shut), self.sees(open_)], [[BOB], [LEAD, ANN, BOB, EVE]])
        self.level(LEAD)
        self.assertEqual([self.sees(shut), self.sees(open_)], [[BOB], [LEAD, ANN]])   # 原来单独选过人的不动

    # ---- 页面
    def web(self, uid):
        client = self.app.test_client()
        client.get('/')
        with client.session_transaction() as session:
            session['user_id'] = uid
        return client

    def test_pages_say_who_and_let_the_right_people_change_it(self):
        big, note = self.task(title='第一个'), self.doc()
        self.doc(project='只有资料')
        ann, bob, eve = self.web(ANN), self.web(BOB), self.web(EVE)
        self.assertIn('大家都看得到', ann.get('/project?name=巡检小车').text)
        self.assertNotIn('id="who"', bob.get('/project?name=巡检小车').text)
        post = lambda client, url, **data: client.post(url, data=dict(data, csrf=re.search(r'name="csrf" value="([^"]+)"', client.get('/tasks/new').text)[1]), follow_redirects=True)
        self.assertIn('只有主负责人', post(bob, '/project', name='巡检小车', private='1').text)
        page = post(ann, '/project', name='巡检小车', private='1', viewers=[BOB]).text
        self.assertIn('1 个任务、1 篇资料跟着变了', page)
        self.assertIn('只有项目里的 3 个人看得到', page)
        self.assertNotIn('<details', bob.get('/project?name=巡检小车').text.split('id="who"')[1].split('</section>')[0])
        self.assertEqual([eve.get('/project?name=巡检小车').status_code, eve.get(f'/tasks/{big}').status_code, eve.get(f'/library/{note}').status_code], [404] * 3)
        self.assertIn('跟着「巡检小车」项目，只有这 3 个人', bob.get(f'/tasks/{big}').text)
        self.assertIn('只给项目里的 3 人', bob.get('/library?at=巡检小车').text)
        self.assertNotIn('巡检小车', eve.get('/tasks/new').text + eve.get('/library').text + eve.get('/library/new').text)
        for url in (f'/tasks/{big}/edit', f'/library/{note}/edit', f'/library/{note}/share', '/tasks/new?project=巡检小车', '/library/new?project=巡检小车'):
            self.assertIn('「巡检小车」里的人</span>', ann.get(url).text, url)
        self.assertRegex(ann.get(f'/tasks/{big}/edit').text, r'name="private" value="" checked')       # 打开再存一次，什么都不变
        values = dict(title='第一个', requirements='能用', tags='代码', project='巡检小车', private='')
        post(ann, f'/tasks/{big}/edit', **values)
        self.assertEqual(self.sees(big), [LEAD, ANN, BOB])
        self.assertEqual(ann.get('/project?name=只有资料').status_code, 200)

    def test_changing_a_big_task_offers_the_whole_project(self):
        big, other = self.task(title='第一个'), self.task(BOB, title='第二个')
        ann = self.web(ANN)
        page = ann.get(f'/tasks/{big}/edit').text
        self.assertIn('整个「巡检小车」项目一起', page)
        self.assertIn('另外 1 个任务', page)
        self.assertNotIn('whole_project', self.web(BOB).get(f'/tasks/{other}/edit').text)
        token = re.search(r'name="csrf" value="([^"]+)"', page)[1]
        ann.post(f'/tasks/{big}/edit', data=dict(title='第一个', requirements='能用', tags='代码', project='巡检小车', private='1', whole_project='1', csrf=token))
        self.assertEqual([self.sees(big), self.sees(other)], [[LEAD, ANN, BOB]] * 2)


if __name__ == '__main__':
    unittest.main()
