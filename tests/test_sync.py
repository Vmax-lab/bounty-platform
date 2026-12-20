"""库和文件夹对上：存文件的机器上是整个库，成员电脑上是自己选的一部分。网站是真的，只是不走网络。
最要紧的一条：不管谁改了什么、断在哪一步，人写的每一段字都还在。"""
import contextlib
import errno
import io
import json
import os
import random
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from werkzeug.serving import make_server

import mission_cli
import mission_keeper
import mission_vault
from bounty import library
from bounty.db import connect
from tests import test_api_cli

OWNER, WORKER, OTHER = 1, 2, 3


class Crash(BaseException):
    """断电：不走任何善后。"""


class Fixture(test_api_cli.Fixture):
    def setUp(self):
        super().setUp()
        self.addCleanup(super().tearDown)
        self.base = Path(self.temp.name).resolve()
        with connect(self.path, write=True) as db:
            db.execute('INSERT INTO leads (user_id) VALUES (1)')
        self.key = self.call('/librarian/key', data={}, status=201)['key']
        self.down, self.lost = [], []      # 还没到网站就断了的；网站收下了、回话丢了的
        self.said = io.StringIO()
        for mock in (patch.object(mission_vault, 'SETTLE', 0), patch.object(mission_keeper, 'SPARE', 0), patch.dict(mission_vault._told, clear=True), patch('sys.stderr', self.said)):
            mock.start()
            self.addCleanup(mock.stop)

    def tearDown(self):
        pass

    def link(self, token):
        def call(method, path, data=None, blob=None, raw=False):
            broken = lambda: mission_cli.CLIError('网断了。', 'network_error', 5)
            if self.down and self.down[0] in path:
                self.down.pop(0)
                raise broken()
            found = self.app.test_client().open('/api/v1' + path, method=method, json=data, data=blob, headers={'Authorization': 'Bearer ' + token})
            if self.lost and self.lost[0] in path:
                self.lost.pop(0)
                raise broken()
            if raw and found.status_code == 200:
                return found.data, int(found.headers['X-Size'])
            if found.status_code >= 300:
                error = mission_cli.CLIError(found.json['error']['message'], found.json['error']['code'], 3 if found.status_code in (401, 403) else 4 if found.status_code < 500 else 5, found.status_code)
                error.got = found.json['error'].get('got')
                raise error
            return found.json
        return call

    def me(self, uid):
        return self.link(self.tokens[uid])

    def put(self, body='托盘 40 厘米', title='尺寸', project='仓库', folder='现场', uid=OWNER, **more):
        return self.call('/docs', uid, dict(dict(body=body, title=title, project=project, folder=folder), **more), 201)['doc']

    def edit(self, doc, body, uid=OWNER, **more):
        rev = self.call(f"/docs/{doc['id']}", uid)['doc']['rev']
        return self.call('/docs', uid, dict(more, id=doc['id'], rev=rev, body=body), 201)['doc']

    def guide(self, doc, summary):
        with connect(self.path, write=True) as db:
            db.execute("INSERT INTO doc_guides (doc_id,rev,summary,points,updated_at) VALUES (?,1,?,'[]','2026-01-01')", (doc['id'], summary))

    def online(self, doc, uid=OWNER):
        return self.call(f"/docs/{doc['id']}", uid)['doc']

    def titles(self, uid=OWNER):
        return sorted('/'.join(part for part in (doc['project'], doc['folder'], doc['title']) if part) for doc in self.call('/docs', uid)['docs'] if not doc['task_id'])


def save(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding='utf-8')
    return path


def files(root):
    return sorted(path.relative_to(root).as_posix() for path in root.rglob('*') if path.is_file() and not any(part.startswith('.') for part in path.relative_to(root).parts))


class MachineTest(Fixture):
    def setUp(self):
        super().setUp()
        self.root = self.base / '库'

    def mirror(self, uid=None, **more):
        """uid 是保管员 --write 用的身份；不写就是图书管理员或者没开 --write 的。"""
        return mission_vault.mirror(self.link(self.key), self.root, self.me(uid) if uid else None, True if uid else more.get('write_back'))

    def pages(self):
        return [name for name in files(self.root) if '/任务/' not in name]

    def text(self, name):
        return (self.root / name).read_text(encoding='utf-8')

    def catalog(self, room):
        return json.loads(self.text(f'{room}/.目录.json'))['items']

    # ---- 网站变了
    def test_the_library_is_laid_out_by_who_can_see_it(self):
        body = '---\nstatus: 在做\n---\n\n看 [[别的]]'
        doc = self.put(body)
        self.put('只给主负责人', '账', to='leads', people=[])
        self.put('点了名', '名单', to='leads', people=[OTHER], folder='')
        self.call('/tasks', data=self.data, status=201)
        self.assertEqual(self.mirror()['got'], 4)
        self.assertEqual(files(self.root), ['主负责人/仓库/现场/账.md', '全员/仓库/现场/尺寸.md', '全员/任务/1 准备算法分享.md', '点名/1-3/仓库/名单.md'])
        self.assertEqual(self.text('全员/仓库/现场/尺寸.md'), body + '\n')
        self.assertEqual({key: self.catalog('全员')['仓库/现场/尺寸.md'][key] for key in ('kind', 'id', 'ver', 'name', 'project', 'who')},
                         dict(kind='doc', id=doc['id'], ver=1, name='尺寸', project='仓库', who='owner'))
        self.assertEqual({path.stat().st_mode & 0o077 for path in self.root.rglob('*') if path.suffix == '.md'}, {0})   # 同一台机器上的别的账号看不到
        self.assertEqual(self.mirror(), dict(got=0, moved=0, removed=0, sent=[], aside=[], waiting=[]))

    def test_changes_moves_and_removals_follow_the_site(self):
        one, two, three = self.put('甲'), self.put('乙', '账'), self.put('丙', '旧的')
        self.mirror()
        self.edit(one, '甲二')
        self.call(f"/docs/{two['id']}/move", data=dict(project='小车', folder='', title='账本'))
        self.call(f"/docs/{three['id']}/shelve", data=dict(away=True))
        done = self.mirror()
        self.assertEqual((done['moved'], done['removed'], done['aside']), (1, 1, []))
        self.assertEqual((self.pages(), self.text('全员/仓库/现场/尺寸.md')), (['全员/仓库/现场/尺寸.md', '全员/小车/账本.md'], '甲二\n'))
        self.assertEqual(self.catalog('全员')['小车/账本.md']['project'], '小车')
        self.call(f"/docs/{three['id']}/shelve", data=dict(away=False))
        self.mirror()
        self.assertIn('全员/仓库/现场/旧的.md', self.pages())

    def test_a_new_list_of_viewers_moves_the_file_at_once(self):
        doc = self.put('秘密的数')
        self.put('别的', '留着', project='小车', folder='')
        self.mirror()
        save(self.root / '全员/.找/意思.sqlite3', 'x')
        self.call('/docs/share', data=dict(ids=[doc['id']], to='leads', people=[OTHER]))
        self.down = ['/vault/read']                                           # 挪在前，取内容在后：断了也已经离开原来的房间
        with self.assertRaises(mission_cli.CLIError):
            self.mirror()
        self.assertEqual(self.pages(), ['全员/小车/留着.md', '点名/1-3/仓库/现场/尺寸.md'])
        self.assertNotIn('尺寸', self.text('全员/.目录.json'))
        self.call('/docs/share', data=dict(ids=[doc['id']], to='leads', people=[]))
        self.mirror()
        self.assertEqual((self.pages(), (self.root / '点名').exists()), (['主负责人/仓库/现场/尺寸.md', '全员/小车/留着.md'], False))

    def test_an_empty_room_goes_with_its_index(self):
        doc = self.put('秘密的数', to='leads', people=[OTHER])
        self.mirror()
        save(self.root / '点名/1-3/.找/意思.sqlite3', 'x')
        self.call('/docs/share', data=dict(ids=[doc['id']], to='all'))
        self.mirror()
        self.assertFalse((self.root / '点名').exists())

    def test_names_can_trade_places(self):
        one, two = self.put('甲', '甲'), self.put('乙', '乙')
        self.mirror()
        for doc, title in ((one, '丙'), (two, '甲'), (one, '乙')):
            self.call(f"/docs/{doc['id']}/move", data=dict(title=title))
        self.mirror()
        self.assertEqual((self.text('全员/仓库/现场/甲.md'), self.text('全员/仓库/现场/乙.md')), ('乙\n', '甲\n'))
        for doc, title in ((one, '丙'), (two, '乙'), (one, '甲')):
            self.call(f"/docs/{doc['id']}/move", data=dict(title=title))
        save(self.root / '全员/仓库/现场/甲.md', '人改过的')                 # 换位置的同时这里也改了
        kept = self.mirror(WORKER)['aside']
        self.assertEqual((self.text('全员/仓库/现场/甲.md'), self.text('全员/仓库/现场/乙.md'), [self.text(name) for name in kept]), ('甲\n', '乙\n', ['人改过的']))

    def test_bad_places_are_skipped(self):
        good, call = self.put('好的'), self.link(self.key)
        bad = ['../外面.md', '/etc/x.md', '仓库/../../x.md', '仓库/.藏着/x.md', '仓库//x.md', '仓库/..\\x.md', '长' * 100 + '.md']

        def twisted(method, path, data=None, **more):
            found = call(method, path, data, **more)
            if path == '/vault/list' and 'entries' in found['data']:
                found['data']['entries'] += [['doc', 90 + n, '全员', rel, 1] for n, rel in enumerate(bad)] + [['doc', 80, '../全员', 'x.md', 1], ['doc', 81, '点名/..', 'x.md', 1],
                                             ['doc', 82, '全员', '仓库/现场/尺寸.md', 1]]
            return found
        done = mission_vault.mirror(twisted, self.root)
        self.assertEqual((len(done['waiting']), self.pages(), sorted(path.name for path in self.base.iterdir() if path.suffix == '.md')), (10, ['全员/仓库/现场/尺寸.md'], []))
        self.assertEqual(self.catalog('全员')['仓库/现场/尺寸.md']['id'], good['id'])

    def test_it_never_writes_through_a_link(self):
        self.put()
        outside = self.base / '外面'
        outside.mkdir()
        (self.root / '全员').mkdir(parents=True)
        (self.root / '全员/仓库').symlink_to(outside)
        self.assertEqual(len(self.mirror()['waiting']), 1)
        self.assertEqual(list(outside.iterdir()), [])

    def test_a_library_belongs_to_one_site(self):
        self.put()
        self.mirror()
        save(self.root / '.网站', '别的网站')
        with self.assertRaisesRegex(mission_vault.Trouble, '.网站'):
            self.mirror()
        self.assertEqual(self.pages(), ['全员/仓库/现场/尺寸.md'])

    # ---- 本机有人动了
    def test_without_write_local_changes_are_kept_aside(self):
        doc = self.put('线上的')
        self.call('/tasks', data=self.data, status=201)
        self.mirror(write_back=False)
        page = self.root / '全员/仓库/现场/尺寸.md'
        save(page, '本机的')
        save(self.root / '全员/仓库/新的.md', '本机新写的')
        save(self.root / '全员/任务/1 准备算法分享.md', '改了生成的页')
        done = self.mirror()
        self.assertEqual((self.text('全员/仓库/现场/尺寸.md'), self.titles()), ('线上的\n', ['仓库/现场/尺寸']))
        self.assertEqual(sorted((self.root / name).read_text(encoding='utf-8') for name in done['aside']), ['改了生成的页', '本机新写的', '本机的'])
        self.assertIn('准备算法分享', self.text('全员/任务/1 准备算法分享.md'))
        page.unlink()                                                         # 删文件不算删
        self.mirror()
        self.assertEqual(self.text('全员/仓库/现场/尺寸.md'), '线上的\n')
        page.rename(page.with_name('换个名.md'))
        self.mirror()
        self.assertEqual((self.pages(), self.online(doc)['title']), (['全员/仓库/现场/尺寸.md'], '尺寸'))
        os.utime(page, (1, 1))                                                # 只是动过时间，内容一样
        self.assertEqual(self.mirror()['aside'], [])

    def test_with_write_local_changes_go_back(self):
        doc, long = self.put('一'), '长文' * 29000
        self.mirror(WORKER)
        save(self.root / '全员/仓库/现场/尺寸.md', long)
        save(self.root / '全员/仓库/新的.md', '都看得到')
        save(self.root / '主负责人/仓库/账.md', '只给主负责人')
        self.assertEqual(len(self.mirror(WORKER)['sent']), 3)
        self.assertEqual((self.online(doc)['body'], self.online(doc)['writer']), (long, 'worker'))
        self.assertEqual((self.titles(OTHER), self.titles()), (['仓库/新的', '仓库/现场/尺寸'], ['仓库/新的', '仓库/现场/尺寸', '仓库/账']))
        self.mirror(WORKER)                                                   # 写的人不是主负责人，所以这一篇归到他和主负责人的房间
        self.assertEqual(self.pages(), ['全员/仓库/新的.md', '全员/仓库/现场/尺寸.md', '点名/1-2/仓库/账.md'])
        self.assertEqual(self.mirror(WORKER), dict(got=0, moved=0, removed=0, sent=[], aside=[], waiting=[]))

    def test_both_sides_changed(self):
        doc = self.put('一')
        self.mirror(WORKER)
        self.edit(doc, '线上二')
        save(self.root / '全员/仓库/现场/尺寸.md', '本机二')
        done = self.mirror(WORKER)
        self.assertEqual((self.text('全员/仓库/现场/尺寸.md'), self.text(done['aside'][0]), self.online(doc)['body']), ('线上二\n', '本机二', '线上二'))
        self.edit(doc, '一样的')
        save(self.root / '全员/仓库/现场/尺寸.md', '一样的\n\n')                # 两边改成一样的就认上
        self.assertEqual((self.mirror(WORKER)['aside'], self.mirror(WORKER)['sent']), ([], []))

    def test_a_rename_here_renames_it_online(self):
        doc = self.put('一', '问题：为什么?')
        self.mirror(WORKER)
        page = next((self.root / '全员').rglob('*.md'))
        page.rename(page.parent.parent / page.name)
        self.mirror(WORKER)
        self.assertEqual((self.online(doc)['folder'], self.online(doc)['title']), ('', '问题：为什么?'))   # 只换了文件夹，标题里换过的字不写回去
        self.mirror(WORKER)
        next((self.root / '全员').rglob('*.md')).rename(self.root / '全员/仓库/答案.md')
        self.mirror(WORKER)
        self.assertEqual((self.online(doc)['title'], self.mirror(WORKER)['moved'], self.pages()), ('答案', 0, ['全员/仓库/答案.md']))
        self.assertEqual(self.catalog('全员')['仓库/答案.md']['name'], '答案')
        save(self.root / '主负责人/仓库/x.md', '占个房间')
        self.mirror(OWNER)
        (self.root / '主负责人/仓库/答案.md').parent.mkdir(exist_ok=True, parents=True)
        (self.root / '全员/仓库/答案.md').rename(self.root / '主负责人/仓库/答案.md')   # 换房间等于改给谁看，不这么改
        self.mirror(OWNER)
        self.assertEqual((self.pages(), self.online(doc, OTHER)['closed']), (['主负责人/仓库/x.md', '全员/仓库/答案.md'], False))

    def test_trading_names_here_does_not_trade_contents(self):
        one, two = self.put('甲的', '甲'), self.put('乙的内容', '乙', to='leads')
        self.put('丙的字数', '丙')
        self.mirror(OWNER)
        here = self.root / '全员/仓库/现场'
        (here / '甲.md').rename(here / '留着.md')
        (here / '丙.md').rename(here / '甲.md')
        (here / '留着.md').rename(here / '丙.md')
        self.mirror(OWNER)
        (self.root / '主负责人/仓库/现场/乙.md').replace(here / '甲.md')              # 只给主负责人的，盖在全员能看的名字上
        self.mirror(OWNER)
        self.assertEqual([self.online(doc)['body'] for doc in (one, two)], ['甲的', '乙的内容'])
        self.assertEqual((self.text('全员/仓库/现场/甲.md'), self.text('主负责人/仓库/现场/乙.md')), ('甲的\n', '乙的内容\n'))

    def test_private_words_do_not_go_out_through_another_room(self):
        words = '第二轮报价每台九百六十元，含安装和两年保修。'
        secret, public = self.put(words, '报价', to='leads'), self.put('先装支架再装相机', '步骤')
        self.mirror(OWNER)
        here, there = self.root / '全员/仓库/现场', self.root / '主负责人/仓库/现场'
        looks = lambda: [self.call(f'/docs?q={word}', OTHER)['docs'] for word in ('九百六十', '三年保修')]
        (there / '报价.md').unlink()                                            # 放进全员、换了名字又改了
        save(here / '终稿.md', words + '\n加一句')
        for _ in range(2):
            self.assertIn('里面有「报价」的内容', ''.join(self.mirror(OWNER)['waiting']))
        self.assertEqual((looks(), self.text('全员/仓库/现场/终稿.md')), ([[], []], words + '\n加一句'))
        (here / '终稿.md').unlink()
        (here / '步骤.md').rename(self.base / '先放着')                          # 互换了名字，私有的又改了
        (there / '报价.md').rename(here / '步骤.md')
        (self.base / '先放着').rename(there / '报价.md')
        save(here / '步骤.md', words + '\n加一句')
        for _ in range(3):
            self.mirror(OWNER)
        self.assertEqual((looks(), self.online(public)['body'], self.online(secret)['body']), ([[], []], '先装支架再装相机', words))
        save(here / '给客户.md', f'---\nshare: all\n---\n{words}')              # 写明了就传
        self.mirror(OWNER)
        self.assertEqual(len(looks()[0]), 1)

    def test_a_new_list_of_viewers_is_not_undone_by_a_rename_here(self):
        words = '第二轮报价每台九百六十元，含安装和两年保修。'
        doc = self.put(words, '报价')
        self.mirror(OWNER)
        self.call('/docs/share', data=dict(ids=[doc['id']], to='leads', people=[]))   # 线上刚改成只给主负责人，本机还不知道
        page = self.root / '全员/仓库/现场/报价.md'
        page.unlink()
        save(page.with_name('终稿.md'), words + '\n第三轮再降五十。')
        self.mirror(OWNER)
        self.assertEqual(self.call('/docs?q=第三轮', OTHER)['docs'], [])
        self.mirror(OWNER)
        self.call(f"/docs/{doc['id']}/shelve", data=dict(away=True))            # 收起来的同时本机改了名
        (self.root / '主负责人/仓库/现场/报价.md').unlink()
        save(page.with_name('另一版.md'), '第四轮谈到八百，别的都没写')
        for _ in range(3):
            self.assertIn('线上收起来了', ''.join(self.mirror(OWNER)['waiting']))
        self.assertEqual(self.titles(OTHER), [])

    def test_two_files_change_places_while_being_read(self):
        """读的那一下正好被换掉：等下一轮再传，不然会把别的一篇当成没改过删掉。"""
        one, two = self.put('甲的内容', '甲'), self.put('乙的内容', '乙')
        self.mirror(WORKER)
        here = self.root / '全员/仓库/现场'
        save(here / '甲.md', '甲新写的一段')
        real, done = mission_vault.read, []

        def read(path):
            text = real(path)
            if path.name == '甲.md' and not done:
                done.append(1)
                path.rename(here / '先放着')
                (here / '乙.md').rename(path)
                (here / '先放着').rename(here / '乙.md')
            return text
        with patch.object(mission_vault, 'read', read):
            self.mirror(WORKER)
        for _ in range(3):
            self.mirror(WORKER)
        kept = {path.read_text(encoding='utf-8').strip() for path in self.root.rglob('*.md')} | {self.online(doc)['body'] for doc in (one, two)}
        self.assertLessEqual({'甲新写的一段', '乙的内容'}, kept)

    def test_notes_outside_the_rooms_and_dated_ones_among_attachments(self):
        self.put('一')
        self.mirror(WORKER)
        save(self.root / '随手记.md', '放错了地方')
        save(self.root / '全员/仓库/附件/2026-12-18 会议.md', '日期开头的笔记')
        done = self.mirror(WORKER)
        self.assertIn('放在房间外面', ''.join(done['waiting']))
        self.assertEqual((self.titles(OTHER), self.text('随手记.md')), (['仓库/现场/尺寸', '仓库/附件/2026-12-18 会议'], '放错了地方'))

    def test_a_move_cut_off_halfway_does_not_look_like_a_change_online(self):
        doc = self.put('一')
        self.mirror(WORKER)
        self.call(f"/docs/{doc['id']}/move", data=dict(folder='新夹'))
        self.down = ['/vault/read']
        with self.assertRaises(mission_cli.CLIError):
            self.mirror(WORKER)
        save(self.root / '全员/仓库/新夹/尺寸.md', '挪完又写的')
        self.assertEqual((self.mirror(WORKER)['aside'], self.online(doc)['body']), ([], '挪完又写的'))

    def test_a_rename_while_offline_is_tried_again(self):
        doc = self.put('一')
        self.mirror(WORKER)
        page = self.root / '全员/仓库/现场/尺寸.md'
        page.rename(page.with_name('新名.md'))
        self.down = ['/move']
        self.assertIn('先没传', self.mirror(WORKER)['waiting'][0])
        self.assertEqual(self.pages(), ['全员/仓库/现场/新名.md'])
        self.mirror(WORKER)
        self.assertEqual((self.online(doc)['title'], self.pages()), ('新名', ['全员/仓库/现场/新名.md']))

    def test_the_librarian_leaves_unsent_changes_to_the_keeper(self):
        doc = self.put('一')
        self.put('二', '别的')
        self.mirror(WORKER)
        save(self.root / '全员/仓库/现场/尺寸.md', '还没传')
        save(self.root / '全员/仓库/新的.md', '也没传')
        (self.root / '全员/仓库/现场/别的.md').rename(self.root / '全员/仓库/改名.md')
        self.assertEqual(self.mirror(), dict(got=0, moved=0, removed=0, sent=[], aside=[], waiting=[]))
        self.assertEqual(self.text('全员/仓库/现场/尺寸.md'), '还没传')
        self.assertEqual(len(self.mirror(WORKER)['sent']), 3)
        self.assertEqual((self.online(doc)['body'], self.titles()), ('还没传', ['仓库/改名', '仓库/新的', '仓库/现场/尺寸']))
        save(self.root / '全员/仓库/现场/尺寸.md', '改了还没传')               # 但该离开房间的，马上离开
        self.call('/docs/share', data=dict(ids=[doc['id']], to='leads'))
        self.mirror()
        self.assertEqual(self.text('主负责人/仓库/现场/尺寸.md'), '改了还没传')
        self.call(f"/docs/{doc['id']}/shelve", data=dict(away=True))
        self.assertEqual(self.text(self.mirror()['aside'][0]), '改了还没传')

    def test_what_cannot_be_sent_stays_and_says_why(self):
        self.put('一')
        self.put('私', '账', to='leads', people=[OTHER])
        self.mirror(WORKER)
        save(self.root / '全员/仓库/现场/尺寸.md', '密码：abc12345!')
        save(self.root / '全员/没有项目.md', '字')
        save(self.root / '全员/仓库/图.txt', '字')
        save(self.root / '全员/任务/混进来的.md', '字')
        save(self.root / '点名/1-3/仓库/现场/账.md', 'TA 看不到这篇')
        save(self.root / '全员/仓库/现场/空.md', '')
        done = self.mirror(WORKER)
        self.assertEqual((len(done['waiting']), done['sent'], len(done['aside'])), (5, [], 1))
        self.assertEqual(self.text('全员/仓库/现场/尺寸.md'), '密码：abc12345!')
        self.assertNotIn('abc12345', self.said.getvalue())
        with connect(self.path) as db:
            self.assertNotIn('abc12345', str([tuple(row) for row in db.execute('SELECT body FROM doc_revs')]))
        before = self.said.getvalue()
        self.mirror(WORKER)
        self.assertEqual(self.said.getvalue(), before)                        # 同一句不反复说

    def test_new_files_in_a_private_task_room_are_not_widened(self):
        task = self.call('/tasks', WORKER, dict(self.data, private=True, viewers=[OTHER]), 201)
        self.mirror(WORKER)
        self.assertEqual([name.split('/')[:2] for name in files(self.root)], [['点名', '2-3']])
        save(self.root / '点名/2-3/仓库/私下.md', '主负责人也不该看到')
        done = self.mirror(WORKER)
        self.assertEqual((done['sent'], len(done['waiting']), self.titles()), ([], 1, []))
        self.assertTrue(task['private'])

    def test_an_edit_at_the_last_moment_is_kept(self):
        doc = self.put('一')
        self.mirror(WORKER)
        self.call(f"/docs/{doc['id']}/shelve", data=dict(away=True))
        look = mission_vault._Mirror.look

        def late(mirror):
            look(mirror)
            save(self.root / '全员/仓库/现场/尺寸.md', '刚写的')
        with patch('mission_vault._Mirror.look', late):
            done = self.mirror(WORKER)
        self.assertEqual([self.text(name) for name in done['aside']], ['刚写的'])

    def test_something_written_into_a_place_about_to_be_taken(self):
        doc = self.put('一')
        self.mirror(WORKER)
        self.call(f"/docs/{doc['id']}/move", data=dict(title='新位置'))
        look = mission_vault._Mirror.look

        def late(mirror):
            look(mirror)
            save(self.root / '全员/仓库/现场/新位置.md', '有人刚写的一整段')
        with patch('mission_vault._Mirror.look', late):
            done = self.mirror(WORKER)
        self.assertEqual(([self.text(name) for name in done['aside']], self.text('全员/仓库/现场/新位置.md')), (['有人刚写的一整段'], '一\n'))

    def test_half_written_files_are_cleared(self):
        doc = self.put('全文')
        self.mirror()
        left = [save(self.root / '全员/仓库/现场/.mission-ab_12xyz', '全文'), save(self.root / '.mission-00000000', '{}')]
        mine = save(self.root / '全员/仓库/.mission-notes.md', '别的')
        self.call('/docs/share', data=dict(ids=[doc['id']], to='leads'))
        self.mirror()
        self.assertEqual(([path.exists() for path in left], mine.exists(), self.pages()), ([False, False], True, ['主负责人/仓库/现场/尺寸.md']))

    def test_names_that_are_not_text_are_left_alone(self):
        self.put('一')
        self.mirror(WORKER)
        save(self.root / '全员/仓库/好的.md', '照常传')
        walk = os.walk
        odd = lambda top, **more: ((at, folders, names + [os.fsdecode(b'\xb2\xe2.md')] * (Path(at).name == '现场')) for at, folders, names in walk(top, **more))
        with patch('os.walk', odd):                                           # 这台电脑建不出这种名字
            done = self.mirror(WORKER)
        self.assertEqual((done['sent'], len(done['waiting'])), (['全员/仓库/好的.md'], 1))
        done['waiting'][0].encode()

    def test_a_new_note_that_cannot_be_moved_does_not_stop_the_rest(self):
        self.put('一')
        self.mirror(write_back=False)
        folder = save(self.root / '全员/仓库/别人的/新写.md', '别的账号写的').parent
        folder.chmod(0o555)
        self.addCleanup(folder.chmod, 0o755)
        self.put('二', '又一篇')
        done = self.mirror()
        self.assertEqual((done['got'], len(done['waiting'])), (1, 1))
        self.assertEqual(self.text('全员/仓库/别人的/新写.md'), '别的账号写的')

    def test_a_file_still_being_written_waits(self):
        self.put('一')
        self.mirror(WORKER)
        with patch.object(mission_vault, 'SETTLE', 60):
            save(self.root / '全员/仓库/现场/尺寸.md', '写到一')
            save(self.root / '全员/仓库/新.md', '写到一')
            self.assertEqual(self.mirror(WORKER)['sent'], [])
        self.assertEqual(len(self.mirror(WORKER)['sent']), 2)

    def test_an_expired_login_keeps_everything_for_later(self):
        doc = self.put('一')
        self.mirror(WORKER)
        save(self.root / '全员/仓库/现场/尺寸.md', '二')
        good, self.tokens[WORKER] = self.tokens[WORKER], 'expired'
        self.assertEqual(len(self.mirror(WORKER)['waiting']), 1)
        self.assertEqual((self.text('全员/仓库/现场/尺寸.md'), self.online(doc)['body']), ('二', '一'))
        self.tokens[WORKER] = good
        self.mirror(WORKER)
        self.assertEqual(self.online(doc)['body'], '二')

    # ---- 断在半路
    def test_a_lost_reply_does_not_make_a_second_copy(self):
        doc = self.put('一')
        self.mirror(WORKER)
        for name, text in (('仓库/现场/尺寸.md', '二'), ('仓库/新的.md', '新写的')):
            save(self.root / '全员' / name, text)
            self.lost = ['/docs']
            if name.endswith('新的.md'):
                self.down, self.lost = [], ['/docs/rules', '/docs']
                self.mirror(WORKER)
                self.lost = ['/docs']
            with patch.object(library, 'rules', library.rules):
                self.mirror(WORKER)
            self.lost = []
        for _ in range(3):
            done = self.mirror(WORKER)
        self.assertEqual((done['sent'], done['aside'], self.titles(), self.online(doc)['body']), ([], [], ['仓库/新的', '仓库/现场/尺寸'], '二'))
        self.assertFalse((self.root / '.对不上').exists())

    def test_a_lost_state_is_rebuilt_and_nothing_is_published(self):
        shut, kept = self.put('曾经给全员看'), self.put('留着', '别的')
        self.mirror(WORKER)
        self.call('/docs/share', data=dict(ids=[shut['id']], to='leads'))
        for broken in ('{"items": {', None):
            for path in [self.root / '.状态.json', *([self.root / '全员/.目录.json'] if broken is None else [])]:
                path.write_text(broken) if broken else path.unlink(missing_ok=True)
            if broken is None:
                save(self.root / '全员/仓库/现场/尺寸.md', '曾经给全员看')      # 记录全没了，旧文件还在原来的房间
            self.mirror(WORKER)
            self.assertEqual((self.pages(), self.titles(OTHER)), (['主负责人/仓库/现场/尺寸.md', '全员/仓库/现场/别的.md'], ['仓库/现场/别的']))
        self.assertEqual(self.online(kept)['rev'], 1)

    def test_a_full_disk_changes_nothing_by_halves(self):
        doc = self.put('一')
        self.mirror(WORKER)
        self.edit(doc, '二')
        self.put('新的', '另一篇')
        full = OSError(errno.ENOSPC, 'No space left on device')
        with patch('mission_vault.tempfile.mkstemp', side_effect=full), self.assertRaises(OSError):
            self.mirror(WORKER)
        self.assertEqual((self.text('全员/仓库/现场/尺寸.md'), self.pages()), ('一\n', ['全员/仓库/现场/尺寸.md']))
        real = mission_vault.write
        with patch('mission_vault.write', side_effect=lambda path, *more: (_ for _ in ()).throw(full) if path.suffix == '.md' else real(path, *more)), self.assertRaisesRegex(mission_vault.Trouble, '磁盘满了'):
            self.mirror(WORKER)
        self.mirror(WORKER)
        self.assertEqual((self.text('全员/仓库/现场/尺寸.md'), self.pages(), [path for path in self.root.rglob('.mission-*')]), ('二\n', ['全员/仓库/现场/另一篇.md', '全员/仓库/现场/尺寸.md'], []))

    def test_what_must_leave_a_room_but_cannot_is_an_error(self):
        doc = self.put('秘密')
        self.mirror()
        self.call('/docs/share', data=dict(ids=[doc['id']], to='leads'))
        with patch('mission_vault.os.rename', side_effect=PermissionError), self.assertRaisesRegex(mission_vault.Trouble, '挪不动'):
            self.mirror()
        self.mirror()
        self.assertEqual(self.pages(), ['主负责人/仓库/现场/尺寸.md'])

    def test_two_at_once_take_turns(self):
        self.put()
        call, inside, most = self.link(self.key), [], []

        def slow(*args, **more):
            inside.append(1)
            most.append(len(inside))
            time.sleep(.05)
            inside.pop()
            return call(*args, **more)
        both = [threading.Thread(target=mission_vault.mirror, args=(slow, self.root)) for _ in range(3)]
        for one in both:
            one.start()
        for one in both:
            one.join(20)
        self.assertEqual((max(most), self.pages()), (1, ['全员/仓库/现场/尺寸.md']))

    # ---- 附件
    def attach(self, name='标定板.pdf', content=b'%PDF original', **more):
        task = self.call('/tasks', data=dict(self.data, project='仓库', **more), status=201)
        item = self.call('/attachments', data=dict(name=name, size=len(content)), status=201)
        self.me(OWNER)('POST', f"/attachments/{item['id']}/bytes?at=0", blob=content)
        self.call(f"/tasks/{task['id']}/attachments", data=dict(ids=[item['id']]), status=201)
        return task, item['id']

    def keep(self, uid=None):
        with contextlib.redirect_stderr(self.said):
            return mission_keeper.serve(self.link(self.key), self.root, once=True, member=self.me(uid) if uid else None)['data']

    def original(self):
        return [name for name in files(self.root) if Path(name).name[0].isdigit() and name.endswith('.pdf')]

    def test_originals_move_with_their_page(self):
        task, number = self.attach()
        done = self.keep()
        self.assertEqual((done['fetch'], self.original()), ([number], [f'全员/仓库/附件/{number}-标定板.pdf']))
        kept = os.stat(self.root / self.original()[0]).st_ino
        with connect(self.path, write=True) as db:
            doc = library.add(db, OWNER, '仓库', '现场', '标定板', '棋盘格')
            db.execute('UPDATE attachments SET doc_id=? WHERE id=?', (doc, number))
        self.mirror()
        self.assertEqual(self.original(), [f'全员/仓库/现场/附件/{number}-标定板.pdf'])
        self.assertEqual(self.catalog('全员')[f'仓库/现场/附件/{number}-标定板.pdf']['kind'], 'file')
        response = self.api.patch(f"/api/v1/tasks/{task['id']}", json=dict(private=True, viewers=[OTHER]), headers={'Authorization': 'Bearer ' + self.tokens[OWNER]})
        self.assertEqual(response.status_code, 200, response.text)
        self.keep()
        self.assertEqual(os.stat(self.root / self.original()[0]).st_ino, kept)    # 从头到尾是同一个文件
        self.assertFalse([name for name in self.original() if name.startswith('全员')])

    def test_the_old_folders_are_taken_over(self):
        """0.6.0 的目录：「归档」里整理好的、「暂存」里没整理的、没挪成的记号。"""
        _, one = self.attach('甲.pdf')
        _, two = self.attach('乙.pdf')
        self.keep()
        save(self.root / f'归档/仓库/现场/测量/{one}-甲.pdf', '').write_bytes((self.root / f'全员/仓库/附件/{one}-甲.pdf').read_bytes())
        (self.root / f'全员/仓库/附件/{two}-乙.pdf').rename(self.root / f'暂存/{two}-乙.pdf')
        save(self.root / f'暂存/.{two}.归档', '{"project": "仓库"')
        save(self.root / '对不上/9-旧的.pdf', '旧')
        for leftover in ('全员', '.状态.json', '.同步'):
            path = self.root / leftover
            mission_vault.shutil.rmtree(path) if path.is_dir() else path.unlink()
        self.assertEqual(self.keep()['failed'], [])
        self.assertEqual((self.original(), (self.root / '归档').exists(), list((self.root / '暂存').iterdir())),
                         (['全员/仓库/附件/' + name for name in (f'{one}-甲.pdf', f'{two}-乙.pdf')] + ['对不上/9-旧的.pdf'], False, []))

    def test_a_missing_original_is_never_reported_lost(self):
        _, number = self.attach()
        self.keep()
        path, safe = self.root / self.original()[0], self.base / '拿走了.pdf'
        path.rename(safe)
        self.me(OTHER)('POST', f'/attachments/{number}/want', {})
        for _ in range(2):
            done = self.keep()
            self.assertEqual((done['failed'], len(done['vault']['waiting'])), ([number], 1))
        self.assertEqual(self.call(f'/attachments/{number}', OTHER)['wanted'], True)      # 还在等，没说丢
        safe.rename(self.root / f'暂存/{number}-别的名字.pdf')                             # 找回来了，只认编号
        self.assertEqual(self.keep()['give'], [number])
        self.assertEqual((self.call(f'/attachments/{number}', OTHER)['here'], self.original()), (True, [f'全员/仓库/附件/{number}-标定板.pdf']))

    def test_an_unmounted_disk_is_not_a_new_library(self):
        self.attach('甲.pdf')
        self.keep()
        away = self.root.rename(self.base / '没挂上')
        self.root.mkdir()
        _, later = self.attach('乙.pdf')
        for attempt in (self.keep, self.mirror):
            with self.assertRaisesRegex(mission_vault.Elsewhere, '硬盘没挂上'):
                attempt()
        self.assertEqual((files(self.root), self.call(f'/attachments/{later}')['here']), ([], True))
        mission_vault.shutil.rmtree(self.root)
        away.rename(self.root)
        self.assertEqual(self.keep()['fetch'], [later])
        (self.root / '.网站').unlink()                                         # 东西还在，只是记号没了：接着用
        self.assertEqual(self.keep()['failed'], [])

    def test_the_last_copy_is_fetched_again_before_it_is_cleared(self):
        _, number = self.attach()
        self.keep()
        self.me(OTHER)('POST', f'/attachments/{number}/want', {})
        self.assertEqual(self.keep()['give'], [number])
        (self.root / self.original()[0]).unlink()
        with patch('mission_keeper.time.sleep', side_effect=[None, None, KeyboardInterrupt]), contextlib.redirect_stderr(self.said), self.assertRaises(KeyboardInterrupt):
            mission_keeper.serve(self.link(self.key), self.root)             # 对库时发现没了，下一轮再取一次
        self.assertEqual(self.original(), [f'全员/仓库/附件/{number}-标定板.pdf'])

    def test_an_original_in_markdown_is_not_taken_for_a_note(self):
        _, number = self.attach('说明.md', b'# original')
        self.keep()
        for name in ('.状态.json', '全员/.目录.json'):
            (self.root / name).unlink()
        self.api.delete(f'/api/v1/attachments/{number}', headers={'Authorization': 'Bearer ' + self.tokens[OWNER]})
        self.keep()
        self.call(f'/attachments/{number}/restore', data={})
        self.me(OTHER)('POST', f'/attachments/{number}/want', {})
        done = self.keep()
        self.assertEqual((done['give'], done['failed'], (self.root / f'全员/仓库/附件/{number}-说明.md').read_bytes()), ([number], [], b'# original'))

    def test_a_broken_original_is_fetched_again_while_there_is_a_good_one(self):
        """机器上的坏了或者没了，网站那份还好：再取一次，不能让网站以为这里有好的就删掉。"""
        _, number = self.attach()
        for what in (lambda path: path.write_bytes(b'broken'), lambda path: path.unlink()):
            self.keep()
            self.me(OTHER)('POST', f'/attachments/{number}/want', {})
            self.keep()
            path = self.root / self.original()[0]
            good = path.read_bytes()
            what(path)
            with contextlib.redirect_stderr(self.said):                        # 跑一次就走的，也要在这一次里取回来
                mission_keeper.serve(self.link(self.key), self.root, once=True)
            self.keep()
            self.assertEqual((self.root / f'全员/仓库/附件/{number}-标定板.pdf').read_bytes(), good)

    def test_missing_originals_do_not_hold_up_the_rest(self):
        numbers = [self.attach(f'{n}.pdf')[1] for n in range(7)]               # 一轮最多送 5 个
        self.keep()
        self.keep()
        for number in numbers:
            self.me(OTHER)('POST', f'/attachments/{number}/want', {})
            if number != numbers[-1]:
                next(path for path in self.root.rglob(f'{number}-*')).rename(self.base / f'拿走的 {number}.pdf')
        store = mission_keeper.Store(self.root).open()
        turn = lambda: mission_keeper.turn(self.link(self.key), store, lambda *_: None)
        self.assertEqual([(len(found['failed']), found['give']) for found in (turn(), turn())], [(5, []), (1, [numbers[-1]])])
        (self.base / f'拿走的 {numbers[0]}.pdf').rename(self.root / f'暂存/{numbers[0]}-0.pdf')      # 找回来了，接着送
        self.assertEqual((turn()['give'], sorted(store.lost)), ([numbers[0]], numbers[1:6]))

    def test_a_deleted_attachment_waits_in_the_tray(self):
        _, number = self.attach()
        self.keep()
        headers = {'Authorization': 'Bearer ' + self.tokens[OWNER]}
        self.api.delete(f'/api/v1/attachments/{number}', headers=headers)
        self.keep()
        self.assertEqual(self.original(), [f'暂存/{number}-标定板.pdf'])
        self.call(f'/attachments/{number}/restore', data={})
        self.keep()
        self.assertEqual(self.original(), [f'全员/仓库/附件/{number}-标定板.pdf'])
        mine = save(self.root / f'全员/仓库/现场/附件/{number}-我的草图.png', '碰巧也这样起名')
        self.api.delete(f'/api/v1/attachments/{number}', headers=headers)
        with connect(self.path, write=True) as db:
            db.execute("UPDATE attachments SET deleted_at='2020-01-01T00:00:00+00:00'")
        self.assertEqual((self.keep()['gone'], self.original(), mine.exists()), ([number], [], True))

    # ---- 资料库自己的原件
    def enclose(self, name='长.md', content='原文一句。'.encode(), uid=OWNER, **more):
        item = self.call('/attachments', uid, dict(name=name, size=len(content)), 201)
        self.me(uid)('POST', f"/attachments/{item['id']}/bytes?at=0", blob=content)
        return self.call('/docs', uid, dict(dict(file=item['id'], project='仓库', folder='现场', title='长'), **more) if 'id' not in more else dict(more, file=item['id']), 201)['doc'], item['id']

    def test_an_original_of_the_library_lives_beside_its_page(self):
        doc, number = self.enclose(to='leads', people=[])
        self.keep()
        at = f'仓库/现场/附件/{number}-长.md'
        self.assertEqual(([name for name in self.pages() if '附件' in name], self.text(f'主负责人/{at}')), ([f'主负责人/{at}'], '原文一句。'))
        self.assertEqual((self.mirror(OWNER)['sent'], self.mirror(OWNER)['waiting'], len(self.titles())), ([], [], 1))     # 原件不会当成笔记传
        self.call('/docs/share', data=dict(ids=[doc['id']], to='all'))
        self.call(f"/docs/{doc['id']}/move", data=dict(folder='测量'))
        self.keep()
        self.assertEqual([name for name in self.pages() if '附件' in name], [f'全员/仓库/测量/附件/{number}-长.md'])
        _, newer = self.enclose(content='第二版。'.encode(), id=doc['id'], rev=self.online(doc)['rev'])
        self.keep()
        self.keep()
        self.assertEqual([name for name in files(self.root) if '-长.md' in name], [f'全员/仓库/测量/附件/{newer}-长.md', f'暂存/{number}-长.md'])   # 旧的先留着，网站说删才删
        with connect(self.path, write=True) as db:
            db.execute("UPDATE attachments SET deleted_at='2020-01-01T00:00:00+00:00' WHERE id=?", (number,))
        self.assertEqual((self.keep()['gone'], [name for name in files(self.root) if '-长.md' in name]), ([number], [f'全员/仓库/测量/附件/{newer}-长.md']))

    def test_words_of_a_private_original_do_not_go_out_through_another_room(self):
        self.enclose(content='这句只在还没整理的长文原件里。'.encode(), to='leads', people=[])
        self.keep()
        self.keep()
        save(self.root / '全员/仓库/抄的.md', '这句只在还没整理的长文原件里。')
        self.assertIn('抄的.md 没传', self.mirror(OWNER)['waiting'][0])
        self.assertEqual(self.titles(OTHER), [])

    def test_words_of_a_note_put_away_just_now_do_not_go_out(self):
        """抄进公开的那篇，同一会儿原来的又收起来了：先来对库的不管是保管员还是图书管理员，都要停下来问。"""
        for n, (first, words) in enumerate(((OWNER, '供应商报价四万二，月底前付清。'), (None, '柱头磁铁换成三毫米的那一种。'))):
            public, shut = self.put('公开的', f'公开{n}'), self.put(words, f'收着{n}', to='leads')
            self.mirror(OWNER)
            save(self.root / f'全员/仓库/现场/公开{n}.md', words)
            self.call(f"/docs/{shut['id']}/shelve", data=dict(away=True))
            self.mirror(first)
            self.assertIn(f'收着{n}', ' '.join(self.mirror(OWNER)['waiting']))
            self.assertEqual(self.online(public)['body'], '公开的')

    def test_words_of_a_private_guide_do_not_go_out_through_another_room(self):
        self.guide(self.put(to='leads'), '图书管理员在导读里总结的一句话。')
        self.mirror(OWNER)
        save(self.root / '全员/仓库/抄的.md', '图书管理员在导读里总结的一句话。')
        self.assertIn('抄的.md 没传', self.mirror(OWNER)['waiting'][0])
        self.assertEqual(self.titles(OTHER), [])

    def test_words_of_a_guide_written_again_do_not_go_out_either(self):
        shut = self.put(to='leads')
        self.guide(shut, '图书管理员在导读里总结的一句话。')
        self.mirror(OWNER)
        with connect(self.path, write=True) as db:                                # 机器上还是旧的导读，抄的是网页上的新的
            db.execute("UPDATE doc_guides SET summary='重新写的导读里才有的另一句话。',updated_at='2026-01-02'")
        save(self.root / '全员/仓库/抄的.md', '重新写的导读里才有的另一句话。')
        self.assertIn('抄的.md 没传', self.mirror(OWNER)['waiting'][0])
        self.assertEqual(self.titles(OTHER), [])

    def test_saved_steps_go_with_the_original(self):
        doc, other = self.put(), self.put('别的', '别的')
        self.mirror(OWNER)
        for number in (doc['id'], other['id']):
            save(self.root / '.整理' / f'{number}.json', '{"given":{}}')
        with connect(self.path, write=True) as db:
            db.execute('DELETE FROM doc_revs WHERE doc_id=?', (doc['id'],))
            db.execute('DELETE FROM docs WHERE id=?', (doc['id'],))
        self.mirror(OWNER)
        self.assertEqual([path.name for path in (self.root / '.整理').iterdir()], [f"{other['id']}.json"])

    def test_a_new_guide_reaches_the_index_without_touching_the_page(self):
        doc = self.put('原来的正文')
        self.mirror(OWNER)
        page = self.root / '全员/仓库/现场/尺寸.md'
        before = mission_vault.stamp(page)
        with connect(self.path, write=True) as db:
            db.execute("INSERT INTO doc_guides (doc_id,rev,summary,points,updated_at) VALUES (?,1,'讲托盘的尺寸','[{\"text\": \"托盘 40 厘米\", \"page\": \"拆出来的\"}]','2026-01-01')", (doc['id'],))
            made = library.add(db, OWNER, '仓库', '现场', '拆出来的', '一段')
            db.execute('UPDATE docs SET made=1 WHERE id=?', (made,))
            db.execute("INSERT INTO doc_sources (doc_id,source_id,name) VALUES (?,?,'拆出来的')", (made, doc['id']))
        self.mirror(OWNER)
        index = self.catalog('全员')
        self.assertEqual((mission_vault.stamp(page), index['仓库/现场/尺寸.md']['raw'], index['仓库/现场/拆出来的.md']['made'], index['仓库/现场/拆出来的.md']['source']), (before, True, True, doc['id']))
        self.assertIn('托盘 40 厘米', index['仓库/现场/尺寸.md']['guide'])
        save(page, '机器上改了正文')                                              # 正好这时导读又变了：改的照样传回去，不算两边都改了
        with connect(self.path, write=True) as db:
            db.execute("UPDATE doc_guides SET summary='换了说法',updated_at='2026-01-02'")
        done = self.mirror(OWNER)
        self.assertEqual((done['sent'], done['aside'], self.online(doc)['body']), (['全员/仓库/现场/尺寸.md'], [], '机器上改了正文'))
        self.assertEqual((self.mirror(OWNER)['aside'], self.mirror(OWNER)['got']), ([], 0))

    def test_a_changed_or_renamed_original(self):
        _, number = self.attach()
        self.keep()
        path = self.root / self.original()[0]
        path.rename(path.with_name('我改了名.pdf'))
        self.mirror()
        self.assertEqual(self.original(), [f'全员/仓库/附件/{number}-标定板.pdf'])
        path.write_bytes(b'someone wrote over it')
        self.assertEqual(len(self.mirror()['waiting']), 1)
        self.assertEqual(path.read_bytes(), b'someone wrote over it')
        self.me(OTHER)('POST', f'/attachments/{number}/want', {})
        self.assertEqual(self.keep()['failed'], [number])                     # 不把改过的当原件送出去

    # ---- 随便折腾
    def test_nothing_anyone_wrote_is_ever_lost(self):
        for seed in range(int(os.environ.get('SYNC_SEEDS', 12))):
            with self.subTest(seed=seed):
                self.shuffle(seed)

    def shuffle(self, seed):
        dice, root, n = random.Random(seed), self.base / f'库{seed}', 0
        self.root, written, project = root, {}, f'项目{seed}'
        docs = [self.put(f'开头 {seed}-{k}', f'篇{k}', project) for k in range(5)]
        everywhere = lambda: {path.read_text(encoding='utf-8').strip() for path in root.rglob('*.md')}
        saved = lambda db: {row[0] for row in db.execute('SELECT body FROM doc_revs')}
        mode = dice.choice([None, WORKER, WORKER])
        self.mirror(mode, write_back=False)

        def at_hand():
            return [path for room in mission_vault.rooms(root) for path in sorted((root / room).rglob('*.md')) if '任务' not in path.parts and project in path.parts]
        for _ in range(25):
            for _ in range(dice.randint(0, 3)):
                n += 1
                text, act, pages = f'第 {seed}-{n} 段', dice.randint(0, 9), at_hand()
                doc = dice.choice(docs)
                if act <= 2 and pages:
                    page = dice.choice(pages)
                    written.pop(page.read_text(encoding='utf-8').strip(), None)   # 同一个人自己盖掉的不算
                    written[text] = save(page, text)
                elif act == 3:
                    written[text] = save(root / dice.choice(['全员', '主负责人']) / project / dice.choice(['', '夹']) / f'新{n}.md', text)
                elif act == 4 and pages:
                    page = dice.choice(pages)
                    page.rename(page.with_name(f'改名{n}.md'))
                elif act == 5 and pages:
                    page = dice.choice(pages)
                    if page.read_text(encoding='utf-8').strip() not in written:
                        page.unlink()
                elif act == 6:
                    self.edit(doc, text)
                elif act == 7:
                    self.call(f"/docs/{doc['id']}/move", data=dict(title=f'线上名{n}', folder=dice.choice(['', '现场', '夹'])))
                elif act == 8:
                    self.call('/docs/share', data=dict(ids=[doc['id']], to=dice.choice(['all', 'leads']), people=[]))
                elif act == 9:
                    self.call(f"/docs/{doc['id']}/shelve", data=dict(away=dice.random() < .4))
            self.hit(dice, lambda: self.mirror(dice.choice([mode, None])))
            with connect(self.path) as db:
                kept = everywhere() | saved(db)
            self.assertEqual([text for text in written if text not in kept], [])
        for _ in range(4):
            waiting = ' '.join(self.mirror(mode, write_back=False)['waiting'])
        stays = set()
        with connect(self.path) as db:
            for path in at_hand():                                            # 折腾完，房间里的和网站的一样
                name = path.relative_to(root).as_posix()
                room = mission_vault.room_of(name)
                if f'{name} 没传' in waiting:                                  # 这个人看不到那一篇，或者同名：留着，说过了
                    stays.add(name)
                    continue
                one = self.catalog(room).get(name[len(room) + 1:])
                self.assertIsNotNone(one, name)
                row = db.execute('SELECT body,closed FROM docs WHERE id=? AND shelved_at IS NULL', (one['id'],)).fetchone()
                self.assertEqual((path.read_text(encoding='utf-8').strip(), room == '全员'), (row[0], not row[1]))
            live = db.execute('SELECT COUNT(*) FROM docs WHERE shelved_at IS NULL AND project=?', (project,)).fetchone()[0]
        self.assertEqual(len([name for name in files(root) if f'/{project}/' in name and name not in stays]) + len(stays & self.known()), live)
        self.assertEqual([path for path in root.rglob('.mission-*')], [])

    def known(self):
        return {f'{room}/{name}' for room in mission_vault.rooms(self.root) if (self.root / room / '.目录.json').exists() for name in self.catalog(room)}

    def hit(self, dice, work):
        """随机断在某一步：断网、回话丢了、断电、磁盘满。"""
        kind, left = dice.randint(0, 6), [dice.randint(0, 6)]

        def stop(real, error):
            def step(*args, **more):
                left[0] -= 1
                if left[0] < 0:
                    raise error
                return real(*args, **more)
            return step
        try:
            if kind == 0:
                self.down = [dice.choice(['/vault/read', '/vault/list', '/docs', '/move'])]
                work()
            elif kind == 1:
                self.lost = [dice.choice(['/vault/read', '/docs', '/move'])]
                work()
            elif kind == 2:
                with patch('mission_vault.os.rename', stop(os.rename, Crash())), patch('mission_vault.os.replace', stop(os.replace, Crash())), patch('mission_vault._Mirror.catalogs', side_effect=Crash):
                    work()
            elif kind == 3:
                with patch('mission_vault.tempfile.mkstemp', stop(mission_vault.tempfile.mkstemp, OSError(errno.ENOSPC, 'full'))):
                    work()
            else:
                work()
        except (Crash, OSError, mission_cli.CLIError, mission_vault.Trouble):
            pass
        self.down, self.lost = [], []


class MemberTest(Fixture):
    def setUp(self):
        super().setUp()
        self.store = self.base / 'config' / 'library.json'
        self.folder = self.base / '笔记'
        self.folder.mkdir()

    def sync(self, *, uid=WORKER, folder=None, yes=True, store=None, fresh=False, **more):
        if fresh:
            more = dict(dict(project='仓库', to='all'), **more)
        found = mission_vault.sync(self.me(uid), 'site', store or self.store, folder or self.folder, yes, **more)
        self.full, self.made = [step for item in found['sync'] for step in item['steps']], sum(item.get('made') or 0 for item in found['sync'])
        return sorted((step['kind'], step['file']) for step in self.full)

    def note(self, name, text):
        return save(self.folder / name, text)

    def read(self, name, folder=None):
        return ((folder or self.folder) / name).read_text(encoding='utf-8')

    def test_the_list_comes_first(self):
        self.note('现场/尺寸.md', '40')
        self.put('线上的', '别的')
        todo = [('fetch', '现场/别的.md'), ('new', '现场/尺寸.md')]
        self.assertEqual(self.sync(fresh=True, yes=False), todo)
        self.assertEqual((self.titles(), files(self.folder), self.store.exists()), (['仓库/现场/别的'], ['现场/尺寸.md'], False))
        self.assertEqual(self.sync(fresh=True), todo)
        self.assertEqual((self.titles(), files(self.folder), self.sync(folder='')), (['仓库/现场/别的', '仓库/现场/尺寸'], ['现场/别的.md', '现场/尺寸.md'], []))

    def test_who_will_see_it(self):
        self.note('跟着走.md', '甲')
        self.note('公开.md', '---\nshare: all\n---\n乙')
        self.note('收着.md', '---\nshare: "leads"\n---\n丙')
        self.note('不传.md', '---\ntags: [a]\nshare: false\n---\n丁')
        self.note('不传二.md', '\ufeff---\r\nShare : no # 说明\r\n---\r\n丁')
        self.note('认不出.md', '---\nshare: 小满\n---\n丁')
        self.note('正文里提到.md', '---\ntags: a\n---\nshare: all')
        with self.assertRaisesRegex(mission_vault.Trouble, '--at'):
            self.sync()
        got = self.sync(project='仓库', people=[dict(id=OTHER, name='other')])   # 没写 to：按主负责人
        self.assertEqual(got, [('blocked', '认不出.md'), ('new', '公开.md'), ('new', '收着.md'), ('new', '正文里提到.md'), ('new', '跟着走.md')])
        self.assertEqual({step['file']: step.get('who') for step in self.full}, {'认不出.md': None, '公开.md': '全员', '收着.md': '主负责人', '正文里提到.md': '主负责人和 other', '跟着走.md': '主负责人和 other'})
        seen = {doc['title']: doc['seen_by'] for doc in self.call('/docs', WORKER)['docs']}
        self.assertEqual((seen['公开'], self.titles(OTHER)), ('全员', ['仓库/公开', '仓库/正文里提到', '仓库/跟着走']))
        self.note('收着.md', '---\nshare: all\n---\n丙')                       # 改了笔记里写的，线上跟着改
        self.assertEqual(self.sync(), [('blocked', '认不出.md'), ('push', '收着.md')])
        self.assertIn('仓库/收着', self.titles(OTHER))
        self.note('跟着走.md', '甲二')                                          # 没写的不动给谁看
        self.sync()
        self.assertEqual(seen['跟着走'], {doc['title']: doc['seen_by'] for doc in self.call('/docs', WORKER)['docs']}['跟着走'])

    def test_a_note_taken_back_stops_syncing(self):
        self.note('甲.md', '一')
        self.sync(fresh=True)
        self.note('甲.md', '---\nshare: false\n---\n二')
        self.assertEqual((self.sync(), self.titles()), ([('keep', '甲.md')], ['仓库/甲']))

    def test_changes_travel_both_ways(self):
        mine, theirs, both = (self.put(title, title, folder='') for title in ('甲', '乙', '丙'))
        self.sync(fresh=True)
        self.note('甲.md', '甲二\n')
        self.edit(theirs, '乙二')
        self.note('丙.md', '本机')
        self.edit(both, '线上')
        self.assertEqual(self.sync(), [('clash', '丙.md'), ('pull', '乙.md'), ('push', '甲.md')])
        self.assertEqual((self.online(mine)['body'], self.read('乙.md'), self.read('丙.md'), self.online(both)['body']), ('甲二', '乙二\n', '本机', '线上'))
        self.assertEqual((self.sync(yes=False, mine=True), self.sync(mine=True)), ([('push', '丙.md')],) * 2)
        self.assertEqual((self.online(both)['body'], self.call(f"/docs/{both['id']}?rev=2")['doc']['body'], self.sync()), ('本机', '线上', []))
        self.note('丙.md', '都一样')
        self.edit(both, '都一样')
        self.assertEqual((self.sync(), self.sync()), ([('link', '丙.md')], []))
        os.utime(self.folder / '甲.md', (5, 5))                                # 只是动过时间
        self.assertEqual((self.sync(), self.online(mine)['rev']), ([('link', '甲.md')], 2))

    def test_the_same_name_online(self):
        one, two = self.put('一样的', '甲', folder=''), self.put('线上写的', '乙', folder='')
        self.note('甲.md', '一样的\n')
        self.note('乙.md', '本机写的')
        self.assertEqual(self.sync(fresh=True), [('link', '甲.md'), ('twin', '乙.md')])
        self.assertEqual((self.online(one)['rev'], self.online(two)['body'], self.read('乙.md')), (1, '线上写的', '本机写的'))
        (self.folder / '乙.md').rename(self.folder / '乙（本机）.md')
        self.assertEqual(self.sync(), [('fetch', '乙.md'), ('new', '乙（本机）.md')])

    def test_renames_travel_both_ways(self):
        here, there, both = self.put('甲', '甲：一?', folder=''), self.put('乙', '乙'), self.put('丙', '丙', folder='')
        self.sync(fresh=True)
        self.assertEqual(files(self.folder), ['丙.md', '现场/乙.md', '甲：一-.md'])
        (self.folder / '新夹').mkdir()
        (self.folder / '甲：一-.md').rename(self.folder / '新夹/甲：一-.md')
        self.call(f"/docs/{there['id']}/move", data=dict(folder='库房', title='乙二'))
        self.edit(there, '乙的新内容')
        self.call(f"/docs/{both['id']}/move", data=dict(title='丙线上'))
        (self.folder / '丙.md').rename(self.folder / '丙本机.md')
        self.assertEqual(self.sync(), [('clash', '丙本机.md'), ('move', '新夹/甲：一-.md'), ('moved', '库房/乙二.md'), ('pull', '丙本机.md'), ('pull', '库房/乙二.md')]
                         if False else sorted(self.kinds))
        self.assertEqual((self.online(here)['folder'], self.online(here)['title']), ('新夹', '甲：一?'))
        self.assertEqual((self.read('库房/乙二.md'), (self.folder / '现场').exists(), self.read('丙本机.md'), self.online(both)['title']), ('乙的新内容\n', False, '丙\n', '丙线上'))
        self.sync(mine=True)
        self.assertEqual(self.online(both)['title'], '丙本机')
        self.sync()
        self.assertEqual(self.sync(), [])

    @property
    def kinds(self):
        return [(step['kind'], step['file']) for step in self.full]

    def test_a_private_note_renamed_and_edited_is_not_published(self):
        self.put('报价 12 万', '报价', folder='', to='leads', uid=WORKER)
        self.put('谁都能看', '甲', folder='')
        self.sync(fresh=True)
        (self.folder / '报价.md').unlink()
        self.note('报价 终稿.md', '报价 13 万')
        for _ in range(2):
            self.assertEqual(self.sync(), [('blocked', '报价 终稿.md'), ('gone', '报价.md')])
        self.assertIn('只给主负责人看', next(step['note'] for step in self.full if step['kind'] == 'blocked'))
        self.assertEqual(self.titles(OTHER), ['仓库/甲'])
        self.note('报价 终稿.md', '---\nshare: leads\n---\n报价 13 万')            # 写明了就传
        self.assertIn(('new', '报价 终稿.md'), self.sync())
        self.assertEqual(self.titles(OTHER), ['仓库/甲'])
        self.note('别的.md', '和它没关系')                                     # 单子上说过不见了的，不再拦后来写的
        self.assertIn(('new', '别的.md'), self.sync())

    def secret(self, text, name, folder=''):
        return self.put(text, name, folder=folder, to='leads', uid=WORKER)

    def test_private_words_do_not_go_out_in_another_note(self):
        """不管怎么挪、怎么抄：要给更多人看的里面有私有的内容，就停下来问。"""
        words, more = '第二轮报价每台九百六十元，含安装和两年保修。', '付款分三次，到货再付一半。'
        self.secret(f'# 报价\n\n{words}\n\n{more}', '报价')
        self.put('谁都能看的安装步骤', '步骤', folder='')
        self.sync(fresh=True)
        old = self.read('报价.md')
        tries = {
            '原来的名字上又写了新的': {'报价 旧版.md': old, '报价.md': '下一轮还没谈'},
            '复制一份再改': {'报价 给客户.md': old.replace('九百六十', '八百') + '\n加一句'},
            '拆出一段': {'明细.md': f'- {more}\n- 别的'},
            '改完再传，抄的是刚改的': {'报价.md': old + '\n尾款拖到明年三月才能付清。', '尾款.md': '尾款拖到明年三月才能付清。'},
            '盖在谁都能看的那篇上': {'报价.md': None, '步骤.md': old + '\n加一句'},
            '互换了名字': {'报价.md': '谁都能看的安装步骤\n', '步骤.md': old + '\n加一句'},
        }
        for what, changes in tries.items():
            before = {path: path.read_text(encoding='utf-8') for path in self.folder.glob('*.md')}
            with self.subTest(what):
                for name, text in changes.items():
                    self.note(name, text) if text else (self.folder / name).unlink()
                for _ in range(3):                                            # 自动同步跑几遍也一样
                    self.sync()
                stopped = [step for step in self.full if step['kind'] == 'blocked']
                self.assertEqual(len(stopped), 1, self.full)
                self.assertIn('「报价」', stopped[0]['note'])
                for word in (words[:8], more[:8], '尾款拖到'):
                    self.assertEqual(self.call(f'/docs?q={word}', OTHER)['docs'], [], word)
            for path in self.folder.glob('*.md'):
                path.unlink()
            for path, text in before.items():
                save(path, text)
            self.sync()
        self.note('明细.md', f'---\nshare: all\n---\n{more}')                 # 写明了就是要公开
        self.assertIn(('new', '明细.md'), self.sync())
        self.assertEqual(len(self.call('/docs?q=付款分三次', OTHER)['docs']), 1)

    def test_a_private_note_no_longer_visible_is_still_remembered(self):
        words = '第二轮报价每台九百六十元，含安装和两年保修。'
        ways = {
            '收起来了': lambda doc: self.call(f"/docs/{doc['id']}/shelve", WORKER, dict(away=True)),
            '挪到别的项目': lambda doc: self.call(f"/docs/{doc['id']}/move", WORKER, dict(project='别处')),
            '不再给我看': lambda doc: self.call('/docs/share', OWNER, dict(ids=[doc['id']], to='leads', people=[])),
        }
        for number, (what, change) in enumerate(ways.items()):
            for between in (False, True):
                with self.subTest(what, between=between):
                    name = f'报价{number}{between}'
                    doc = self.put(words, name, folder='', to='leads', uid=OWNER, people=[WORKER]) if what == '不再给我看' else self.secret(words, name)
                    self.sync(fresh=True)
                    change(doc)
                    if between:
                        self.sync()
                    (self.folder / f'{name}.md').unlink()
                    self.note(f'{name} 终稿.md', '第三轮报价每台八百元，含安装和三年保修。')
                    for _ in range(3):
                        self.sync()
                        self.assertIn(('blocked', f'{name} 终稿.md'), [(step['kind'], step['file']) for step in self.full])
                    self.assertEqual(self.call('/docs?q=三年保修', OTHER)['docs'], [])
                    (self.folder / f'{name} 终稿.md').unlink()
                    self.sync()
        self.note('别的.md', '和它没关系')                                      # 说过了，也没有等着弄清楚的
        self.assertIn(('new', '别的.md'), self.sync())

    def test_a_wrong_mark_does_not_let_it_through_later(self):
        self.secret('第二轮报价每台九百六十元，含安装。', '报价')
        self.sync(fresh=True)
        (self.folder / '报价.md').unlink()
        text = '第二轮报价每台九百六十元，含安装和保修。\n\n第二轮报价每台九百六十元，含安装。'
        self.note('终稿.md', f'---\nshare: 大家\n---\n{text}')
        self.assertIn(('blocked', '终稿.md'), self.sync())
        self.sync()
        self.note('终稿.md', text)
        self.assertIn(('blocked', '终稿.md'), self.sync())
        self.assertEqual(self.titles(OTHER), [])

    def test_what_was_held_back_is_remembered_after_the_file_is_gone(self):
        self.secret('报价十二万，先别外传。', '报价')
        self.sync(fresh=True)
        (self.folder / '报价.md').unlink()
        self.note('说明.md', '报价十二万，先别外传。\n供应商周五给最后的答复。')
        self.sync()
        self.note('摘要.md', '供应商周五给最后的答复。')
        self.assertIn(('blocked', '摘要.md'), self.sync())
        (self.folder / '说明.md').unlink()
        self.sync()
        (self.folder / '摘要.md').unlink()
        self.sync()
        self.note('周报.md', '这周的进展。\n供应商周五给最后的答复。')
        for _ in range(2):
            self.assertIn(('blocked', '周报.md'), self.sync())
        self.note('周报.md', '---\nshare: all\n---\n供应商周五给最后的答复。')
        self.assertIn(('new', '周报.md'), self.sync())

    def test_the_old_name_is_used_again(self):
        """改了名，又在原来的名字上新写一篇：各是各的，不串，也不公开。"""
        secret = self.secret('季度会议定在周五，报价先不说。', '会议')
        self.sync(fresh=True)
        (self.folder / '会议.md').rename(self.folder / '会议 旧.md')
        self.note('会议.md', '下周开会，带上相机。')
        for _ in range(3):
            self.assertIn(('blocked', '会议.md'), self.sync())                  # 这个名字原来是私有的，问一句
        self.assertEqual((self.online(secret)['title'], self.online(secret)['body'], self.titles(OTHER)), ('会议 旧', '季度会议定在周五，报价先不说。', []))
        self.note('会议.md', '---\nshare: all\n---\n下周开会，带上相机。')
        self.assertIn(('new', '会议.md'), self.sync())
        self.assertEqual((self.titles(OTHER), self.online(secret)['body']), (['仓库/会议'], '季度会议定在周五，报价先不说。'))

    def test_a_record_is_not_pushed_out_by_another(self):
        """本机互换了名字，线上又有人改了其中一篇的名字：谁是谁都还记得。"""
        secret, public = self.secret('报价十二万，先别外传。', '报价'), self.put('周五去现场装相机。', '安排', folder='')
        self.sync(fresh=True)
        (self.folder / '报价.md').rename(self.folder / '先放着')
        (self.folder / '安排.md').rename(self.folder / '报价.md')
        (self.folder / '先放着').rename(self.folder / '安排.md')
        self.sync()
        self.call(f"/docs/{secret['id']}/move", WORKER, dict(title='报价 终稿'))
        for _ in range(4):
            self.sync()
        self.assertEqual((self.call('/docs?q=十二万', OTHER)['docs'], self.online(secret)['body'], self.online(public)['body']), ([], '报价十二万，先别外传。', '周五去现场装相机。'))
        self.assertEqual(len(self.call('/docs', OWNER)['docs']), 2)

    def test_taking_over_a_public_note_is_asked_about(self):
        public = self.put('线上的周报', '周报', folder='', uid=OWNER)
        self.note('周报.md', '本机写的，只想给主负责人')
        self.assertEqual(self.sync(fresh=True, to='leads', mine=True), [('twin', '周报.md')])
        self.assertIn('全员看得到', self.full[0]['note'])
        self.assertEqual(self.online(public)['body'], '线上的周报')

    def test_one_removed_note_does_not_hold_up_the_new_ones(self):
        self.secret('报价十二万，先别外传。', '报价')
        self.sync(fresh=True)
        (self.folder / '报价.md').unlink()
        for n, text in enumerate(('先装支架再装相机，线留长一点。', '叉车通道要留一米五。', '十二月的照片放在网盘里。')):
            self.note(f'新的{n}.md', text)
        self.assertEqual([kind for kind, _ in self.sync()], ['gone', 'new', 'new', 'new'])

    def test_ordinary_notes_do_not_get_stopped(self):
        """同一个模板、同一个表头、同一个链接，不算抄了私有的。"""
        frame = '---\nstatus: 在谈\n---\n# 背景和目标是什么\n\n- 日期：{}\n- 参与人：{}\n\n| 名称 | 数量 | 负责人和截止时间 |\n|---|---|---|\n| {} | 3 | 老周 |\n\nhttps://example.com/same/very/long/address\n\n{}'
        self.secret(frame.format('10 号', '阿青', '报价', '每台九百六十元，这是最低价。'), '报价')
        self.sync(fresh=True)
        self.note('步骤.md', frame.format('11 号', '小满', '托盘', '先装支架再装相机。'))
        self.assertIn(('new', '步骤.md'), self.sync())

    def test_a_note_renamed_onto_another_one(self):
        public, secret = self.put('全员看的甲', '甲', folder=''), self.put('只给主负责人的乙', '乙', folder='', to='leads', uid=WORKER)
        self.sync(fresh=True)
        (self.folder / '乙.md').replace(self.folder / '甲.md')
        for mine in (False, True):
            self.assertEqual(self.sync(mine=mine), [('clash', '甲.md'), ('gone', '甲.md')])
        self.assertIn('原来的 乙.md', self.full[0]['note'])
        self.assertEqual((self.online(public, OTHER)['body'], self.online(secret)['title'], self.read('甲.md')), ('全员看的甲', '乙', '只给主负责人的乙\n'))
        (self.folder / '甲.md').rename(self.folder / '乙.md')                   # 改回来就都对上了
        self.assertEqual(self.sync(), [('gone', '甲.md')])

    def test_names_that_differ_only_in_case_can_be_two_files(self):
        doc = self.put('线上的', 'a', folder='')
        self.sync(fresh=True)
        self.call(f"/docs/{doc['id']}/move", data=dict(title='A'))
        if not (self.folder / 'A.md').exists():                               # 分大小写的磁盘上是两个文件
            self.note('A.md', '我在本机另写的一篇')
            self.sync()
            self.assertEqual((self.read('A.md'), self.read('a.md')), ('我在本机另写的一篇', '线上的\n'))
            (self.folder / 'A.md').unlink()
        self.sync()
        self.assertEqual((files(self.folder), self.sync()), (['A.md'], []))

    def test_names_that_are_not_text_and_half_written_files(self):
        self.note('z.md', '照常传')
        left = self.note('夹/.mission-ab_12xyz', '半篇')
        paths = Path.rglob
        odd = lambda folder, pattern: [*paths(folder, pattern), *[folder / os.fsdecode(b'\xb2\xe2.md')] * (pattern == '*.md')]
        with patch.object(Path, 'rglob', odd), patch.object(Path, 'is_file', lambda path: True):
            self.assertEqual(self.sync(fresh=True)[1:], [('new', 'z.md')])
        self.assertIn('改个名字', self.full[0]['note'])
        json.dumps(self.full, ensure_ascii=False).encode()
        self.assertEqual((self.titles(), left.exists()), (['仓库/z'], False))

    def test_gone_on_one_side(self):
        one, two, three, four = (self.put(title, title, folder='') for title in ('甲', '乙', '丙', '丁'))
        self.sync(fresh=True)
        (self.folder / '甲.md').unlink()                                       # 本机删了：线上不动，也不再拿回来
        self.call(f"/docs/{two['id']}/shelve", data=dict(away=True))
        self.call('/docs/share', data=dict(ids=[three['id']], to='leads'))     # 刚不给 TA 看了
        self.call(f"/docs/{four['id']}/move", data=dict(project='小车'))
        self.note('丙.md', '改过也不会再传')
        want = [('away', '丁.md'), ('away', '丙.md'), ('away', '乙.md'), ('gone', '甲.md')]
        self.assertEqual([self.sync(), self.sync()], [want, want])
        notes = {step['file']: step['note'] for step in self.full}
        self.assertIn('--back', notes['乙.md'])
        self.assertIn('不再给你看', notes['丙.md'])
        self.assertIn('小车', notes['丁.md'])
        self.assertEqual((files(self.folder), self.online(one)['body'], self.online(three)['rev']), (['丁.md', '丙.md', '乙.md'], '甲', 1))
        (self.folder / '乙.md').rename(self.folder / '乙改名.md')               # 收起来的改个名，也不会当成新的再传一遍
        self.sync()
        self.assertEqual((self.sync()[-1:], len(self.titles())), ([('gone', '甲.md')], 3))
        self.assertIn(('away', '乙改名.md'), self.kinds)
        self.call(f"/docs/{two['id']}/shelve", data=dict(away=False))
        self.assertNotIn('乙改名', str(self.sync(fresh=False)[0]) if False else '')

    def test_part_of_a_project_or_all_projects(self):
        self.put('甲', '甲', folder='现场/测量')
        self.put('乙', '乙', folder='现场外')
        self.put('丙', '丙', '小车', folder='')
        self.note('新.md', '新')
        self.assertEqual(self.sync(project='仓库', at_folder='现场', to='all'), [('fetch', '测量/甲.md'), ('new', '新.md')])
        self.assertIn('仓库/现场/新', self.titles())
        with self.assertRaisesRegex(mission_vault.Trouble, '--forget'):
            self.sync(project='小车')
        whole = self.base / '全部'
        save(whole / '小车/丁.md', '丁')
        save(whole / '散的.md', '散')
        self.assertEqual(self.sync(folder=whole, project=None, to='all'), [('blocked', '散的.md'), ('fetch', '仓库/现场/新.md'), ('fetch', '仓库/现场/测量/甲.md'), ('fetch', '仓库/现场外/乙.md'), ('fetch', '小车/丙.md'), ('new', '小车/丁.md')])
        self.assertIn('小车/丁', self.titles())
        with self.assertRaisesRegex(mission_vault.Trouble, '套在一起'):
            self.sync(folder=whole / '小车', fresh=True)
        self.assertEqual(mission_vault.where(self.me(WORKER), '仓库/现场/测量'), dict(project='仓库', at_folder='现场/测量'))
        self.put('戊', '戊', 'A/B', folder='里')
        self.assertEqual(mission_vault.where(self.me(WORKER), '/A/B/里'), dict(project='A/B', at_folder='里'))
        self.assertIn(('fetch', 'A-B/里/戊.md'), self.sync(folder=whole))
        save(whole / 'A-B/里/己.md', '己')                                      # 换过字的文件夹名，认回原来的项目
        self.sync(folder=whole)
        self.assertIn('A/B/里/己', self.titles())

    def test_skips_are_remembered_both_ways(self):
        self.put('线上日志', '长', folder='日志')
        for name in ('日志/短.md', '私人.md', '要的.md', '.藏着/x.md'):
            self.note(name, name)
        self.assertEqual(self.sync(fresh=True, skip=['日志', '私人']), [('new', '要的.md')])
        self.assertEqual((self.sync(), files(self.folder)), ([], ['.藏着/x.md', '日志/短.md', '私人.md', '要的.md'][1:]))

    def test_long_and_refused_notes(self):
        self.note('长.md', '长' * 60000)
        self.note('密.md', '好\n密码：abc12345!')
        self.note('空.md', ' \n')
        self.folder.joinpath('乱码.md').write_bytes(b'\xff\xfe\x00x')
        self.assertEqual(self.sync(fresh=True), [('blocked', name) for name in sorted(('乱码.md', '密.md', '空.md'))] + [('new', '长.md')])
        self.assertNotIn('abc12345', str(self.full))
        other = self.base / '另一台'
        other.mkdir()
        self.sync(uid=OTHER, folder=other, store=self.base / 'b.json', fresh=True)
        self.assertEqual(len(self.read('长.md', other)), 60001)

    # ---- 超过 6 万字的：线上是一份原件加一篇说明
    LONG = staticmethod(lambda mark, n=61000: f'# {mark}\n\n' + ''.join(f'{mark}写的第 {k} 段，讲的是托盘。\n' for k in range(n // 14)) + f'{mark}的最后一句在这里。\n')

    def other(self, uid=OTHER, name='另一台', **more):
        """另一台电脑：返回它的文件夹和同步它的办法。"""
        folder, store = self.base / name, self.base / f'{name}.d' / 'library.json'
        folder.mkdir(exist_ok=True)
        return folder, lambda **extra: self.sync(uid=uid, folder=folder, store=store, project='仓库', to='all', **dict(more, **extra))

    def whole(self, doc, uid=WORKER):
        """线上那份原件的字节。"""
        number = self.online(doc, uid)['file']
        found = io.BytesIO()
        found.fileno = lambda: os.open(os.devnull, os.O_RDONLY)
        with patch('mission_keeper.os.fsync'):
            mission_keeper.receive(self.me(uid), f'/attachments/{number}/bytes', found, self.call(f'/attachments/{number}', uid)['size'])
        return found.getvalue().decode()

    def only(self):
        """线上唯一的那篇。"""
        doc, = [doc for doc in self.call('/docs', WORKER)['docs'] if not doc.get('source')]
        return doc

    def test_a_long_note_goes_up_whole_and_is_never_replaced_by_its_page(self):
        text = self.LONG('甲')
        page = self.note('现场/长.md', text)
        self.assertEqual(self.sync(fresh=True), [('new', '现场/长.md')])
        self.assertIn('当原件传', self.full[0]['note'])
        doc = self.only()
        self.assertEqual((doc['folder'], doc['title'], self.whole(doc)), ('现场', '长', text))
        self.assertLess(doc['size'], 60000)
        self.assertEqual(self.sync(), [])
        for _ in range(2):                                                      # 说明被图书管理员或者别人改了几版，本机的都不动
            self.edit(doc, f'一篇说明 {time.time()}', OTHER)
            self.assertEqual((self.sync(), self.sync(mine=True), page.read_text(encoding='utf-8')), ([], [], text))
        folder, sync = self.other()
        self.assertEqual((sync(), files(folder)), ([('far', '现场/长.md')], []))     # 别人的长文只列出来
        self.assertEqual(sync(), [('far', '现场/长.md')])
        page.write_text(text + '又添了一句。', encoding='utf-8')
        self.assertEqual((self.sync(), self.sync()), ([('push', '现场/长.md')], []))
        self.assertEqual((self.only()['id'], self.whole(doc)), (doc['id'], text + '又添了一句。'))

    def test_words_of_a_private_guide_are_not_passed_on(self):
        self.note('收着.md', '---\nshare: leads\n---\n正文里没有那句话')
        self.sync(fresh=True)
        self.guide(self.only(), '图书管理员在导读里总结的一句话。')
        self.note('抄的.md', '图书管理员在导读里总结的一句话。')
        self.assertEqual(self.sync(), [('blocked', '抄的.md')])
        self.assertIn('「收着」', self.full[0]['note'])

    def test_words_of_a_private_guide_stay_private_after_it_is_put_away_or_rewritten(self):
        self.note('收着.md', '---\nshare: leads\n---\n正文里没有那句话')
        self.sync(fresh=True)
        doc = self.only()
        self.guide(doc, '图书管理员在导读里总结的一句话。')
        self.sync()
        self.call(f"/docs/{doc['id']}/shelve", WORKER, dict(away=True))
        self.note('抄的.md', '图书管理员在导读里总结的一句话。')
        self.assertIn(('blocked', '抄的.md'), self.sync())
        self.call(f"/docs/{doc['id']}/shelve", WORKER, dict(away=False))
        with connect(self.path, write=True) as db:
            db.execute("UPDATE doc_guides SET summary='换了一种说法',updated_at='2026-01-02'")
        for _ in range(2):
            self.assertIn(('blocked', '抄的.md'), self.sync())
        self.assertEqual([doc['title'] for doc in self.call('/docs', OTHER)['docs']], [])

    def test_a_long_note_becomes_short_and_long_again(self):
        page = self.note('长.md', self.LONG('甲'))
        self.sync(fresh=True)
        doc = self.only()
        for text in ('改短了，只剩这一句。', self.LONG('乙'), '又短了。'):
            page.write_text(text, encoding='utf-8')
            self.assertEqual((self.sync(), self.sync(), page.read_text(encoding='utf-8')), ([('push', '长.md')], [], text))
            self.assertEqual((self.only()['id'], self.whole(doc)), (doc['id'], text))
        page.write_text('', encoding='utf-8')                                   # 清空了的不传，线上的留着
        self.assertEqual((self.sync(), self.whole(doc)), ([('blocked', '长.md')], '又短了。'))
        page.unlink()
        self.assertEqual((self.sync(), self.whole(doc)), ([('gone', '长.md')], '又短了。'))

    def test_a_short_note_grows_long_while_others_have_it(self):
        self.note('篇.md', '短的')
        self.sync(fresh=True)
        doc, (folder, sync) = self.only(), self.other()
        self.assertEqual(sync(), [('fetch', '篇.md')])
        text = self.LONG('甲')
        self.note('篇.md', text)
        self.assertEqual((self.sync(), self.sync(), self.only()['id']), ([('push', '篇.md')], [], doc['id']))
        self.assertEqual((sync(), sync(mine=True), self.read('篇.md', folder)), ([('stale', '篇.md')],) * 2 + ('短的\n',))
        (folder / '篇.md').rename(folder / '改名.md')                            # 改个名照样跟着，内容不动
        self.assertEqual((sync(), self.sync(), self.read('改名.md')), ([('move', '改名.md'), ('stale', '改名.md')], [('moved', '改名.md')], text))
        save(folder / '改名.md', '我在旧的上面改了')                              # 没见过那份长文，加 --mine 也不换掉它
        for mine in (False, True):
            self.assertEqual((sync(mine=mine), self.whole(doc), self.read('改名.md', folder)), ([('clash', '改名.md')], text, '我在旧的上面改了'))
        save(folder / '改名.md', text)                                          # 下载下来换掉本机的，就对上了
        self.assertEqual((sync(), sync()), ([('link', '改名.md')], []))
        save(folder / '改名.md', text + '我添的。')
        self.assertEqual((sync(), self.whole(doc)), ([('push', '改名.md')], text + '我添的。'))
        self.assertEqual((self.sync(), self.read('改名.md')), ([('stale', '改名.md')], text))

    def test_two_long_notes_with_the_same_name(self):
        text = self.LONG('甲')
        self.note('长.md', text)
        self.sync(fresh=True)
        doc = self.only()
        same, sync = self.other()
        save(same / '长.md', text)
        self.assertEqual((sync(), sync(), self.only()['rev']), ([('link', '长.md')], [], doc['rev']))
        different, sync = self.other(name='第三台')
        mine = self.LONG('丙')
        for written in (mine, '短短一篇', text.replace('托盘', '货架')):              # 字数一样的也不当成一样
            save(different / '长.md', written)
            for force in (False, True):
                self.assertEqual((sync(mine=force), self.whole(doc), self.read('长.md', different)), ([('twin', '长.md')], text, written))
        (different / '长.md').rename(different / '另一篇.md')
        self.assertEqual((sync(), len(self.call('/docs', WORKER)['docs'])), ([('far', '长.md'), ('new', '另一篇.md')], 2))

    def test_both_sides_changed_a_long_note(self):
        page = self.note('长.md', self.LONG('甲'))
        self.sync(fresh=True)
        doc, (folder, sync) = self.only(), self.other()
        save(folder / '长.md', page.read_text(encoding='utf-8'))
        sync()
        save(folder / '长.md', self.LONG('乙'))
        self.assertEqual(sync(), [('push', '长.md')])
        self.assertEqual(self.sync(), [('stale', '长.md')])
        page.write_text(self.LONG('丙'), encoding='utf-8')
        self.assertEqual((self.sync(), self.whole(doc)), ([('clash', '长.md')], self.LONG('乙')))
        self.assertIn('mission attachment get', self.full[0]['note'])
        self.assertEqual((self.sync(mine=True), self.whole(doc), self.sync()), ([('push', '长.md')], self.LONG('丙'), []))
        self.assertEqual((sync(), self.read('长.md', folder)), ([('stale', '长.md')], self.LONG('乙')))

    def test_a_long_note_cut_off_halfway_goes_on(self):
        text = self.LONG('甲', 200000)
        page = self.note('长.md', text)
        real, sent = self.me(WORKER), []

        def flaky(method, path, data=None, blob=None, raw=False):
            if blob is not None:
                sent.append(int(path.partition('?at=')[2]))
                if len(sent) == 3:
                    raise KeyboardInterrupt
            return real(method, path, data, blob, raw)
        with self.assertRaises(KeyboardInterrupt):
            mission_vault.sync(flaky, 'site', self.store, self.folder, True, project='仓库', to='all')
        self.assertEqual((self.call('/docs', WORKER)['docs'], sent[0]), ([], 0))
        mission_vault.sync(flaky, 'site', self.store, self.folder, True)
        self.assertEqual((sent[2], sent[3]), (sent[3], 2 * mission_keeper.CHUNK))          # 从断的地方接着，不从头来
        doc = self.only()
        self.assertEqual((self.whole(doc), self.sync()), (text, []))

        def once(method, path, data=None, blob=None, raw=False):                             # 网站收下了、回话丢了
            found = real(method, path, data, blob, raw)
            if (method, path) == ('POST', '/docs'):
                raise mission_cli.CLIError('断了', 'outcome_unknown', 5)
            return found
        broken = lambda: self.assertRaises(mission_cli.CLIError, mission_vault.sync, once, 'site', self.store, self.folder, True)
        page.write_text(text + '第二版', encoding='utf-8')
        broken()
        self.assertEqual((self.sync(), self.only()['id'], self.whole(doc)), ([], doc['id'], text + '第二版'))
        save(self.folder / '新长.md', self.LONG('丁'))
        broken()
        save(self.folder / '新长.md', self.LONG('丁') + '断了以后又写的')                     # 断了以后又改过：还是那一篇，换新的一版
        (self.folder / '长.md').rename(self.folder / '改了名.md')
        self.assertEqual((self.sync(), len(self.call('/docs', WORKER)['docs'])), ([('move', '改了名.md'), ('push', '新长.md')], 2))
        self.assertEqual(self.sync(), [])
        save(self.folder / '又一篇.md', self.LONG('戊'))
        broken()
        (self.folder / '又一篇.md').rename(self.folder / '又一篇改名.md')                      # 断了以后改了名，也认得
        self.assertEqual((self.sync(), len(self.call('/docs', WORKER)['docs'])), ([('move', '又一篇改名.md')], 3))

    def test_long_notes_are_checked_for_private_words_too(self):
        secret = '供应商私下答应再降百分之七的价格。'
        private = self.note('账/私.md', '---\nshare: leads\n---\n' + self.LONG('私密') + '中间这句是谈判底线，谁都别说。\n' + secret)
        public = self.note('公.md', self.LONG('公开'))
        self.sync(fresh=True)
        self.assertEqual([doc['title'] for doc in self.call('/docs', OTHER)['docs']], ['公'])
        self.note('抄.md', self.LONG('另外') + secret)                              # 长的抄了私有的
        public.write_text(self.LONG('公开') + secret, encoding='utf-8')
        self.assertEqual(self.sync(), [('blocked', '公.md'), ('blocked', '抄.md')])
        public.write_text(self.LONG('公开') + '平常的改动。', encoding='utf-8')
        (self.folder / '抄.md').unlink()
        self.assertEqual(self.sync(), [('push', '公.md')])
        private.write_text(private.read_text(encoding='utf-8').replace('中间这句是谈判底线，谁都别说。', ''), encoding='utf-8')
        self.note('拆.md', '中间这句是谈判底线，谁都别说。')                          # 从私有的长文里剪出来，另存一篇
        self.assertEqual(self.sync(), [('blocked', '拆.md'), ('push', '账/私.md')])

    def test_pages_made_by_the_librarian_stay_online_unless_asked_for(self):
        self.note('长.md', self.LONG('甲'))
        self.sync(fresh=True)
        doc = self.only()
        ids = self.tidied(doc, 甲一='# 甲一\n\n## 原文\n\n前半', 甲二='# 甲二\n\n## 原文\n\n后半')
        self.assertEqual((self.sync(), self.made, files(self.folder)), ([], 2, ['长.md']))
        self.note('甲一.md', '我自己的一篇')                                                   # 碰巧同名：说清楚，谁也不动
        for mine in (False, True):
            self.assertEqual((self.sync(mine=mine), self.online(dict(id=ids[0]), WORKER)['made']), ([('twin', '甲一.md')], True))
        (self.folder / '甲一.md').unlink()
        self.assertEqual(self.sync(made=True), [('fetch', '甲一.md'), ('fetch', '甲二.md')])
        self.assertEqual((self.sync(), self.made), ([], 0))                                  # 记住了
        self.note('甲一.md', self.read('甲一.md') + '我改的')
        self.assertEqual((self.sync(), self.online(dict(id=ids[0]), WORKER)['made']), ([('push', '甲一.md')], False))
        self.assertEqual((self.sync(made=False), self.made), ([], 0))                        # 已经在本机的照常对着
        mission_vault.sync(self.me(WORKER), 'site', self.store, self.folder, forget=True)
        self.assertEqual(self.sync(fresh=True), [('link', '甲一.md'), ('link', '甲二.md'), ('link', '长.md')])   # 断开再对，一样的认上

    def test_a_page_filed_from_a_task_is_an_ordinary_note(self):
        """从任务附件整理来的那篇也带着原件编号，可是正文就是全部：照样拿回来、照样能改。"""
        task = self.call('/tasks', OWNER, dict(self.data, project='仓库'), 201)
        item = self.call('/attachments', OWNER, dict(name='标定.txt', size=3), 201)
        self.me(OWNER)('POST', f"/attachments/{item['id']}/bytes?at=0", blob=b'abc')
        self.call(f"/tasks/{task['id']}/attachments", OWNER, dict(ids=[item['id']]), 201)
        doc = self.put('整理好的', '标定', folder='')
        with connect(self.path, write=True) as db:
            db.execute('UPDATE attachments SET doc_id=? WHERE id=?', (doc['id'], item['id']))
        self.assertEqual((self.sync(fresh=True), self.sync()), ([('fetch', '标定.md')], []))
        self.note('标定.md', '我补了一句')
        self.assertEqual((self.sync(), self.online(doc)['body'], self.sync()), ([('push', '标定.md')], '我补了一句', []))
        self.edit(doc, '别人又改了')
        self.assertEqual((self.sync(), self.read('标定.md')), ([('pull', '标定.md')], '别人又改了\n'))

    def test_words_in_a_made_page_are_private_too(self):
        self.sync(fresh=True)
        there = self.base / '私的'
        there.mkdir()
        save(there / '长.md', self.LONG('甲'))
        self.sync(folder=there, project='账', to='leads')
        doc, = self.call('/docs', WORKER)['docs']
        self.tidied(doc, 甲一='# 甲一\n\n图书管理员写的摘要，价格谈到了三折。\n\n## 原文\n\n前半')
        self.call(f"/docs/{doc['id']}/move", WORKER, dict(project='仓库'))
        self.note('抄.md', '图书管理员写的摘要，价格谈到了三折。')
        self.assertIn(('blocked', '抄.md'), self.sync())

    def test_what_the_librarian_sorts_does_not_move_files_here(self):
        page = self.note('待整理/乱.md', '乱写的一篇')
        long = self.note('待整理/长.md', self.LONG('甲'))
        self.sync(fresh=True)
        for doc in self.call('/docs', WORKER)['docs']:
            self.call(f"/docs/{doc['id']}/move", WORKER, dict(folder='原文' if doc['title'] == '长' else '测量', title=f"理好的{doc['title']}"))
        before = mission_vault.stamp(page), mission_vault.stamp(long)
        self.assertEqual((self.sync(), self.sync(), mission_vault.stamp(page), mission_vault.stamp(long)), ([('pull', '待整理/乱.md')], [], *before))
        save(page, '又改了一句')
        save(long, self.LONG('乙'))
        self.assertEqual((self.sync(), self.titles(WORKER)), ([('push', '待整理/乱.md'), ('push', '待整理/长.md')], ['仓库/原文/理好的长', '仓库/测量/理好的乱']))

    def test_what_was_sorted_is_not_sent_again_from_another_computer(self):
        """扔进「待整理」的，图书管理员理好挪走了；换一台电脑、或者断开重新对，认得出是同一篇。"""
        words, long = '乱写的一篇，说托盘。', self.LONG('甲')
        self.note('待整理/乱.md', words)
        self.note('待整理/长.md', long)
        self.sync(fresh=True)
        docs = {doc['title']: doc['id'] for doc in self.call('/docs', WORKER)['docs']}
        for title, number in docs.items():
            self.call(f'/docs/{number}/move', WORKER, dict(folder='原文' if title == '长' else '测量'))
        folder, sync = self.other(WORKER)
        save(folder / '待整理/乱.md', words)
        save(folder / '待整理/长.md', long)
        save(folder / '待整理/别的.md', '没传过的')
        self.assertEqual([step for step in sync() if step[0] == 'new'], [('new', '待整理/别的.md')])
        self.assertEqual(len(self.titles(WORKER)), 3)
        mission_vault.sync(self.me(WORKER), 'site', self.store, self.folder, forget=True)
        self.sync(fresh=True)
        self.assertEqual(len(self.titles(WORKER)), 3)
        save(folder / '待整理/乱.md', words + '又添了一句')                              # 认上以后，改的照常传
        sync()
        self.assertIn('又添了一句', self.online(dict(id=docs['乱']), WORKER)['body'])

    def test_only_the_heap_is_synced(self):
        """对着的就是「待整理」这个文件夹：理好挪走了也还是它，本机再改照样传上去。"""
        page = self.note('乱.md', '乱写的一篇')
        self.sync(fresh=True, at_folder='待整理')
        doc, = self.call('/docs', WORKER)['docs']
        self.assertEqual(doc['folder'], '待整理')
        self.call(f"/docs/{doc['id']}/move", WORKER, dict(folder='测量', title='理好的'))
        self.sync()
        save(page, '乱写的一篇，又改了一句')
        self.sync()
        self.assertEqual((self.online(doc, WORKER)['body'], self.titles(WORKER), self.sync()), ('乱写的一篇，又改了一句', ['仓库/测量/理好的'], []))

    def test_a_change_to_one_that_left_the_folder_is_said(self):
        page = self.note('乱.md', '乱写的一篇')
        self.sync(fresh=True, at_folder='现场')
        doc, = self.call('/docs', WORKER)['docs']
        self.call(f"/docs/{doc['id']}/move", WORKER, dict(folder='测量'))
        save(page, '本机又改了一句')
        self.sync()
        self.assertIn('本机后来改的没有传', ' '.join(step.get('note', '') for step in self.full))
        self.assertEqual(page.read_text(encoding='utf-8'), '本机又改了一句')

    def test_long_notes_are_never_lost(self):
        """长短来回变、两个人、随便断：每段字都还在某处，说明从来不会写进本机的文件。"""
        with patch.object(library, 'BODY_LIMIT', 60):
            for seed in range(int(os.environ.get('SYNC_SEEDS', 12))):
                with self.subTest(seed=seed):
                    self.shuffle(seed, lambda dice: '长' * dice.choice([0, 0, 80, 300]), converge=False)

    def test_a_file_that_is_too_big_stays(self):
        self.note('长.md', self.LONG('甲'))
        self.note('别的.md', '照常')
        with patch('mission_vault.WHOLE', 1000):
            self.assertEqual(self.sync(fresh=True), [('blocked', '长.md'), ('new', '别的.md')])
        self.note('长.md', self.LONG('甲') + '密码：abc12345!')
        self.assertEqual(self.sync(), [('blocked', '长.md')])

    def test_breaking_off_and_going_on(self):
        for n in range(6):
            self.note(f'{n}.md', f'第 {n} 篇')
        for lost in (False, True):                                             # 没送到，和送到了、回话丢了
            calls, real = [], self.me(WORKER)

            def flaky(method, path, data=None):
                if method == 'POST' and path == '/docs':
                    calls.append(path)
                    if len(calls) == 3:
                        if lost:
                            real(method, path, data)
                        raise mission_cli.CLIError('断了', 'outcome_unknown', 5)
                return real(method, path, data)
            with self.assertRaises(mission_cli.CLIError):
                mission_vault.sync(flaky, 'site', self.store, self.folder, True, **({} if lost else dict(project='仓库', to='all')))
        self.sync()
        self.assertEqual((self.sync(), self.titles()), ([], [f'仓库/{n}' for n in range(6)]))
        self.assertEqual({doc['rev'] for doc in self.call('/docs')['docs']}, {1})

    def test_an_edit_during_the_sync_is_not_missed(self):
        doc = self.put('线上', '甲', folder='')
        page = self.note('乙.md', '一')
        real = self.me(WORKER)

        def busy(method, path, data=None):
            found = real(method, path, data)
            if path == '/docs' and method == 'POST':
                save(page, '传的时候又写了')
            if path == '/docs/read':
                save(self.folder / '甲.md', '正好在本机新建')
            return found
        mission_vault.sync(busy, 'site', self.store, self.folder, True, project='仓库', to='all')
        self.assertEqual(self.read('甲.md'), '正好在本机新建')
        self.assertEqual(self.sync(), [('push', '乙.md'), ('twin', '甲.md')])
        self.assertEqual(self.online(doc)['body'], '线上')

    def test_it_stays_inside_the_folder(self):
        self.put('坏', '..', folder='../../外面')
        outside = self.base / '外面'
        outside.mkdir()
        (self.folder / '现场').symlink_to(outside)
        self.put('x', '尺寸')
        self.put('y', '长' * 100, folder='')
        self.assertEqual([kind for kind, _ in self.sync(fresh=True)], ['blocked', 'fetch', 'fetch'])
        self.assertEqual((list(outside.iterdir()), self.sync(folder='')), ([], [('blocked', '现场/尺寸.md')]))
        self.assertTrue(all(len(Path(name).name.encode()) < 255 for name in files(self.folder)))

    def test_a_full_disk_or_locked_folder_keeps_the_old_copy(self):
        doc = self.put('一', '甲', folder='')
        self.sync(fresh=True)
        self.edit(doc, '二')
        real = mission_vault.write
        with patch('mission_vault.write', side_effect=lambda path, *more: (_ for _ in ()).throw(OSError(errno.ENOSPC, 'full')) if path.suffix == '.md' else real(path, *more)):
            self.assertEqual(self.sync(), [('blocked', '甲.md')])
        self.assertEqual((self.read('甲.md'), self.sync(), self.read('甲.md')), ('一\n', [('pull', '甲.md')], '二\n'))

    def test_one_at_a_time_and_a_broken_record(self):
        self.sync(fresh=True)
        with mission_vault.alone(self.store.with_suffix('.lock'), ''), self.assertRaisesRegex(mission_vault.Trouble, '另一个同步'):
            self.sync()
        self.store.write_text('{"site": {')
        with self.assertRaisesRegex(mission_vault.Trouble, '坏了'):
            self.sync()
        self.assertEqual(self.store.read_text(), '{"site": {')

    def test_folders_from_0_6_0_go_on(self):
        doc = self.put('一', '问-号', folder='')
        page = self.note('问-号.md', '一\n')
        self.store.parent.mkdir()
        self.store.write_text(json.dumps(dict(site={str(self.folder): dict(project='仓库', skip=['私人'], files={'问-号.md': dict(id=doc['id'], rev=1, stamp=mission_vault.stamp(page))})})))
        self.note('私人/x.md', 'x')
        self.assertEqual(self.sync(), [])
        self.note('新.md', '新')
        self.assertEqual((self.sync(), self.titles(OTHER)), ([('new', '新.md')], ['仓库/新', '仓库/问-号']))   # 以前传的就是全员

    def test_an_older_site_still_works(self):
        self.put('线上', '甲', folder='')
        self.note('乙.md', '本机')
        real = self.me(WORKER)

        def old(method, path, data=None):
            if path == '/docs/read':
                raise mission_cli.CLIError('没有', 'http_error', 4, 404)
            return real(method, path, data)
        mission_vault.sync(old, 'site', self.store, self.folder, True, project='仓库', to='all')
        self.assertEqual((self.read('甲.md'), self.titles()), ('线上\n', ['仓库/乙', '仓库/甲']))

    def test_nothing_anyone_wrote_is_ever_lost(self):
        for seed in range(int(os.environ.get('SYNC_SEEDS', 12))):
            with self.subTest(seed=seed):
                self.shuffle(seed)

    def tidied(self, doc, **pages):
        """图书管理员把一份原文拆成了几篇；返回编号。"""
        with connect(self.path, write=True) as db:
            row = db.execute('SELECT * FROM docs WHERE id=?', (doc['id'],)).fetchone()
            ids = []
            for title, body in pages.items():
                ids.append(library.add(db, row['user_id'], row['project'], row['folder'], title, body))
                db.execute('UPDATE docs SET made=1,closed=1 WHERE id=?', (ids[-1],))
                db.execute('INSERT INTO doc_sources (doc_id,source_id,name) VALUES (?,?,?)', (ids[-1], doc['id'], title))
        return ids

    def shuffle(self, seed, tail=lambda dice: '', converge=True):
        """两台电脑、两个人，随便改、随便断；每段字都还在某处，最后两边一样。"""
        dice, project, n, written = random.Random(seed), f'项目{seed}', 0, set()
        sides = [(uid, self.base / f'{seed}-{uid}', self.base / f'{seed}-{uid}.json') for uid in (WORKER, OTHER)]
        for _, folder, _ in sides:
            folder.mkdir()
        run = lambda uid, folder, store, mine=False: self.sync(uid=uid, folder=folder, store=store, mine=mine, project=project, to='all')
        for _ in range(30):
            uid, folder, store = dice.choice(sides)
            for _ in range(dice.randint(0, 3)):
                n += 1
                text, pages, act = f'第 {seed}-{n} 段' + tail(dice), sorted(folder.rglob('*.md')), dice.randint(0, 5)
                if act <= 1 or not pages:
                    save(folder / dice.choice(['', '夹', '夹/里']) / f'{dice.randint(0, 5)}.md', text) if not pages else None
                    if pages:
                        fresh = folder / dice.choice(['', '夹', '夹/里']) / f'新{n}.md'
                        save(fresh, text)
                    written.add(text)
                elif act <= 3:
                    page = dice.choice(pages)
                    written.discard(page.read_text(encoding='utf-8').strip())
                    save(page, text)
                    written.add(text)
                elif act == 4:
                    page = dice.choice(pages)
                    page.rename(page.with_name(f'改名{n}.md'))
                else:
                    page = dice.choice(pages)
                    written.discard(page.read_text(encoding='utf-8').strip())
                    page.unlink()
            self.hit(dice, lambda: run(uid, folder, store, dice.random() < .2))
            with connect(self.path) as db:
                kept = {row[0] for row in db.execute('SELECT body FROM doc_revs')}
            here = {path.read_text(encoding='utf-8').strip() for _, folder, _ in sides for path in folder.rglob('*.md')}
            attached = Path(self.path).parent / 'attach'                              # 换下来的原件留 7 天
            kept |= here | {path.read_text(encoding='utf-8').strip() for path in (attached.glob('*') if attached.exists() else ()) if path.name.isdecimal()}
            self.assertEqual(written - kept, set())
            self.assertEqual([text for text in here if not text.startswith('第 ')], [])
        for _ in range(4):
            for side in sides:
                run(*side, mine=True)
        left = [run(*side) for side in sides]
        if not converge:
            return
        self.assertEqual({kind for found in left for kind, _ in found} - {'gone'}, set())
        bodies = {row['id']: row for row in self.call(f'/docs?project={project}')['docs']}
        for _, folder, store in sides:
            for name, known in json.loads(store.read_text())['site'][str(folder)]['files'].items():
                if (folder / name).exists():
                    self.assertEqual((folder / name).read_text(encoding='utf-8').strip(), self.online(bodies[known['id']])['body'])

    hit = MachineTest.hit


class CommandTest(Fixture):
    """命令行走一遍：先让人看懂，--json 给程序。"""
    def setUp(self):
        super().setUp()
        server = make_server('127.0.0.1', 0, self.app, threaded=True)
        server.RequestHandlerClass.log_request = lambda *_: None
        threading.Thread(target=server.serve_forever, kwargs=dict(poll_interval=.02), daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.url = f'http://127.0.0.1:{server.server_port}'

    def run_cli(self, *args, uid=OWNER, code=0, json_out=True):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), patch.dict(os.environ, MISSION_TOKEN=self.tokens[uid]):
            got = mission_cli.main(['--server', self.url, '--config', str(self.base / f'{uid}.d/c.json'), *(['--json'] if json_out else []), *map(str, args)])
        self.err = err.getvalue()
        self.assertEqual(got, code, out.getvalue() + self.err)
        if not json_out:
            return out.getvalue() if not code else self.err
        result = json.loads(out.getvalue())
        return result.get('data', result.get('error'))

    def say(self, *args, **more):
        return self.run_cli(*args, json_out=False, **more)

    def test_the_library_from_the_command_line(self):
        doc = self.run_cli('vault', 'write', '仓库/现场/尺寸', '--body', '---\nstatus: 在做\n---\n托盘 40')['doc']
        self.assertEqual((doc['project'], doc['folder'], doc['seen_by'], self.titles(OTHER)), ('仓库', '现场', '全员', ['仓库/现场/尺寸']))   # 没写给谁，跟着项目
        self.assertIn('给 主负责人', self.say('vault', 'share', '仓库/现场', '--to', '主负责人'))
        self.assertIn('给 全员', self.say('vault', 'share', '仓库/现场', '--to', '全员'))
        self.run_cli('vault', 'write', doc['id'], '--rev', 1, '--body', '---\nstatus: 做完了\n---\n托盘 42', uid=WORKER)
        self.assertIn('现在是第 2 版', self.run_cli('vault', 'write', doc['id'], '--rev', 1, '--body', 'x', code=4)['message'])
        self.run_cli('vault', 'write', '仓库/账', '--body', '账', '--to', '主负责人', 'other')
        self.assertEqual(self.run_cli('vault')['folders'], [dict(at='仓库', docs=1, seen_by={'主负责人和 other': 1}), dict(at='仓库/现场', docs=1, seen_by={'全员': 1})])
        text = self.say('vault')
        self.assertIn('仓库/现场  1 篇  给全员', text)
        text = self.say('vault', 'ls', '仓库')
        self.assertIn('现场/  1 篇', text)
        self.assertIn('账', text)
        self.assertEqual(self.run_cli('vault', 'read', '仓库/现场/尺寸')['doc']['body'], '---\nstatus: 做完了\n---\n托盘 42')
        self.assertIn('托盘 40', self.say('vault', 'read', doc['id'], '--rev', 1))
        self.assertEqual([one['id'] for one in self.run_cli('vault', 'read', doc['id'], '仓库/账')['docs']], [doc['id'], doc['id'] + 1])
        self.assertEqual(self.run_cli('vault', 'read', doc['id'], doc['id'] + 1, uid=WORKER)['missing'], [doc['id'] + 1])
        self.assertEqual([one['title'] for one in self.run_cli('vault', 'search', '托盘', '--at', '仓库')['docs']], ['尺寸'])
        self.assertIn('没有找到', self.say('vault', 'search', '没写过的'))
        self.assertEqual([row['name'] for row in self.run_cli('vault', 'table', '仓库', '--where', 'status:做完了')['rows']], ['尺寸'])
        self.assertIn('状态：做完了', self.say('vault', 'table', '仓库', '--sort=-name'))
        self.run_cli('vault', 'move', '仓库/现场/尺寸', '--at', '小车/测量', '--title', '大小')
        self.assertIn('小车/测量/大小', self.titles())
        self.run_cli('vault', 'put-away', doc['id'])
        self.assertIn('大小', self.say('vault', 'ls', '--shelved'))
        self.assertIn('放回来了', self.say('vault', 'put-away', doc['id'], '--back'))
        for bad in (('vault', 'read', '没有/这篇'), ('vault', 'write', '没写项目', '--body', 'x'), ('vault', 'share', doc['id'], '--to', '没这个人'),
                    ('vault', 'share', doc['id'], '--to', '全员', 'other'), ('vault', 'move', doc['id'])):
            self.assertEqual(self.run_cli(*bad, code=2)['code'], 'input_error')

    def test_what_it_prints_can_be_used_as_it_is(self):
        task = self.call('/tasks', data=dict(self.data, project='仓库'), status=201)
        self.call('/docs', data=dict(task_id=task['id'], body='背景'), status=201)
        one = self.run_cli('vault', 'write', '仓库/现场/尺寸', '--body', '---\nstatus: 在做\n---\n40', '--to', '全员')['doc']
        two = self.run_cli('vault', 'write', '仓库/现场/计划', '--body', '看 [[尺寸]]', '--to', '主负责人')['doc']
        self.assertIn('仓库/任务的上下文  1 篇', self.say('vault'))
        self.assertIn('背景', self.say('vault', 'ls', '仓库/任务的上下文'))
        self.assertIn('仓库/现场/尺寸', self.say('vault', 'ls', '仓库/现场'))
        self.assertIn('状态：在做', self.say('vault', 'table', '仓库', '--where', '状态:在做'))
        self.assertIn('没有对得上的', self.say('vault', 'table', '仓库', '--where', '状态:没有这种'))
        self.assertIn('属性:值', self.say('vault', 'table', '仓库', '--where', '没冒号', code=4))
        text = self.say('vault', 'share', '仓库/现场', '--to', '全员')
        self.assertIn('改了 1 篇。另外 1 篇本来就是这样', text)
        self.assertEqual((f"资料 {two['id']}" in text, f"资料 {one['id']}" in text), (True, False))
        self.assertIn(f"旧名字，那里的链接要跟着改：资料 {two['id']}「计划」", self.say('vault', 'move', one['id'], '--title', '托盘尺寸'))

    def test_notes_go_along_with_the_tasks(self):
        folder, big = self.base / '笔记', self.call('/tasks', data=dict(self.data, title='做小车', kind='team', project='仓库', join_self=True), status=201)
        save(folder / '尺寸.md', '40')
        told = self.run_cli('task', 'comment', big['id'], '--body', '在量')
        self.assertIn('mission vault sync <本机文件夹> --at 仓库', told['notes']['next'])   # 没对过文件夹：任务照办，只说一声
        self.assertIn('还没有对上', self.say('task', 'comment', big['id'], '--body', '还在量'))
        self.run_cli('vault', 'sync', folder, '--at', '仓库', '--yes')
        save(folder / '接线.md', '红线接一号口')
        save(folder / '登录.md', '密码：abcd1234efgh')
        self.put('队友写的', '相机', folder='', uid=WORKER)
        done = self.run_cli('task', 'deliver', big['id'], '--body', '接好了')
        self.assertEqual((done['notes']['sent'], done['notes']['fetched'], [one['file'] for one in done['notes']['left']]), (1, 1, ['登录.md']))
        self.assertIn('仓库/接线', self.titles(OTHER))
        self.assertTrue((folder / '相机.md').is_file())
        self.assertNotIn('仓库/登录', self.titles())
        save(folder / '接线.md', '红线接二号口')
        text = self.say('context', big['id'], '--body', '做到接线了')
        self.assertIn('传上去 1 篇', text)
        self.assertIn('没动：登录.md', text)
        self.assertNotIn('notes', self.run_cli('task', 'show', big['id']))              # 只是看看，不动笔记
        elsewhere = self.run_cli('task', 'create', '--title', '别的项目', '--requirements', '能用', '--deadline', self.data['deadline'], '--project', '厨房', '--tag', '讲解')
        self.assertIn('--at 厨房', elsewhere['notes']['next'])
        self.assertNotIn('notes', self.run_cli('task', 'create', '--title', '没有项目', '--requirements', '能用', '--deadline', self.data['deadline'], '--tag', '讲解'))
        before = len(self.run_cli('task', 'show', big['id'])['deliveries'])
        with patch.object(mission_vault, 'sync', side_effect=mission_cli.CLIError('网断了。', 'network_error', 5)):   # 笔记没对成，任务那边不能说没办成
            self.assertEqual(self.run_cli('task', 'deliver', big['id'], '--body', '又一批')['notes']['left'], [dict(file=str(folder.resolve()), note='网断了，没有对完。做好的都记下了，下次会接着来，不会重复传')])
        self.assertEqual(len(self.run_cli('task', 'show', big['id'])['deliveries']), before + 1)

    def test_a_project_is_seen_and_changed_as_a_whole(self):
        self.run_cli('leads', '--set', 'owner')
        big = self.call('/tasks', data=dict(self.data, title='做小车', kind='team', project='仓库'), status=201)
        folder = self.base / '笔记'
        save(folder / '尺寸.md', '40')
        self.run_cli('vault', 'sync', folder, '--at', '仓库', '--yes')
        self.assertIn('仓库  大家都能看', self.say('project', '仓库', uid=OTHER))
        self.assertIn('1 个任务开着  1 篇资料', self.say('project', uid=OTHER))
        self.assertIn('只有owner能改', self.run_cli('project', '仓库', '--private', uid=OTHER, code=4)['message'])
        text = self.say('project', '仓库', '--private', '--with', 'worker')
        self.assertIn('私密，只给：owner、worker', text)
        self.assertIn('1 个任务、1 篇资料跟着改了', text)
        self.assertEqual((self.titles(OTHER), self.titles(WORKER)), ([], ['仓库/尺寸']))
        self.assertEqual(self.run_cli('project', '仓库', uid=OTHER, code=4)['message'], self.run_cli('project', '没有的', uid=OTHER, code=4)['message'])
        self.assertEqual(self.run_cli('project', uid=OTHER)['projects'], [])
        save(folder / '接线.md', '红线')                                        # 新写的也只给项目里的人
        shown = self.run_cli('project', '仓库')
        self.assertEqual((shown['notes']['sent'], [task['id'] for task in shown['tasks']], self.titles(OTHER)), (1, [big['id']], []))
        self.assertEqual({doc['title']: doc['seen_by'] for doc in self.call('/docs')['docs']}, {'尺寸': '「仓库」里的人', '接线': '「仓库」里的人'})
        save(folder / '接线.md', '---\nshare: all\n---\n红线')                  # 私密项目里的全员就是项目里的人
        self.assertEqual((self.run_cli('project', '仓库')['notes']['sent'], self.titles(OTHER)), (1, []))
        save(folder / '接线.md', '---\nshare: leads\n---\n红线')
        self.run_cli('vault', 'sync', '--yes')
        self.assertEqual((self.titles(WORKER), self.run_cli('vault', 'sync')['sync'][0]['steps']), (['仓库/尺寸'], []))
        self.assertIn('1 个任务、1 篇资料跟着改了', self.say('project', '仓库', '--public'))
        self.assertEqual(self.titles(OTHER), ['仓库/尺寸'])
        for wrong in (('project', '--private'), ('project', '--with', 'worker'), ('project', '仓库', '--with', 'worker'), ('project', '仓库', '--public', '--with', 'worker')):
            self.run_cli(*wrong, code=2)
        self.run_cli('project', '仓库', '--private', '--with', 'worker')
        text = self.say('project', '仓库', '--with', 'other')                             # 加一个人，原来的还在
        self.assertIn('私密，只给：other、owner、worker', text)
        self.assertIn('新加了：other', text)
        self.assertIn('本来就是这样，没动', self.say('project', '仓库', '--private'))
        self.assertIn('去掉了，看不到了：worker', self.say('project', '仓库', '--without', 'worker'))
        self.assertIn('去不掉', self.run_cli('project', '仓库', '--without', 'owner', code=2)['message'])
        self.assertIn('没有「仓厍」这个项目', self.run_cli('project', '仓厍', '--private', code=4)['message'])
        self.assertIn('整个「车库」都只给这些人看了', self.say('task', 'create', '--title', '修车库', '--requirements', '能用', '--deadline', self.data['deadline'], '--kind', 'team',
                                                       '--project', '车库', '--tag', '讲解', '--viewer', WORKER))

    def carrying(self, *files, project='仓库', at=None, **more):
        """一个大任务，和一个对好了的文件夹。"""
        big = self.call('/tasks', data=dict(self.data, title='做小车', kind='team', project=project, **more), status=201)
        folder = self.base / '笔记'
        for name in files:
            save(folder / name, f'{name} 写的东西')
        self.run_cli('vault', 'sync', folder, '--at', at or project, '--yes')
        return big['id'], folder

    def test_delegated_create_and_split_carry_notes_once_but_calendar_does_not(self):
        _, folder = self.carrying('清单.md')
        save(folder / '清单.md', '更新清单')
        root = self.run_cli('task', 'create', '--kind', 'team', '--assignee', WORKER,
                            '--title', '准备会场', '--project', '仓库', '--tag', '讲解',
                            '--deadline', self.data['deadline'], '--requirements', '交清单')
        self.assertEqual([m['id'] for m in root['members']], [WORKER])
        self.assertEqual(root['notes']['sent'], 1)
        save(folder / '场地.md', '今天量了场地')
        piece = self.run_cli('task', 'split', root['id'], '--member', WORKER, '--title', '量高度',
                             '--tag', '讲解', '--kind', 'light-normal', '--body', '记录')
        self.assertEqual([m['id'] for m in piece['members']], [WORKER])
        self.assertEqual(piece['notes']['sent'], 1)
        save(folder / '尺寸.md', '高度为三米')
        self.assertNotIn('notes', self.run_cli('task', 'calendar', '--project', '仓库'))
        self.assertNotIn('仓库/尺寸', self.titles())
        result = self.run_cli('note', '测量完成', '--task', piece['id'])
        self.assertEqual(result['notes']['sent'], 1)

    def test_the_task_is_done_whatever_happens_to_the_notes(self):
        big, folder = self.carrying('尺寸.md')
        store = self.base / f'{OWNER}.d' / 'library.json'
        good, comment = store.read_text(encoding='utf-8'), lambda: self.run_cli('task', 'comment', big, '--body', '在量')['notes']
        for wrong in (b'{"a', b'[]', b'\xff\xfe{', json.dumps({self.url: {str(folder): {'files': {}}}}).encode(), json.dumps({self.url: 3}).encode()):
            store.write_bytes(wrong)
            self.assertEqual(len(comment()['left']), 1, wrong)
        store.write_text(good, encoding='utf-8')
        for trouble in (KeyboardInterrupt, RuntimeError('没想到的'), OSError('盘坏了')):
            with patch.object(mission_vault, 'plan', side_effect=trouble):
                self.assertEqual(len(comment()['left']), 1)
        before = self.titles()
        (folder / '尺寸.md').rename(self.base / '先挪开.md')                          # 硬盘没挂上：一句话，不一篇篇劝人收起来
        self.assertEqual([one['note'] for one in comment()['left']], ['文件夹现在是空的，没有动线上的'])
        (self.base / '先挪开.md').rename(folder / '尺寸.md')
        folder.chmod(0)
        try:
            self.assertEqual([one['note'] for one in comment()['left']], ['文件夹打不开，没有动线上的'])
        finally:
            folder.chmod(0o700)
        folder.rename(self.base / '拔了')
        self.assertEqual([one['note'] for one in comment()['left']], ['文件夹不在了，没有动线上的'])
        self.assertEqual(self.titles(), before)

    def test_a_cut_in_the_middle_says_how_far_it_got(self):
        big, folder = self.carrying('尺寸.md')
        for n in range(4):
            save(folder / f'新{n}.md', f'第 {n} 篇写的东西')
        more = self.base / '另一个'
        save(more / '别的.md', '另一个文件夹')
        self.run_cli('vault', 'sync', more, '--at', '仓库/别处', '--yes')
        real, sent, tried = mission_cli.Client.call, [], []

        def call(client, method, path, data=None, **rest):
            tried.append(path)
            if method == 'POST' and path == '/docs':
                if len(sent) == 2:
                    raise mission_cli.CLIError('写入结果未知', 'outcome_unknown', 5)
                sent.append(path)
            return real(client, method, path, data, **rest)
        with patch.object(mission_cli.Client, 'call', call):
            notes = self.run_cli('task', 'comment', big, '--body', '在量')['notes']
        self.assertEqual((notes['sent'], notes['to'], len(notes['left'])), (2, ['全员'], 1))       # 断了就不再试别的文件夹
        self.assertIn('网断了，没有对完', notes['left'][0]['note'])
        self.assertEqual(sum('/project?' in path for path in tried), 1)
        text = self.say('task', 'comment', big, '--body', '又在量')
        self.assertIn('传上去 2 篇（新的给全员看）', text)
        self.assertEqual(len([name for name in self.titles() if '新' in name]), 4)

    def test_a_folder_paired_in_another_spelling(self):
        big, folder = self.carrying('一.md', project='Robot', at='robot')
        self.assertEqual((self.titles(), self.run_cli('vault', 'sync')['sync'][0]['at']), (['Robot/一'], 'Robot'))
        self.run_cli('project', 'robot', '--private', '--with', 'worker')
        save(folder / '二.md', '第二篇写的东西')
        self.put('队友写的', '三', project='Robot', folder='', uid=WORKER)
        notes = self.run_cli('task', 'comment', big, '--body', '在量')['notes']
        self.assertEqual((notes['sent'], notes['fetched'], notes['to'], files(folder)), (1, 1, ['「Robot」里的人'], ['一.md', '三.md', '二.md']))
        self.assertEqual(self.run_cli('vault', 'sync', folder, '--at', 'ROBOT', '--yes')['sync'][0]['steps'], [])

    def test_all_projects_in_one_folder_with_a_private_one(self):
        words = '机械臂的底座离桌边四十二厘米整'
        self.run_cli('leads', '--set', 'owner')
        self.call('/tasks', data=dict(self.data, title='做小车', kind='team', project='仓库', private=True, viewers=[WORKER]), status=201)
        root = self.base / '全部'
        save(root / '仓库/尺寸.md', words)
        save(root / '厨房/菜.md', '西红柿炒鸡蛋')
        self.run_cli('vault', 'sync', root, '--at', '/', '--yes')
        save(root / '仓库/说明.md', words + '。另外补一句')                           # 同一个项目里引用，不用问
        save(root / '厨房/抄.md', words)                                             # 抄到大家都看得到的项目，停下来问
        listed = self.run_cli('vault', 'sync')['sync'][0]
        self.assertIn('私密项目里的只给项目里的人', listed['to'])
        notes = self.run_cli('project', '仓库')['notes']
        self.assertEqual((notes['sent'], notes['to'], [one['file'] for one in notes['left']]), (1, ['「仓库」里的人'], ['厨房/抄.md']))
        self.assertEqual(self.titles(OTHER), ['厨房/菜'])

    def test_a_question_follows_who_can_see_it_now(self):
        words = '机械臂的底座离桌边四十二厘米整'
        self.run_cli('leads', '--set', 'owner')
        self.carrying('先有的.md', private=True, viewers=[WORKER])
        self.call('/tasks', data=dict(self.data, title='做饭', kind='team', project='厨房'), status=201)
        yard = self.base / '厨房'
        save(yard / '菜.md', '西红柿炒鸡蛋')
        self.run_cli('vault', 'sync', yard, '--at', '厨房', '--yes')
        save(self.base / '笔记' / '尺寸.md', words)
        save(self.base / '笔记' / '账.md', '---\nshare: leads\n---\n这个月一共花了四万二千元')
        self.run_cli('project', '仓库')
        save(yard / '搬来.md', words + '。这边也这样装')
        save(self.base / '笔记' / '小结.md', '这个月一共花了四万二千元。其他照旧')
        ask = lambda project: {one['file']: one['note'] for one in self.run_cli('project', project)['notes']['left']}
        self.assertIn('那篇只给「仓库」里的人看，这篇要给全员看', ask('厨房')['搬来.md'])
        self.assertIn('那篇只给主负责人看，这篇要给「仓库」里的人看', ask('仓库')['小结.md'])
        self.run_cli('project', '仓库', '--public')
        self.assertIn('那篇只给主负责人看，这篇要给全员看', ask('仓库')['小结.md'])          # 说的是现在会给谁
        self.assertEqual((ask('厨房'), '厨房/搬来' in self.titles(OTHER), '仓库/小结' in self.titles(OTHER)), ({}, True, False))      # 原来那篇公开了，不用再问
        self.run_cli('project', '仓库', '--private')
        self.run_cli('project', '仓库')
        self.run_cli('project', '仓库', '--public')                                         # 又公开了，这台电脑还没对过那个文件夹
        save(yard / '又一篇.md', words + '。再装一台')
        self.assertEqual((ask('厨房'), '厨房/又一篇' in self.titles(OTHER)), ({}, True))

    def test_put_away_notes_are_looked_up_together(self):
        big, folder = self.carrying(*(f'{n}.md' for n in range(8)))
        for doc in self.call('/docs')['docs']:
            self.call(f"/docs/{doc['id']}/shelve", data=dict(away=True))
        real, asked = mission_cli.Client.call, []

        def call(client, method, path, data=None, **rest):
            asked.append(path)
            return real(client, method, path, data, **rest)
        with patch.object(mission_cli.Client, 'call', call):
            notes = self.run_cli('task', 'comment', big, '--body', '在量')['notes']
        self.assertEqual((len(notes['left']), notes['more']), (5, 3))
        self.assertIn('收起来了', notes['left'][0]['note'])
        self.assertLess(len(asked), 8, asked)

    def test_leads(self):
        self.assertIn('owner', self.say('leads', uid=OTHER))
        self.assertEqual(self.run_cli('leads', '--set', 'owner', 'worker')['leads'], [dict(id=1, name='owner'), dict(id=2, name='worker')])
        self.run_cli('leads', '--set', 'other', uid=OTHER, code=4)

    def test_a_folder_is_set_once(self):
        folder = self.base / '笔记'
        for n in range(15):
            save(folder / '日志' / f'{n}.md', f'第 {n} 篇')
        save(folder / '尺寸.md', '40')
        self.assertIn('--at', self.run_cli('vault', 'sync', folder, code=2)['message'])
        text = self.say('vault', 'sync', folder, '--at', '仓库/现场', '--skip', '3')
        for part in ('↔  仓库/现场    新传的给：全员', '新的，传上去（15 篇）', '日志/  14 篇', '最外层  1 篇', '--yes'):
            self.assertIn(part, text)
        self.assertEqual(self.titles(), [])
        self.run_cli('vault', 'sync', folder, '--at', '仓库/现场', '--skip', '3', '--yes')
        self.assertEqual((len(self.titles()), len(self.titles(OTHER)), self.run_cli('vault', 'sync')['sync'][0]['steps']), (15, 15, []))
        self.assertIn('两边一样', self.say('vault', 'sync'))
        save(folder / '尺寸.md', '42')
        self.assertEqual(self.say('vault', 'sync', '--yes').count('尺寸.md'), 1)
        self.assertEqual(self.run_cli('doc', 'sync', folder)['sync'][0]['to'], '全员')   # 旧写法也听记住的
        self.assertIn('mission vault', self.err)
        self.assertIn('都还在', self.say('vault', 'sync', folder, '--forget'))
        self.assertIn('还没有对过', self.say('vault', 'sync'))
        self.run_cli('vault', 'sync', '--at', '仓库', code=2)

    def test_anything_can_be_dropped_in(self):
        heap = self.base / '一堆'
        save(heap / '想法.txt', '先量托盘')
        save(heap / '子/想法.md', '再量货架')
        save(heap / '子/密.txt', '好\n密码：abc12345!')
        save(heap / '.藏着', 'x')
        (heap / '图.png').write_bytes(b'\x89PNG\0\0')
        self.assertIn('--at', self.run_cli('vault', 'drop', heap, code=2)['message'])
        self.assertIn('没有这个文件', self.run_cli('vault', 'drop', heap / '没有', '--at', '仓库', code=2)['message'])
        found = self.run_cli('vault', 'drop', heap, '--at', '仓库')
        self.assertEqual((found['at'], found['to'], sorted((step['kind'], Path(step['file']).name, step['folder']) for step in found['dropped'])),
                         ('仓库/待整理', '全员', [('blocked', '密.txt', '待整理/一堆/子'), ('new', '图.png', '待整理/一堆'), ('new', '想法.md', '待整理/一堆/子'), ('new', '想法.txt', '待整理/一堆')]))
        self.assertNotIn('abc12345', str(found))
        self.assertEqual((len(self.titles()), len(self.titles(OTHER))), (3, 3))                       # 不写给谁看，就跟着项目
        text = self.say('vault', 'drop', heap / '想法.txt', '--at', '仓库/现场', '--to', '主负责人')     # 写了文件夹就放那里
        self.assertIn('放在 现场，给 主负责人', text)
        self.assertNotIn('仓库/现场/想法', self.titles(OTHER))
        again = self.run_cli('vault', 'drop', heap, '--at', '仓库')['dropped']                      # 再运行一次，不会多出来
        self.assertEqual((sorted(step['kind'] for step in again), len(self.titles())), (['blocked', 'same', 'same', 'same'], 4))
        save(heap / '想法.txt', '又写了别的')                                                        # 改过的算另一份，不盖掉上次的
        self.run_cli('vault', 'drop', heap / '想法.txt', '--at', '仓库/现场')
        self.assertIn('仓库/现场/想法 (2)', self.titles())

    def test_what_is_dropped_in_is_checked_for_private_words(self):
        folder = self.base / '笔记'
        save(folder / '私.md', '供应商私下答应再降百分之七的价格。')
        self.run_cli('vault', 'sync', folder, '--at', '账', '--to', '主负责人', '--yes')
        heap = self.base / '一堆'
        save(heap / '抄.txt', '听说供应商私下答应再降百分之七的价格。\n供应商私下答应再降百分之七的价格。')
        found, = self.run_cli('vault', 'drop', heap / '抄.txt', '--at', '仓库', '--to', '全员')['dropped']
        self.assertEqual((found['kind'], self.titles(OTHER)), ('blocked', []))
        self.assertIn('「私」的内容', found['note'])
        self.assertEqual(self.run_cli('vault', 'drop', heap / '抄.txt', '--at', '仓库', '--to', '主负责人')['dropped'][0]['kind'], 'new')       # 只给主负责人就没关系
        save(heap / '想好了.md', '---\nshare: all\n---\n供应商私下答应再降百分之七的价格。')
        self.assertEqual(self.run_cli('vault', 'drop', heap / '想好了.md', '--at', '仓库', '--to', '全员')['dropped'][0]['who'], '全员')

    def test_asking_the_librarian_to_tidy(self):
        doc = self.run_cli('vault', 'write', '仓库/现场/长的', '--body', '一段原文。' * 2000)['doc']
        self.assertIn(f"排上队了，图书管理员有空就理：资料 {doc['id']}", self.say('vault', 'tidy', '仓库/现场'))
        self.assertIn('以后不整理了', self.say('vault', 'tidy', doc['id'], '--never'))
        self.assertIn('看着办', self.say('vault', 'tidy', doc['id'], '--auto'))
        with connect(self.path, write=True) as db:
            db.execute("INSERT INTO doc_guides (doc_id,rev,summary,points,updated_at) VALUES (?,1,'讲托盘的尺寸','[{\"text\": \"托盘 40 厘米\", \"page\": \"拆出来的\"}]','2026-01-01')", (doc['id'],))
            made = library.add(db, OWNER, '仓库', '现场', '拆出来的', '一段')
            db.execute('UPDATE docs SET made=1,closed=1 WHERE id=?', (made,))
            db.execute("INSERT INTO doc_sources (doc_id,source_id,name) VALUES (?,?,'拆出来的')", (made, doc['id']))
        text = self.say('vault', 'read', doc['id'])
        self.assertLess(text.index('托盘 40 厘米'), text.index('一段原文'))                          # 先给导读
        self.assertIn(f'资料 {made}「拆出来的」', text)
        self.assertIn(f"来自资料 {doc['id']}", self.say('vault', 'read', made))
        self.assertIn('--pages', self.say('vault', 'put-away', doc['id']))
        self.assertEqual(self.titles(), ['仓库/现场/拆出来的'])
        self.say('vault', 'put-away', doc['id'], '--back')
        self.say('vault', 'put-away', doc['id'], '--pages')
        self.assertEqual(self.titles(), [])

    def made(self, source, title, body='一段', folder='现场'):
        with connect(self.path, write=True) as db:
            number = library.add(db, OWNER, '仓库', folder, title, body)
            db.execute('UPDATE docs SET made=1,closed=1 WHERE id=?', (number,))
            db.execute('INSERT INTO doc_sources (doc_id,source_id,name) VALUES (?,?,?)', (number, source, title))
        return number

    def test_a_name_that_means_two_is_not_guessed(self):
        docs = [self.put(title=title) for title in ('尺寸', '别的')]
        twin = self.put(title='暂名')
        with connect(self.path, write=True) as db:
            db.execute("UPDATE docs SET title='尺寸' WHERE id=?", (twin['id'],))
        said = self.run_cli('vault', 'tidy', '仓库/现场/尺寸', code=2)['message']
        for number in (docs[0]['id'], twin['id']):
            self.assertIn(str(number), said)
        self.run_cli('vault', 'put-away', '仓库/现场/尺寸', code=2)
        self.assertEqual(len(self.titles()), 3)

    def test_a_whole_folder_skips_what_needs_no_tidying(self):
        """说了哪几篇，就是哪几篇：整理出来的、已经理好的不再从头理。"""
        done, fresh = self.put('理过的', '理过的'), self.put('没理的', '没理的')
        made = self.made(done['id'], '拆出来的')
        self.guide(done, '讲托盘的')
        self.assertEqual(self.run_cli('vault', 'tidy', '仓库/现场')['ids'], [fresh['id']])
        text = self.say('vault', 'tidy', '仓库/现场', '--never')
        self.assertTrue(str(done['id']) in text and str(fresh['id']) in text and str(made) not in text, text)
        self.assertEqual(self.run_cli('vault', 'tidy', done['id'])['ids'], [done['id']])     # 写了编号的就是要从头理
        with connect(self.path, write=True) as db:
            db.execute('DELETE FROM doc_guides')
            db.execute("UPDATE docs SET tidy=''")
            db.execute("INSERT INTO doc_guides (doc_id,rev,summary,points,updated_at) SELECT id,rev,'好','[]','2026-01-01' FROM docs")
        self.assertIn('没有要整理的', self.say('vault', 'tidy', '仓库/现场'))

    def test_who_wrote_it_is_said_right(self):
        raw = self.put('原文的话', '原文那篇')
        made = self.made(raw['id'], '拆出来的')
        text = self.say('vault', 'read', made)
        self.assertIn('图书管理员整理', text)
        self.assertNotIn('经 AI', text)
        self.assertEqual(text.count('图书管理员整理'), 1)
        folder = self.base / '笔记'
        save(folder / '一.md', '一')
        self.assertIn('图书管理员整理的', self.say('vault', 'sync', folder, '--at', '仓库', '--made'))

    def test_a_picture_is_not_listed_as_a_note(self):
        item = self.call('/attachments', OWNER, dict(name='照片.png', size=3), 201)
        self.me(OWNER)('POST', f"/attachments/{item['id']}/bytes?at=0", blob=b'abc')
        self.call('/docs', OWNER, dict(file=item['id'], project='仓库'), 201)
        folder = self.base / '笔记'
        save(folder / '一.md', '一')
        steps = self.run_cli('vault', 'sync', folder, '--at', '仓库')['sync'][0]['steps']
        self.assertIn('待整理/照片.png', [step['file'] for step in steps])
        self.assertNotIn('待整理/照片.md', [step['file'] for step in steps])

    def test_the_keeper_writes_back_as_the_member_who_logged_in(self):
        key = self.base / 'key'
        key.write_text(self.key)
        doc, root = self.put('一'), self.base / '库'
        keeper = ('keeper', '--dir', root, '--key-file', key, '--once')
        self.assertEqual(self.run_cli(*keeper, '--write', uid=WORKER)['vault']['got'], 1)
        save(root / '全员/仓库/现场/尺寸.md', '二')
        self.assertEqual(self.run_cli(*keeper, '--write', uid=WORKER)['vault']['sent'], ['全员/仓库/现场/尺寸.md'])
        self.assertEqual(self.online(doc)['writer'], 'worker')
        self.tokens[OTHER] = 'nobody'
        self.run_cli(*keeper, '--write', uid=OTHER, code=3)
        save(root / '.网站', '别处')
        self.assertIn('.网站', self.run_cli(*keeper, code=2)['message'])


if __name__ == '__main__':
    unittest.main()
