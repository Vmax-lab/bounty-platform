"""私密任务：只有发布者、选中的人和在做的人看得到，别人在哪儿都碰不到它。"""
import json
import re
import sqlite3
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from app import create_app
from bounty import archive, discover, home, notes, private, shame, stages, talk, teams
from bounty.db import connect, initialize
from bounty.service import InvalidAction, act, clap, create_task, edit_task

SECRET = '秘密'   # 私密任务上的每一段文字都带这两个字，别人看到的任何页面里都不该有
OWNER, ANN, BOB, EVE = 1, 2, 3, 4   # ann 是选中的人，bob 来做，eve 什么都看不到


def soon(days):
    return (datetime.now(timezone.utc) + timedelta(days=days)).isoformat()


class PrivateTaskTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = str(Path(self.temp.name) / 'test.sqlite3')
        self.app = create_app({'TESTING': True, 'DATABASE': self.path, 'SECRET_KEY': 'test'})
        self.app.extensions['mission_cli_auth'] = dict(
            authenticate=lambda token: self.one('SELECT id,name FROM users WHERE name=?', token), revoke=lambda token: None)
        self.clients = {}
        for uid, name in ((OWNER, 'owner'), (ANN, 'ann'), (BOB, 'bob'), (EVE, 'eve')):
            self.clients[uid] = self.app.test_client()
            self.post(uid, '/auth/register', name=name, password='test-password')
        self.data = dict(title=f'{SECRET}标题', brief=f'{SECRET}一句话', requirements=f'{SECRET}要求', description=f'{SECRET}说明',
                         project=f'{SECRET}项目', tags=f'{SECRET}标签', importance='standard', urgency='normal', deadline=soon(9))

    def tearDown(self):
        self.temp.cleanup()

    def one(self, sql, *values):
        with connect(self.path) as db:
            return db.execute(sql, values).fetchone()

    def post(self, uid, url, **data):
        client = self.clients[uid]
        client.get('/auth/login')
        with client.session_transaction() as session:
            csrf = session['csrf']
        return client.post(url, data={**data, 'csrf': csrf}, follow_redirects=True)

    def api(self, uid, method, url, **data):
        name = {OWNER: 'owner', ANN: 'ann', BOB: 'bob', EVE: 'eve'}[uid]
        return self.app.test_client().open('/api/v1' + url, method=method, json=data if method != 'GET' else None,
                                           headers={'Authorization': 'Bearer ' + name})

    def secret(self, **more):
        return create_task(self.path, OWNER, {**self.data, 'private': '1', 'viewers': [str(ANN)], 'members': [str(BOB)], **more})

    def sees(self, task_id):
        with connect(self.path) as db:
            return [uid for uid in (OWNER, ANN, BOB, EVE) if private.can_see(db, uid, task_id)]

    def fill(self):
        """一个私密大任务，各处都留下过痕迹：分工、讨论、成果、验收、勋章、寄合、手帳、待办、耻辱柱、归档、做完的。"""
        big = self.secret(kind='team')
        with connect(self.path, write=True) as db:
            db.execute("INSERT INTO org_tags (name,note,position,created_at) VALUES ('杂活','',99,'2026-01-01')")
        piece = teams.split(self.path, big, OWNER, dict(title=f'{SECRET}分工', tag='杂活', kind='light-normal', note=f'{SECRET}分工说明'))
        done = self.secret(title=f'{SECRET}做完的')
        act(self.path, piece, BOB, 'join')
        act(self.path, big, ANN, 'comment', f'{SECRET}讨论 @eve')
        stages.deliver(self.path, big, BOB, f'{SECRET}成果')
        act(self.path, done, BOB, 'submit', f'{SECRET}交付')
        act(self.path, done, OWNER, 'accept', f'{SECRET}夸奖')
        clap(self.path, done, ANN)
        late = self.secret(title=f'{SECRET}过期的')
        with connect(self.path, write=True) as db:
            db.execute('UPDATE tasks SET deadline=? WHERE id=?', (soon(-1), late))
        pin = shame.pin(self.path, late, OWNER, BOB, f'{SECRET}理由', 'other')
        topic, _ = talk.start(self.path, BOB, f'{SECRET}话题', f'{SECRET}第一帖 @eve', big)
        note, _ = notes.write(self.path, BOB, f'{SECRET}记录 @eve', 'problem', piece)
        notes.add_todo(self.path, BOB, f'{SECRET}待办', big)
        # 公开的问题发成了私密任务：记录照样看得到，任务名看不到
        asked, _ = notes.write(self.path, OWNER, '公开的问题', 'problem')
        notes.link_spawn(self.path, OWNER, asked, done)
        self.secret(title=f'{SECRET}没人接的', members=[])
        teams.split(self.path, big, OWNER, dict(title=f'{SECRET}没人接的分工', tag='杂活', kind='light-normal'))
        shame.lift(self.path, shame.pin(self.path, big, OWNER, BOB, f'{SECRET}理由', 'other'), OWNER)
        # 原来公开、eve 也说过话、被点过名，后来改成了私密
        turned = create_task(self.path, OWNER, {**self.data, 'project': f'{SECRET}旧项目', 'title': f'{SECRET}改成私密的', 'members': [str(BOB)]})
        act(self.path, turned, EVE, 'comment', f'{SECRET}讨论')
        chat, _ = talk.start(self.path, BOB, f'{SECRET}旧话题', f'{SECRET} @eve 看一下', turned)
        called, _ = notes.write(self.path, BOB, f'{SECRET}旧记录 @eve', 'progress', turned)
        notes.write(self.path, EVE, '我自己记的', 'progress', turned)
        notes.add_todo(self.path, EVE, '我自己的待办', turned)
        edit_task(self.path, turned, OWNER, dict(private=True, viewers=[ANN]))
        with connect(self.path, write=True) as db:   # 标签是公开时进的表，别让它干扰下面的检查
            db.execute('DELETE FROM org_tags WHERE name=?', (f'{SECRET}标签',))
        return dict(big=big, piece=piece, done=done, late=late, turned=turned, pin=pin, topic=topic, chat=chat, note=note, called=called)

    def test_nobody_else_sees_a_trace_anywhere(self):
        made = self.fill()
        with connect(self.path) as db:
            for uid, want in ((ANN, True), (EVE, False)):
                self.assertEqual(bool(talk.topic(db, made['topic'], uid)), want)
                self.assertEqual(made['big'] in [item['id'] for item in home.moving(db, uid)], want)
            self.assertEqual((notes.unseen_count(db, EVE), talk.unread_mention_count(db, EVE), talk.unread_count(db, EVE)), (0, 0, 0))
            self.assertEqual((notes.unseen(db, EVE), notes.mentions(db, EVE), talk.mentions_of(db, EVE), talk.inbox(db, EVE)), ([], [], [], []))
            self.assertEqual([SECRET in str([tuple(item.values()) for item in discover.team_feed(db, uid, 50)]) for uid in (ANN, EVE)], [True, False])
        public = create_task(self.path, OWNER, {**self.data, 'title': f'公开任务，参考 #{made["big"]}', 'brief': '', 'requirements': '能跑',
                                                'description': '', 'project': '', 'tags': '杂活'})
        fixed = {'task_id': [public, made['big'], made['piece'], made['done'], made['late'], made['turned']], 'topic_id': [made['topic'], made['chat']],
                 'note_id': [made['note'], made['called']], 'user_id': [OWNER, ANN, BOB], 'mode': ['login'], 'day': ['2026-01-01'], 'n': [1], 'seed': [3]}
        extra = ['/?status=', '/?status=done', '/?status=active', f'/?q={SECRET}', f'/?status=&project={SECRET}项目', '/?scope=claimed&status=',
                 '/tasks/archive?scope=all', '/notes/team?scope=crew', f'/talk?q={SECRET}', f'/talk/new?task={made["big"]}', f'/tasks/{public}/edit',
                 f'/api/v1/tasks?q={SECRET}', '/api/v1/tasks?archived=all', f'/api/v1/tasks?parent_id={made["big"]}', '/api/v1/tasks?assignee_id=3',
                 f'/api/v1/talk?task_id={made["big"]}', '/api/v1/notes?user_id=3', '/api/v1/notes?user_id=1']
        urls = []
        for rule in self.app.url_map.iter_rules():   # 以后新加的页面和接口也会自动走到
            if 'GET' not in rule.methods or rule.endpoint == 'static':
                continue
            names = re.findall(r'<(?:\w+:)?(\w+)>', rule.rule)
            for value in max([fixed.get(name, [1]) for name in names], key=len, default=[None]):
                urls.append(re.sub(r'<(?:\w+:)?(\w+)>', lambda found: str(value if value in fixed.get(found[1], [1]) else fixed.get(found[1], [1])[0]), rule.rule))
        self.assertGreater(len(urls), 40)
        seen_by_ann = 0
        for url in urls + extra:
            shown = {}
            for uid in (ANN, EVE):
                if url.startswith('/api/'):
                    response = self.api(uid, 'GET', url[len('/api/v1'):])
                    shown[uid] = response.status_code, json.dumps(response.get_json(), ensure_ascii=False)
                else:
                    response = self.clients[uid].get(url)
                    shown[uid] = response.status_code, response.text
                self.assertLess(response.status_code, 500, url)
            text = shown[EVE][1]
            if SECRET in url:   # 自己输的搜索词会原样回显，不算
                text = re.sub(rf'(value="|project=|「|q=|>)({SECRET}(项目)?)', r'\1', text)
            self.assertNotIn(SECRET, text, f'{url} 把私密任务露给了别人')
            seen_by_ann += SECRET in shown[ANN][1]
        self.assertGreater(seen_by_ann, 15)   # 选中的人在这些地方都看得到，说明上面查的是真内容
        self.assertEqual([self.clients[EVE].get(f'/notes/n/{made[key]}').status_code for key in ('note', 'called')], [404, 404])
        self.assertIn('我自己记的', self.clients[EVE].get('/notes').text)
        self.assertIn('公开的问题', self.clients[EVE].get('/notes/u/1').text)

    def test_numbers_do_not_give_it_away(self):
        """私密任务在不在，别人看到的页面一个字都不差，包括各处的数字。"""
        self.fill()
        create_task(self.path, OWNER, {**self.data, 'title': '公开的', 'brief': '', 'description': '', 'project': '', 'tags': '杂活'})
        with connect(self.path, write=True) as db:   # eve 自己写的那两条会跟着任务清掉关联，先拿走
            db.execute('DELETE FROM note_mentions'); db.execute('DELETE FROM notes WHERE user_id=?', (EVE,)); db.execute('DELETE FROM todos')
            db.execute('DELETE FROM notes WHERE spawned_task_id IS NOT NULL')
        urls = ['/', '/?status=', '/?status=open', '/?status=done', '/?status=active', '/tasks/archive', '/big', '/tags', '/talk', '/shame', '/mine',
                '/tasks/new', '/notes/at', '/alerts', '/api/v1/tags', '/api/v1/tasks', '/api/v1/tasks?archived=all', '/api/v1/talk']

        def look():
            return {url: re.sub(r'(name="csrf" value|content)="[0-9a-f]{40,}"', '', self.api(EVE, 'GET', url[7:]).text if url.startswith('/api') else
                                self.clients[EVE].get(url).text) for url in urls}
        for client in self.clients.values():
            client.get('/')   # 第一次打开首页会记下「看过了」
        there = look()
        for row in self.all('SELECT id FROM tasks WHERE private=1 AND parent_id IS NULL'):
            with connect(self.path, write=True) as db:
                archive._purge_ids(db, [row['id']])
        self.assertEqual(len(self.all('SELECT 1 FROM tasks WHERE purged=0')), 1)   # 有人得过奖励的只剩空壳，下面确认空壳也不露
        with connect(self.path, write=True) as db:
            db.execute('DELETE FROM topic_reads')
            for table in ('post_mentions', 'posts', 'topics'):
                db.execute(f'DELETE FROM {table}')
        gone = look()
        for url in urls:
            self.assertEqual(there[url], gone[url], url)

    def test_nobody_else_can_act_on_it(self):
        made = self.fill()
        before = [tuple(row) for row in self.all('SELECT id,status,deadline,title FROM tasks')], len(self.all('SELECT 1 FROM events'))
        for task_id in (made['big'], made['piece'], made['done'], made['late']):
            for rule in self.app.url_map.iter_rules():
                if 'POST' in rule.methods and '<int:task_id>' in rule.rule and not rule.rule.startswith('/api/'):
                    url = rule.rule.replace('<int:task_id>', str(task_id)).replace('<action>', 'join').replace('<move>', 'push')
                    self.assertEqual(self.post(EVE, url, body='闯进来', deadline='2030-01-01T10:00').status_code, 404, url)
            for method, url, data in (('GET', '', {}), ('GET', '/events', {}), ('PATCH', '', dict(title='改掉')), ('DELETE', '', {}),
                                      ('POST', '/actions', dict(action='join')), ('POST', '/actions', dict(action='comment', body='闯进来')),
                                      ('POST', '/clap', {}), ('POST', '/deliveries', dict(body='闯进来'))):
                self.assertEqual(self.api(EVE, method, f'/tasks/{task_id}{url}', **data).status_code, 404)
        with self.assertRaisesRegex(InvalidAction, '任务不存在'):
            archive.soft_delete_many(self.path, [made['big']], EVE)
        with self.assertRaisesRegex(InvalidAction, '话题不存在'):
            talk.reply(self.path, made['topic'], EVE, '闯进来')
        for attempt in (lambda: talk.start(self.path, EVE, '标题', '内容', made['big']), lambda: notes.write(self.path, EVE, '内容', task_id=made['big']),
                        lambda: notes.add_todo(self.path, EVE, '内容', made['big'])):
            with self.assertRaisesRegex(InvalidAction, '关联的任务不存在'):
                attempt()
        with self.assertRaisesRegex(InvalidAction, '记录不存在'):
            notes.solve(self.path, EVE, made['note'])
        with self.assertRaises(InvalidAction):
            shame.lash(self.path, made['pin'], EVE)
        self.assertEqual(before, ([tuple(row) for row in self.all('SELECT id,status,deadline,title FROM tasks')], len(self.all('SELECT 1 FROM events'))))
        self.assertEqual(self.clients[EVE].get('/tasks/99999').text, self.clients[EVE].get(f'/tasks/{made["big"]}').text)   # 和没有这个编号一个样

    def all(self, sql):
        with connect(self.path) as db:
            return db.execute(sql).fetchall()

    def test_chosen_people_and_whoever_does_it_see_it(self):
        big = self.secret(kind='team')
        self.assertEqual(self.sees(big), [OWNER, ANN, BOB])
        self.assertIn(f'{SECRET}一句话', self.clients[ANN].get(f'/tasks/{big}').text)
        self.assertIn('只有这 3 个人看得到：owner、bob、ann', self.clients[ANN].get(f'/tasks/{big}').text)
        piece = teams.split(self.path, big, OWNER, dict(title='分工', tag='代码', kind='light-normal'))
        self.assertEqual(self.sees(piece), [OWNER, ANN, BOB])
        self.post(ANN, f'/tasks/{piece}/join')   # 选中的人能接，接了就在做
        self.assertEqual(self.one('SELECT status FROM tasks WHERE id=?', piece)[0], 'active')
        act(self.path, big, BOB, 'leave')        # 退出了还看得到，发布者可以再拿掉
        self.assertEqual(self.sees(big), [OWNER, ANN, BOB])
        solo = create_task(self.path, OWNER, {**self.data, 'private': '1'})
        self.assertEqual(self.sees(solo), [OWNER])
        self.assertIn('现在只有你自己看得到', self.clients[OWNER].get(f'/tasks/{solo}').text)

    def test_publisher_changes_who_sees_it(self):
        self.data['requirements'] = '第一条\r\n第二条'
        task = create_task(self.path, OWNER, {**self.data, 'members': [str(BOB)]})
        tags = lambda: {row[0] for row in self.all('SELECT name FROM org_tags')}
        self.assertEqual(self.sees(task), [OWNER, ANN, BOB, EVE])
        form = {key: self.data[key] for key in ('title', 'brief', 'requirements', 'description', 'project', 'tags')}
        self.post(OWNER, f'/tasks/{task}/edit', **form, private='1', viewers=[ANN])
        self.assertEqual(self.sees(task), [OWNER, ANN, BOB])
        self.post(OWNER, f'/tasks/{task}/edit', **form)   # 没带「谁能看到」的旧页面，不会把它变成公开
        self.assertEqual(self.sees(task), [OWNER, ANN, BOB])
        self.post(OWNER, f'/tasks/{task}/edit', **{**form, 'tags': '新暗号'}, private='1', viewers=[EVE])
        self.assertEqual(self.sees(task), [OWNER, BOB, EVE])
        self.assertNotIn('新暗号', tags())     # 私密时标签不进团队的标签表
        self.post(OWNER, f'/tasks/{task}/edit', **{**form, 'tags': '新暗号'}, private='')
        self.assertEqual(self.sees(task), [OWNER, ANN, BOB, EVE])
        self.assertIn('新暗号', tags())
        log = [row[0] for row in self.all("SELECT body FROM events WHERE kind='edit' ORDER BY id")]
        self.assertNotIn('交付要求', ''.join(log))   # 只改了名单，多行的要求没动过，不能记成改过
        self.assertTrue(log[0].startswith('改了谁能看到。') and '所有人' in log[0] and 'owner、bob、eve' in log[-1], log)
        big = self.secret(kind='team')
        piece = teams.split(self.path, big, OWNER, dict(title='分工', tag='代码', kind='light-normal'))
        with self.assertRaisesRegex(InvalidAction, '跟着所属的大任务走'):
            edit_task(self.path, piece, OWNER, dict(private=False))
        with self.assertRaisesRegex(InvalidAction, '只有发布者'):
            edit_task(self.path, big, ANN, dict(private=False))
        with self.assertRaisesRegex(InvalidAction, '选的人不存在'):
            edit_task(self.path, big, OWNER, dict(private=True, viewers=[99]))
        self.assertEqual(self.sees(piece), [OWNER, ANN, BOB])

    def test_next_phase_stays_private(self):
        big = self.secret(kind='team')
        stages.deliver(self.path, big, BOB, '第一段')
        follow = stages.settle(self.path, big, OWNER, '', soon(20))
        self.assertEqual(self.sees(follow), [OWNER, ANN, BOB])

    def test_calling_on_people(self):
        big = self.secret(kind='team')
        with self.assertRaisesRegex(InvalidAction, 'eve 看不到这个私密任务'):
            talk.start(self.path, OWNER, '标题', '内容', big, [EVE])
        topic, named = talk.start(self.path, OWNER, '标题', '@ann @eve 看一下', big)
        self.assertEqual(named, [ANN])
        page = self.clients[OWNER].get(f'/talk/{topic}').text
        self.assertTrue('value="2"' in page and 'value="4"' not in page)   # 点名的名单里也没有看不到的人
        self.assertEqual(notes.write(self.path, BOB, '卡住了 @ann @eve', 'problem', big)[1], [ANN])

    def test_a_problem_from_a_private_task_becomes_a_private_task(self):
        big = self.secret(kind='team')
        note, _ = notes.write(self.path, BOB, '卡住了', 'problem', big)
        page = self.clients[BOB].get(f'/tasks/new?from_note={note}', follow_redirects=True).text
        self.assertRegex(page, r'name="private" value="" checked')      # 跟着项目走的：填好同一个项目，里面的人都看得到
        self.assertIn(f'「{SECRET}项目」里的人', page)
        self.assertNotIn(SECRET, self.clients[EVE].get(f'/tasks/new?from_note={note}').text)
        note, _ = notes.write(self.path, BOB, '又卡住了', 'problem', self.secret(kind='solo', project=''))
        page = self.clients[BOB].get(f'/tasks/new?from_note={note}').text
        self.assertRegex(page, r'name="private" value="1" checked')
        self.assertRegex(page, r'name="viewers" value="2" checked')
        self.assertNotRegex(page, r'name="viewers" value="4" checked')
        self.assertRegex(self.clients[EVE].get(f'/tasks/new?from_note={note}').text, r'name="private" value="" checked')

    def test_purging_keeps_what_was_said_private(self):
        made = self.fill()
        archive.soft_delete(self.path, made['big'], OWNER)
        self.assertEqual(self.sees(made['big']), [OWNER, ANN, BOB])
        archive.purge_one(self.path, made['big'], OWNER)
        self.assertIsNone(self.one('SELECT task_id FROM topics WHERE id=?', made['topic'])[0])
        self.assertEqual(self.clients[EVE].get(f'/talk/{made["topic"]}').status_code, 404)
        self.assertEqual(self.clients[BOB].get(f'/talk/{made["topic"]}').status_code, 200)
        archive.soft_delete(self.path, made['turned'], OWNER)
        archive.purge_one(self.path, made['turned'], OWNER)   # 在里面说过话、后来被排除在外的人，清掉以后也看不回来
        self.assertEqual([self.clients[uid].get(f'/talk/{made["chat"]}').status_code for uid in (ANN, EVE)], [200, 404])
        for url in ('/talk', '/notes/u/3', '/notes/team', '/notes/at'):
            self.assertNotIn(SECRET, self.clients[EVE].get(url).text, url)
        self.assertIn(f'{SECRET}记录', self.clients[BOB].get('/notes').text)
        self.assertEqual(len(self.all(f'SELECT 1 FROM task_viewers WHERE task_id={made["big"]}')), 0)

    def test_api_publishes_and_changes_visibility(self):
        row = dict(self.data, title='短标题', tags=['代码'])
        made = self.api(OWNER, 'POST', '/tasks', **row, viewers=[ANN]).get_json()['data']   # 给了名单就是私密的
        self.assertEqual((made['private'], [person['name'] for person in made['viewers']]), (True, ['owner', 'ann']))
        url = f'/tasks/{made["id"]}'
        self.assertEqual(self.api(EVE, 'GET', url).get_json()['error']['message'], self.api(EVE, 'GET', '/tasks/999').get_json()['error']['message'])
        edit = lambda **data: self.api(OWNER, 'PATCH', url, **data)
        self.assertEqual(edit(viewers=[EVE]).status_code, 200)
        self.assertEqual(self.sees(made['id']), [OWNER, EVE])
        edit(private=True)
        self.assertEqual(self.sees(made['id']), [OWNER, EVE])   # 名单照旧
        for wrong in (dict(private='1'), dict(private=False, viewers=[ANN]), dict(viewers='2'), dict(viewers=[99])):
            self.assertEqual(edit(**wrong).status_code, 400, wrong)
        self.assertEqual(edit(private=False).get_json()['data']['private'], False)
        self.assertEqual(self.sees(made['id']), [OWNER, ANN, BOB, EVE])
        self.assertFalse(self.api(OWNER, 'POST', '/tasks', **row).get_json()['data']['private'])

    def test_older_databases_stay_public(self):
        task = create_task(self.path, OWNER, self.data)
        topic, _ = talk.start(self.path, OWNER, '标题', '内容', task)
        with sqlite3.connect(self.path) as db:
            db.execute('DROP TABLE task_viewers')
            db.execute('ALTER TABLE tasks DROP COLUMN private')
            db.execute('ALTER TABLE topics DROP COLUMN only_for')
        for _ in range(2):
            initialize(self.path)
        self.assertEqual(self.sees(task), [OWNER, ANN, BOB, EVE])
        self.assertEqual(self.clients[EVE].get(f'/talk/{topic}').status_code, 200)


if __name__ == '__main__':
    unittest.main()
