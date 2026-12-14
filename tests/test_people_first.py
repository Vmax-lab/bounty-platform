"""给人看的那一层：一句话、在哪做、首页三件事、讨论和工作记录分开、一次拆几份、一次收几个。"""
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from app import create_app
from bounty import archive, art, discover, home, stages, teams
from bounty.db import connect, initialize
from bounty.richtext import points
from bounty.service import InvalidAction, act, create_task, crumb, edit_task, plain_title, set_interests, short_title


def soon(days):
    return (datetime.now(timezone.utc) + timedelta(days=days)).isoformat()


class PeopleFirstTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = str(Path(self.temp.name) / 'test.sqlite3')
        self.app = create_app({'TESTING': True, 'DATABASE': self.path, 'SECRET_KEY': 'test'})
        self.clients = []
        for name in ('owner', 'ann', 'bob'):
            client = self.app.test_client()
            self.post(client, '/auth/register', {'name': name, 'password': 'test-password'})
            self.clients.append(client)
        self.data = dict(title='推进基线', requirements='能跑', tags='代码', importance='standard', urgency='normal', deadline=soon(9))

    def tearDown(self):
        self.temp.cleanup()

    def post(self, client, path, data):
        client.get('/auth/login')
        with client.session_transaction() as session:
            csrf = session['csrf']
        return client.post(path, data={**data, 'csrf': csrf}, follow_redirects=True)

    def task(self, *members, **more):
        return create_task(self.path, 1, {**self.data, 'members': [str(m) for m in members], **more})

    def row(self, task_id):
        with connect(self.path) as db:
            return db.execute('SELECT * FROM tasks WHERE id=?', (task_id,)).fetchone()

    def test_titles_read_short(self):
        self.assertEqual(short_title('【真机】到货实测（含 CAN 与夹爪）'), '到货实测')
        self.assertEqual(short_title('推进基线（第 2 期）'), '推进基线（第 2 期）')
        self.assertEqual(short_title('【只有标签】'), '【只有标签】')
        self.assertEqual(crumb('第二阶段总任务（12 月）：取放与搬运'), '第二阶段总任务')
        self.assertEqual(crumb('展会：布置'), '展会：布置')
        self.assertEqual(plain_title(dict(kind='solo', title='R07 命名核对', brief='给两只手臂起好名字')), '给两只手臂起好名字')
        self.assertEqual(plain_title(dict(kind='team', title='【总】办展会', brief='前后都要稳')), '办展会')

    def test_one_sentence_and_place_are_saved_and_shown(self):
        task = self.task(title='R07 设备固定命名、CAN 开机服务、左右身份核对', brief='  给两只手臂\n起好名字 ', place='onsite')
        self.assertEqual((self.row(task)['brief'], self.row(task)['place'], self.row(task)['description']), ('给两只手臂 起好名字', 'onsite', ''))
        ann = self.clients[1]
        page = ann.get('/').text
        self.assertIn('给两只手臂 起好名字', page)
        self.assertNotIn('R07', page)
        self.assertIn('R07', ann.get(f'/tasks/{task}').text)            # 原来的标题在「完整说明」里
        self.assertIn(f'data-task="{task}"', ann.get('/?place=onsite').text)
        self.assertNotIn(f'data-task="{task}"', ann.get('/?place=desk').text)
        for wrong in (dict(brief='字' * 41), dict(place='moon'), dict(kind='team', brief='字' * 81)):
            with self.assertRaises(InvalidAction):
                self.task(**wrong)
        edit_task(self.path, task, 1, {'brief': '核对左右手', 'place': ''})
        self.assertEqual((self.row(task)['brief'], self.row(task)['place']), ('核对左右手', ''))
        with self.assertRaises(InvalidAction):
            edit_task(self.path, task, 1, {'brief': '字' * 41})

    def test_home_puts_what_is_waiting_for_me_first(self):
        later = self.task(2)
        today = self.task(2)
        back = self.task(2)
        late = self.task(2)
        act(self.path, back, 2, 'submit', '好了')
        act(self.path, back, 1, 'return', '再改改')
        check = create_task(self.path, 2, {**self.data, 'members': ['3']})
        act(self.path, check, 3, 'submit', '好了')
        with connect(self.path, write=True) as db:
            db.execute('UPDATE tasks SET deadline=? WHERE id=?', ((datetime.now(timezone.utc) + timedelta(minutes=1)).isoformat(), today))
        big = self.task(2, kind='team')
        share = teams.split(self.path, big, 2, dict(title='造数据', tag='数据', kind='light-normal'))
        act(self.path, share, 2, 'join')
        with connect(self.path, write=True) as db:
            db.execute("UPDATE tasks SET deadline='2020-01-01T00:00:00+00:00' WHERE id IN (?,?)", (share, late))
        with connect(self.path) as db:
            # 以「一分钟后」所在的那一天为今天，免得半夜跑测试时跨天
            hand = [(t['id'], t['verb']) for t in home.turn(db, 2, timezone.utc)]
        if (datetime.now(timezone.utc) + timedelta(minutes=1)).date() == datetime.now(timezone.utc).date():
            self.assertEqual(hand[0], (today, 'today'))
        self.assertEqual(set(hand[1:3]), {(back, 'redo'), (check, 'check')})
        self.assertEqual(hand[3:], [(later, 'doing'), (share, 'late')])   # 拆了分工的大任务不重复算；过期的小任务在归档里
        page = self.clients[1].get('/mine').text
        self.assertIn('<b class="big num">5</b>', page)                   # 和首页说的是同一个数
        self.assertIn('一起推进的大任务', page)

    def test_needs_lists_only_what_nobody_has_taken(self):
        here = self.task(place='onsite')
        light = self.task(place='desk', importance='light')
        taken = self.task(3)
        off = self.task(title='重复发的')
        act(self.path, off, 1, 'comment', '这条重复了，请勿认领。')
        act(self.path, here, 3, 'comment', '有人说请勿认领也不算')          # 只认发布者说的
        with connect(self.path) as db:
            found = home.needs(db, 2)
            self.assertEqual({t['id'] for t in found['tasks']}, {here, light})
            self.assertEqual((found['total'], found['counts']), (2, dict(onsite=1, desk=1, light=1)))
            self.assertEqual([t['id'] for t in home.needs(db, 2, 'onsite')['tasks']], [here])
            self.assertNotIn(off, [t['id'] for t in discover.open_tasks(db, 2)])
        ann = self.clients[1]
        self.assertNotIn(f'data-task="{here}"', ann.get('/?need=desk').text)
        page = ann.get('/?status=open').text
        self.assertIn(f'data-task="{taken}"', page)                       # 已经有人做、还能一起的，在「找任务」里
        self.assertNotIn('重复发的', page)

    def test_chosen_directions_come_first_and_include_what_others_started(self):
        paper = self.task(tags='论文')
        code = self.task(tags='代码')
        started = self.task(3, tags='代码')
        with connect(self.path) as db:
            before = home.needs(db, 2)
            self.assertEqual({t['id'] for t in before['tasks']}, {paper, code})
            self.assertEqual((before['tags']['代码'], before['tags']['论文']), (2, 1))   # 格子上的数就是选了以后能看到的
            after = home.needs(db, 2, chosen=['代码'])
            self.assertEqual({t['id'] for t in after['tasks'][:2]}, {code, started})
            self.assertEqual(after['tasks'][2]['id'], paper)
        set_interests(self.path, 2, '代码')
        page = self.clients[1].get('/').text
        self.assertIn(f'data-task="{started}"', page)
        self.assertIn('2 件能接', page)
        self.assertIn('value="代码" checked', page)

    def test_the_sea_shows_one_wave_for_each_share(self):
        big = self.task(2, 3, kind='team')
        one, two, three, four = teams.split_many(self.path, big, 1, ['甲', '乙', '丙', '<丁>'], dict(tag='代码', kind='light-normal'))
        for share in (one, two, three):
            act(self.path, share, 2, 'join')
        for share in (one, two):
            act(self.path, share, 2, 'submit', '好了')
        act(self.path, one, 1, 'accept')
        page = self.clients[1].get(f'/tasks/{big}').text
        self.assertIn('4 份分工：做完 1，等验收 1，在做 1，缺人 1', page)
        self.assertIn('--up:0.250', page)                                 # 太阳升了四分之一
        wide = page.split('class="sea wide"')[1].split('class="sea narrow"')[0]
        self.assertEqual([wide.count(f'class="w {status}"') for status in ('done', 'review', 'active', 'open')], [1, 1, 1, 1])
        self.assertIn(f'<a href="/tasks/{four}" tabindex="-1"><title>&lt;丁&gt;</title>', wide)
        home_page = self.clients[1].get('/').text
        self.assertIn('4 份分工：做完 1，等验收 1，在做 1，缺人 1', home_page)

    def test_the_sea_fits_its_box_whatever_the_number_of_shares(self):
        for count in (1, 2, 7, 30, 63, 200):
            pile = art.sea([('active', '', None)] * count, 1180, 150, 72)
            self.assertEqual(pile['rows'].count('class="w active"'), count)
            self.assertLessEqual(pile['w'], 1181)
            self.assertLessEqual(pile['h'], 153)

    def test_posters_follow_the_effort_and_stay_the_same_for_a_task(self):
        self.assertEqual(art.poster('major', 7), art.poster('major', 7))
        self.assertNotEqual(art.poster('light', 7), art.poster('major', 7))
        task = self.task()
        page = self.clients[1].get('/').text
        self.assertIn(str(art.poster('standard', task)), page)
        self.assertIn(str(art.poster('standard', task)), self.clients[1].get(f'/tasks/{task}').text)

    def test_state_line_says_what_a_big_task_is_waiting_for(self):
        big = self.task(2, 3, kind='team')
        one, two, three = teams.split_many(self.path, big, 1, ['甲', '乙', '丙'], dict(tag='代码', kind='light-normal'))
        act(self.path, one, 2, 'join')
        act(self.path, two, 3, 'join')
        act(self.path, two, 3, 'submit', '好了')
        with connect(self.path) as db:
            item = next(item for item in home.moving(db, 2) if item['id'] == big)
        self.assertEqual(item['state'], '1 份等验收 · 1 份缺人')
        self.assertEqual([share['status'] for share in item['shares']], ['review', 'active', 'open'])
        self.assertIn(item['state'], self.clients[1].get('/').text)

    def test_split_several_at_once_or_none(self):
        big = self.task(2, kind='team')
        page = self.post(self.clients[1], f'/tasks/{big}/split', {'title': '量柜位\r\n\r\n 挑扫描仪 ', 'tag': '代码',
                                                                  'kind': 'light-normal', 'place': 'onsite', 'deadline': ''})
        self.assertEqual(page.status_code, 200)
        with connect(self.path) as db:
            rows = db.execute('SELECT title,place,owner_id FROM tasks WHERE parent_id=? ORDER BY id', (big,)).fetchall()
            self.assertEqual([tuple(r) for r in rows], [('量柜位', 'onsite', 2), ('挑扫描仪', 'onsite', 2)])
        wrong = {'title': '好的\n' + '长' * 121, 'tag': '代码', 'kind': 'light-normal', 'deadline': ''}
        page = self.post(self.clients[1], f'/tasks/{big}/split', wrong).text
        self.assertIn('不超过 120 字', page)
        self.assertIn('长' * 121, page)                                   # 写好的字还在，不用重打
        with connect(self.path) as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM tasks WHERE parent_id=?', (big,)).fetchone()[0], 2)

    def test_talk_and_work_records_are_apart(self):
        task = self.task(2)
        self.post(self.clients[1], f'/tasks/{task}/comment', {'body': '夹爪用哪一款' + '？' * 250})
        act(self.path, task, 2, 'comment', '第 3 轮回归全部通过', via='cli')
        with connect(self.path, write=True) as db:                        # 以前的讨论没记是谁写的：看长短
            for body in ('旧的短讨论', '旧的长记录' * 60):
                db.execute("INSERT INTO events (task_id,user_id,kind,body,created_at,via) VALUES (?,2,'comment',?,?,'')",
                           (task, body, '2026-11-01T00:00:00+00:00'))
        with connect(self.path) as db:
            events = db.execute('SELECT e.*,u.name FROM events e JOIN users u ON u.id=e.user_id WHERE task_id=? ORDER BY e.id', (task,)).fetchall()
            board = stages.board(db, self.row(task), events, 2)
            self.assertEqual([c['body'][:5] for c in board['comments']], ['旧的短讨论', '夹爪用哪一'])
            self.assertEqual(board['records'], 2)
            latest = next(t for t in discover.my_tasks(db, 2)['yours'] if t['id'] == task)
        self.assertEqual(latest['last_body'], '旧的短讨论')                 # 「我的」里显示大家说的，不显示工作记录
        page = self.clients[1].get(f'/tasks/{task}').text
        talk = page[page.index('id="talk"'):page.index('id="full"')]
        self.assertIn('旧的短讨论', talk)
        self.assertNotIn('第 3 轮回归', talk)
        self.assertIn('第 3 轮回归', page[page.index('id="log"'):])

    def test_clear_several_of_my_own_tasks(self):
        mine = [self.task(title=f'重复的 {n}') for n in range(3)]
        theirs = create_task(self.path, 2, self.data)
        with self.assertRaises(InvalidAction):
            archive.soft_delete_many(self.path, [mine[0], theirs], 1)     # 有一个不是自己的，就都不动
        self.assertIsNone(self.row(mine[0])['deleted_at'])
        owner = self.clients[0]
        self.assertIn('先勾上', self.post(owner, '/tasks/delete-many', {}).text)
        page = self.post(owner, '/tasks/delete-many', {'ids': [str(i) for i in mine[:2]]}).text
        self.assertIn('2 个任务移入了回收站', page)
        self.assertEqual([self.row(i)['deleted_at'] is None for i in (*mine, theirs)], [False, False, True, True])
        self.assertIn('重复的 0', owner.get('/tasks/trash').text)
        self.assertEqual(self.app.test_client().post('/tasks/delete-many').status_code, 400)

    def test_points_pick_a_few_short_lines(self):
        self.assertEqual(points('1. 量托盘\n2. 量柜位\n3. 拍照\n4. 写下来'), (['量托盘', '量柜位', '拍照'], True))
        self.assertEqual(points('能跑。附脚本。'), (['能跑', '附脚本'], False))
        short, more = points('交付：\n' + '长' * 80)
        self.assertTrue(more and len(short[0]) < 60)

    def test_old_database_gains_the_columns_once(self):
        task = self.task(2)
        act(self.path, task, 2, 'comment', '以前说的话')
        with connect(self.path, write=True) as db:
            for table, column in (('tasks', 'brief'), ('tasks', 'place'), ('events', 'via')):
                db.execute(f'ALTER TABLE {table} DROP COLUMN {column}')
            before = [tuple(r) for r in db.execute('SELECT id,title,status,owner_id FROM tasks')], \
                     [tuple(r) for r in db.execute('SELECT id,kind,body FROM events')]
        initialize(self.path)
        initialize(self.path)
        with connect(self.path) as db:
            after = [tuple(r) for r in db.execute('SELECT id,title,status,owner_id FROM tasks')], \
                    [tuple(r) for r in db.execute('SELECT id,kind,body FROM events')]
            self.assertEqual(before, after)
            self.assertEqual({r[0] for r in db.execute('SELECT via FROM events')}, {''})
        self.assertEqual((self.row(task)['brief'], self.row(task)['place']), ('', ''))
        self.assertIn('以前说的话', self.clients[1].get(f'/tasks/{task}').text)


if __name__ == '__main__':
    unittest.main()
