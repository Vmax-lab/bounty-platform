"""阶段成果、只有自己在做的任务、收一期、改任务，以及正文排版。"""
import sqlite3
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from app import create_app
from bounty import archive, discover, progress, richtext, stages, teams, titles, unlocks
from bounty.db import connect, initialize
from bounty.service import InvalidAction, act, create_task, edit_task


def soon(days=3):
    return (datetime.now(timezone.utc) + timedelta(days=days)).isoformat()


class Fixture(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = str(Path(self.temp.name) / 'test.sqlite3')
        self.app = create_app({'TESTING': True, 'DATABASE': self.path, 'SECRET_KEY': 'test-only'})
        with connect(self.path, write=True) as db:
            db.executemany("INSERT INTO users (name,password) VALUES (?, '!')", [('owner',), ('ann',), ('bob',), ('eve',)])
        self.clients = []
        for uid in (1, 2, 3, 4):
            client = self.app.test_client()
            with client.session_transaction() as session:
                session['user_id'] = uid
            self.clients.append(client)
        self.data = dict(title='推进基线', description='把三个基线跑通', requirements='代码和指标', tags='代码',
                         importance='standard', urgency='normal', deadline=soon())

    def tearDown(self):
        self.temp.cleanup()

    def task(self, *members, **extra):
        task_id = create_task(self.path, 1, {**self.data, **extra})
        for uid in members:
            act(self.path, task_id, uid, 'join')
        return task_id

    def row(self, task_id):
        with connect(self.path) as db:
            return db.execute('SELECT * FROM tasks WHERE id=?', (task_id,)).fetchone()

    def xp(self, uid):
        with connect(self.path) as db:
            return progress.person_progress(db, uid)['xp']

    def have(self, uid, key='standard-normal'):
        with connect(self.path) as db:
            return stages.pieces(db, uid, key)['have']

    def medals(self, task_id, uid):
        with connect(self.path) as db:
            return [row[0] for row in db.execute('SELECT stage FROM honors WHERE task_id=? AND user_id=? ORDER BY stage', (task_id, uid))]

    def post(self, client, path, data):
        client.get('/')
        with client.session_transaction() as session:
            csrf = session['csrf']
        return client.post(path, data={**data, 'csrf': csrf}, follow_redirects=True)


class StageTest(Fixture):
    def test_a_piece_arrives_without_acceptance(self):
        task = self.task(2, 3)
        stages.deliver(self.path, task, 2, '跑通了第一个基线', [3])
        self.assertEqual(self.row(task)['status'], 'active')          # 任务接着做
        self.assertEqual([self.have(uid) for uid in (1, 2, 3)], [0, 1, 1])
        with connect(self.path) as db:
            item = stages.listing(db, task)[0]
        self.assertEqual([person['name'] for person in item['people']], ['ann', 'bob'])

    def test_only_people_in_an_active_task_hand_in(self):
        task = self.task()
        with connect(self.path, write=True) as db:                    # 发布者可以直接交，这里换成别人发布的
            db.execute('UPDATE tasks SET owner_id=3 WHERE id=?', (task,))
        for uid, body, people in ((2, '成果', []),):
            with self.assertRaises(InvalidAction):
                stages.deliver(self.path, task, uid, body, people)
        act(self.path, task, 2, 'join')
        for uid, body, people in ((1, '成果', []), (2, '  ', []), (2, '长' * 10001, []), (2, '成果', [4])):
            with self.assertRaises(InvalidAction):
                stages.deliver(self.path, task, uid, body, people)
        with self.assertRaises(InvalidAction):
            act(self.path, task, 2, 'submit', '成果', people=[4])
        self.assertEqual(self.row(task)['status'], 'active')
        act(self.path, task, 2, 'submit', '成果')
        with self.assertRaises(InvalidAction):                        # 交去验收以后先等结果
            stages.deliver(self.path, task, 2, '又一段')

    def test_five_pieces_of_one_kind_make_a_medal(self):
        first, second, other = self.task(2), self.task(2), self.task(2, importance='major')
        for task in (first, first, second, other, first):             # 同一种的碎片不分任务，别的种类另外攒
            stages.deliver(self.path, task, 2, '一段')
        self.assertEqual((self.have(2), self.have(2, 'major-normal'), self.xp(2)), (4, 1, 4 * 6 + 16))   # 每一块当场就有经验
        stages.deliver(self.path, second, 2, '第五段')
        self.assertEqual((self.medals(first, 2), self.medals(second, 2), self.have(2)), ([], [1], 0))
        self.assertEqual(self.xp(2), 5 * 6 + 16)                      # 五块正好等于一枚，拼起来不多给
        with connect(self.path) as db:
            got = stages.receipt(db, second, 2)
            self.assertEqual((got['medal'], got['key'], got['left']), (True, 'standard-normal', 5))
            self.assertEqual(progress.person_progress(db, 2)['counts']['standard-normal'], 1)
            self.assertEqual(titles.counts(db, 2)['together'], 0)
        client = self.clients[1]
        client.get('/honors')
        with client.session_transaction() as session:
            csrf = session['csrf']
        result = client.post('/honors/reveal', data={'csrf': csrf}).json
        self.assertEqual([(a['stage'], a['n'], a['xp'], a['praise']) for a in result['awards']], [(1, 1, 0, None)])
        self.assertEqual(result['before']['xp'], result['after']['xp'])
        self.assertEqual(client.post('/honors/reveal', data={'csrf': csrf}).json['awards'], [])
        # 整个任务做完，那一枚照常发；提交那次也得一块碎片
        act(self.path, second, 2, 'submit', '全部做完')
        act(self.path, second, 1, 'accept', '很稳')
        self.assertEqual((self.medals(second, 2), self.xp(2), self.have(2)), ([0, 1], 46 + 6 + 30, 1))
        result = client.post('/honors/reveal', data={'csrf': csrf}).json
        self.assertEqual([(a['stage'], a['xp'], a['praise']) for a in result['awards']], [(0, 30, '很稳')])
        page = client.get('/honors').text
        self.assertIn('5 份小贡献拼成', page)
        self.assertIn('碎片 1 / 5', page)

    def test_a_task_can_give_more_than_one_pieced_medal(self):
        task = self.task(2)
        for _ in range(11):
            stages.deliver(self.path, task, 2, '一段')
        self.assertEqual((self.medals(task, 2), self.have(2)), ([1, 2], 1))

    def test_pieces_from_a_teammate_light_the_dot_until_seen(self):
        task = self.task(2, 3)
        stages.deliver(self.path, task, 2, '一段', [3])                # 自己在网页交的当场看到；被带上的人还没看到
        stages.deliver(self.path, task, 2, 'AI 交的', via='cli')
        with connect(self.path) as db:
            self.assertEqual([stages.unseen(db, uid) for uid in (2, 3)], [1, 1])
            self.assertEqual(stages.all_pieces(db, 3)['standard-normal'], dict(have=1, fresh=1))
        bob = self.clients[2]
        self.assertIn('shard-new', bob.get('/honors').text)
        with bob.session_transaction() as session:
            csrf = session['csrf']
        bob.post('/honors/reveal', data={'csrf': csrf})
        page = bob.get('/honors').text
        self.assertNotIn('shard-new', page)
        self.assertIn('碎片 1 / 5', page)

    def test_shares_are_not_capped_and_stay_reachable_after_their_deadline(self):
        big = create_task(self.path, 1, {**self.data, 'kind': 'team'})
        act(self.path, big, 2, 'join')
        for n in range(35):
            last = teams.split(self.path, big, 1, dict(title=f'分工 {n}', tag='代码', kind='light-normal'))
        with connect(self.path, write=True) as db:
            db.execute("UPDATE tasks SET deadline='2020-01-01T00:00:00+00:00' WHERE id=?", (last,))
        self.assertIn('我来做', self.clients[2].get(f'/tasks/{last}').text)
        act(self.path, last, 3, 'join')                               # 大任务还在做，过了截止的分工照样能接
        with connect(self.path) as db:
            self.assertIn(last, [row['id'] for row in discover.my_tasks(db, 3)['yours']])
        with connect(self.path, write=True) as db:
            db.execute("UPDATE tasks SET status='done' WHERE id=?", (big,))
        with self.assertRaises(InvalidAction):
            act(self.path, last, 4, 'join')

    def test_work_handed_in_still_waits_for_the_checker_after_the_deadline(self):
        task = self.task(2)
        act(self.path, task, 2, 'submit', '做完了')
        with connect(self.path, write=True) as db:
            db.execute("UPDATE tasks SET deadline='2020-01-01T00:00:00+00:00' WHERE id=?", (task,))
        with connect(self.path) as db:
            self.assertEqual([row['id'] for row in discover.my_tasks(db, 1)['yours']], [task])

    def test_a_task_only_its_publisher_works_on_is_finished_directly(self):
        task = self.task(join_self='1')
        self.assertEqual(act(self.path, task, 1, 'submit', '做完了'), 'done')
        self.assertEqual(self.row(task)['status'], 'done')
        self.assertEqual((self.medals(task, 1), self.xp(1), self.have(1)), ([0], 36, 1))
        big = self.task(2, kind='team')
        share = teams.split(self.path, big, 2, dict(title='一份', tag='代码', kind='light-normal'))
        act(self.path, share, 2, 'join')
        self.assertEqual(act(self.path, share, 2, 'submit', '好了'), 'review')   # 大任务的发布者还能验收它
        with self.assertRaises(InvalidAction):
            act(self.path, share, 2, 'accept')
        act(self.path, share, 1, 'accept')
        # 大任务的发布者接了别人拆的分工，也不能自己验收自己
        other = teams.split(self.path, big, 2, dict(title='另一份', tag='代码', kind='light-normal'))
        act(self.path, other, 1, 'join')
        act(self.path, other, 1, 'submit', '好了')
        with self.assertRaises(InvalidAction):
            act(self.path, other, 1, 'accept')
        act(self.path, other, 2, 'accept')

    def test_a_long_big_task_is_settled_phase_by_phase(self):
        big = self.task(2, 3, kind='team', importance='major', project='校赛')
        old = self.row(big)['deadline']
        with self.assertRaises(InvalidAction):                        # 还什么都没做出来
            stages.settle(self.path, big, 1, '', soon(9))
        done, open_, late = (teams.split(self.path, big, 1, dict(title=title, tag='代码', kind='light-normal')) for title in ('一', '二', '三'))
        fixed = teams.split(self.path, big, 1, dict(title='四', tag='代码', kind='light-normal', deadline=soon(1)))
        act(self.path, done, 2, 'join')
        act(self.path, done, 2, 'submit', '好了')
        act(self.path, done, 1, 'accept')
        act(self.path, late, 3, 'join')
        for uid in (2, 4):
            with self.assertRaises(InvalidAction):
                stages.settle(self.path, big, uid, '', soon(9))
        with self.assertRaises(InvalidAction):
            stages.settle(self.path, big, 1, '', 'bad')
        self.assertEqual(self.row(big)['status'], 'active')
        follow = stages.settle(self.path, big, 1, '第一期很顺', soon(9))
        self.assertEqual((self.row(big)['status'], self.medals(big, 2), self.medals(big, 3)), ('done', [0], [0]))
        new = self.row(follow)
        self.assertEqual((new['title'], new['status'], new['kind'], new['project'], new['importance']),
                         ('推进基线（第 2 期）', 'active', 'team', '校赛', 'major'))
        self.assertEqual([self.row(x)['parent_id'] for x in (done, open_, late, fixed)], [big, follow, follow, follow])
        self.assertEqual(self.row(open_)['deadline'], new['deadline'])
        self.assertNotIn(self.row(fixed)['deadline'], (old, new['deadline']))   # 单独定过截止的不动
        with connect(self.path) as db:
            self.assertEqual([p['id'] for p in teams.members_by_task(db, [follow])[follow]], [2, 3])
        act(self.path, late, 3, 'submit', '接着做完了')
        act(self.path, late, 1, 'accept')
        third = stages.settle(self.path, follow, 1, '', soon(20))
        self.assertEqual(self.row(third)['title'], '推进基线（第 3 期）')

    def test_pages_keep_results_and_talk_apart(self):
        owner, ann, bob, _ = self.clients
        task = self.task(2, 3)
        page = self.post(ann, f'/tasks/{task}/deliver', {'body': '第一段 **完成**', 'people': '3'}).text
        self.assertIn('data-confirmed-action="deliver"', page)
        self.assertIn('得到一块「线」碎片', page)
        self.assertIn('+6 经验，1 / 5，再推进 4 次拼成一枚', page)
        self.assertIn('<strong>完成</strong>', page)
        page = self.post(bob, f'/tasks/{task}/comment', {'body': '这里怎么配环境'}).text
        talk = page[page.index('id="talk"'):page.index('id="full"')]
        results = page[page.index('id="results"'):page.index('id="talk"')]
        self.assertIn('这里怎么配环境', talk)
        self.assertNotIn('第一段', talk)
        self.assertIn('第一段', results)
        self.assertNotIn('这里怎么配环境', results)
        page = self.post(ann, f'/tasks/{task}/deliver', {'body': '全做完了', 'whole': '1'}).text
        self.assertIn('data-confirmed-action="submit"', page)
        self.assertEqual(self.row(task)['status'], 'review')
        own = self.task(join_self='1')
        page = self.post(owner, f'/tasks/{own}/deliver', {'body': '自己做完', 'whole': '1'}).text
        self.assertIn('data-confirmed-action="finish"', page)
        self.assertEqual(self.app.test_client().post(f'/tasks/{task}/deliver').status_code, 400)

    def test_phase_page_and_recap(self):
        owner, ann, *_ = self.clients
        big = self.task(2, kind='team')
        self.assertIn('有一件就能收', owner.get(f'/tasks/{big}').text)
        stages.deliver(self.path, big, 2, '一段')
        self.assertIn('收这一期', owner.get(f'/tasks/{big}').text)
        self.assertNotIn('收这一期', ann.get(f'/tasks/{big}').text)
        self.assertIn('份贡献', ann.get('/recap').text)               # 还没有做完的任务，绘卷也有内容
        page = self.post(owner, f'/tasks/{big}/phase', {'deadline': '2099-01-01T10:00', 'credit_form': '1', 'credit': '2'}).text
        self.assertIn('推进基线（第 2 期）', page)

    def test_editing_keeps_the_old_text(self):
        owner, ann, *_ = self.clients
        task = self.task(2)
        with self.assertRaises(InvalidAction):
            edit_task(self.path, task, 2, {'title': '抢改'})
        with self.assertRaises(InvalidAction):
            edit_task(self.path, task, 1, {'title': ' '})
        self.assertEqual(edit_task(self.path, task, 1, {'title': '推进基线'}), [])
        self.assertIn('改任务', owner.get(f'/tasks/{task}/edit').text)
        self.assertNotIn('class="editor', self.clients[1].get(f'/tasks/{task}/edit', follow_redirects=True).text)
        page = self.post(owner, f'/tasks/{task}/edit', {'title': '推进四个基线', 'description': '多加一个', 'requirements': '代码和指标',
                                                        'project': '', 'tags': '代码', 'new_tags': '评测', 'importance': 'major'}).text
        self.assertIn('改好了', page)
        row = self.row(task)
        self.assertEqual((row['title'], row['description'], row['importance']), ('推进四个基线', '多加一个', 'standard'))
        with connect(self.path) as db:
            self.assertEqual({r[0] for r in db.execute('SELECT tag FROM task_tags WHERE task_id=?', (task,))}, {'代码', '评测'})
            body = db.execute("SELECT body FROM events WHERE task_id=? AND kind='edit'", (task,)).fetchone()[0]
        self.assertIn('把三个基线跑通', body)
        act(self.path, task, 2, 'submit', '好')
        act(self.path, task, 1, 'accept')
        with self.assertRaises(InvalidAction):
            edit_task(self.path, task, 1, {'title': '晚了'})

    def test_deleting_for_good_clears_the_text_and_keeps_the_reward(self):
        task = self.task(2)
        stages.deliver(self.path, task, 2, '一段')
        unused = self.task()
        archive.soft_delete(self.path, task, 1)
        self.assertEqual((self.have(2), self.xp(2)), (1, 6))          # 删任务不动别人得到的
        archive.restore(self.path, task, 1)
        for task_id in (task, unused):
            archive.soft_delete(self.path, task_id, 1)
            archive.purge_one(self.path, task_id, 1)
        self.assertEqual((self.have(2), self.xp(2)), (1, 6))
        with connect(self.path) as db:
            self.assertEqual([row[0] for row in db.execute('SELECT body FROM deliveries')], [''])   # 正文清掉，只留这一笔
            self.assertFalse(db.execute('SELECT 1 FROM tasks WHERE id=?', (unused,)).fetchone())    # 没人得过奖励的彻底删
            self.assertFalse(db.execute('PRAGMA foreign_key_check').fetchall())

    def test_stage_medals_open_play_but_not_finished_counts(self):
        big = self.task(2, kind='team', importance='major')
        for _ in range(5):
            stages.deliver(self.path, big, 2, '一段')
        with connect(self.path) as db:
            self.assertEqual(unlocks.standing(db, 2)[0], {'major-normal': 1})
            self.assertEqual(unlocks.team_count(db, 2), 0)
            self.assertEqual(titles.counts(db, 2)['hardcore'], 0)
            self.assertEqual(teams.together(db, 2), [])


class MigrationTest(unittest.TestCase):
    def test_old_medals_and_submissions_are_kept(self):
        with tempfile.TemporaryDirectory() as temp:
            path = str(Path(temp) / 'old.sqlite3')
            initialize(path)
            with sqlite3.connect(path) as db:
                db.executescript('''
                    DROP TABLE delivery_people; DROP TABLE deliveries; DROP TABLE honors;
                    CREATE TABLE honors (task_id INTEGER NOT NULL REFERENCES tasks(id), user_id INTEGER NOT NULL REFERENCES users(id),
                        medal_key TEXT NOT NULL, awarded_at TEXT NOT NULL, seen_at TEXT, bonus INTEGER NOT NULL DEFAULT 0,
                        PRIMARY KEY(task_id,user_id));
                    INSERT INTO users (id,name,password) VALUES (1,'owner','!'),(2,'ann','!');
                    INSERT INTO tasks (id,title,description,category,importance,urgency,deadline,requirements,owner_id,status,created_at)
                        VALUES (1,'旧任务','说明','代码','standard','normal','2026-10-01T00:00:00+00:00','要求',1,'done','2026-09-01T00:00:00+00:00');
                    INSERT INTO task_members VALUES (1,2,'2026-09-02T00:00:00+00:00');
                    INSERT INTO events (task_id,user_id,kind,body,created_at) VALUES (1,2,'submit','旧成果','2026-09-03T00:00:00+00:00'),
                        (1,1,'accept','很好','2026-09-04T00:00:00+00:00');
                    INSERT INTO honors VALUES (1,2,'standard-normal','2026-09-04T00:00:00+00:00','2026-09-05T00:00:00+00:00',6);''')
            for _ in range(2):                                        # 重复启动也一样
                initialize(path)
                with connect(path) as db:
                    self.assertEqual([tuple(r) for r in db.execute('SELECT task_id,user_id,medal_key,seen_at,bonus,stage FROM honors')],
                                     [(1, 2, 'standard-normal', '2026-09-05T00:00:00+00:00', 6, 0)])
                    self.assertEqual([(d['body'], d['final'], d['people']) for d in stages.listing(db, 1)], [('旧成果', 1, [dict(id=2, name='ann')])])
                    self.assertEqual([progress.person_progress(db, uid)['xp'] for uid in (1, 2)], [6, 42])   # 旧的提交和验收也补上一份
                    self.assertEqual(stages.pieces(db, 2, 'standard-normal')['have'], 1)
            with connect(path, write=True) as db:                     # 退回上一版时，旧的写法还能用
                db.execute("INSERT INTO honors (task_id,user_id,medal_key,awarded_at,bonus) VALUES (1,1,'standard-normal','2026-09-04',0)")


class RichTextTest(unittest.TestCase):
    def html(self, text):
        return str(richtext.render(text))

    def test_common_markdown(self):
        html = self.html('## 结论\n**跑通了** `run.py`\n\n- 第一条\n  - 里面\n- 第二条\n\n1. 甲\n2. 乙\n\n> 引用\n\n---\n| 模型 | 分数 |\n|---|---|\n| A | 0.9 |')
        for part in ('<h4>结论</h4>', '<strong>跑通了</strong>', '<code>run.py</code>', '<li>第一条<ul><li>里面</li></ul></li>',
                     '<ol><li>甲</li><li>乙</li></ol>', '<blockquote>引用</blockquote>', '<hr>', '<th>模型</th>', '<td>0.9</td>'):
            self.assertIn(part, html)

    def test_nothing_unsafe_gets_through(self):
        html = self.html('<script>alert(1)</script>\n[点我](javascript:alert(1)) [好](https://a.test/x?a=1&b="2")\n'
                         '# <img src=x onerror=1>\n| <b>a</b> | b |\n|---|---|\n| <i>c</i> | d |\n```\n</code><script>\n```')
        for bad in ('<script', '<img', '<b>', '<i>', 'href="javascript', '</code><'):
            self.assertNotIn(bad, html.replace('</code></pre>', ''))
        self.assertNotIn('"2"', html)

    def test_plain_text_stays_as_written(self):
        self.assertEqual(self.html('a < b\n3 * 4 * 5 和 x_y_z'), '<p>a &lt; b\n3 * 4 * 5 和 x_y_z</p>')
        self.assertEqual(self.html(''), '')
        self.assertEqual(richtext.plain('## 目标\n- **跑通** `a.py`').split(), ['目标', '跑通', 'a.py'])
        self.assertFalse(richtext.is_long('短的'))
        self.assertTrue(richtext.is_long('行\n' * 12))

    def test_task_numbers_link_only_when_they_exist(self):
        with tempfile.TemporaryDirectory() as temp:
            path = str(Path(temp) / 'a.sqlite3')
            app = create_app({'TESTING': True, 'DATABASE': path, 'SECRET_KEY': 'x'})
            with connect(path, write=True) as db:
                db.execute("INSERT INTO users (name,password) VALUES ('a','!')")
            create_task(path, 1, dict(title='第一个', description='d', requirements='r', tags='代码', importance='light',
                                      urgency='normal', deadline=soon()))
            with app.test_request_context('/'):
                html = self.html('接着 #1 做，不是 PR #1，也没有 #99，颜色 #123456')
            self.assertEqual(html.count('class="tref"'), 1)
            self.assertIn('href="/tasks/1"', html)


if __name__ == '__main__':
    unittest.main()
