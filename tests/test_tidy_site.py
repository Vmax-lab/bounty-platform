"""闲着时的整理，网站这一边：挑哪份、收下几篇和导读、谁看得到、人动过以后怎么办、资料库的原件。"""
import base64
import contextlib
import gzip
import json
import random
import re
import sqlite3
import tracemalloc
from datetime import datetime, timedelta, timezone
from pathlib import Path

from bounty import archive, attach, cleanup, library, private, progress, projects, tidy, vault, work
from bounty.db import connect, initialize
from bounty.service import InvalidAction, edit_task
from tests import test_attachments, test_vault_site

CANARY = '夜航灯塔七七四'
pack = lambda text: base64.b64encode(gzip.compress(text.encode())).decode()
before = lambda **gap: (datetime.now(timezone.utc) - timedelta(**gap)).isoformat(timespec='seconds')


class Fixture(test_attachments.Fixture):
    """1 是主负责人，2 写东西，3 是旁人。"""
    def setUp(self):
        super().setUp()
        library.set_leads(self.path, None, [1])

    def sql(self, statement, *values):
        with connect(self.path, write=True) as db:
            return [dict(row) for row in db.execute(statement, values)]

    def settle(self):
        """当作都放了一天。"""
        self.sql('UPDATE docs SET updated_at=?', before(days=1))
        self.sql("UPDATE doc_guides SET updated_at=? WHERE rev>0", before(days=1))

    def put(self, body='字' * 9000, title='周会记录', uid=2, **extra):
        doc_id = library.save(self.path, uid, body, title, extra.pop('project', '仓库盘点'), **extra)
        self.settle()
        return doc_id

    def doc(self, doc_id, uid=1):
        return self.ask('GET', f'/docs/{doc_id}', uid)['doc']

    def sees(self, uid):
        return {doc['id'] for doc in self.ask('GET', '/docs', uid)['docs']}

    def line(self):
        return self.machine('/tidy/next')['next']

    def page(self, doc_id, title, body='摘要\n\n## 原文\n\n托盘 42 厘米。', rev=1, folder='现场', **extra):
        return self.machine(f'/tidy/{doc_id}/page', dict(rev=rev, title=title, folder=folder, body_gz=pack(body)), **extra)

    def finish(self, doc_id, *titles, rev=1, folder='现场', points=(), **extra):
        return self.machine(f'/tidy/{doc_id}/done', dict(rev=rev, summary='讲盘点怎么定。', points=list(points), titles=list(titles), folder=folder, left_out=2), **extra)

    def split(self, doc_id, *titles, rev=1, **extra):
        made = [self.page(doc_id, title, rev=rev, **extra)['doc_id'] for title in titles]
        self.finish(doc_id, *titles, rev=rev, points=[dict(text=f'{title}定了', page=title) for title in titles])
        return made

    def enclose(self, text='托盘 42 厘米', name='图纸.pdf', uid=2, sent=True, **extra):
        """传一份原件，建一篇带着它的。"""
        file_id = self.upload(text.encode(), name, uid)
        doc = self.ask('POST', '/docs', uid, dict(dict(file=file_id, project='仓库盘点'), **extra), status=201)['doc']
        if sent:
            self.take(file_id)
        self.settle()
        return doc['id'], file_id

    def filed(self, file_id, text='托盘 42 厘米', title='托盘图纸', folder='说明书'):
        self.assertEqual(self.machine('/filing/next')['next']['id'], file_id)
        given = self.machine(f'/filing/{file_id}/text', dict(text=text[:attach.TEXT_LIMIT], total=len(text)))
        if given['messages']:
            return self.machine(f'/filing/{file_id}/done', dict(title=title, folder=folder, summary='讲托盘。', points=['42 厘米']))['doc_id']


class FlowTest(Fixture):
    def test_split_then_changed_then_split_again(self):
        doc_id = self.put(folder='现场')
        item = self.line()
        self.assertEqual({key: item[key] for key in ('id', 'rev', 'name', 'project', 'folder', 'old', 'file')},
                         dict(id=doc_id, rev=1, name='周会记录', project='仓库盘点', folder='现场', old=[], file=None))
        self.assertEqual((item['folders'], item['about'], item['rules']['limit'], self.line()), (['现场'], 'worker 写的，项目：仓库盘点', library.BODY_LIMIT, item))
        first = self.page(doc_id, '托盘尺寸')
        self.assertEqual((self.page(doc_id, '托盘尺寸'), first['kept']), (first, False))
        self.assertNotIn(first['doc_id'], self.sees(1))                                 # 没交齐之前不露出来
        self.assertIn('还有 1 篇没交上来', self.finish(doc_id, '托盘尺寸', '供应商', status=400)['error']['message'])
        second = self.page(doc_id, '供应商')['doc_id']
        self.finish(doc_id, '托盘尺寸', '供应商', points=[dict(text='42 厘米', page='托盘尺寸'), dict(text='两家', page='没有的')])
        shown = self.doc(doc_id, 3)
        self.assertEqual((shown['tidy'], shown['made'], shown['source'], [one['id'] for one in shown['pages']]), (dict(state='done', text='整理好了'), False, None, [first['doc_id'], second]))
        self.assertEqual(shown['guide'], dict(summary='讲盘点怎么定。', rev=1, left_out=2,
                                              points=[dict(text='42 厘米', page='托盘尺寸', doc_id=first['doc_id']), dict(text='两家', page='', doc_id=None)]))
        one = self.doc(first['doc_id'], 3)
        self.assertEqual((one['made'], one['source'], one['rev'], one['writer'], one['seen_by'], one['tidy']['state']), (True, doc_id, 1, 'worker', '全员', ''))
        self.finish(doc_id, '托盘尺寸', '供应商')                                          # 回执丢了再交一遍，没关系
        self.assertIsNone(self.line())
        library.save(self.path, 2, '新的' * 5000, doc_id=doc_id, rev=1)
        self.assertEqual(self.doc(doc_id)['tidy']['state'], 'stale')
        self.assertIn('原文又改了', self.page(doc_id, '托盘尺寸', status=400)['error']['message'])
        self.assertIn('原文又改了', self.finish(doc_id, '托盘尺寸', status=400)['error']['message'])
        self.assertIsNone(self.line())                                                  # 刚改过，先等等
        self.sql('UPDATE docs SET updated_at=?', before(hours=1))
        self.assertIsNone(self.line())                                                  # 今天理过了
        self.settle()
        self.assertEqual((self.line()['rev'], self.line()['old']), (2, ['托盘尺寸', '供应商']))
        self.assertEqual(self.page(doc_id, '托盘尺寸', '换了', rev=2)['doc_id'], first['doc_id'])
        third = self.split(doc_id, '托盘尺寸', '货架', rev=2)[1]
        self.assertEqual([self.doc(number)['rev'] for number in (first['doc_id'], third)], [1, 1])   # 交齐了才换，最后交的和架上的一样，就不多出一版
        self.assertEqual(self.sees(3), {doc_id, first['doc_id'], third})                  # 这次没有的收起来
        library.save(self.path, 2, '再改' * 5000, doc_id=doc_id, rev=2)
        self.split(doc_id, '供应商', rev=3)                                               # 再用到就放回来，编号不换
        self.assertEqual(self.sees(3), {doc_id, second})

    def test_one_topic_only_gets_a_guide_and_leaves_the_heap(self):
        doc_id = self.put('短的', '随手记', folder='待整理/旧的')
        self.assertEqual((self.line()['id'], self.doc(doc_id)['tidy']['state']), (doc_id, 'waiting'))
        self.finish(doc_id, folder='待整理')                                               # 模型又说放回去，不听
        self.assertEqual((self.doc(doc_id)['folder'], self.doc(doc_id)['pages'], self.line()), ('', [], None))
        big = self.put(title='大杂烩', folder='待整理/旧的')
        self.split(big, '甲')
        self.assertEqual(self.doc(big)['folder'], '原文/旧的')
        twin = self.put(title='大杂烩', folder='待整理/旧的')
        self.split(twin, '乙')
        self.assertEqual(self.doc(twin)['folder'], '原文/旧的/2')                          # 同名的不挤在一起
        library.save(self.path, 2, '还能接着改', doc_id=twin, rev=1)

    def test_who_goes_first(self):
        long, short = self.put('字' * 20000, '长的'), self.put('字' * 9000, '短一些')
        self.put('太短', '不用理')
        task = self.publish(project='仓库盘点')['id']
        context = library.save(self.path, 1, '字' * 9000, task_id=task)
        self.assertEqual(self.line()['id'], short)
        self.assertTrue(self.machine(f'/tidy/{short}/release', dict(rev=1, why='没交对'))['released'])
        self.assertEqual(self.line()['id'], long)                                       # 没成的往后排，不挡着别的
        heap = self.put('乱', '扔进来的', folder='待整理')
        self.assertEqual(self.line()['id'], heap)
        self.ask('POST', '/docs/tidy', 3, dict(ids=[long], how='ask'))                   # 看得到的人都能点
        self.assertEqual(self.line()['id'], long)
        for number in (long, heap):
            self.ask('POST', '/docs/tidy', 3, dict(ids=[number], how='never'))
        self.assertEqual((self.doc(long)['tidy']['state'], self.line()['id']), ('never', short))
        self.assertIn('原文又改了', self.page(long, '甲', status=400)['error']['message'])
        for _ in range(2):
            self.machine(f'/tidy/{short}/release', dict(rev=1, why='密码是 hunter2345'))
        state = self.doc(short)['tidy']
        self.assertEqual((self.line(), state), (None, dict(state='failed', text='没整理成：试了几次没理成，原文还在，可以再试一次')))
        self.ask('POST', '/docs/tidy', 3, dict(ids=[short], how='ask'))                  # 再点一次，从头数
        self.assertEqual(self.line()['id'], short)
        self.finish(short)
        self.assertEqual(self.doc(short)['tidy']['state'], 'done')
        self.ask('POST', '/docs/tidy', 3, dict(ids=[short], how='ask'))                  # 刚理过的，有人点了也马上再来
        self.assertEqual(self.line()['id'], short)
        self.assertEqual(self.machine(f'/tidy/{short}/release', dict(rev=7, why='x'))['released'], False)
        for data in (dict(ids=[context], how='ask'), dict(ids=[short], how='x'), dict(ids=[short]), dict(ids=[999], how='ask')):
            self.ask('POST', '/docs/tidy', 3, data, status=400)

    def test_what_is_refused(self):
        doc_id = self.put()
        bad = '第一行\n密码：hunter2345\n'
        self.assertEqual(self.page(doc_id, '甲', bad, status=400)['error']['message'].split('，')[0], '第 2 行像是密码或密钥')
        self.page(doc_id, '密码：hunter2345', status=400)
        self.page(doc_id, '', status=400)
        self.page(doc_id, '甲', '字' * 60001, status=400)
        self.finish(doc_id, points=[dict(text='密码：hunter2345')], status=400)
        for extra in (dict(points='x'), dict(points=[1]), dict(points=[dict(text=1)]), dict(titles='x'), dict(left_out=-1), dict(summary=3)):
            self.machine(f'/tidy/{doc_id}/done', dict(dict(rev=1, summary='x', titles=[]), **extra), status=400)
        self.assertEqual(len(self.sees(1)), 1)
        for path in ('next', f'{doc_id}/page', f'{doc_id}/done', f'{doc_id}/release'):
            self.ask('POST', f'/tidy/{path}', 1, {}, status=401)

    def test_a_private_key_never_reaches_the_note(self):
        _, file_id = self.enclose()
        text = '前面\n-----BEGIN RSA PRIVATE KEY-----\nMIIabc\nxyz\n-----END RSA PRIVATE KEY-----\n后面\n密码：hunter2345'
        self.machine('/filing/next')
        asked = self.machine(f'/filing/{file_id}/text', dict(text=text, total=len(text)))['messages'][1]['content']
        self.assertNotRegex(asked, 'MIIabc|xyz|hunter|BEGIN')
        self.assertRegex(asked, '前面\n（这一行像有密码，没有放上来）\n后面')
        self.assertEqual(attach._scrub('-----BEGIN PRIVATE KEY-----\nMIIabc\n只贴了一半。\n后面的还在'), f'{attach.HIDDEN}\n只贴了一半。\n后面的还在')


class AudienceTest(Fixture):
    def test_pages_follow_the_source(self):
        doc_id = self.put(title=CANARY, closed=True, people=[3])
        made = self.split(doc_id, f'{CANARY}甲', f'{CANARY}乙', folder=CANARY)
        library.save(self.path, 1, '人改过了 ' + CANARY, doc_id=made[0], rev=1)
        everything = {doc_id, *made}
        self.assertEqual((self.sees(3), self.doc(made[0], 3)['seen_by']), (everything, '主负责人和 other'))
        self.ask('POST', '/docs/share', 2, dict(ids=[doc_id], to='leads'))
        self.assertEqual([self.sees(uid) for uid in (1, 2, 3)], [everything, everything, set()])
        for who in (1, 2):
            self.assertIn('在原文上改', self.ask('POST', '/docs/share', who, dict(ids=made[:1], to='all'), status=400)['error']['message'])
        for path, data in ((f'/docs/{made[0]}/shelve', {}), (f'/docs/{made[1]}/move', dict(title='x')), ('/docs/tidy', dict(ids=[doc_id], how='ask')), ('/docs/tidy', dict(ids=made, how='ask')), ('/docs', dict(id=made[1], rev=1, body='x'))):
            self.assertNotIn(CANARY, json.dumps(self.ask('POST', path, 3, data, status=400), ensure_ascii=False))
        with self.browser.session_transaction() as session:
            session['user_id'] = 3
        for url in ('/library', '/library?queue=1', '/library?at=仓库盘点', '/library?shelved=1', *(f'/library/{number}' for number in everything)):
            self.assertNotIn(CANARY, self.browser.get(url).text, url)
        with connect(self.path) as db:
            self.assertEqual([len(tidy.recent(db, uid)['done']) for uid in (1, 2, 3)], [1, 1, 0])
        self.ask('POST', '/docs/share', 2, dict(ids=[doc_id], to='all'))
        self.assertEqual(self.sees(3), everything)

    def test_a_private_task_takes_its_pages_along(self):
        task, file_id, doc_id = self.file(text='字' * 9000, project='仓库盘点')
        self.settle()
        item = self.line()
        self.assertEqual((item['id'], item['file']), (doc_id, file_id))
        made = self.split(doc_id, '甲', '乙')
        self.split(self.put(title='不相干'), '丙')
        self.assertLess({doc_id, *made}, self.sees(3))
        self.make_private(task)
        self.assertFalse({doc_id, *made} & self.sees(3))
        self.assertTrue({doc_id, *made} <= self.sees(2))
        self.assertEqual(self.doc(made[0], 2)['seen_by'], '看得到这个任务的人')
        self.assertIn('原文又改了', self.page(doc_id, '甲', status=400)['error']['message'])
        self.assertIn('跟着任务走', self.ask('POST', '/docs/tidy', 2, dict(ids=[doc_id], how='ask'), status=400)['error']['message'])
        rooms = {number: room for kind, number, room, *_ in self.machine('/vault/list')['entries'] if kind == 'doc'}
        self.assertEqual({rooms[number] for number in (doc_id, *made)}, {'点名/1-2'})
        library.shelve(self.path, 2, made[1])
        archive.soft_delete(self.path, task, 1)
        archive.purge_one(self.path, task, 1)                                          # 彻底删掉，一篇不留
        self.assertEqual(self.sql(f'SELECT id FROM docs WHERE id IN ({doc_id},{made[0]},{made[1]})'), [])
        self.assertEqual(self.sql('SELECT doc_id FROM doc_revs WHERE doc_id NOT IN (SELECT id FROM docs)'), [])

    def test_names_do_not_tell_of_hidden_ones(self):
        self.put('藏着', '托盘尺寸', closed=True, folder=f'{CANARY}夹')
        doc_id = self.put()
        self.assertEqual(self.line()['folders'], [])                                    # 只有部分人看得到的文件夹名，不给
        self.assertEqual(self.doc(self.split(doc_id, '托盘尺寸')[0])['title'], '托盘尺寸')
        other = self.split(self.put(title='另一份'), '托盘尺寸')[0]
        self.assertEqual(self.doc(other)['title'], '托盘尺寸 (2)')
        shut = self.put('字' * 20000, '私有的', closed=True)
        self.assertEqual((self.line()['id'], self.line()['folders']), (shut, [f'{CANARY}夹', '现场']))
        self.ask('POST', '/docs/share', 2, dict(ids=[shut], to='leads', people=[3]))
        self.assertEqual(self.line()['folders'], ['现场'])                               # 点了名的人看不到那个文件夹

    def test_a_hidden_folder_name_is_not_passed_on(self):
        """给主负责人看的时候用了只有他们知道的文件夹名，后来原文公开了：几篇挪到最外面，名字不跟着出去。"""
        self.put('藏着', '别的', closed=True, folder=f'{CANARY}夹/里面')
        doc_id = self.put(closed=True)
        self.assertIn(f'{CANARY}夹/里面', self.line()['folders'])
        made = self.split(doc_id, '甲', folder=f'{CANARY}夹/里面') + self.split(self.put(title='公开的'), '乙', folder='现场')
        self.assertEqual(self.doc(made[0])['folder'], f'{CANARY}夹/里面')
        self.ask('POST', '/docs/share', 2, dict(ids=[doc_id], to='all'))
        self.assertEqual([self.doc(number, 3)['folder'] for number in made], ['', '现场'])
        self.page(doc_id, '丙', folder=f'{CANARY}夹')                                   # 正理着的时候改的：机器手里还是旧的名单
        self.finish(doc_id, '甲', '丙')
        self.assertNotIn(CANARY, json.dumps(self.ask('GET', '/docs', 3), ensure_ascii=False))

    def test_pages_in_a_private_project(self):
        """整个项目设成私密、加人、去掉人、再公开：整理出来的几篇一直和原文一样，文件夹的名字也不多说。"""
        self.put('定金额', '项目本身', uid=1)
        self.put('藏着', '报价', uid=1, closed=True, folder=f'{CANARY}夹')
        doc_id = self.put(uid=3)
        made = self.split(doc_id, '甲', '乙')
        everything = {doc_id, *made}
        seen = lambda: [everything & self.sees(uid) for uid in (1, 2, 3)]
        self.assertEqual(seen(), [everything] * 3)
        changed = projects.set_level(self.path, 1, '仓库盘点', True, [3])
        self.assertEqual((seen(), changed['docs']), ([everything, set(), everything], 2))                       # 数目只算原来写的那几篇
        self.assertEqual({self.doc(number, 3)['seen_by'] for number in everything}, {'「仓库盘点」里的人'})
        rooms = {number: room for kind, number, room, *_ in self.machine('/vault/list')['entries'] if kind == 'doc'}
        self.assertEqual({rooms[number] for number in everything}, {'点名/1-3'})
        self.assertIn('在原文上改', self.ask('POST', '/docs/share', 1, dict(ids=made[:1], to='leads'), status=400)['error']['message'])
        self.assertIn('没有开放给你', self.ask('POST', '/docs', 2, dict(file=self.upload(b'x', '塞.txt', 2), project='仓库盘点'), status=400)['error']['message'])
        dropped, _ = self.enclose(uid=3, name='清单.pdf')
        self.assertEqual((self.doc(dropped, 3)['seen_by'], dropped in self.sees(2)), ('「仓库盘点」里的人', False))   # 扔进来的也跟着项目
        projects.set_level(self.path, 1, '仓库盘点', True, [2])                                                   # 写它的人不在项目里了
        self.assertEqual(seen(), [everything, everything, set()])
        self.sql('UPDATE docs SET folder=? WHERE id=?', f'{CANARY}夹', made[0])
        projects.set_level(self.path, 1, '仓库盘点', True, [2, 3])
        self.assertEqual((seen(), self.doc(made[0], 2)['folder']), ([everything] * 3, ''))                      # 这个名字只有主负责人那篇在用
        self.put('别处的', '别处的', uid=1, project='别处')
        projects.set_level(self.path, 1, '别处', True)
        self.assertIn('谁能看跟着原文', self.ask('POST', f'/docs/{made[0]}/move', 1, dict(project='别处'), status=400)['error']['message'])
        library.move(self.path, 1, doc_id, '公开的项目')                                                           # 挪出去，还是只给原来那些人看
        self.assertEqual((seen(), self.doc(made[1], 2)['project']), ([everything] * 3, '公开的项目'))
        projects.set_level(self.path, 1, '仓库盘点', False)
        self.assertEqual(self.doc(made[1], 2)['seen_by'], '主负责人和 worker')      # 写它的人总看得到，不用点名

    def test_a_deleted_private_attachment_does_not_block_the_line(self):
        task, file_id, doc_id = self.file(text='字' * 9000, project='仓库盘点')
        self.make_private(task)
        self.set(file_id, deleted_at=before(hours=1))
        other = self.put('字' * 12000, '后面那份')
        self.assertEqual(self.line()['id'], other)
        self.assertEqual(self.doc(doc_id, 2)['tidy'], dict(state='', text=''))


class HandsTest(Fixture):
    def test_what_people_change_is_left_alone(self):
        doc_id = self.put()
        edited, renamed, moved, away, same = made = self.split(doc_id, '改', '名', '挪', '收', '没动')
        library.save(self.path, 3, '人写的', doc_id=edited, rev=1)
        library.move(self.path, 3, renamed, title='新名字')
        library.move(self.path, 3, moved, folder='别处')
        library.shelve(self.path, 3, away)
        self.assertEqual([self.doc(number)['made'] for number in made], [False, False, True, False, True])
        library.save(self.path, 2, '新的' * 5000, doc_id=doc_id, rev=1)
        self.settle()
        self.assertEqual(self.line()['old'], ['改', '名', '挪', '收', '没动'])
        self.assertEqual([self.page(doc_id, title, '更新过', rev=2, folder='另一处') for title in ('改', '名', '挪', '收', '没动')],
                         [dict(doc_id=number, kept=kept) for number, kept in zip(made, (True, True, False, True, False))])
        self.finish(doc_id, '改', '名', '挪', '收', '没动', rev=2)
        self.assertEqual([self.doc(number)['body'][:3] for number in made], ['人写的', '摘要\n', '更新过', '摘要\n', '更新过'])
        self.assertEqual((self.doc(moved)['folder'], self.doc(away)['shelved'], self.doc(renamed)['title']), ('别处', True, '新名字'))
        library.save(self.path, 2, '又新的' * 5000, doc_id=doc_id, rev=2)
        self.split(doc_id, '全新', rev=3)
        self.assertTrue({edited, renamed} <= self.sees(3))                              # 人动过的，这次没有也不收
        self.assertFalse({moved, same} & self.sees(3))

    def test_new_words_for_a_changed_page_get_a_page_of_their_own(self):
        """有人改过的那篇不盖；可是它对应的原文添了新内容，就另开一篇，不能哪里都没有。"""
        doc_id = self.put()
        old = self.split(doc_id, '尺寸', '供应商')
        library.save(self.path, 3, self.doc(old[0])['body'] + '\n\n老周补的', doc_id=old[0], rev=1)
        self.assertTrue(self.raw(doc_id))                                               # 照抄的还在，几篇包含了原文
        library.save(self.path, 2, '新的' * 5000, doc_id=doc_id, rev=1)
        self.settle()
        for _ in range(2):                                                              # 回话丢了，再交一遍也一样
            for title in ('尺寸', '供应商'):
                self.page(doc_id, title, '摘要\n\n## 原文\n\n托盘 42 厘米。新添了一段', rev=2)
            self.finish(doc_id, '尺寸', '供应商', rev=2, points=[dict(text='42 厘米', page='尺寸')])
        pages = {one['name']: one['id'] for one in self.doc(doc_id)['pages']}
        self.assertEqual((sorted(pages), [pages['尺寸'], pages['供应商']]), (['供应商', '尺寸', '尺寸 (2)'], old))
        self.assertIn('老周补的', self.doc(old[0])['body'])
        self.assertIn('新添了一段', self.doc(pages['尺寸 (2)'])['body'])
        self.assertEqual((self.doc(doc_id)['guide']['points'][0]['doc_id'], self.raw(doc_id)), (pages['尺寸 (2)'], True))

    def raw(self, doc_id):
        return self.machine('/vault/read', dict(want=[['doc', doc_id]]))['items'][0]['raw']

    def test_the_original_is_searched_when_its_pages_do_not_cover_it(self):
        doc_id = self.put()
        one, two = self.split(doc_id, '甲', '乙')
        self.assertTrue(self.raw(doc_id))
        library.shelve(self.path, 3, two)                                               # 有一篇收起来了
        self.assertFalse(self.raw(doc_id))
        library.shelve(self.path, 3, two, away=False)
        self.assertTrue(self.raw(doc_id))
        library.save(self.path, 3, '只留一句', doc_id=one, rev=1)                         # 照抄的那段被人删了
        self.assertFalse(self.raw(doc_id))
        file_doc, file_id = self.enclose('长' * 30000, '说明.txt')
        self.filed(file_id, '长' * 30000)
        self.settle()
        self.split(file_doc, '丙')
        self.assertTrue(self.raw(file_doc))
        library.save(self.path, 3, self.doc(file_doc)['body'] + '\n\n老周在这里添的', doc_id=file_doc, rev=1)
        self.settle()
        self.split(file_doc, '丙', rev=2)                                               # 几篇是从原件拆的，这句不在里面
        self.assertFalse(self.raw(file_doc))

    def test_nothing_on_the_shelf_changes_until_all_is_in(self):
        doc_id = self.put()
        one = self.split(doc_id, '甲')[0]
        was = self.doc(one)['body']
        library.save(self.path, 2, '新的' * 5000, doc_id=doc_id, rev=1)
        self.settle()
        self.page(doc_id, '甲', '换过的', rev=2)
        self.assertEqual((self.doc(one)['body'], self.doc(one)['rev']), (was, 1))
        self.ask('POST', '/docs/tidy', 2, dict(ids=[doc_id], how='never'))              # 半路说不用整理了
        self.assertEqual(self.doc(one)['body'], was)
        self.ask('POST', '/docs/tidy', 2, dict(ids=[doc_id], how='ask'))
        self.page(doc_id, '甲', '换过的', rev=2)
        self.finish(doc_id, '甲', rev=2)
        self.assertEqual((self.doc(one)['body'], self.doc(one)['rev']), ('换过的', 2))

    def test_a_new_name_is_not_a_new_version(self):
        doc_id = self.put()
        one, two = self.split(doc_id, '甲', '乙')
        for number in (one, two):
            self.sql('UPDATE docs SET body=? WHERE id=?', '---\nstatus: 定了\nsource: "[[周会记录]]"\n---\n\n正文\n\nsource: "[[周会记录]]"', number)
        self.sql('UPDATE doc_revs SET body=(SELECT body FROM docs WHERE id=doc_id) WHERE doc_id IN (?,?)', one, two)
        told = self.ask('POST', f'/docs/{doc_id}/move', 2, dict(title='周会 12 月'))
        self.assertEqual(told.get('linked') or [], [])                                  # 没有人动过的几篇自己跟上了，不用谁去改
        self.assertEqual((self.doc(doc_id)['tidy']['state'], self.doc(doc_id)['guide']['rev']), ('done', self.doc(doc_id)['rev']))
        self.assertEqual(self.doc(one)['body'], '---\nstatus: 定了\nsource: "[[周会 12 月]]"\n---\n\n正文\n\nsource: "[[周会记录]]"')
        self.assertTrue(self.doc(one)['made'])
        self.settle()
        self.assertIsNone(self.line())

    def test_putting_away_twice_still_comes_back_together(self):
        doc_id = self.put()
        one = self.split(doc_id, '甲')[0]
        self.ask('POST', f'/docs/{doc_id}/shelve', 2, dict(away=True, pages=True))
        self.sql('UPDATE docs SET shelved_at=? WHERE shelved_at IS NOT NULL', before(hours=2))
        self.ask('POST', f'/docs/{doc_id}/shelve', 2, dict(away=True))                  # 又点了一次
        self.ask('POST', f'/docs/{doc_id}/shelve', 2, dict(away=False))
        self.assertEqual(self.sees(3), {doc_id, one})

    def test_what_people_did_while_the_site_was_rolled_back(self):
        """退回 0.7.0 再升回来：旧代码改、收整理出来的几篇，不会记下是人动的。"""
        doc_id, other = self.put(), self.put(title='另一份')
        edited, away, same = made = self.split(doc_id, '改', '收', '没动')
        both = self.split(other, '一起收的')[0]
        self.settle()
        self.sql('UPDATE docs SET created_at=?', before(days=2))
        self.sql("UPDATE docs SET body='人写的',rev=2 WHERE id=?", edited)
        self.sql("INSERT INTO doc_revs (doc_id,rev,title,body,user_id,via,created_at) SELECT id,2,title,body,user_id,via,updated_at FROM docs WHERE id=?", edited)
        self.sql('UPDATE docs SET shelved_at=? WHERE id=?', before(hours=1), away)
        self.sql('UPDATE docs SET shelved_at=? WHERE id IN (?,?)', before(hours=3), other, both)
        for _ in range(2):
            initialize(self.path)
        self.assertEqual([row['made'] for row in self.sql('SELECT made FROM docs WHERE id IN (?,?,?,?) ORDER BY id', *made, both)], [0, 0, 1, 1])
        library.save(self.path, 2, '新的' * 5000, doc_id=doc_id, rev=1)
        self.settle()
        self.split(doc_id, '改', '收', '没动', rev=2)
        self.assertEqual((self.doc(edited)['body'], self.doc(away)['shelved']), ('人写的', True))

    def test_shelving_and_moving_the_source(self):
        doc_id = self.put()
        one, two = self.split(doc_id, '甲', '乙')
        library.save(self.path, 3, '人写的', doc_id=two, rev=1)
        library.move(self.path, 2, doc_id, project='巡检小车')
        self.assertEqual([self.doc(number)['project'] for number in (one, two)], ['巡检小车', '仓库盘点'])
        self.ask('POST', f'/docs/{doc_id}/shelve', 2, dict(away=True))
        self.assertEqual((self.sees(3), self.line()), ({one, two}, None))
        self.ask('POST', f'/docs/{doc_id}/shelve', 2, dict(away=False))
        library.shelve(self.path, 2, two)
        self.sql('UPDATE docs SET shelved_at=? WHERE id=?', before(days=2), two)
        self.ask('POST', f'/docs/{doc_id}/shelve', 2, dict(away=True, pages=True))
        self.assertEqual(self.sees(3), set())
        self.ask('POST', f'/docs/{doc_id}/shelve', 2, dict(away=False))
        self.assertEqual((self.sees(3), self.doc(one)['made']), ({doc_id, one}, True))     # 一起收的一起回来，早就收了的不动

    def test_it_does_not_count_as_anyones_work(self):
        doc_id = self.put()

        def counted():
            with connect(self.path) as db:
                people = work.everyone(db, 1, '')
                return (people['total'], [person['xp'] for person in people['people']], progress.everyone_levels(db), [tuple(row) for row in db.execute('SELECT * FROM events')],
                        [{key: value for key, value in self.ask('GET', path, 2).items() if key != 'cursor'} for path in ('/news', '/inbox', '/work')])   # cursor 是现在几点
        was = counted()
        self.split(doc_id, '甲', '乙')
        self.assertEqual(counted(), was)


class OriginalTest(Fixture):
    def test_from_upload_to_note(self):
        doc_id, file_id = self.enclose(name='扫描件 3.pdf', to='leads', sent=False)
        doc = self.doc(doc_id, 2)
        self.assertEqual((doc['title'], doc['folder'], doc['file'], doc['closed'], doc['tidy']['state']), ('扫描件 3', '待整理', file_id, True, 'waiting'))
        self.assertEqual(self.ask('POST', '/docs', 2, dict(file=file_id, project='仓库盘点'), status=201)['doc']['id'], doc_id)   # 重发一次还是它
        self.assertIsNone(self.line())                                                  # 还没抽出文字
        self.assertEqual([one['id'] for one in self.next()['fetch']], [file_id])
        self.assertEqual(self.take(file_id), '托盘 42 厘米'.encode())
        entry = lambda kind, number: next((row[2:] for row in self.machine('/vault/list')['entries'] if row[:2] == [kind, number]), None)
        self.assertEqual(entry('file', file_id)[:2], ['点名/1-2', f'仓库盘点/待整理/附件/{file_id}-扫描件 3.pdf'])
        was = entry('doc', doc_id)[2]
        self.assertEqual(self.filed(file_id), doc_id)
        doc = self.doc(doc_id, 2)
        self.assertEqual((doc['title'], doc['folder'], doc['rev'], doc['tidy']['state']), ('托盘图纸', '说明书', 1, 'done'))
        self.assertIn('- 42 厘米\n\n## 原文\n\n托盘 42 厘米', doc['body'])
        self.assertNotEqual(entry('doc', doc_id)[2], was)                               # 机器要重新取
        self.ask('GET', f'/attachments/{file_id}', 1)
        for method, path, data in (('GET', f'/attachments/{file_id}', None), ('POST', f'/attachments/{file_id}/want', {}), ('DELETE', f'/attachments/{file_id}', None)):
            self.ask(method, path, 3, data, status=404)
        self.assertIn('原件', self.ask('DELETE', f'/attachments/{file_id}', 2, status=400)['error']['message'])
        self.assertFalse(self.ask('POST', f'/attachments/{file_id}/want', 1, {})['here'])
        self.assertEqual(self.ask('POST', '/tasks', 2, {**self.data, 'attachments': [file_id]}, status=400)['error']['code'], 'invalid_action')   # 不能再挂到任务上
        task = self.ask('POST', '/tasks', 2, self.data, status=201)['id']
        self.ask('POST', f'/tasks/{task}/attachments', 2, dict(ids=[file_id]), status=400)

    def test_words_with_nowhere_to_go_become_a_page(self):
        """原件还没读完，正文就被人换成了自己写的：不盖掉，也不能让原件里的文字哪里都搜不到。"""
        doc_id, file_id = self.enclose('托盘 42 厘米，短短一份。', folder='现场', title='图纸')
        library.save(self.path, 3, '人写的说明', doc_id=doc_id, rev=1)
        self.filed(file_id, '托盘 42 厘米，短短一份。')
        self.settle()
        self.assertEqual((self.doc(doc_id)['body'], self.doc(doc_id)['tidy']['state']), ('人写的说明', 'waiting'))
        self.assertEqual((self.line()['id'], self.line()['room']), (doc_id, 0))
        other, second = self.enclose('另一份 43 厘米', '乙.txt', folder='现场', title='乙')
        self.filed(second, '另一份 43 厘米')
        self.settle()
        self.assertEqual(self.line()['id'], doc_id)                                     # 放得下的那份不用再理

    def test_a_note_added_before_the_file_is_read_stays(self):
        doc_id, file_id = self.enclose('托盘 42 厘米', folder='现场', title='图纸')
        library.save(self.path, 3, '老周的话\n\n' + self.doc(doc_id)['body'], doc_id=doc_id, rev=1)
        self.filed(file_id)
        body = self.doc(doc_id)['body']
        self.assertTrue('老周的话' in body and '托盘 42 厘米' in body and '读完会把内容写在这里' not in body, body)
        self.settle()
        self.assertIsNone(self.line())

    def test_an_open_editor_does_not_wipe_what_was_read(self):
        doc_id, file_id = self.enclose('托盘 42 厘米', folder='现场', title='图纸')
        opened = self.doc(doc_id)                                                       # 编辑页开着，这时文字抽出来了，还是第 1 版
        self.filed(file_id)
        library.save(self.path, 3, opened['body'] + '\n\n老周补的一句', doc_id=doc_id, rev=1)
        body = self.doc(doc_id)['body']
        self.assertTrue('老周补的一句' in body and '托盘 42 厘米' in body and '读完会把内容写在这里' not in body, body)

    def test_nothing_to_read_is_not_a_failure(self):
        doc_id, file_id = self.enclose('x', '照片.png')
        self.filed(file_id, '')
        doc = self.doc(doc_id)
        self.assertEqual((doc['tidy']['state'], '没整理成' in doc['tidy']['text'], '没有能读的文字' in doc['tidy']['text']), ('', False, True))
        self.assertNotIn('读完会把内容写在这里', doc['body'])
        self.assertIn('没有能读的文字', self.ask('POST', '/docs/tidy', 2, dict(ids=[doc_id], how='ask'), status=400)['error']['message'])

    def test_a_new_version_replaces_the_file(self):
        doc_id, first = self.enclose(folder='现场', title='图纸')
        self.filed(first, title='不该用这个名字')
        self.assertEqual((self.doc(doc_id)['title'], self.doc(doc_id)['folder']), ('图纸', '现场'))   # 不在「待整理」里的，名字和位置不动
        second = self.upload('托盘 45 厘米'.encode(), '图纸.pdf', 2)
        self.ask('POST', '/docs', 2, dict(file=second, id=doc_id, rev=9), status=400)
        doc = self.ask('POST', '/docs', 2, dict(file=second, id=doc_id, rev=1), status=201)['doc']
        self.assertEqual((doc['rev'], doc['file']), (2, second))
        self.assertIsNotNone(self.row(first)['deleted_at'])
        self.assertIn('换成新的了', self.ask('POST', f'/attachments/{first}/restore', 2, {}, status=400)['error']['message'])
        self.take(second)
        self.filed(second, '托盘 45 厘米')
        self.assertIn('45 厘米', self.doc(doc_id)['body'])
        library.save(self.path, 3, '人写的说明', doc_id=doc_id, rev=2)
        third = self.upload('托盘 48 厘米'.encode(), '图纸.pdf', 2)
        self.ask('POST', '/docs', 2, dict(file=third, id=doc_id, rev=3), status=201)
        self.take(third)
        self.filed(third, '托盘 48 厘米')
        self.assertEqual((self.doc(doc_id)['body'], self.doc(doc_id)['rev'], self.doc(doc_id)['file']), ('人写的说明', 4, third))   # 有人写过的不盖
        self.sql('UPDATE attachments SET deleted_at=? WHERE deleted_at IS NOT NULL', before(days=8))
        self.assertEqual(self.next()['gone'], [first, second])
        for number in (first, second):
            self.machine(f'/keeper/{number}/gone')
        cleanup.run(self.path, force=True)
        self.assertEqual([self.row(number) is None for number in (first, second, third)], [True, True, False])

    def test_a_note_can_turn_into_a_file(self):
        doc_id = self.put('字' * 59000, '长日志')
        self.split(doc_id, '甲')
        text = '长' * 90000
        file_id = self.upload(text.encode(), '长日志.md', 2)
        doc = self.ask('POST', '/docs', 2, dict(file=file_id, id=doc_id, rev=1), status=201)['doc']
        self.assertEqual((doc['rev'], doc['title'], doc['file']), (2, '长日志', file_id))
        self.assertIsNone(self.line())
        self.take(file_id)
        self.assertIsNone(self.filed(file_id, text))                                    # 长的不问模型，先放上开头
        self.assertEqual((self.row(file_id)['chars'], self.row(file_id)['filing'], self.doc(doc_id)['tidy']['state']), (90000, 'done', 'stale'))
        self.assertIn('没放下的还有大约 72000 字', self.doc(doc_id)['body'])
        self.settle()
        self.assertEqual((self.line()['id'], self.line()['file'], self.line()['rev']), (doc_id, file_id, 2))
        self.set(file_id, gone_at='2026-01-01')
        self.assertIsNone(self.line())

    def test_cleaning_leaves_it_alone(self):
        doc_id, waiting = self.enclose(sent=False)
        _, sent = self.enclose(name='乙.pdf')
        for n in range(3):
            self.enclose(name=f'{n}.pdf', sent=False)
        self.set(waiting, created_at='2026-01-01')
        self.set(sent, created_at='2026-01-01')
        cleanup.run(self.path, force=True)
        self.assertEqual([self.row(number)['deleted_at'] for number in (waiting, sent)], [None, None])
        self.assertIn(str(waiting), self.files())
        with patch_loose(2):
            self.upload(b'x', '没挂上的.txt', 2)                                           # 资料库的原件不算没挂上的
        library.shelve(self.path, 2, doc_id)
        self.assertNotIn(['file', waiting], [row[:2] for row in self.machine('/vault/list')['entries']])
        self.assertEqual(self.next()['gone'], [])

    def test_only_your_own_finished_upload(self):
        theirs, half = self.upload(uid=3), self.ask('POST', '/attachments', 2, dict(name='半.pdf', size=9), status=201)['id']
        on_task = self.publish(self.upload())['attachments'][0]['id']
        page = self.split(self.put(), '甲')[0]
        mine = self.upload(uid=2)
        for who, data in ((2, dict(file=theirs)), (2, dict(file=half)), (1, dict(file=on_task)), (2, dict(file=999)), (2, dict(file=mine, project='')), (2, dict(file=mine, id=page, rev=1)), (2, dict(file=mine, id=999, rev=1)), (2, dict(file='x'))):
            self.ask('POST', '/docs', who, dict(dict(project='仓库盘点'), **data), status=400)
        self.assertIsNone(self.row(mine)['doc_id'])


@contextlib.contextmanager
def patch_loose(count):
    was, attach.LOOSE = attach.LOOSE, count
    try:
        yield
    finally:
        attach.LOOSE = was


class RoomTest(test_vault_site.Site):
    """随便拆、随便改一通，每改几下就逐人对照：看得到原文的，正好看得到它的几篇和原件。"""
    compare, seeds = test_vault_site.RoomTest.compare, range(6)

    def expected(self, db, uid):
        found = test_vault_site.RoomTest.expected(self, db, uid)
        return found | {('file', row[0]) for row in db.execute('SELECT id,doc_id FROM attachments WHERE task_id IS NULL AND deleted_at IS NULL AND sent_at IS NOT NULL') if ('doc', row[1]) in found}

    def rev(self, doc_id):
        with connect(self.path) as db:
            row = db.execute('SELECT rev FROM docs WHERE id=?', (doc_id,)).fetchone()
            return row[0] if row else 0                                                # 跟着私密任务彻底删掉了

    def check(self, seed):
        self.compare(seed)
        with connect(self.path) as db:
            links = {row[0]: row[1] for row in db.execute('SELECT doc_id,source_id FROM doc_sources')}
            files = {row[0]: row[1] for row in db.execute('SELECT id,doc_id FROM attachments WHERE task_id IS NULL AND doc_id IS NOT NULL')}
            every = [row[0] for row in db.execute('SELECT id FROM docs')]
            for row in db.execute('SELECT id,project FROM docs WHERE by_project=1'):            # 跟着私密项目的，正好给项目里的人看
                filed = db.execute('SELECT task_id FROM attachments WHERE doc_id=? AND task_id IS NOT NULL', (row['id'],)).fetchone()
                self.assertEqual({uid for uid in (1, 2, 3, 4) if vault.seen(db, uid, [('doc', row['id'])])},
                                 {uid for uid in private.folk(db, row['project']) if not filed or private.can_see(db, uid, filed[0])}, (seed, row['id']))
            for uid in (1, 2, 3, 4, None):
                can = {number for _, number in vault.seen(db, uid, [('doc', number) for number in every])}
                self.assertFalse([one for one, base in links.items() if (one in can) != (base in can)], (seed, uid))
                self.assertEqual({number for _, number in vault.seen(db, uid, [('file', number) for number in files])}, {number for number, doc in files.items() if doc in can}, (seed, uid))
                for number in files if uid else ():
                    self.assertEqual(attach._allowed(db, uid, attach._row(db, number)), files[number] in can, (seed, uid))
                if uid:
                    self.assertTrue(tidy.waiting(db, uid) | {row['id'] for row in tidy.recent(db, uid)['done']} <= can)
                    for doc_id in every:
                        doc = library.get(db, doc_id, uid)
                        if doc and links.get(doc_id) in can:
                            self.assertEqual(library.who(db, doc), library.who(db, library.get(db, links[doc_id], uid)), (seed, uid))

    def test_pages_and_originals_match_their_source(self):
        for seed in self.seeds:
            dice = random.Random(seed)
            library.set_leads(self.path, None, dice.sample((1, 2, 3, 4), dice.randint(1, 3)))
            docs, tasks, pages = [], [], []
            for n in range(36):
                who, some, closed = dice.randint(1, 4), dice.sample((1, 2, 3, 4), dice.randint(0, 3)), dice.random() < .7
                move = dice.choice(('doc', 'doc', 'filed', 'filed', 'private', 'split', 'split', 'split', 'original', 'original', 'audience', 'audience', 'leads', 'private', 'edit', 'shelve', 'shelve', 'project', 'trash', 'purge', 'page', 'level', 'level', 'level'))
                doc, task = dice.choice(docs) if docs else None, dice.choice(tasks) if tasks else None
                with contextlib.suppress(InvalidAction):
                    if move == 'doc':
                        docs.append(self.put(title=f'资料 {seed}-{n}', uid=who, closed=closed, people=some if closed else []))
                    elif move == 'filed':
                        tasks.append(self.task(title=f'任务 {seed}-{n}', private=dice.random() < .4, viewers=some, project='巡检小车'))
                        with connect(self.path, write=True) as db:
                            docs.append(library.add(db, 1, '巡检小车', '现场', f'附件 {seed}-{n}', '摘要'))
                            db.execute("INSERT INTO attachments (user_id,task_id,name,size,sent_at,doc_id,created_at) VALUES (1,?,'图纸.pdf',9,'2026',?,'2026')", (tasks[-1], docs[-1]))
                        pages.append(tidy.page(self.path, docs[-1], 1, '甲', '现场', f'{n} 写的')['doc_id'])
                        tidy.done(self.path, docs[-1], 1, '摘要', [], ['甲'])
                    elif move == 'split' and doc:
                        rev = self.rev(doc)
                        titles = dice.sample('甲乙丙丁', dice.randint(0, 3))
                        pages += [tidy.page(self.path, doc, rev, title, '现场', f'{n} 写的')['doc_id'] for title in titles]
                        if dice.random() < .8:
                            tidy.done(self.path, doc, rev, '摘要', [], titles)
                    elif move == 'original':
                        with connect(self.path, write=True) as db:
                            number = db.execute("INSERT INTO attachments (user_id,name,size,here,created_at) VALUES (?,'扫描.pdf',9,1,'2026')", (who,)).lastrowid
                        if doc and dice.random() < .5:
                            rev = self.rev(doc)
                            attach.enclose(self.path, who, number, doc_id=doc, rev=rev)
                        else:
                            docs.append(attach.enclose(self.path, who, number, project='仓库盘点', closed=closed, people=some if closed else []))
                        with connect(self.path, write=True) as db:
                            db.execute("UPDATE attachments SET sent_at='2026',here=0 WHERE id=?", (number,))
                    elif move == 'audience' and doc:
                        library.share(self.path, 1, [doc], closed, some if closed else [])
                    elif move == 'leads':
                        library.set_leads(self.path, None, some or [1])
                    elif move == 'private' and task:
                        edit_task(self.path, task, 1, dict(private=closed, viewers=some if closed else []))
                    elif move in ('edit', 'page') and pages:
                        one = dice.choice(pages)
                        with connect(self.path) as db:
                            found = library.get(db, one, who)
                        if found and move == 'edit':
                            library.save(self.path, who, f'人改的 {n}', doc_id=one, rev=found['rev'])
                        elif found:
                            library.move(self.path, who, one, **dice.choice((dict(title=f'改名 {n}'), dict(folder='别处'))))
                    elif move == 'shelve' and docs:
                        library.shelve(self.path, who, dice.choice(docs + pages), dice.random() < .5, dice.random() < .5)
                    elif move == 'project' and doc:
                        library.move(self.path, who, dice.choice((doc, *pages)), project=dice.choice(('仓库盘点', '巡检小车', '新开的')))
                    elif move == 'level':
                        projects.set_level(self.path, who, dice.choice(('仓库盘点', '巡检小车')), closed, some if closed else [])
                    elif move in ('trash', 'purge') and task:
                        archive.soft_delete(self.path, task, 1)
                        if move == 'purge':
                            archive.purge_one(self.path, task, 1)
                if n % 4 == 3:
                    self.check((seed, n))
            with connect(self.path) as db:
                self.assertFalse(db.execute('PRAGMA foreign_key_check').fetchall())
                self.assertFalse(db.execute('SELECT id FROM docs WHERE made=1 AND id NOT IN (SELECT doc_id FROM doc_sources)').fetchall())


class UpkeepTest(Fixture):
    def test_old_databases_gain_the_columns(self):
        doc_id = self.put()
        with connect(self.path, write=True) as db:
            for statement in ('DROP INDEX docs_long', 'DROP TABLE doc_sources', 'DROP TABLE doc_guides', 'ALTER TABLE docs DROP COLUMN made', 'ALTER TABLE docs DROP COLUMN tidy',
                              'ALTER TABLE attachments DROP COLUMN chars', 'ALTER TABLE attachments DROP COLUMN wrote'):
                db.execute(statement)
        for _ in range(2):
            initialize(self.path)
        self.assertEqual(self.line()['id'], doc_id)
        self.split(doc_id, '甲')
        was = self.sql('SELECT * FROM docs') + self.sql('SELECT * FROM doc_guides') + self.sql('SELECT * FROM doc_sources')
        initialize(self.path)
        self.assertEqual(self.sql('SELECT * FROM docs') + self.sql('SELECT * FROM doc_guides') + self.sql('SELECT * FROM doc_sources'), was)

    def test_picking_never_reads_the_bodies(self):
        for n in range(60):
            self.put('字' * 50000, f'长文 {n}', folder='现场')
        with connect(self.path) as db:
            asked = []
            db.set_trace_callback(asked.append)
            tidy._queue(db)
            db.set_trace_callback(None)
            self.assertIn('SEARCH d USING INDEX docs_long (<expr>>?)', str([row['detail'] for row in db.execute('EXPLAIN QUERY PLAN ' + asked[0])]).replace('COVERING ', ''))
        tracemalloc.start()
        self.assertTrue(tidy.next_one(self.path))
        peak = tracemalloc.get_traced_memory()[1]
        tracemalloc.stop()
        self.assertLess(peak, 2 * 1024 ** 2)

    def test_the_list_says_when_to_read_again(self):
        doc_id = self.put()
        ver = lambda number: next(row[4] for row in self.machine('/vault/list')['entries'] if row[:2] == ['doc', number])
        self.assertEqual(ver(doc_id), 1)                                                # 没整理过的还是第几版
        one = self.split(doc_id, '甲')[0]
        first = ver(doc_id)
        self.assertTrue(first.startswith('1-'))
        read = lambda number: self.machine('/vault/read', dict(want=[['doc', number]]))['items'][0]
        item, page = read(doc_id), read(one)
        self.assertEqual((item['ver'], item['rev'], item['raw'], item['made'], item['source'], item['guide']), (first, 1, True, False, None, '讲盘点怎么定。\n- 甲定了'))
        self.assertEqual((page['ver'], page['raw'], page['made'], page['source'], page['guide']), (1, False, True, doc_id, ''))
        library.shelve(self.path, 1, one)                                               # 没有拆出来的了，就不算原文
        self.assertNotEqual(ver(doc_id), first)
        self.assertEqual(self.ask('POST', '/docs', 1, dict(id=doc_id, rev=first, body='旧机器端照着清单写回来'), status=201)['doc']['rev'], 2)
        self.assertTrue(all(len(row) == 5 for row in self.machine('/vault/list')['entries']))

    def test_the_written_way_back_really_works(self):
        notes = (Path(__file__).parents[1] / 'deploy/README.md').read_text(encoding='utf-8').split('## 升级到 0.10.0')[1]
        task, _, doc_id = self.file(text='字' * 9000, project='仓库盘点')
        self.split(doc_id, '私密的')
        self.make_private(task)
        public = self.put(title='公开的')
        kept = self.split(public, '公开的几篇')
        inside, left = self.put(title='还在里面的人写的', project='巡检小车'), self.put(title='离开的人写的', project='巡检小车', uid=3)
        kept += self.split(inside, '留着的')
        self.split(left, '离开的人会看到的')
        projects.set_level(self.path, 1, '巡检小车', True, [2])
        with contextlib.closing(sqlite3.connect(self.path, isolation_level=None)) as db:
            db.executescript(re.search(r'```sql\n(.*?)```', notes, re.S)[1])
            self.assertEqual({row[0] for row in db.execute('SELECT id FROM docs')}, {doc_id, public, inside, left, *kept})
            self.assertEqual([row[0] for row in db.execute('SELECT doc_id FROM doc_guides ORDER BY doc_id')], [public, inside])
            self.assertEqual([row[0] for row in db.execute('SELECT closed FROM docs WHERE made=1')], [1, 1])
            self.assertEqual(db.execute('PRAGMA foreign_key_check').fetchall(), [])
