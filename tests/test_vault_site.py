"""团队的库，网站这一边：谁能看、分到哪个房间、生成的页、给机器的接口、谁能看问答、升级。"""
import base64
import contextlib
import gzip
import io
import json
import random
import re
import sqlite3
import sys
from pathlib import Path
from unittest.mock import patch

import manage
from bounty import archive, librarian, library, notes, private, talk, teams, vault
from bounty.db import connect, initialize
from bounty.service import InvalidAction, act, edit_task
from tests import test_attachments
from tests.test_stages import Fixture, soon

CANARY = '夜航灯塔七七四'


class Site(Fixture):
    """1 阿青 是主负责人，2 小满 写东西，3 老周 是旁人，4 也是旁人。"""
    def setUp(self):
        super().setUp()
        with connect(self.path, write=True) as db:
            db.executemany('UPDATE users SET name=? WHERE id=?', [('阿青', 1), ('小满', 2), ('老周', 3)])
        library.set_leads(self.path, None, [1])

    def put(self, body='托盘 42 厘米。', title='尺寸', project='仓库盘点', uid=2, **extra):
        return library.save(self.path, uid, body, title, project, **extra)

    def entries(self):
        with connect(self.path) as db:
            return {(kind, number): (room, path, ver) for kind, number, room, path, ver in vault.entries(db)}

    def rooms(self, uid):
        with connect(self.path) as db:
            return vault.rooms(db, uid)

    def page(self, *ref):
        with connect(self.path) as db:
            return next(vault.pages(db, [ref]), None)

    def mine(self, uid):
        with connect(self.path) as db:
            return {row['id'] for row in library.outline(db, uid)}

    def answered(self, uid, *refs, after=None, text='答案'):
        ask_id = librarian.ask(self.path, uid, '托盘多大', after=after)
        self.assertEqual(librarian.next_ask(self.path)['id'], ask_id)
        librarian.step(self.path, ask_id, [dict(say='搜「托盘」', refs=[list(ref) for ref in refs])])
        return ask_id, librarian.answer(self.path, ask_id, text)

    def asked(self, uid):
        with connect(self.path) as db:
            return [row['id'] for row in librarian.recent(db, uid)]


class RoomTest(Site):
    def expected(self, db, uid):
        """不经过 vault，直接照各处现有的规则算这个人看得到哪些。"""
        hidden = private.hidden(db, uid)
        found = {('doc', row[0]) for row in db.execute(f'SELECT id FROM ({library.select(db, uid)}) WHERE shelved_at IS NULL')}
        found |= {('task', row[0]) for row in db.execute('''SELECT t.id FROM tasks t JOIN tasks r ON r.id=COALESCE(t.parent_id,t.id)
            WHERE t.deleted_at IS NULL AND r.deleted_at IS NULL''') if row[0] not in hidden}
        found |= {('note', row[0]) for row in db.execute('SELECT id,task_id FROM notes WHERE private=0') if row[1] not in hidden}
        found |= {('file', row[0]) for row in db.execute('''SELECT a.id,a.task_id FROM attachments a JOIN tasks t ON t.id=a.task_id JOIN tasks r ON r.id=COALESCE(t.parent_id,t.id)
            WHERE a.sent_at IS NOT NULL AND t.deleted_at IS NULL AND r.deleted_at IS NULL''') if row[1] not in hidden}
        return found | {('talk', row[0]) for row in db.execute(f'SELECT t.id FROM topics t WHERE {talk.opened(db, uid)}', dict(me=uid))}

    def compare(self, seed):
        with connect(self.path) as db:
            rows = vault.entries(db)
            self.assertEqual(len({(room, path.casefold()) for _, _, room, path, _ in rows}), len(rows))
            for uid in (1, 2, 3, 4, None):
                rooms = vault.rooms(db, uid)
                inside = {(kind, number) for kind, number, room, _, _ in rows if room in rooms}
                self.assertEqual(inside, self.expected(db, uid), (seed, uid))
                every = {(kind, number) for kind, number, *_ in rows}
                self.assertEqual(vault.seen(db, uid, every), inside, (seed, uid))      # 一份一份问，和按房间给的一样
                if uid:
                    self.assertEqual({number for kind, number in inside if kind == 'doc'}, {row['id'] for row in library.outline(db, uid)})

    def test_rooms_match_what_each_person_can_see(self):
        """随便建、随便改一通，每改几下就逐人对照一遍。"""
        for seed in range(6):
            dice = random.Random(seed)
            library.set_leads(self.path, None, dice.sample((1, 2, 3, 4), dice.randint(1, 3)))
            tasks, docs = [], []
            for n in range(30):
                who, some = dice.randint(1, 4), dice.sample((1, 2, 3, 4), dice.randint(0, 3))
                move = dice.choice(('task', 'task', 'share', 'doc', 'doc', 'doc', 'context', 'note', 'talk', 'join', 'private', 'trash', 'audience', 'leads', 'shelve', 'filed', 'purge'))
                task = dice.choice(tasks) if tasks else None
                with contextlib.suppress(InvalidAction):
                    if move == 'task':
                        secret = dice.random() < .6
                        tasks.append(self.task(title=f'任务 {seed}-{n}', kind=dice.choice(('team', 'solo')), private=secret, viewers=some if secret else [], project='巡检小车'))
                    elif move == 'share' and task:
                        tasks.append(teams.split(self.path, task, 1, dict(title=f'分工 {seed}-{n}', tag='代码', kind='light-normal')))
                    elif move == 'doc':
                        closed = dice.random() < .7
                        docs.append(self.put(title=f'资料 {seed}-{n}', uid=who, closed=closed, people=some if closed else []))
                    elif move == 'context' and task:
                        library.save(self.path, 1, '背景', task_id=task)
                    elif move == 'note':
                        notes.write(self.path, who, f'记录 {n}', task_id=task, private=dice.random() < .2)
                    elif move == 'talk':
                        talk.start(self.path, 1, f'话题 {n}', '说说', task)
                    elif move == 'join' and task:
                        act(self.path, task, who, 'join')
                    elif move == 'private' and task:
                        secret = dice.random() < .5
                        edit_task(self.path, task, 1, dict(private=secret, viewers=some if secret else []))
                    elif move in ('trash', 'purge') and task:
                        archive.soft_delete(self.path, task, 1)
                        if move == 'purge':
                            archive.purge_one(self.path, task, 1)
                    elif move == 'audience' and docs:
                        library.share(self.path, 1, [dice.choice(docs)], True, some)
                    elif move == 'leads':
                        library.set_leads(self.path, None, some or [1])
                    elif move == 'shelve' and docs:
                        library.shelve(self.path, 1, dice.choice(docs))
                    elif move == 'filed' and task:                                     # 从附件整理出来的
                        with connect(self.path, write=True) as db:
                            made = library.add(db, 1, '巡检小车', '现场', f'附件 {seed}-{n}', '摘要')
                            db.execute("INSERT INTO attachments (user_id,task_id,name,size,sent_at,doc_id,created_at) VALUES (1,?,'图纸.pdf',9,'2026',?,'2026')", (task, made))
                if n % 5 == 4:
                    self.compare((seed, n))

    def test_rooms_are_named_after_who_is_inside(self):
        everyone, leads, named = self.put(title='公开'), self.put(title='只给主负责人', uid=1, closed=True), self.put(title='点名', closed=True, people=[4])
        task = self.task(title='搬家', private=True)
        room = lambda *ref: self.entries()[ref][0]
        self.assertEqual([room('doc', everyone), room('doc', leads), room('doc', named), room('task', task)], ['全员', '主负责人', '点名/1-2-4', '主负责人'])
        self.assertEqual([self.rooms(uid) for uid in (1, 2, 3)], [['全员', '主负责人', '点名/1-2-4'], ['全员', '点名/1-2-4'], ['全员']])
        library.set_leads(self.path, None, [1, 3])                                      # 名单一变，房间跟着变
        self.assertEqual([room('doc', leads), room('doc', named), room('task', task)], ['主负责人', '点名/1-2-3-4', '点名/1'])
        self.assertEqual(self.rooms(3), ['全员', '主负责人', '点名/1-2-3-4'])
        self.assertLess(len(vault._room(set(range(1000, 1200)), set()).encode()), 250)
        with connect(self.path) as db:
            self.assertEqual(vault.entries(db), vault.entries(db))

    def test_paths_are_safe_and_do_not_collide(self):
        for number, (title, folder) in enumerate((('../../etc/passwd', '..\\..\\外面/.git'), ('尺寸', 'A'), ('尺寸', 'a'), ('a:b', ''), ('a?b', ''), ('.目录.json', ''), ('CON\u202e\n.', '  '),
                                                  ('长' * 120, '深' * 190), ('x', '甲.md'), ('甲', ''), ('...', '...'))):
            self.put(title=title, folder=folder, project='任务' if number == 3 else '仓库盘点')
        self.put(title='没归项目', project='a/b')
        paths = [path for _, path, _ in self.entries().values()]
        self.assertEqual(len({path.casefold() for path in paths}), 12)
        for path in paths:
            self.assertNotRegex(path, r'[\\:*?"<>|\x00-\x1f\u202e]|\A/')
            for part in path.split('/'):
                self.assertFalse(part.startswith('.') or not part.strip() or len(part.encode()) > 230, path)
        self.assertEqual(sum('（资料 ' in path for path in paths), 1)                    # 只差大小写的也算撞名
        self.assertTrue(any(path.startswith('任务（项目）/') for path in paths))
        folders, files = {path.rsplit('/', 1)[0].casefold() for path in paths}, {path.casefold() for path in paths}
        self.assertFalse(folders & files)


class PageTest(Site):
    def test_generated_pages_read_well_and_link(self):
        team = self.task(title='盘点改造', kind='team', project='仓库盘点', brief='换一批托盘')
        share = teams.split(self.path, team, 1, dict(title='量尺寸', tag='代码', kind='light-normal'))
        act(self.path, team, 2, 'join')
        act(self.path, team, 2, 'comment', '供应商周五送样')
        library.save(self.path, 2, '先看尺寸', task_id=team)
        note, _ = notes.write(self.path, 2, '托盘比图纸厚', kind='problem', task_id=team)
        topic, _ = talk.start(self.path, 3, '夹爪选哪个', '我倾向两指', team)
        talk.reply(self.path, topic, 2, '同意')
        page = self.page('task', team)['text']
        for words in ('---\nstatus: 在做\nowner: 阿青\nmembers: [小满]\n', 'project: 仓库盘点', '# 盘点改造\n\n换一批托盘', '## 说明\n\n把三个基线跑通', f'- [[{share} 量尺寸]]（还没人做）',
                      '小满：供应商周五送样', f'[[{team} 盘点改造 上下文]]', f' {note}]] 托盘比图纸厚', f'[[{topic} 夹爪选哪个]]'):
            self.assertIn(words, page)
        stems = {Path(path).stem for _, path, _ in self.entries().values()}
        for name in ('task', 'note', 'talk'):                                          # 页里的双链都有对应的文件
            text = self.page(name, dict(task=team, note=note, talk=topic)[name])['text']
            links = set(re.findall(r'\[\[([^\]]+)\]\]', text))
            self.assertTrue(links and links <= stems, (links, stems))
        self.assertIn('大任务：[[', self.page('task', share)['text'])
        self.assertRegex(self.page('talk', topic)['text'], r'老周（\d{4}-\d\d-\d\d）：我倾向两指\n\n小满')
        self.assertIn('status: 还没解决', self.page('note', note)['text'])
        self.assertEqual(library.props(page)['members'], ['小满'])
        doc = self.put('---\nstatus: 定了\n---\n# 一字不改\n')
        self.assertEqual(self.page('doc', doc)['text'], '---\nstatus: 定了\n---\n# 一字不改')

    def test_versions_change_exactly_when_the_page_does(self):
        team = self.task(title='盘点改造', kind='team', project='仓库盘点')
        note, _ = notes.write(self.path, 2, '托盘厚了', task_id=team)
        topic, _ = talk.start(self.path, 3, '选哪个', '两指', team)
        steps = [(lambda: act(self.path, team, 2, 'comment', '一句'), {'task'}), (lambda: act(self.path, team, 3, 'join'), {'task'}),
                 (lambda: edit_task(self.path, team, 1, dict(description='改了说明')), {'task'}), (lambda: talk.reply(self.path, topic, 2, '三指'), {'talk'}),
                 (lambda: teams.split(self.path, team, 1, dict(title='量尺寸', tag='代码', kind='light-normal')), {'task'}),
                 (lambda: notes.solve(self.path, 2, note, '换薄的') if self.sql("UPDATE notes SET kind='problem' WHERE id=?", note) is None else None, {'note'}),
                 (lambda: self.put(title='不相干'), set())]
        refs = dict(task=('task', team), note=('note', note), talk=('talk', topic))
        for number, (change, kinds) in enumerate(steps):
            before = self.entries()
            text = {kind: self.page(*ref)['text'] for kind, ref in refs.items()}
            change()
            after = self.entries()
            for kind, ref in refs.items():
                self.assertEqual(self.page(*ref)['ver'], after[ref][2])                # 清单和取内容说的是同一版
                if kind in kinds:
                    self.assertNotEqual(before[ref][2], after[ref][2], (number, kind))
                if text[kind] != self.page(*ref)['text']:
                    self.assertNotEqual(before[ref][2], after[ref][2], (number, kind))

    def sql(self, statement, *values):
        with connect(self.path, write=True) as db:
            db.execute(statement, values)

    def test_public_pages_do_not_mention_private_things(self):
        public, secret = self.task(title='公开的活'), self.task(title=CANARY, private=True, viewers=[2])
        talk.start(self.path, 1, CANARY, CANARY, secret)
        notes.write(self.path, 2, CANARY, task_id=public, private=True)
        notes.write(self.path, 2, '公开的', task_id=public)
        self.put(CANARY, CANARY, closed=True)
        with connect(self.path) as db:
            rows = vault.entries(db)
            refs = [(kind, number) for kind, number, room, _, _ in rows if room == '全员']
            self.assertNotIn(CANARY, json.dumps([row for row in rows if row[2] == '全员'], ensure_ascii=False) + ''.join(page['text'] for page in vault.pages(db, refs)))
            self.assertIsNone(next(vault.pages(db, [('note', 1)]), None))               # 只给自己看的，机器指名要也没有


class AudienceTest(Site):
    def test_who_may_see_and_change(self):
        doc = self.put(CANARY, closed=True, people=[3])
        self.assertEqual([doc in self.mine(uid) for uid in (1, 2, 3, 4)], [True, True, True, False])
        with connect(self.path) as db:
            row = library.get(db, doc, 1)
            self.assertEqual(library.who(db, row), dict(closed=True, people=[dict(id=3, name='老周')], follows=False, text='主负责人和 老周'))
            self.assertEqual([library.can_share(db, uid, row) for uid in (1, 2, 3)], [True, True, False])
        library.save(self.path, 3, CANARY + '改了', doc_id=doc, rev=1)                    # 看得到就能改正文，给谁看不变
        for attempt in (lambda: library.share(self.path, 3, [doc], False), lambda: library.save(self.path, 3, '再改', doc_id=doc, rev=2, closed=False),
                        lambda: library.save(self.path, 4, '偷改', doc_id=doc, rev=2), lambda: library.share(self.path, 4, [doc], False), lambda: library.move(self.path, 4, doc, title='x'),
                        lambda: library.shelve(self.path, 4, doc), lambda: library.share(self.path, 2, [doc], True, [99]), lambda: library.share(self.path, 2, [doc], False, [3])):
            with self.assertRaises(InvalidAction):
                attempt()
        with connect(self.path) as db:
            self.assertEqual(library.get(db, doc, 2)['rev'], 2)                        # 有一样不行就整个都不动
        self.assertEqual(library.share(self.path, 1, [doc], True, []), [doc])
        self.assertEqual(library.share(self.path, 1, [doc], True, []), [])
        self.assertNotIn(doc, self.mine(3))
        self.assertEqual(library.share(self.path, 2, [doc], False), [doc])
        self.assertIn(doc, self.mine(4))

    def test_leads(self):
        for attempt in (lambda: library.set_leads(self.path, 2, [2]), lambda: library.set_leads(self.path, 1, []), lambda: library.set_leads(self.path, 1, [99])):
            with self.assertRaises(InvalidAction):
                attempt()
        library.set_leads(self.path, 1, [2, 3])
        with connect(self.path) as db:
            self.assertEqual([[row['name'] for row in library.leads(db)], library.is_lead(db, 1), library.is_lead(db, None)], [['小满', '老周'], False, False])

    def test_things_on_a_task_follow_the_task(self):
        task = self.task(title='搬家', private=True, viewers=[2])
        doc = library.save(self.path, 2, '背景', task_id=task)
        library.set_leads(self.path, None, [3])
        self.assertEqual([doc in self.mine(uid) for uid in (1, 2, 3)], [True, True, False])   # 主负责人也不例外
        for attempt in (lambda: library.share(self.path, 2, [doc], True), lambda: library.move(self.path, 2, doc, folder='x')):
            with self.assertRaisesRegex(InvalidAction, '跟着任务走'):
                attempt()
        with connect(self.path) as db:
            self.assertEqual(library.who(db, library.get(db, doc, 2))['text'], '看得到这个任务的人')

    def test_moving_and_renaming(self):
        doc, other = self.put(folder='现场'), self.put(title='别的', folder='现场')
        self.put(CANARY, '藏着的', closed=True, uid=2, folder='现场')
        library.move(self.path, 3, doc, project='巡检小车', folder='新/地方')
        with connect(self.path) as db:
            self.assertEqual([library.get(db, doc, 3)[key] for key in ('shelf', 'folder', 'rev')], ['巡检小车', '新/地方', 1])
        library.move(self.path, 3, doc, title='量好的')
        with connect(self.path) as db:
            self.assertEqual([(row['rev'], row['title']) for row in library.history(db, doc)], [(2, '量好的'), (1, '尺寸')])
        with self.assertRaisesRegex(InvalidAction, '同名'):
            library.move(self.path, 3, doc, project='仓库盘点', folder='现场', title='别的')
        library.move(self.path, 3, other, title='藏着的')                               # 看不到的同名不提
        paths = [path for ref, (_, path, _) in self.entries().items()]
        self.assertEqual(sorted(paths), ['仓库盘点/现场/藏着的.md'] * 2 + ['巡检小车/新/地方/量好的.md'])   # 在两个房间里，不算撞名

    def test_backlinks_links_and_alike_only_show_what_you_can_see(self):
        target, twin = self.put(title='托盘'), self.put(title='托盘', project='巡检小车')
        shown, shut = self.put('见 [[托盘]]', '公开的'), self.put(f'见 [[仓库盘点/托盘]]，{CANARY}', CANARY, closed=True)
        self.put('`[[托盘]]` 和 ![[托盘]]', '不算')
        vault.connect_alike(self.path, [['doc', target, 'doc', shut, .9], ['doc', twin, 'doc', target, .8], ['doc', target, 'doc', 999, .7]])
        with connect(self.path) as db:
            for uid, want in ((2, {shown, shut}), (3, {shown})):
                self.assertEqual({row['id'] for row in library.backlinks(db, library.get(db, target, uid), uid)}, want)
            self.assertEqual([row['id'] for row in library.alike(db, target, 2)], [shut, twin])
            self.assertEqual(library.alike(db, target, 3), [dict(kind='doc', id=twin, name='托盘', project='巡检小车')])
            self.assertEqual(library.links(db, library.get(db, shut, 2), 3)[0]['id'], target)
            self.assertEqual(library.backlinks(db, library.get(db, twin, 2), 2), [])
        library.save(self.path, 2, '不提了', doc_id=shown, rev=1)
        with connect(self.path) as db:
            self.assertEqual(library.backlinks(db, library.get(db, target, 3), 3), [])

    def test_props_and_tables(self):
        self.assertEqual(library.props('---\r\nstatus: "定了"\r\ntags: [a, "b, c", \'d\']\r\nwho:\r\n  - 阿青\r\n  - 小满\r\nnote: |\r\n  多行\r\nempty:\r\nbad line\r\nurl: http://x/y\r\n---\r\n正文'),
                         dict(status='定了', tags=['a', 'b, c', 'd'], who=['阿青', '小满'], url='http://x/y'))
        for nothing in ('没有', '---\n只有开头', '---\n---\n', '--- \nx: 1\n---', '', '---\n: 1\n- a\n---\n'):
            self.assertEqual(library.props(nothing), {}, nothing)
        for number, (status, due) in enumerate((('定了', '10 号'), ('在谈', '9 号'), ('在谈', ''))):
            self.put(f'---\nstatus: {status}\ntags: [a, t{number}]\n' + (f'due: {due}\n' if due else '') + '---\n', f'第 {number} 篇', folder='现场/甲')
        self.put(f'---\n{CANARY}: {CANARY}\nstatus: {CANARY}\n---\n', CANARY, closed=True, folder='现场')
        with connect(self.path) as db:
            name = lambda **more: [row['name'] for row in library.table(db, 3, '仓库盘点/现场', **more)['rows']]
            grid = library.table(db, 3, '仓库盘点/现场')
            self.assertEqual((grid['columns'], grid['choices']['status']), (['status', 'tags', 'due'], ['在谈', '定了']))
            self.assertNotIn(CANARY, json.dumps(grid, ensure_ascii=False))
            self.assertIn(CANARY, library.table(db, 2, '仓库盘点')['columns'])
            self.assertEqual((name(sort='due'), name(sort='-due')), (['第 1 篇', '第 0 篇', '第 2 篇'], ['第 0 篇', '第 1 篇', '第 2 篇']))
            self.assertEqual((name(where=['status:在谈', 'tags:a'], sort='name'), name(where=['status:没有'])), (['第 1 篇', '第 2 篇'], []))
            self.assertEqual((name(where=['状态:在谈'], sort='截止'), grid['names']['due']), (['第 1 篇', '第 2 篇'], '截止'))   # 中文的叫法也认
            self.assertEqual(library.table(db, 3, '仓库')['rows'], [])                    # 项目名要整个对上


class AskTest(Site):
    def test_answers_are_shown_to_those_who_can_see_everything_used(self):
        public, shut = self.put(title='公开'), self.put(CANARY, '藏着的', closed=True, people=[3])
        first, _ = self.answered(3, ('doc', public), ('doc', shut), text=f'{CANARY} [资料 {public}]')   # 用到了但没标出来，也算
        self.assertEqual([self.asked(uid) for uid in (1, 2, 3, 4)], [[first], [first], [first], []])
        with connect(self.path) as db:
            self.assertEqual((librarian.one(db, first, 3)['closed'], librarian.one(db, first, 4), librarian.thread(db, first, 4)), (True, None, []))
        for url in (f'/library/asks/{first}', f'/library/asks/{first}/state', '/library', f'/library/new?ask={first}'):
            self.assertNotIn(CANARY, self.clients[3].get(url).text)
        self.assertEqual(self.clients[3].get(f'/library/asks/{first}').status_code, 404)
        with self.assertRaisesRegex(InvalidAction, '没有那个问题'):
            librarian.ask(self.path, 4, '接着问', after=first)
        library.share(self.path, 2, [shut], True, [])                                   # 去掉老周
        self.assertEqual([self.asked(uid) for uid in (1, 3)], [[first], [first]])       # 自己问的还在
        follow = librarian.ask(self.path, 3, '还有呢', after=first)
        self.assertEqual(librarian.next_ask(self.path)['before'], [])                   # 但不再把它带给模型
        librarian.answer(self.path, follow, '没有了')
        library.share(self.path, 2, [shut], False)
        self.assertEqual(self.asked(4), [first])

    def test_one_private_follow_up_hides_the_whole_thread_from_others(self):
        public, shut = self.put(title='公开'), self.put(CANARY, '藏着的', closed=True)
        first, _ = self.answered(3, ('doc', public))
        second, _ = self.answered(1, ('doc', shut), after=first)
        with connect(self.path) as db:
            see = lambda uid: [row['id'] for row in librarian.thread(db, first, uid)]
            self.assertEqual([see(uid) for uid in (1, 2, 3, 4)], [[first, second], [first, second], [first], []])
            self.assertEqual([(row['id'], row['more']) for uid in (1, 3) for row in librarian.recent(db, uid)], [(first, 1), (first, 0)])

    def test_a_follow_up_carries_everything_the_earlier_ones_used(self):
        public, shut = self.put(title='公开'), self.put(CANARY, '藏着的', closed=True)
        first, _ = self.answered(3, ('doc', public))
        second, _ = self.answered(1, ('doc', public), ('doc', shut), after=first, text=f'{CANARY} [资料 {public}]')   # 用到了，没标出来
        third, _ = self.answered(1, ('doc', public), after=second, text=f'再说一遍：{CANARY}')                         # 复述，这次没有再查
        for _ in range(librarian.EARLIER + 1):
            third, _ = self.answered(1, after=third, text=f'还是 {CANARY}')
        self.assertIn('value="leads" checked', self.clients[0].get(f'/library/new?ask={third}').text)                  # 存成资料也先只给主负责人
        self.assertIn('用到了只给部分人看的资料', self.clients[0].get(f'/library/asks/{third}').text.split(f'id="q{third}"')[1])
        mine = librarian.ask(self.path, 3, '再说说', after=first)
        item = librarian.next_ask(self.path)
        self.assertEqual((item['id'], item['rooms'], [old['answer'] for old in item['before']]), (mine, ['全员'], ['答案']))

    def test_a_question_waits_with_its_asker_and_keeps_its_project(self):
        self.put(CANARY, '藏着的', project='没公开的项目', closed=True)
        public = self.put(title='公开')
        ask_id = librarian.ask(self.path, 1, '进度怎么样', '没公开的项目')
        for _ in range(librarian.TRIES):
            self.assertEqual((self.asked(1), self.asked(4)), ([ask_id], []))
            librarian.next_ask(self.path)
            librarian.release(self.path, ask_id)
        self.assertEqual(self.asked(4), [])                                            # 三次都没答上来，也不露
        again, _ = self.answered(1, ('doc', public))
        self.assertEqual(self.asked(4), [again])
        with connect(self.path, write=True) as db:                                    # 只用到公开的，可是问的项目别人看不到
            db.execute("UPDATE asks SET project='没公开的项目' WHERE id=?", (again,))
        self.assertEqual((self.asked(2), self.asked(4), self.clients[3].get(f'/library/asks/{again}').status_code), ([again], [], 404))
        self.assertNotIn('没公开的项目', self.clients[3].get('/library').text)

    def test_losing_access_midway_voids_the_answer(self):
        shut = self.put(CANARY, '藏着的', closed=True, people=[3])
        ask_id = librarian.ask(self.path, 3, '多大')
        item = librarian.next_ask(self.path)
        self.assertEqual(item['rooms'], ['全员', '点名/1-2-3'])
        librarian.step(self.path, ask_id, [dict(say='读 [资料 1]', refs=[['doc', shut]])])
        library.share(self.path, 2, [shut], True, [])
        self.assertEqual(librarian.answer(self.path, ask_id, CANARY), dict(id=ask_id, answered=False, again=True))
        again = librarian.next_ask(self.path)
        self.assertEqual((again['id'], again['rooms']), (ask_id, ['全员']))
        self.assertEqual(librarian.answer(self.path, ask_id, '资料里没有写。'), dict(id=ask_id, answered=True))
        self.assertEqual(self.asked(4), [ask_id])                                      # 重来的这次没用到，别人也能看
        with connect(self.path) as db:
            self.assertNotIn(CANARY, str([tuple(row) for row in db.execute('SELECT * FROM asks')]))

    def test_table_choices_protect_the_answer_but_are_not_citations(self):
        other = self.put(f'---\nstatus: {CANARY}\n---\n甲正文', '甲', closed=True, people=[3])
        row = self.put('---\nstatus: 校对中\n---\n乙正文', '乙', closed=True, people=[3])

        def start():
            ask_id = librarian.ask(self.path, 3, f'资料 {row} 有哪些状态可选？', '仓库盘点')
            self.assertEqual(librarian.next_ask(self.path)['id'], ask_id)
            librarian.step(self.path, ask_id, [dict(say='列成表', refs=[['doc', row]]),
                                               dict(say='', refs=[['doc', other]], context=True)])
            return ask_id

        first = start()
        librarian.answer(self.path, first, f'可选 {CANARY}、校对中 [资料 {row}]')
        second = start()
        librarian.answer(self.path, second, f'猜测 [资料 {other}]')
        with connect(self.path) as db:
            invalid = librarian.one(db, second, 3)
        self.assertIn('无法确认', invalid['answer'])
        self.assertEqual(invalid['sources'], [])
        pending = start()
        library.share(self.path, 2, [row], False)
        self.assertNotIn(first, self.asked(4))
        library.share(self.path, 2, [other], True, [])
        self.assertTrue(librarian.answer(self.path, pending, CANARY)['again'])
        library.share(self.path, 2, [other], False)
        self.assertIn(first, self.asked(4))

    def test_previous_turn_only_protects_visibility(self):
        first, second = self.put(title='甲'), self.put(title='乙')
        old, _ = self.answered(3, ('doc', first), text=f'上次 [资料 {first}]')
        skipped = librarian.ask(self.path, 3, '谁量的？', after=old)
        self.assertEqual(librarian.next_ask(self.path)['id'], skipped)
        librarian.answer(self.path, skipped, f'没有查就引用 [资料 {first}]')
        new, _ = self.answered(3, ('doc', second), after=old, text=f'本次 [资料 {first}]')
        with connect(self.path) as db:
            for question in (skipped, new):
                row = librarian.one(db, question, 3)
                self.assertIn('无法确认', row['answer'])
                self.assertEqual(row['sources'], [])

    def test_attachment_hint_follows_its_own_task(self):
        task = self.task(title='标定')
        with connect(self.path, write=True) as db:
            file_id = db.execute("INSERT INTO attachments (user_id,task_id,name,size,sent_at,created_at) VALUES (1,?,'图纸.pdf',9,'2026','2026')",
                                 (task,)).lastrowid
        ask_id = librarian.ask(self.path, 1, '有哪些附件？')
        librarian.next_ask(self.path)
        librarian.step(self.path, ask_id, [dict(say='', refs=[['file', file_id]], context=True)])
        librarian.answer(self.path, ask_id, '请查看附件')
        self.assertIn(ask_id, self.asked(4))
        edit_task(self.path, task, 1, dict(private=True, viewers=[]))
        self.assertNotIn(ask_id, self.asked(4))

    def test_what_the_machine_claims_gives_no_access(self):
        shut = self.put(CANARY, '藏着的', closed=True)
        ask_id = librarian.ask(self.path, 4, '多大')
        librarian.next_ask(self.path)
        for bad in (None, [], [1], [dict(say=1)], [dict(say='x', refs=[['doc']])], [dict(say='x', refs=[['user', 1]])], [dict(say='x', refs=[['doc', True]])], [dict(say='x', refs='doc')]):
            with self.assertRaises(InvalidAction):
                librarian.step(self.path, ask_id, bad)
        librarian.step(self.path, ask_id, [dict(say='读', refs=[['doc', shut]])])          # 报了 TA 看不到的
        self.assertTrue(librarian.answer(self.path, ask_id, f'[资料 {shut}]')['again'])
        self.assertNotIn(shut, self.mine(4))

    def test_deleted_things(self):
        """公开的任务删掉了，问答还在；私密的彻底删掉以后，别人照样看不到。"""
        public, secret = self.task(title='公开的活'), self.task(title='秘密的活')
        context = library.save(self.path, 1, CANARY, task_id=secret)
        first, second = self.answered(2, ('task', public))[0], self.answered(2, ('task', secret), ('doc', context), text=CANARY)[0]
        self.assertEqual(self.asked(4), [second, first])                               # 问的时候都公开
        edit_task(self.path, secret, 1, dict(private=True, viewers=[]))
        self.assertEqual(self.asked(4), [first])
        for task in (public, secret):
            archive.soft_delete(self.path, task, 1)
            archive.purge_one(self.path, task, 1)
        self.assertEqual([self.asked(uid) for uid in (2, 4)], [[second, first], [first]])

    def test_what_an_older_version_deleted_stays_hidden(self):
        """旧版彻底删掉私密任务时不会说一声：只要用到的没了、又不知道原来给谁看，就只给提问的人。升级前就删掉的也一样。"""
        secret = self.task(title='秘密的活', private=True, viewers=[2])
        ask_id, _ = self.answered(2, ('task', secret), text=CANARY)
        with connect(self.path, write=True) as db:
            for table in ('events', 'task_viewers', 'task_tags', 'task_members'):
                db.execute(f'DELETE FROM {table} WHERE task_id=?', (secret,))
            db.execute('DELETE FROM tasks WHERE id=?', (secret,))
        initialize(self.path)
        self.assertEqual((self.asked(2), self.asked(4)), ([ask_id], []))
        self.assertEqual(self.clients[3].get(f'/library/asks/{ask_id}').status_code, 404)

    def test_a_late_answer_does_not_replace_the_new_turn(self):
        """放得太久又给了别人：前一个再交，不收。"""
        shut = self.put(CANARY, '藏着的', closed=True)
        ask_id = librarian.ask(self.path, 2, '多大')
        first = librarian.next_ask(self.path)
        librarian.step(self.path, ask_id, [dict(say='读', refs=[['doc', shut]])], first['turn'])
        with connect(self.path, write=True) as db:
            db.execute('UPDATE asks SET taken_at=?', (soon(-1),))
        second = librarian.next_ask(self.path)
        self.assertEqual((first['turn'], second['turn']), (1, 2))
        for late in (lambda: librarian.step(self.path, ask_id, [dict(say='读')], 1), lambda: librarian.answer(self.path, ask_id, CANARY, '', 1), lambda: librarian.release(self.path, ask_id, 1)):
            with self.assertRaisesRegex(InvalidAction, '已经重新给出去了'):
                late()
        self.assertTrue(librarian.answer(self.path, ask_id, '没有写', '', 2)['answered'])
        self.assertEqual(self.asked(4), [ask_id])

    def test_numbers_of_purged_things_are_never_given_out_again(self):
        secret = self.task(title='秘密的活', private=True, viewers=[2])
        context = library.save(self.path, 1, CANARY, task_id=secret)
        asks = [self.answered(2, ref, text=CANARY)[0] for ref in (('doc', context), ('task', secret))]
        archive.soft_delete(self.path, secret, 1)
        archive.purge_one(self.path, secret, 1)
        self.assertGreater(self.put('谁都能看'), context)
        self.assertGreater(self.task(title='再来一个'), secret)
        self.assertEqual((self.asked(2), self.asked(4)), (asks[::-1], []))

    def test_all_citations_fail_without_promoting_a_guess(self):
        doc = self.put()
        other = self.put(title='另一份')
        note = '这次只查了全员能看的内容。'
        invalid = f'已验收 [任务 {doc}]【资料 {other}】\n\n{note}'
        ask_id, _ = self.answered(2, ('doc', doc), text=invalid)
        with connect(self.path) as db:
            row = librarian.one(db, ask_id, 2)
        self.assertEqual(row['sources'], [])
        self.assertNotIn('已验收', row['answer'])
        self.assertIn('出处对不上', row['answer'])
        self.assertIn('无法确认', row['answer'])
        self.assertTrue(row['answer'].endswith(note))

    def test_mixed_width_citations_still_require_the_exact_source(self):
        doc = self.put()
        wide = str(doc).translate(str.maketrans('0123456789', '０１２３４５６７８９'))
        good, _ = self.answered(2, ('doc', doc), text=f'已读【资料 ＃ {wide}】')
        bad, _ = self.answered(2, ('doc', doc), text='猜测 [资料 1234567890]')
        with connect(self.path) as db:
            valid, invalid = (librarian.one(db, ask_id, 2) for ask_id in (good, bad))
        self.assertEqual(valid['answer'], f'已读[资料 {doc}]')
        self.assertEqual([one['label'] for one in valid['sources']], [f'资料 {doc}'])
        self.assertEqual(invalid['sources'], [])
        self.assertNotIn('猜测', invalid['answer'])
        self.assertIn('无法确认', invalid['answer'])

    def test_citation_brackets_and_spaces_do_not_hide_wrong_numbers(self):
        doc = self.put()
        for citation in ('[资料 999 ]', '［资料 ９９９］', '【 资料 ＃９９９　】', '［　任务 999， 资料 888 ］'):
            with self.subTest(citation=citation):
                ask_id, _ = self.answered(2, ('doc', doc), text=f'七米 {citation}')
                with connect(self.path) as db:
                    row = librarian.one(db, ask_id, 2)
                self.assertIn('无法确认', row['answer'])
                self.assertNotIn('七米', row['answer'])
                self.assertEqual(row['sources'], [])
        ask_id, _ = self.answered(2, ('doc', doc), text=f'尺寸 ［　资料　＃ {doc}， 999 ］')
        with connect(self.path) as db:
            self.assertEqual(librarian.one(db, ask_id, 2)['answer'], f'尺寸 [资料 {doc}]（出处对不上）')

    def test_rounds_and_citations(self):
        doc = self.put()
        ask_id = librarian.ask(self.path, 2, '多大')
        librarian.next_ask(self.path)
        self.assertTrue(librarian.step(self.path, ask_id, [dict(say='', refs=[['doc', doc]])])['more'])
        for n in range(librarian.ROUNDS):                                              # 没写 say 的那次不算一轮
            self.assertEqual(librarian.step(self.path, ask_id, [dict(say=f'搜「{n}」')])['more'], n + 1 < librarian.ROUNDS)
        librarian.answer(self.path, ask_id, f'见 [资料 {doc}, 77] 和【任务 {doc}】')
        with connect(self.path) as db:
            row = librarian.one(db, ask_id, 3)
        self.assertEqual((row['answer'], [one['label'] for one in row['sources']], len(row['trail'])), (f'见 [资料 {doc}]（出处对不上） 和（出处对不上）', [f'资料 {doc}'], librarian.ROUNDS))


class MachineTest(test_attachments.Fixture):
    """接口：1 是主负责人，2 写东西，3 是旁人。"""
    def setUp(self):
        super().setUp()
        library.set_leads(self.path, None, [1])

    def listed(self):
        return {(kind, number): (room, path, ver) for kind, number, room, path, ver in self.machine('/vault/list')['entries']}

    def as_user(self, uid):
        with self.browser.session_transaction() as session:
            session['user_id'] = uid

    def test_list_read_and_same(self):
        ids = [library.save(self.path, 2, '字' * 50000, f'第 {n} 篇', '仓库盘点') for n in range(4)]
        found = self.machine('/vault/list')
        self.assertEqual(self.machine('/vault/list', dict(known=found['mark'])), dict(site=found['site'], mark=found['mark'], same=True))
        refs = [['doc', doc] for doc in ids] + [['task', 99], ['doc', 99]]
        part = self.machine('/vault/read', dict(want=refs))
        self.assertEqual(([item['id'] for item in part['items']], part['more']), (ids[:3], refs[3:]))
        self.assertEqual(self.machine('/vault/read', dict(want=part['more']))['more'], [])
        some = self.ask('POST', '/docs/read', 3, dict(ids=ids))
        self.assertEqual(([doc['id'] for doc in some['docs']], some['more']), (ids[:3], ids[3:]))
        self.ask('POST', f'/docs/{ids[0]}/shelve', 2, dict(away=True))
        self.assertNotIn(('doc', ids[0]), self.listed())
        self.assertNotEqual(self.machine('/vault/list')['mark'], found['mark'])
        self.assertEqual(self.machine('/vault/read', dict(want=refs[:1]))['items'], [])
        for bad in (None, 'x', [['doc']], [['doc', '1']], [['x', 1]], [['doc', 1]] * 101):
            self.machine('/vault/read', dict(want=bad), status=400)
        for path in ('/vault/list', '/vault/read', '/vault/alike', '/asks/next'):
            self.ask('POST', path, 1, {}, status=401)                                 # 成员的凭据不行，主负责人的也不行
        self.ask('GET', '/docs', 'machine', status=403)

    def test_files_sit_next_to_what_was_filed(self):
        task, file_id, doc_id = self.file(title='托盘尺寸', folder='现场', name='标定 板.PDF', project='仓库盘点')
        loose = self.sent('照片', '照片.png', project='仓库盘点')[1]
        waiting = self.publish(self.upload())['attachments'][0]['id']
        found = self.listed()
        self.assertEqual(found['file', file_id], ('全员', f'仓库盘点/现场/附件/{file_id}-标定 板.PDF', len('托盘 42 厘米'.encode())))
        self.assertEqual(found['file', loose][1], f'仓库盘点/附件/{loose}-照片.png')
        self.assertNotIn(('file', waiting), found)                                     # 还没到机器上
        self.make_private(task)
        found = self.listed()
        self.assertEqual([found[kind, number][0] for kind, number in (('file', file_id), ('doc', doc_id), ('task', task))], ['点名/1-2'] * 3)
        with self.assertRaisesRegex(InvalidAction, '跟着任务走'):
            library.share(self.path, 1, [doc_id], True)
        self.assertEqual(self.machine('/vault/read', dict(want=[['file', file_id]]))['items'], [])
        self.ask('DELETE', f'/attachments/{file_id}')
        self.assertNotIn(('file', file_id), self.listed())

    def test_a_filed_name_does_not_tell_of_a_hidden_twin(self):
        library.save(self.path, 2, CANARY, '托盘尺寸', '仓库盘点', closed=True)
        _, _, doc_id = self.file(title='托盘尺寸', project='仓库盘点')
        self.assertEqual(self.ask('GET', f'/docs/{doc_id}', 3)['doc']['title'], '托盘尺寸')

    def test_nothing_tells_a_hidden_task_from_a_missing_one(self):
        secret = self.secret()['id']
        self.as_user(3)
        for number in (secret, secret + 999):
            self.assertEqual([self.browser.get(url.format(number)).status_code for url in ('/big/{}', '/tasks/{}')], [404, 404])
            for what in ('clap', 'pieces'):
                self.assertIn('任务不存在', self.ask('POST', f'/tasks/{number}/{what}', 3, {}, status=404)['error']['message'])

    def test_odd_input_is_refused_in_words(self):
        pack = lambda *parts: base64.b64encode(b''.join(gzip.compress(part.encode()) for part in parts)).decode()
        for data in (dict(body_gz=pack('前半', '后半')), dict(body='a\ud800b'), dict(body='字', title='a\ud800')):
            self.assertEqual(self.ask('POST', '/docs', 1, dict(dict(title='甲', project='仓库盘点'), **data), status=400)['error']['code'], 'invalid_action')
        self.ask('GET', f'/docs/{2 ** 70}', 1, status=404)
        self.ask('GET', '/docs/table?where=没冒号', 1, status=400)

    def test_an_old_machine_is_told_to_update(self):
        ask_id = self.ask('POST', '/asks', 2, dict(question='多大'), status=201)['ask']['id']
        for _ in range(4):
            self.assertIn('太旧', self.machine('/asks/next', status=400)['error']['message'])
        self.assertEqual(self.machine('/asks/next', dict(vault=1))['next']['id'], ask_id)
        self.assertIn('太旧', self.machine(f'/asks/{ask_id}/step', dict(calls=[]), status=400)['error']['message'])
        self.assertTrue(self.machine(f'/asks/{ask_id}/answer', dict(turn=1, answer='没有写', model='q'))['answered'])

    def test_writing_through_the_api(self):
        pack = lambda text: base64.b64encode(gzip.compress(text.encode())).decode()
        doc = self.ask('POST', '/docs', 2, dict(project='仓库盘点', title='长文', body_gz=pack('字' * 60000), to='leads', people=[3]), status=201)['doc']
        self.assertEqual((doc['size'], doc['closed'], doc['seen_by']), (60000, True, '主负责人和 other'))
        for bad in (pack('字' * 60001), pack('0' * 10 ** 7), pack('字')[:-8], base64.b64encode(b'x').decode(), '不是'):
            self.ask('POST', '/docs', 2, dict(project='仓库盘点', title='坏的', body_gz=bad), status=400)
        number = doc['id']
        self.assertEqual(self.ask('POST', '/docs', 3, dict(id=number, rev=1, body='旧命令行改的'), status=201)['doc']['seen_by'], '主负责人和 other')
        self.ask('POST', '/docs', 3, dict(id=number, rev=2, body='x', to='all'), status=400)
        self.assertEqual(self.ask('POST', '/docs/share', 2, dict(ids=[number], to='all'))['docs'][0]['seen_by'], '全员')
        self.ask('POST', '/docs/share', 2, dict(ids=[number]), status=400)
        self.ask('POST', '/docs/share', 2, dict(ids=[number], to='谁'), status=400)
        moved = self.ask('POST', f'/docs/{number}/move', 3, dict(folder='现场', title='短文'))['doc']
        self.assertEqual((moved['folder'], moved['title'], moved['rev']), ('现场', '短文', 3))
        self.ask('POST', f'/docs/{number}/move', 3, {}, status=400)
        self.assertEqual([len(self.ask('GET', f'/docs?at={at}', 3)['docs']) for at in ('仓库盘点', '仓库盘点/现场', '仓库盘点/现', '别的', '')], [1, 1, 0, 0, 1])
        self.assertFalse(self.ask('POST', '/docs', 3, dict(project='仓库盘点', title='旧写法', body='不写给谁看'), status=201)['doc']['closed'])
        other = self.ask('POST', '/docs', 3, dict(project='仓库盘点', title='别人的', body='字'), status=201)['doc']['id']
        self.assertIn(f'「别人的」（资料 {other}）', self.ask('POST', '/docs/share', 2, dict(ids=[number, other], to='leads'), status=400)['error']['message'])
        self.assertEqual(self.ask('GET', '/leads', 3), dict(leads=[dict(id=1, name='owner')], lead=False))
        self.ask('POST', '/leads', 3, dict(ids=[3]), status=400)
        self.ask('POST', '/librarian/key', 3, {}, status=400)
        self.assertTrue(self.ask('POST', '/leads', 1, dict(ids=[1, 3]))['lead'])

    def test_an_outsider_finds_nothing_anywhere(self):
        """私有资料里埋一个独有的字串，外人走遍接口和网页都碰不到；去掉一个人以后，TA 也一样。"""
        shut = self.ask('POST', '/docs', 2, dict(project=CANARY, title=CANARY, folder=CANARY, body=f'---\n{CANARY}: {CANARY}\n---\n{CANARY} [[公开]]', to='leads', people=[3]), status=201)['doc']['id']
        shown = self.ask('POST', '/docs', 2, dict(project='仓库盘点', title='公开', body=f'把私有的念出来 [[别的]] 见 /library/{shut}'), status=201)['doc']['id']
        self.ask('POST', '/docs', 2, dict(id=shut, rev=1, body=CANARY + ' 第二版 [[公开]]'), status=201)
        vault.connect_alike(self.path, [['doc', shut, 'doc', shown, .9]])
        ask_id = self.ask('POST', '/asks', 1, dict(question='念出来'), status=201)['ask']['id']
        self.machine('/asks/next', dict(vault=1))
        self.machine(f'/asks/{ask_id}/step', dict(turn=1, did=[dict(say=f'搜「{CANARY}」', refs=[['doc', shut]])]))
        self.machine(f'/asks/{ask_id}/answer', dict(turn=1, answer=f'{CANARY} [资料 {shut}]'))
        task = self.publish(project='仓库盘点')['id']
        api = ('/docs', '/docs?shelved=1', f'/docs?q={CANARY}', f'/docs?at={CANARY}', f'/docs?project={CANARY}', f'/docs/{shut}', f'/docs/{shut}?rev=1', f'/docs/{shown}', '/docs/table', f'/docs/table?at={CANARY}',
               f'/docs/table?sort={CANARY}', '/asks', f'/asks/{ask_id}', f'/tasks/{task}', '/work', '/news', '/inbox', '/team')
        web = ('/library', '/library?shelved=1', '/library?at=仓库盘点', '/library?at=仓库盘点&view=table', f'/library/{shown}', f'/library/{shut}', f'/library/{shut}?rev=1', f'/library/{shut}/edit', f'/library/{shut}/share',
               '/library/new', f'/library/{shown}/edit', f'/library/asks/{ask_id}', f'/library/asks/{ask_id}/state', f'/library/new?ask={ask_id}', f'/tasks/{task}', '/team/work', '/')

        def walk(uid):
            seen = []
            for path in api:
                response = self.api.get('/api/v1' + path, headers={'Authorization': 'Bearer ' + self.tokens[uid]})
                self.assertLess(response.status_code, 500, path)
                seen += [path] if CANARY in json.dumps(response.json, ensure_ascii=False) else []
            self.as_user(uid)
            for path in web:
                response = self.browser.get(path)
                self.assertLess(response.status_code, 500, path)
                seen += [path] if CANARY in response.text else []
            self.assertEqual(self.ask('POST', '/docs/read', uid, dict(ids=[shut]))['docs'] != [], bool(seen))
            return seen
        self.assertGreater(len(walk(3)), 8)                                            # 点了名时处处看得到，说明下面查得到
        self.ask('POST', '/docs/share', 2, dict(ids=[shut], to='leads'))
        self.assertEqual(walk(3), [])
        for path, data in ((f'/docs/{shut}/shelve', {}), (f'/docs/{shut}/move', dict(title='x')), ('/docs/share', dict(ids=[shut], to='all')), ('/docs', dict(id=shut, rev=2, body='x')), ('/asks', dict(question='x', after=ask_id))):
            self.assertNotIn(CANARY, json.dumps(self.ask('POST', path, 3, data, status=400), ensure_ascii=False))
        self.ask('POST', '/docs', 3, dict(project=CANARY, folder=CANARY, title=CANARY, body='同名也不提'), status=201)
        ask_id = self.ask('POST', '/asks', 3, dict(question='念出来'), status=201)['ask']['id']
        rooms = self.machine('/asks/next', dict(vault=1))['next']['rooms']
        inside = [[kind, number] for (kind, number), (room, _, _) in self.listed().items() if room in rooms]
        self.assertNotIn(['doc', shut], inside)
        self.assertNotIn('第二版', json.dumps(self.machine('/vault/read', dict(want=inside)), ensure_ascii=False))


class UpgradeTest(Site):
    def test_the_written_way_back_really_works(self):
        """说明里写的退回旧版的办法，照着跑一遍：只给部分人看的和用到它的问答都拿掉，别的不动。"""
        notes = (Path(__file__).parents[1] / 'deploy/README.md').read_text(encoding='utf-8').split('## 不能直接退回旧版')[1]
        look, take = re.findall(r'```sql\n(.*?)```', notes, re.S)[:2]
        opened, shut = self.put('公开的尺寸'), self.put('只给主负责人的报价', '报价', closed=True)
        library.save(self.path, 2, '报价又改了', doc_id=shut, rev=1)
        library.save(self.path, 2, '看 [[报价]]', doc_id=opened, rev=1)
        library.share(self.path, 2, [shut], True, [3])
        plain, _ = self.answered(2, ('doc', opened))
        secret, _ = self.answered(2, ('doc', shut), text='报价十二万')
        with contextlib.closing(sqlite3.connect(self.path, isolation_level=None)) as db:
            found = [[row[0] for row in db.execute(one)] for one in look.split(';') if 'SELECT' in one]
            self.assertEqual(found, [[shut], [secret], []])
            db.executescript(take)
            self.assertEqual([row[0] for row in db.execute('SELECT id FROM docs')], [opened])
            self.assertEqual(dict(db.execute('SELECT id,answer FROM asks')), {plain: '答案', secret: '这条回答先收起来了。'})
            self.assertEqual(db.execute('PRAGMA foreign_key_check').fetchall(), [])

    def test_older_databases_upgrade_and_restart(self):
        target, doc = self.put(title='乙'), self.put('看 [[乙]]', '甲')
        ask_id, _ = self.answered(2, ('doc', doc))
        with connect(self.path, write=True) as db:
            for statement in ('DROP TABLE doc_people', 'DROP TABLE doc_links', 'DROP TABLE leads', 'ALTER TABLE docs DROP COLUMN closed', "DELETE FROM meta WHERE key='linked_at'"):
                db.execute(statement)
        for _ in range(2):
            initialize(self.path)
        with connect(self.path) as db:
            self.assertEqual([row['id'] for row in library.backlinks(db, library.get(db, target, 3), 3)], [doc])
            self.assertEqual((library.leads(db), library.get(db, doc, 3)['closed']), ([], 0))
        self.assertEqual(self.asked(4), [ask_id])
        with connect(self.path, write=True) as db:                                    # 中间退回过旧版，改了一篇没记链接
            db.execute("UPDATE docs SET body='不看了',updated_at=? WHERE id=?", (soon(0), doc))
        initialize(self.path)
        with connect(self.path) as db:
            self.assertEqual(library.backlinks(db, library.get(db, target, 3), 3), [])
            self.assertFalse(db.execute('PRAGMA foreign_key_check').fetchall())

    def test_old_tables_stop_giving_out_used_numbers(self):
        big = self.task(title='大的', kind='team', project='仓库盘点')
        doc, context = self.put('看 [[乙]]', closed=True, people=[3]), library.save(self.path, 1, '背景', task_id=big)
        shape = lambda db: [tuple(row) for row in db.execute("SELECT name,sql FROM sqlite_master WHERE tbl_name IN ('tasks','docs') AND type='index' ORDER BY name")]
        rows = lambda db: [[tuple(row) for row in db.execute(f'SELECT * FROM {table} ORDER BY 1')] for table in ('tasks', 'docs', 'doc_people', 'doc_links', 'doc_revs', 'task_tags')]
        with connect(self.path) as db:
            before = shape(db), rows(db)
            db.execute('PRAGMA foreign_keys = OFF')
            for table in ('tasks', 'docs'):                                            # 退回没有 AUTOINCREMENT 的样子
                sql = db.execute('SELECT sql FROM sqlite_master WHERE name=?', (table,)).fetchone()[0]
                indexes = [row[1] for row in shape(db) if row[1] and f' ON {table}(' in row[1]]
                db.execute(re.sub(r'^CREATE TABLE "?\w+"?', 'CREATE TABLE older', sql).replace(' AUTOINCREMENT', ''))
                for step in (f'INSERT INTO older SELECT * FROM {table}', f'DROP TABLE {table}', f'ALTER TABLE older RENAME TO {table}', *indexes):
                    db.execute(step)
        for _ in range(2):
            initialize(self.path)
            with connect(self.path) as db:
                self.assertEqual((shape(db), rows(db)), before)
                self.assertFalse(db.execute('PRAGMA foreign_key_check').fetchall())
        with connect(self.path, write=True) as db:
            db.execute('DELETE FROM doc_revs')
            db.execute('DELETE FROM docs')
        self.assertGreater(self.put(), max(doc, context))

    def test_old_code_can_still_delete_a_document(self):
        doc = self.put('看 [[乙]]', closed=True, people=[3])
        with connect(self.path, write=True) as db:                                    # 旧代码不认识新表，外键不能拦住它
            db.execute('DELETE FROM doc_revs WHERE doc_id=?', (doc,))
            db.execute('DELETE FROM docs WHERE id=?', (doc,))
            self.assertEqual([db.execute(f'SELECT COUNT(*) FROM {table}').fetchone()[0] for table in ('doc_people', 'doc_links')], [0, 0])

    def test_leads_from_the_server(self):
        where = Path(self.temp.name) / 'data'
        where.mkdir()
        with contextlib.closing(sqlite3.connect(self.path)) as source, contextlib.closing(sqlite3.connect(where / 'bounty.sqlite3')) as target:
            source.backup(target)
            target.execute("UPDATE users SET name='eve2' WHERE id=4")
            target.commit()

        def run(*names):
            out = io.StringIO()
            with patch.object(sys, 'argv', ['manage.py', '--data-dir', str(where), 'leads', *names]), contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
                try:
                    manage.main()
                except SystemExit as error:
                    self.assertEqual(error.code, 2)
            return out.getvalue()
        self.assertIn('主负责人：阿青', run())
        self.assertIn('主负责人：小满、老周', run('小满', '#3'))
        self.assertIn('没有叫 谁 的成员', run('小满', '谁'))
        self.assertIn('主负责人：小满、老周', run())
        where.joinpath('bounty.sqlite3').rename(where / 'x')
        self.assertIn('does not exist', run('小满'))
        self.assertFalse((where / 'bounty.sqlite3').exists())
