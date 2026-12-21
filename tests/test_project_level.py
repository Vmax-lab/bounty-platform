"""整个项目谁能看：大任务定一次，任务、分工、讨论、资料都跟着走。"""
import json
import re
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

import mission_find
from app import create_app
from bounty import archive, librarian, library, private, projects, stages, talk, teams, vault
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
        changed = projects.set_level(self.path, who, name, shut, viewers)
        return dict(tasks=changed['tasks'], docs=changed['docs'])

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
            with self.assertRaisesRegex(InvalidAction, '只有小满、阿青能改'):
                self.level(who)
        sneaky = self.task(EVE, title='混进来', private='1')   # 给别人的项目发一个私密大任务，收不走整个项目
        self.assertEqual(self.sees(sneaky), [EVE])
        with self.assertRaisesRegex(InvalidAction, '只有小满、阿青能改'):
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

    # ---- 谁能改，名单里有谁
    def test_an_older_task_moved_in_does_not_take_the_project_over(self):
        older = self.task(BOB, project='老周自己的')
        self.task(ANN); note = self.doc(ANN)
        edit_task(self.path, older, BOB, dict(project='巡检小车'))
        for shut in (True, False):
            with self.assertRaisesRegex(InvalidAction, '只有小满、阿青能改'):
                self.level(BOB, shut)
        edit_task(self.path, older, BOB, dict(private=True, viewers=[]))
        self.assertEqual((self.sees(older), self.reads(note)), ([BOB], [LEAD, ANN, BOB, EVE]))
        with self.assertRaisesRegex(InvalidAction, '只有小满、阿青能改'):
            edit_task(self.path, self.task(BOB), BOB, dict(private=True, viewers=[], whole_project=True))
        self.level(ANN)

    def test_everybody_on_the_list_can_see_it_and_nobody_else(self):
        self.task(); his = self.doc(BOB, '接线')
        changed = projects.set_level(self.path, ANN, '巡检小车', True, [EVE])
        self.assertEqual((changed['lost'], self.reads(his)), (['老周'], [LEAD, ANN, EVE]))      # 写它的人没在名单里，也看不到
        changed = projects.set_level(self.path, ANN, '巡检小车', True, [BOB])
        self.assertEqual((changed['added'], changed['removed'], changed['lost'], self.reads(his)), (['老周'], ['eve'], [], [LEAD, ANN, BOB]))
        self.assertTrue(projects.set_level(self.path, ANN, '巡检小车', True)['same'])              # 没说名单就照现在的
        self.assertEqual(self.reads(his), [LEAD, ANN, BOB])
        self.level(ANN)
        for change in (lambda: library.move(self.path, LEAD, his, project='别处'), lambda: library.share(self.path, LEAD, [his], True)):
            with self.assertRaisesRegex(InvalidAction, '这篇是老周写的，TA 已经不在「巡检小车」里了'):
                change()
        self.level(ANN, viewers=[BOB])
        library.move(self.path, BOB, his, project='别处')
        self.assertEqual(self.reads(his), [LEAD, ANN, BOB])
        with connect(self.path) as db:
            self.assertEqual(library.who(db, library.get(db, his, BOB))['text'], '主负责人和 小满')

    def test_a_former_lead_leaves_unless_chosen_or_working(self):
        big = self.task(private=True, viewers=[])
        library.set_leads(self.path, None, [LEAD, EVE])
        self.assertEqual(self.sees(big), [LEAD, ANN, EVE])
        self.level(ANN, viewers=None)
        library.set_leads(self.path, None, [LEAD])
        self.assertEqual(self.sees(big), [LEAD, ANN])
        library.set_leads(self.path, None, [LEAD, EVE])
        self.level(ANN, viewers=[EVE])
        library.set_leads(self.path, None, [LEAD])
        self.assertEqual(self.sees(big), [LEAD, ANN, EVE])                                         # 另外选过的还在

    def test_narrowed_to_the_leads_stays_there(self):
        self.task(LEAD, private=True, viewers=[ANN]); note = self.doc(ANN)
        library.share(self.path, ANN, [note], True)
        self.level(LEAD, viewers=[ANN, BOB])
        self.assertEqual(self.reads(note), [LEAD, ANN])
        library.share(self.path, ANN, [note], False)
        self.assertEqual(self.reads(note), [LEAD, ANN, BOB])

    def test_only_people_inside_can_be_brought_along(self):
        self.task(private=True, viewers=[])
        alone = self.task(BOB, project='老周自己的', private=True, viewers=[EVE], kind='solo')
        with self.assertRaisesRegex(InvalidAction, '没有开放给你'):
            edit_task(self.path, alone, BOB, dict(project='巡检小车'))
        self.level(ANN, viewers=[BOB])
        with self.assertRaisesRegex(InvalidAction, 'eve 还不在「巡检小车」里.*能加人的是小满、阿青'):
            edit_task(self.path, alone, BOB, dict(project='巡检小车'))
        edit_task(self.path, alone, BOB, dict(private=True, viewers=[]))
        edit_task(self.path, alone, BOB, dict(project='巡检小车'))
        self.assertEqual(self.sees(alone), [BOB])
        self.level(ANN)                                                                            # 又不在里面了，自己那件还是只有自己看得到
        with self.assertRaisesRegex(InvalidAction, '老周 还不在'):
            edit_task(self.path, alone, BOB, dict(private=False))
        self.assertEqual(self.sees(alone), [BOB])

    def test_names_are_one_project_however_they_are_written(self):
        big = self.task(project='Robot Car'); note = self.doc(project='Robot Car')
        self.assertEqual(self.level(ANN, name='robot car'), dict(tasks=1, docs=1))
        self.assertEqual((self.sees(big), self.reads(note)), ([LEAD, ANN], [LEAD, ANN]))
        with connect(self.path) as db:
            self.assertEqual([tuple(row) for row in db.execute('SELECT name,private FROM projects')], [('Robot Car', 1)])
        self.task(project='Π0', private=True, viewers=[])
        away = self.doc(BOB, '参数', project='π0')                                                  # 库里只认得英文的大小写，这是两个项目
        with self.assertRaisesRegex(InvalidAction, '没有开放给你'):
            library.move(self.path, BOB, away, project='Π0')
        for wrong in ('没有的', '', '  '):
            with self.assertRaisesRegex(InvalidAction, '没有「没有的」这个项目|写上是哪个项目'):
                self.level(LEAD, name=wrong)
        with connect(self.path) as db:
            self.assertIsNone(private.folk(db, '没有的'))

    # ---- 分工、回收站、退回旧版
    def test_pieces_go_where_the_big_task_goes(self):
        with connect(self.path, write=True) as db:
            db.execute("INSERT OR IGNORE INTO org_tags (name,note,position,created_at) VALUES ('代码','',9,'2026-01-01')")
        big = self.task(); piece = teams.split(self.path, big, ANN, dict(title='一份分工', tag='代码', kind='light-normal'))
        edit_task(self.path, big, ANN, dict(project='新车'))
        self.assertEqual(self.one('SELECT project FROM tasks WHERE id=?', piece)[0], '新车')
        with self.assertRaisesRegex(InvalidAction, '分工跟着大任务的项目走'):
            edit_task(self.path, piece, ANN, dict(project='巡检小车'))
        web, post = self.browse(ANN)
        self.assertNotIn('name="project"', web.get(f'/tasks/{piece}/edit').text)
        self.assertIn('改好了', post(f'/tasks/{piece}/edit', title='换个说法', requirements='', tags='代码'))
        with connect(self.path, write=True) as db:
            db.execute("UPDATE tasks SET project='巡检小车' WHERE id=?", (piece,))                   # 旧版留下的
        initialize(self.path)
        self.assertEqual(self.one('SELECT project FROM tasks WHERE id=?', piece)[0], '新车')

    def test_counts_leave_out_what_was_thrown_away(self):
        big, gone = self.task(), self.task(title='扔了的'); self.doc(); away = self.doc(title='收起来的')
        archive.soft_delete(self.path, gone, ANN); library.shelve(self.path, ANN, away)
        with connect(self.path) as db:
            self.assertEqual([projects.reach(db, '巡检小车')[key] for key in ('tasks', 'docs')], [1, 1])
        self.assertEqual(self.level(ANN), dict(tasks=1, docs=1))
        with connect(self.path) as db:
            self.assertFalse([uid for uid in (BOB, EVE) if private.can_see(db, uid, big) or private.can_see(db, uid, gone) or library.get(db, away, uid)])

    def test_after_running_the_older_version_for_a_while(self):
        big, moved = self.task(private=True, viewers=[]), self.task(title='后来挪走的'); note = self.doc()
        library.set_leads(self.path, None, [LEAD, BOB])
        with connect(self.path, write=True) as db:                                                 # 旧版不认识这几张表：挪走不改标记，换主负责人不补人
            db.execute("UPDATE tasks SET project='别处' WHERE id=?", (moved,))
            db.execute('DELETE FROM leads WHERE user_id=?', (BOB,))
            db.execute('INSERT INTO leads (user_id) VALUES (?)', (EVE,))
        initialize(self.path)
        self.assertEqual((self.sees(big), self.reads(note)), ([LEAD, ANN, EVE],) * 2)
        self.assertEqual(self.one('SELECT private,by_project FROM tasks WHERE id=?', moved)[:], (1, 0))
        self.level(ANN, shut=False)
        self.assertEqual((self.sees(big), EVE in self.sees(moved)), ([LEAD, ANN, BOB, EVE], False))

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
        self.assertIn('只有小满、阿青能改', post(bob, '/project', name='巡检小车', private='1').text)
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

    def browse(self, uid):
        web = self.app.test_client()
        with web.session_transaction() as session:
            session['user_id'], session['csrf'] = uid, 'x'
        return web, lambda url, **data: web.post(url, data=dict(data, csrf='x'), follow_redirects=True).text

    def answer(self, uid, method, url, status=200, **data):
        self.app.extensions['mission_cli_auth'] = dict(authenticate=lambda token: self.one('SELECT id,name FROM users WHERE id=?', token), revoke=lambda token: None)
        response = getattr(self.app.test_client(), method)('/api/v1' + url, headers=dict(Authorization=f'Bearer {uid}'), **({} if method == 'get' else dict(json=data)))
        self.assertEqual(response.status_code, status, response.text)
        return response.json['data'] if status < 400 else response.json['error']['message']

    def test_moving_out_on_the_page_does_not_open_it(self):
        big = self.task(private=True, viewers=[BOB])
        web, post = self.browse(ANN)
        form = dict(title='做一件事', requirements='能用', tags='代码', private='')
        self.task(EVE, project='有人用的')
        self.assertIn('它还是只给原来那些人看', post(f'/tasks/{big}/edit', project='有人用的', **form))
        self.assertEqual(self.sees(big), [LEAD, ANN, BOB])
        post(f'/tasks/{big}/edit', project='有人用的', **form)
        self.assertEqual(self.sees(big), [LEAD, ANN, BOB, EVE])

    def test_roster_filters_pickers_and_rejects_stale_ids_without_changing_history(self):
        big = self.task(private=True, viewers=[BOB])
        solo = self.task(project='', kind='solo', private=True, viewers=[BOB, EVE])
        self.app.extensions['mission_roster'] = lambda db: db.execute('SELECT id,name FROM users WHERE id<>?', (BOB,))
        try:
            for url in ('/project?name=巡检小车', f'/tasks/{solo}/edit', '/tasks/new', '/library/new',
                        '/library/leads', '/talk/new', '/notes'):
                with self.subTest(url=url):
                    html = self.web(LEAD if url == '/library/leads' else ANN).get(url, follow_redirects=True)
                    self.assertEqual(html.status_code, 200)
                    self.assertNotIn('老周', html.text)
            here = self.answer(ANN, 'get', '/project?name=巡检小车')['project']
            self.assertNotIn(BOB, [p['id'] for p in here['people']])
            self.assertNotIn(BOB, [p['id'] for p in self.answer(ANN, 'get', f'/tasks/{solo}')['viewers']])
            self.answer(ANN, 'post', '/project', 400, name='巡检小车', private=True, viewers=[BOB])
            self.answer(ANN, 'patch', f'/tasks/{solo}', 400, private=True, viewers=[BOB])
            self.answer(ANN, 'patch', f'/tasks/{solo}', private=True, title='只改标题')
            self.answer(LEAD, 'patch', f'/tasks/{solo}', 404, private=True)
            self.answer(EVE, 'patch', f'/tasks/{solo}', 400, private=True)
            self.answer(ANN, 'post', '/talk', 400, title='开会', body='进度', to=[BOB])
            with self.app.app_context(), self.assertRaises(InvalidAction):
                self.doc(closed=True, people=[BOB])
            self.assertIsNotNone(self.one('SELECT 1 FROM project_people WHERE user_id=?', BOB))
            self.assertIsNotNone(self.one('SELECT 1 FROM task_viewers WHERE task_id=? AND user_id=?', solo, BOB))
        finally:
            del self.app.extensions['mission_roster']
        self.assertIn(BOB, [p['id'] for p in self.answer(ANN, 'get', f'/tasks/{big}')['viewers']])
        self.assertIn(BOB, [p['id'] for p in self.answer(ANN, 'get', f'/tasks/{solo}')['viewers']])

    def test_former_member_stays_in_history_but_cannot_be_selected(self):
        big = self.task(members=[BOB, EVE])
        self.app.extensions['mission_roster'] = lambda db: db.execute('SELECT id,name FROM users WHERE id<>?', (BOB,))
        with self.app.app_context():
            from bounty import shame
            with connect(self.path) as db:
                self.assertEqual([p['id'] for p in shame.candidates(db, private.root(db, big), ANN)], [EVE])
            with self.assertRaises(InvalidAction):
                stages.deliver(self.path, big, EVE, '记录', [BOB])
            with self.assertRaises(InvalidAction):
                act(self.path, big, EVE, 'submit', '记录', people=[BOB])
            act(self.path, big, EVE, 'submit', '记录')
            with self.assertRaises(InvalidAction):
                act(self.path, big, ANN, 'accept', credit=[BOB])
        self.assertIn(BOB, [p['id'] for p in self.answer(ANN, 'get', f'/tasks/{big}')['members']])

    def test_calendar_counts_pages_and_search_drop_private_project_on_revocation(self):
        root = self.task(title='密封底座', deadline='2099-02-10T09:00:00+00:00')
        piece = teams.split(self.path, root, ANN, dict(title='密封图纸', tag='代码', kind='light-normal', place='desk'))
        self.task(EVE, '对照组', title='对照工作', deadline='2099-02-10T08:00:00+00:00')
        query = '/tasks/calendar?view=day&date=2099-02-10&tz=UTC&limit=1'
        self.assertEqual(self.answer(EVE, 'get', query)['total'], 3)
        self.level(ANN, viewers=[BOB])
        self.assertEqual(self.answer(BOB, 'get', query)['total'], 3)
        web = self.web(EVE)
        for day in (self.answer(EVE, 'get', query), web.get(query).json['data']):
            self.assertEqual((day['total'], day['days'][0]['total'], day['next_offset']), (1, 1, None))
            self.assertNotIn('密封', str(day))
        for suffix in ('&q=密封', '&project=巡检小车', f'&parent_id={root}', '&place=desk&importance=light', '&offset=1&q=图纸'):
            day = self.answer(EVE, 'get', query+suffix)
            self.assertEqual((day['total'], day['items'], day['next_offset']), (0, [], None))
            self.assertFalse(any(v for k,v in day['days'][0].items() if k!='date'))
        self.assertEqual(self.answer(EVE, 'get', f'/tasks?parent_id={root}')['total'], 0)
        self.assertEqual(self.answer(EVE, 'get', '/activity?project=巡检小车')['items'], [])
        self.level(ANN, viewers=[])
        self.assertEqual(self.answer(BOB, 'get', query)['total'], 1)
        self.answer(BOB, 'get', f'/tasks/{piece}', 404)

    def test_search_and_context_only_use_rooms_of_the_viewer(self):
        self.task(title='薄暮样本')
        self.doc(title='薄暮说明')
        self.doc(title='普通说明', project='公开资料')
        self.level(ANN, viewers=[BOB])
        # 用网站的清单和正文模拟同步后的目录，同一份缓存先给项目成员查，再给外人查。
        root = Path(self.temp.name) / '资料库'
        lists = {}
        with connect(self.path) as db:
            for kind, number, room, path, _ in vault.entries(db):
                page = next(vault.pages(db, [(kind, number)]))
                target = root / room / path
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(page.pop('text'), encoding='utf-8')
                lists.setdefault(room, {})[path] = page
            for room, items in lists.items():
                (root / room / mission_find.LIST).write_text(json.dumps(dict(items=items)), encoding='utf-8')
            member = mission_find.Shelf(root, vault.rooms(db, BOB))
            outside = mission_find.Shelf(root, vault.rooms(db, EVE))
        self.assertIn('薄暮说明', mission_find.find(member, ['薄暮'])[0])
        self.assertEqual(len(outside.items), 1)
        for text, refs in (mission_find.find(outside, ['薄暮']), mission_find.grep(outside, '薄'),
                           mission_find.table(outside), mission_find.ls(outside),
                           mission_find.opening(outside, '摘要', '公开资料')):
            self.assertNotIn('薄暮', text)
            self.assertNotIn('巡检小车', text)
            self.assertLessEqual(set(refs), set(outside.at))

    def test_project_context_is_not_evidence_and_rechecked_after_removal(self):
        self.task()
        secret = self.doc(title='内部说明')
        public = self.doc(title='公开说明', project='公开资料')
        self.level(ANN, viewers=[BOB])
        ask = librarian.ask(self.path, BOB, '合并哪些？')
        librarian.next_ask(self.path)
        librarian.step(self.path, ask, [dict(refs=[['doc', secret]], context=True),
                                        dict(refs=[['doc', public]], say='读公开说明')])
        librarian.answer(self.path, ask, f'[资料 {secret}] [资料 {public}]')
        with connect(self.path) as db:
            result = librarian.one(db, ask, BOB)
            self.assertEqual([s['id'] for s in result['sources']], [public])
            self.assertIn('出处对不上', result['answer'])
            self.assertIsNone(librarian.one(db, ask, EVE))
        pending = librarian.ask(self.path, BOB, '再查一遍')
        librarian.next_ask(self.path)
        librarian.step(self.path, pending, [dict(refs=[['doc', secret]], context=True),
                                            dict(refs=[['doc', public]], say='读公开说明')])
        self.level(ANN, viewers=[])
        self.assertTrue(librarian.answer(self.path, pending, f'[资料 {public}]')['again'])

    def test_project_search_rooms_and_citation_recheck(self):
        root = self.task()
        doc = self.doc()
        self.level(ANN, viewers=[BOB])
        with connect(self.path) as db:
            entries = {(kind, number):room for kind, number, room, *_ in vault.entries(db)}
            for ref in (('task',root), ('doc',doc)):
                self.assertNotIn(entries[ref], vault.rooms(db, EVE))
                self.assertIn(entries[ref], vault.rooms(db, BOB))
        ask = librarian.ask(self.path, BOB, '查一下尺寸', '巡检小车')
        librarian.next_ask(self.path)
        librarian.step(self.path, ask, [dict(say='查文件夹', refs=[['doc', doc]], context=True),
                                        dict(say='读任务', refs=[['task', root]])])
        self.level(ANN, viewers=[])
        self.assertTrue(librarian.answer(self.path, ask, f'未公开 [任务 {root}]')['again'])
        retry = librarian.next_ask(self.path)
        self.assertNotIn(entries['doc',doc], retry['rooms'])
        librarian.answer(self.path, ask, f'不能出现这句话 [资料 {doc}]')
        with connect(self.path) as db:
            self.assertIsNone(librarian.one(db, ask, EVE))
            self.assertNotIn('不能出现这句话', librarian.one(db, ask, BOB)['answer'])
        self.assertNotIn('尺寸', str(self.answer(EVE, 'get', '/docs?project=巡检小车')))

    def test_a_private_project_under_a_new_name_stays_private(self):
        big = self.task(private=True, viewers=[BOB])
        web, post = self.browse(ANN)
        self.assertIn('「新名字」里的人看得到', post(f'/tasks/{big}/edit', project='新名字', title='做一件事', requirements='能用', tags='代码', private=''))
        self.assertEqual((self.sees(big), self.sees(self.task(project='新名字', title='后来的'))), ([LEAD, ANN, BOB],) * 2)
        opened = self.task(project='再来一个', private=True, viewers=[])
        self.answer(ANN, 'patch', f'/tasks/{opened}', project='公开的', private=False)                # 写明了要公开
        self.assertEqual(self.sees(opened), [LEAD, ANN, BOB, EVE])
        lone = self.task(project='只有它')
        self.assertIn('「只有它」里只有这个大任务，项目也跟着它走', web.get(f'/tasks/{lone}/edit').text)

    def test_the_tick_for_the_whole_project_is_heard(self):
        web, post = self.browse(ANN)
        form = dict(title='做一件事', requirements='能用', tags='代码', project='巡检小车', private='1')
        big, note, his = self.task(), self.doc(), self.doc(BOB, '接线')
        self.assertIn('整个「巡检小车」项目一起', web.get(f'/tasks/{big}/edit').text)
        self.assertRegex(web.get('/project?name=巡检小车').text, f'name="viewers" value="{BOB}" checked')      # 写过资料的人先替你选上
        post(f'/tasks/{big}/edit', whole_project='0', **form)                                      # 取消了勾：只有这一个
        self.assertEqual((self.sees(big), self.reads(note)), ([ANN], [LEAD, ANN, BOB, EVE]))
        post(f'/tasks/{big}/edit', **dict(form, private=''))
        self.assertIn('整个「巡检小车」项目都只给选中的人看了。老周写过里面的资料，没选上', post(f'/tasks/{big}/edit', whole_project=['0', '1'], **form))
        self.assertEqual((self.sees(big), self.reads(note), self.reads(his)), ([LEAD, ANN],) * 3)
        other = self.task(project='新车'); self.doc(project='新车')
        self.assertIn('分两次改', post(f'/tasks/{other}/edit', whole_project=['0', '1'], **dict(form, project='又一个')))
        self.assertEqual(self.one('SELECT project,private FROM tasks WHERE id=?', other)[:], ('新车', 0))

    def test_two_people_changing_it_at_once(self):
        self.task(); note = self.doc()
        web, post = self.browse(ANN)
        was = re.search(r'name="was" value="([^"]*)"', web.get('/project?name=巡检小车').text)[1]
        self.level(LEAD, viewers=[BOB])
        self.assertIn('刚刚有人改过', post('/project', name='巡检小车', private='1', viewers=[EVE], was=was))
        self.assertEqual(self.reads(note), [LEAD, ANN, BOB])

    def test_chosen_for_one_task_only(self):
        """只被单独选进一个任务的人：看得到那个任务，不知道项目里还有谁，也不请 TA 往里发。"""
        self.task(private=True, viewers=[BOB])
        extra = self.task(title='另外给人看的')
        with connect(self.path, write=True) as db:                                                  # 先前单独选的人，项目后来才定成私密
            private.choose(db, extra, True, [EVE])
        web, _ = self.browse(EVE)
        page = web.get('/project?name=巡检小车').text
        self.assertIn('另外给人看的', page)
        self.assertNotIn('发大任务', page)
        self.assertNotIn('老周', page)
        told = self.answer(EVE, 'get', '/project?name=巡检小车')
        self.assertEqual((told['project']['member'], told['project']['people'], [row['id'] for row in told['tasks']], told['docs']), (False, [], [extra], []))
        asked = librarian.ask(self.path, ANN, '报价谈到哪一步了', '巡检小车')                        # 项目里问的，没用到资料也只给项目里的人看
        with connect(self.path, write=True) as db:
            db.execute("UPDATE asks SET answer='还没写下来',answered_at=created_at WHERE id=?", (asked,))
        with connect(self.path) as db:
            self.assertEqual([uid for uid in (LEAD, ANN, BOB, EVE) if librarian.one(db, asked, uid)], [LEAD, ANN, BOB])
            self.assertTrue(librarian.one(db, asked, ANN)['closed'])
        self.assertIn('问答只给项目里的人看', self.browse(BOB)[0].get('/library?at=巡检小车').text)
        self.level(LEAD, False)
        with connect(self.path) as db:
            self.assertTrue(librarian.one(db, asked, EVE))

    def test_the_api_says_when_more_than_asked_changes(self):
        data = dict(title='做一件事', requirements='能用', tags=['代码'], kind='team', project='巡检小车', deadline=soon(), private=True)
        made = self.answer(ANN, 'post', '/tasks', 201, **data)
        self.assertEqual(made['whole_project'], '巡检小车')
        self.assertNotIn('whole_project', self.answer(ANN, 'post', '/tasks', 201, **data))
        self.assertIn('mission project 巡检小车 --public', self.answer(ANN, 'patch', f"/tasks/{made['id']}", 400, private=False))
        one = self.answer(ANN, 'post', '/tasks', 201, **dict(data, project='新车', private=False))
        self.doc(project='新车')
        self.assertNotIn('whole_project', self.answer(ANN, 'patch', f"/tasks/{one['id']}", private=True, whole_project=False))
        self.answer(ANN, 'patch', f"/tasks/{one['id']}", private=False)
        self.assertEqual(self.answer(ANN, 'patch', f"/tasks/{one['id']}", private=True, whole_project=True)['whole_project'], '新车')
        self.assertEqual([doc['closed'] for doc in self.answer(ANN, 'get', '/docs?project=新车')['docs']], [False])      # 跟着项目走的就是「全员」那一档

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
