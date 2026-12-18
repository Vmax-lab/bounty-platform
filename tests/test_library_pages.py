"""资料页：文件夹树、书架、表格、写和改、给谁看、主负责人名单、问答页。阿青是主负责人，老周是外人。"""
import json
import re

from bounty import attach, librarian, library, library_pages, tidy
from bounty.db import connect
from bounty.service import create_task, now
from tests.test_stages import Fixture

QING, MAN, ZHOU, NAN = 1, 2, 3, 4
SECRET = '暗号七四二九'


class PagesTest(Fixture):
    def setUp(self):
        super().setUp()
        with connect(self.path, write=True) as db:
            db.executemany('UPDATE users SET name=? WHERE id=?', [('阿青', 1), ('小满', 2), ('老周', 3), ('阿南', 4)])
            db.execute('INSERT INTO leads (user_id) VALUES (1)')

    def put(self, title, folder='现场', project='仓库盘点', body='托盘宽 42 厘米。', uid=MAN, **extra):
        return library.save(self.path, uid, body, title, project, folder=folder, **extra)

    def page(self, uid, url, status=200):
        response = self.clients[uid - 1].get(url)
        self.assertEqual(response.status_code, status, url)
        return response.text

    def send(self, uid, url, **data):
        return self.post(self.clients[uid - 1], url, data)

    def ask(self, uid, refs, answer=SECRET):
        with connect(self.path, write=True) as db:
            return db.execute('''INSERT INTO asks (user_id,project,question,via,created_at,answer,sources,trail,tries,answered_at) VALUES (?,'','验收要跑几天','web',?,?,?,?,1,?)''',
                              (uid, now(), answer, json.dumps(refs), json.dumps([dict(say='搜「验收」', refs=refs)]), now())).lastrowid

    def twigs(self, page):
        """树上的每一行：(名字, 数目)。"""
        tree = page[page.index('id="lib-tree"'):page.index('</nav>', page.index('id="lib-tree"'))]
        return [(name, int(count)) for name, count in re.findall(r'<span>([^<]+)</span><em class="num">(\d+)</em>', tree)]


class ShelfTest(PagesTest):
    def test_the_tree_opens_only_the_branch_being_read(self):
        for title, folder, project in (('尺寸', '现场', '仓库盘点'), ('照片', '现场/照片', '仓库盘点'), ('路线', '算法', '仓库盘点'), ('轮子', '底盘', '巡检小车'), ('先看', '', '巡检小车')):
            self.put(title, folder, project)
        self.assertEqual(self.twigs(self.page(ZHOU, '/library')), [('仓库盘点', 3), ('巡检小车', 2)])
        self.assertEqual(self.twigs(self.page(ZHOU, '/library?at=仓库盘点')), [('仓库盘点', 3), ('现场', 2), ('算法', 1), ('巡检小车', 2)])
        page = self.page(ZHOU, '/library?at=仓库盘点/现场')
        self.assertEqual(self.twigs(page), [('仓库盘点', 3), ('现场', 2), ('照片', 1), ('算法', 1), ('巡检小车', 2)])
        for title, there in (('尺寸', True), ('照片', True), ('路线', False), ('轮子', False)):
            self.assertEqual(f'aria-label="{title}"' in page, there, title)
        self.assertIn('href="/library?at=%E4%BB%93%E5%BA%93%E7%9B%98%E7%82%B9/%E7%8E%B0%E5%9C%BA/%E7%85%A7%E7%89%87"', page)

    def test_old_addresses_and_odd_names_still_work(self):
        self.put('尺寸')
        self.put('出差', '三月', '合作/北方')
        for url in ('/library?project=仓库盘点', '/library?at=仓库盘点', '/library?at=/仓库盘点/'):
            self.assertIn('aria-label="尺寸"', self.page(ZHOU, url))
        self.assertIn('aria-label="出差"', self.page(ZHOU, '/library?at=合作/北方/三月'))   # 项目名里有斜杠
        self.assertIn('这里还没有资料', self.page(ZHOU, '/library?at=没有的'))
        self.assertIn('没有找到', self.page(ZHOU, '/library?q=没有的'))
        self.assertIn('aria-label="尺寸"', self.page(ZHOU, '/library?at=仓库盘点&q=托盘'))
        self.assertNotIn('aria-label="尺寸"', self.page(ZHOU, '/library?at=合作/北方&q=托盘'))

    def test_task_contexts_and_put_away_ones(self):
        task = self.task(project='仓库盘点')
        library.save(self.path, QING, '做到一半', task_id=task)
        away = self.put('旧的')
        library.shelve(self.path, MAN, away)
        page = self.page(ZHOU, '/library?at=仓库盘点')
        self.assertIn(('任务的上下文', 1), self.twigs(page))
        self.assertNotIn('view=table', page)                         # 上下文没有属性，不给表格
        self.assertIn('推进基线', self.page(ZHOU, '/library?at=仓库盘点/任务的上下文'))
        self.assertNotIn('aria-label="旧的"', page)
        self.assertIn('aria-label="旧的"', self.page(ZHOU, '/library?shelved=1'))

    def test_a_long_folder_is_cut_and_can_be_opened_whole(self):
        for n in range(library_pages.ALL + 3):
            self.put(f'第 {n} 篇', '实验')
        rows = lambda url: self.page(ZHOU, url).count('<time>')
        self.assertEqual(rows('/library?at=仓库盘点/实验'), library_pages.ALL)
        self.assertEqual(rows('/library?at=仓库盘点/实验&all=1'), library_pages.ALL + 3)
        self.assertEqual(rows('/library'), library_pages.LATEST)


class TableTest(PagesTest):
    def setUp(self):
        super().setUp()
        self.put('夹爪', body='---\nstatus: 在做\nowner: 老周\ntags: [采购, 夹爪]\n---\n开口 60')
        self.put('相机', body='---\nstatus: 定了\nowner: 小满\ntags: [相机]\n---\n标定')
        self.put('报价', body=f'---\nstatus: 在做\nowner: {SECRET}\n---\n分开报', uid=QING, closed=True)

    def names(self, uid, query):
        page = self.page(uid, '/library?at=仓库盘点&view=table' + query)
        return re.findall(r'<b>([^<]+)</b>', page[page.index('<tbody'):page.index('</tbody>')]) if '<tbody' in page else []

    def test_sorting_and_filtering_live_in_the_address(self):
        self.assertEqual(self.names(MAN, '&sort=name'), sorted(['夹爪', '相机']))
        self.assertEqual(self.names(MAN, '&sort=-name'), sorted(['夹爪', '相机'], reverse=True))
        self.assertEqual(self.names(MAN, '&where=status:在做'), ['夹爪'])
        self.assertEqual(self.names(MAN, '&where=tags:采购&where=owner:老周'), ['夹爪'])
        self.assertEqual(self.names(MAN, '&where=tags:采购&where=owner:小满'), [])
        page = self.page(MAN, '/library?at=仓库盘点&view=table&where=status:在做&where=owner:老周')
        self.assertIn('去掉条件 状态 在做', page)
        self.assertEqual(page.count('class="spine s'), 2)          # 没筛中的沉下去，不是不见了
        self.assertEqual(len(re.findall(r'class="spine [^"]*\bout"', page)), 1)

    def test_hidden_ones_do_not_show_in_columns_or_choices(self):
        self.assertNotIn(SECRET, self.page(ZHOU, '/library?at=仓库盘点&view=table'))
        self.assertIn(SECRET, self.page(QING, '/library?at=仓库盘点&view=table'))
        self.assertEqual(self.names(ZHOU, f'&where=owner:{SECRET}'), [])

    def test_odd_input_is_shown_as_text(self):
        self.put('怪的', body='---\nstatus: "<b>x</b>"\n"><script>: 1\n---\n正文')
        for url in ('&where=status:<script>alert(1)</script>', '&sort=<script>', '&where=没有冒号', '&where=:', '&sort=-'):
            self.assertNotIn('<script>alert', self.page(MAN, '/library?at=仓库盘点&view=table' + url))


    def test_many_rows_and_a_narrow_pick(self):
        for n in range(library_pages.ALL + 5):
            self.put(f'记录 {n}', folder='日志', body=f"---\nstatus: {'定了' if n == 3 else '在写'}\n---\n第 {n} 天")
        page = self.page(MAN, '/library?at=仓库盘点/日志&view=table')
        self.assertEqual(page.count('<tr role="row"><th scope="row"'), library_pages.ALL)
        self.assertIn(f'看全部 {library_pages.ALL + 5} 篇', page)
        self.assertEqual(self.page(MAN, '/library?at=仓库盘点/日志&view=table&all=1').count('<tr role="row"><th scope="row"'), library_pages.ALL + 5)
        picked = self.page(MAN, '/library?at=仓库盘点/日志&view=table&where=status:定了')
        self.assertEqual([('out' in kind, name) for kind, name in re.findall(r'<a class="(spine[^"]*)".*?aria-label="([^"]+)"', picked)][0], (False, '记录 3'))   # 筛中的站在架上


class WhoTest(PagesTest):
    def setUp(self):
        super().setUp()
        self.open = self.put('公开的', body=f'见 [[报价单]]，和 {{}} 有关')
        self.shut = self.put('报价单', '合同', body=f'---\nstatus: {SECRET}\n---\n{SECRET}', uid=MAN, closed=True)

    def test_outsiders_find_nothing_anywhere(self):
        asked = self.ask(MAN, [['doc', self.shut]])
        urls = ['/library', '/library?at=仓库盘点', '/library?at=仓库盘点/合同', '/library?at=仓库盘点&view=table', '/library?at=仓库盘点&view=table&sort=status', f'/library?q={SECRET}', '/library?q=报价单',
                '/library?shelved=1', f'/library/{self.open}', '/library/new', f'/library/{self.open}/edit']
        for url in urls:
            page = self.page(ZHOU, url)
            for word in (SECRET, '合同') if url.startswith(('/library?at=仓库盘点/合同', f'/library?q={SECRET}')) else (SECRET, '合同', f'/library/{self.shut}"'):
                if not (word in url):
                    self.assertNotIn(word, page, url)
        self.assertEqual(self.twigs(self.page(ZHOU, '/library?at=仓库盘点')), [('仓库盘点', 1), ('现场', 1)])
        for url in (f'/library/{self.shut}', f'/library/{self.shut}?rev=1', f'/library/{self.shut}/edit', f'/library/{self.shut}/share', f'/library/asks/{asked}'):
            self.page(ZHOU, url, 404)
        self.assertNotIn(SECRET, self.page(ZHOU, f'/library/new?ask={asked}'))
        self.assertEqual(self.clients[ZHOU - 1].get(f'/library/asks/{asked}/state').json, dict(state='failed', say=''))
        self.send(ZHOU, f'/library/{self.shut}/shelve', away='1')
        self.assertIn(SECRET, self.page(MAN, f'/library/{self.shut}'))

    def test_the_writer_names_people_and_takes_them_off_again(self):
        url = f'/library/{self.shut}/share'
        self.assertIn('只给主负责人看', self.page(QING, f'/library/{self.shut}'))
        self.send(MAN, url, to='leads', people=['3'])
        page = self.page(ZHOU, f'/library/{self.shut}')
        self.assertIn('只给主负责人和 老周看', page)
        self.assertNotIn('/share"', page)                           # 看得到，但不能改给谁看
        self.page(ZHOU, url, 404)
        self.assertEqual(self.clients[ZHOU - 1].get('/library').text.count('class="spine'), 2)
        self.send(QING, url, to='leads')
        self.page(ZHOU, f'/library/{self.shut}', 404)
        self.send(QING, url, to='all')
        self.assertIn('全员能看', self.page(NAN, f'/library/{self.shut}'))

    def test_older_versions_are_mentioned_before_opening_up(self):
        for page in (f'/library/{self.shut}/share', f'/library/{self.shut}/edit'):
            self.assertNotIn('旧版也会一起公开', self.page(MAN, page))
        library.save(self.path, MAN, '删掉了要紧的', doc_id=self.shut, rev=1)
        for page in (f'/library/{self.shut}/share', f'/library/{self.shut}/edit'):
            self.assertIn('前面的 1 个旧版也会一起公开', self.page(MAN, page))

    def test_writing_and_editing_choose_readers(self):
        self.send(MAN, '/library/new', title='预算', project='仓库盘点', folder='合同/明年', body='一半', to='leads', people=['4'])
        with connect(self.path) as db:
            doc = next(row for row in library.outline(db, MAN) if row['title'] == '预算')
        self.assertEqual((doc['folder'], doc['closed']), ('合同/明年', 1))
        self.page(ZHOU, f"/library/{doc['id']}", 404)
        page = self.page(NAN, f"/library/{doc['id']}/edit")
        self.assertNotIn('给谁看', page)
        self.send(NAN, f"/library/{doc['id']}/edit", title='预算', body='三成', rev='1')      # 点了名的人能改正文，给谁看不动
        self.page(ZHOU, f"/library/{doc['id']}", 404)
        self.send(NAN, f"/library/{doc['id']}/edit", title='预算', body='偷偷公开', rev='2', to='all')
        self.page(ZHOU, f"/library/{doc['id']}", 404)
        self.assertIn('三成', self.page(MAN, f"/library/{doc['id']}"))
        refused = self.post(self.clients[MAN - 1], '/library/new', dict(title='又一篇', project='仓库盘点', body='密码：abc12345!', to='leads', people=['4']))
        self.assertRegex(refused.text, r'value="leads" checked')                              # 没存上，选好的还在
        self.assertRegex(refused.text, r'name="people" value="4" checked')

    def test_editing_can_move_it(self):
        self.send(ZHOU, f'/library/{self.open}/edit', title='公开的', body='搬家', rev='1', project='巡检小车', folder='底盘')
        self.assertIn('aria-label="公开的"', self.page(NAN, '/library?at=巡检小车/底盘'))
        self.put('占着', '现场')
        stuck = self.put('占着', '算法')
        page = self.send(ZHOU, f'/library/{stuck}/edit', title='占着', body='改过了', rev='1', project='仓库盘点', folder='现场').text
        self.assertIn('没挪过去', page)
        self.assertIn('改过了', page)

    def test_the_list_of_leads(self):
        for uid in (MAN, ZHOU):
            self.assertNotIn('/library/leads', self.page(uid, '/library'))
            self.page(uid, '/library/leads', 404)
            self.send(uid, '/library/leads', leads=[str(uid)])
        self.assertIn('/library/leads', self.page(QING, '/library'))
        self.assertIn('看得到全部资料', self.page(QING, '/library/leads'))
        self.assertIn('至少留一个', self.send(QING, '/library/leads').text)
        self.send(QING, '/library/leads', leads=['1', '3'])
        self.assertIn(SECRET, self.page(ZHOU, f'/library/{self.shut}'))
        self.send(ZHOU, '/library/leads', leads=['1'])
        self.page(ZHOU, f'/library/{self.shut}', 404)

    def test_answers_from_hidden_papers_say_so(self):
        asked, plain = self.ask(MAN, [['doc', self.shut]]), self.ask(MAN, [['doc', self.open]], '都能看')
        self.assertIn('用到了只给部分人看的资料', self.page(QING, f'/library/asks/{asked}'))
        self.assertIn('问答大家都看得到', self.page(ZHOU, '/library'))
        self.assertNotIn('用到了只给部分人看的资料', self.page(ZHOU, f'/library/asks/{plain}'))
        self.assertRegex(self.page(MAN, f'/library/new?ask={asked}'), r'value="leads" checked')   # 存成资料时先只给主负责人
        self.assertRegex(self.page(ZHOU, f'/library/new?ask={plain}'), r'value="all" checked')
        self.assertNotIn('私密任务', self.page(MAN, f'/library/new?ask={asked}'))
        task = create_task(self.path, MAN, dict(self.data, title='来访', private=True))   # 主负责人本来也看不到的，存之前说一声
        self.assertIn('用到了私密任务里的内容，存下来主负责人都看得到', self.page(MAN, f"/library/new?ask={self.ask(MAN, [['task', task]])}"))

    def test_private_tasks_stay_with_their_people(self):
        task = self.task(title='来访', private=True, viewers=[MAN], project='仓库盘点')
        doc = library.save(self.path, QING, SECRET, task_id=task)
        page = self.page(MAN, f'/library/{doc}')
        self.assertIn('看得到这个任务的人', page)
        self.assertNotIn(f'/library/{doc}/share', page)
        self.page(ZHOU, f'/library/{doc}', 404)
        self.assertNotIn('任务的上下文', self.page(ZHOU, '/library?at=仓库盘点'))


class ReadingTest(PagesTest):
    def test_two_people_editing_at_once(self):
        doc = self.put('尺寸', body='一')
        form = dict(title='尺寸', project='仓库盘点', folder='现场', rev='1')
        self.send(MAN, f'/library/{doc}/edit', **form, body='小满写的')
        for _ in range(2):                                                             # 拦下来以后再点一次，还是拦
            page = self.send(QING, f'/library/{doc}/edit', **form, body='阿青写的').text
            self.assertIn('name="rev" value="1"', page)
            self.assertIn('阿青写的', page)
            self.assertIn('看看最新的第 2 版', page)
        self.assertIn('小满写的', self.page(ZHOU, f'/library/{doc}'))
        self.send(QING, f'/library/{doc}/edit', **form, merged='2', body='并好的')
        self.assertIn('并好的', self.page(ZHOU, f'/library/{doc}'))
        self.assertEqual(self.send(MAN, f'/library/{doc}/edit', **form, merged='2', body='又晚了一步').status_code, 400)

    def test_an_old_page_does_not_undo_what_others_changed(self):
        """开着编辑页的时候，主负责人改了给谁看、挪了文件夹：只改一个错字，别的都照现在的。"""
        doc = self.put('尺寸', body='托盘宽 42 厘米')
        fields = lambda page: {**{name: value for name, value in re.findall(r'name="(rev|was_\w+|title|project|folder)"[^>]*?value="([^"]*)"', page)},
                               'to': re.search(r'name="to" value="(\w+)" checked', page)[1], 'people': re.findall(r'name="people" value="(\d+)" checked', page)}
        old = fields(self.page(MAN, f'/library/{doc}/edit'))
        library.share(self.path, QING, [doc], True, [])
        library.move(self.path, QING, doc, project='财务', folder='账')
        self.assertEqual(self.send(MAN, f'/library/{doc}/edit', **old, body='托盘宽 43 厘米').status_code, 200)
        now_ = lambda: next((row['closed'], row['project'], row['folder'], row['body']) for row in [self.row(doc)])
        self.assertEqual(now_(), (1, '财务', '账', '托盘宽 43 厘米'))
        self.page(ZHOU, f'/library/{doc}', 404)
        fresh = fields(self.page(MAN, f'/library/{doc}/edit'))                         # 自己真改了的才算数
        self.send(MAN, f'/library/{doc}/edit', **dict(fresh, to='leads', people=[str(ZHOU)], folder='账/新'), body='托盘宽 43 厘米')
        self.assertEqual(now_(), (1, '财务', '账/新', '托盘宽 43 厘米'))
        self.page(ZHOU, f'/library/{doc}')
        self.send(MAN, f'/library/{doc}/edit', **dict(fields(self.page(MAN, f'/library/{doc}/edit')), to='all', people=[]), body='托盘宽 43 厘米')
        self.assertEqual(now_()[0], 0)

    def row(self, doc):
        with connect(self.path) as db:
            return dict(db.execute('SELECT * FROM docs WHERE id=?', (doc,)).fetchone())

    def test_what_was_typed_is_always_given_back(self):
        doc, long = self.put('尺寸', body='一'), '很长的一段话' * 6000
        library.save(self.path, QING, '二', doc_id=doc, rev=1)
        self.page(MAN, f'/library/{doc}/edit')
        with self.clients[MAN - 1].session_transaction() as session:
            form = dict(title='尺寸', rev='1', body=long, csrf=session['csrf'])
        page = self.clients[MAN - 1].post(f'/library/{doc}/edit', data=form, content_type='multipart/form-data').text      # 写得长，又被拦下来
        self.assertTrue(long in page)
        library.share(self.path, QING, [doc], True, [])
        page = self.send(ZHOU, f'/library/{doc}/edit', title='尺寸', rev='2', body='老周写的字')     # 写到一半不给看了
        self.assertEqual(page.status_code, 404)
        self.assertIn('老周写的字', page.text)
        self.assertIn('action="/library/new"', page.text)
        self.assertRegex(page.text, r'value="leads" checked')
        self.assertEqual(self.clients[ZHOU - 1].get(f'/library/{doc}/edit').status_code, 404)
        task = self.task()
        context = library.save(self.path, QING, '先写好的', task_id=task)
        page = self.send(MAN, '/library/new', task=str(task), body='小满也写了').text              # 两个人同时写第一份上下文
        self.assertIn('小满也写了', page)
        self.assertIn(f'action="/library/{context}/edit"', page)
        self.assertIn('name="merged" value="1"', page)
        self.assertEqual(self.send(MAN, f'/library/{context}/edit', rev='0', merged='1', body='并好的').status_code, 200)
        self.assertEqual(self.row(context)['body'], '并好的')

    def test_renaming_says_which_links_break(self):
        doc = self.put('相机标定')
        self.put('先看这篇', body='看 [[相机标定]]')
        page = self.send(MAN, f'/library/{doc}/edit', title='相机的标定', project='仓库盘点', folder='现场', rev='1', body='托盘宽 42 厘米。').text
        self.assertIn('「先看这篇」里写的还是旧名字', page)

    def test_numbers_too_big_are_simply_not_there(self):
        for url in ('/library/{}', '/library/asks/{}', '/tasks/{}'):
            self.page(MAN, url.format(10 ** 20), 404)
        for key in ('ask', 'task'):
            self.page(MAN, f'/library/new?{key}={10 ** 20}', 404)

    def test_properties_become_labels_that_lead_to_the_same_ones(self):
        doc = self.put('夹爪', body='---\nstatus: 在做\ntags:\n  - 采购\n  - "[[老周]]"\n---\n# 结论\n用两指的')
        page = self.page(ZHOU, f'/library/{doc}')
        self.assertIn('class="st active"', page)
        self.assertIn('where=tags:%E9%87%87%E8%B4%AD', page)
        self.assertIn('<dt>标签</dt>', page)
        self.assertNotIn('[[老周]]', page)
        self.assertNotIn('---', page[page.index('<div class="rt">'):])

    def test_too_long_for_the_form(self):
        doc = self.put('长的', body='长' * (library_pages.WEB_BYTES // 3 + 10))
        page = self.page(MAN, f'/library/{doc}/edit')
        self.assertIn('用命令行同步改', page)
        self.assertNotIn('<textarea', page)

    def test_newcomers_are_sent_to_sign_in(self):
        for url in ('/library', '/library/1', '/library/leads', '/library/asks/1'):
            self.assertEqual(self.app.test_client().get(url).status_code, 302)

    def test_asking_and_following_up(self):
        self.put('尺寸')
        page = self.send(ZHOU, '/library/asks', question='托盘多宽', project='仓库盘点').text
        self.assertIn('托盘多宽', page)
        self.assertIn('wait-books', page)
        self.page(NAN, '/library/asks/1', 404)                                         # 没答完的只有问的人看得到
        self.assertNotIn('托盘多宽', self.page(NAN, '/library'))
        librarian.next_ask(self.path)
        librarian.answer(self.path, 1, '42 厘米。')
        self.assertIn('托盘多宽', self.page(NAN, '/library'))
        self.send(NAN, '/library/asks', question='谁量的', after='1')
        self.assertNotIn('谁量的', self.page(MAN, '/library/asks/1'))
        self.assertEqual(self.clients[3].get('/library/asks/2/state').json['state'], 'waiting')
        librarian.next_ask(self.path)
        librarian.answer(self.path, 2, '没写。')
        self.assertIn('谁量的', self.page(MAN, '/library/asks/1'))
        self.assertIn('接着问', self.page(MAN, '/library/asks/1'))
        with connect(self.path) as db:
            self.assertEqual(librarian.one(db, 1, ZHOU)['project'], '仓库盘点')


class TidyTest(PagesTest):
    """图书管理员整理出来的：导读、拆成的几篇、扔文件、最近理了什么。"""
    def split(self, title='流水账', uid=MAN, pages=('托盘尺寸', '相机标定'), word='', **extra):
        """一份长的，拆成几篇：(原文, {标题: 编号})。"""
        raw = self.put(title, '待整理', body=f'# 乱记\n\n{word}' + '现场量了三次。' * 400, uid=uid, **extra)
        made = {name: tidy.page(self.path, raw, 1, name, '测量', f'---\nstatus: 定了\nsource: "[[{title}]]"\n---\n\n{name}的结论{word}。\n\n- 要记的\n\n## 原文\n\n当时写的：{word}量了三次')['doc_id'] for name in pages}
        tidy.done(self.path, raw, 1, f'一共三个月的事{word}。', [dict(text=f'{name}定了{word}', page=name) for name in pages] or [dict(text='先断电', page='')], list(pages), '说明书', 2 if pages else 0)
        return raw, made

    def article(self, uid, doc):
        page = self.page(uid, f'/library/{doc}')
        return page[page.index('<article'):page.index('</article>')]

    def file(self, uid, name='十月会议.docx', data=b'x' * 50):
        row = attach.begin(self.path, uid, name, len(data))
        attach.put(self.path, uid, row['id'], 0, data)
        return str(row['id'])

    def test_a_split_original_leads_with_its_guide(self):
        raw, made = self.split()
        page = self.article(ZHOU, raw)
        self.assertIn('图书管理员写的，按第 1 版', page)
        self.assertIn('class="guide lit"', page)
        self.assertIn('拆成了 2 篇，有 2 段没收进去', page)
        for name, number in made.items():
            self.assertRegex(page, rf'<a href="/library/{number}" title="{name}">.*?{name}定了')          # 要点通到那一篇
            self.assertRegex(page, rf'class="spine [^>]*href="/library/{number}"')
        self.assertIn('<details class="lib-full', page)                                                   # 长的先收着
        self.assertNotIn('提到它的', page)                                                                # 已经在架上的不再列一遍
        library.save(self.path, MAN, '改过的，' * 900, doc_id=raw, rev=1)
        page = self.article(ZHOU, raw)
        self.assertIn('按第 1 版，原文后来又改了', page)
        self.assertNotIn('guide lit', page)
        self.assertNotIn('class="guide', self.page(ZHOU, f'/library/{raw}?rev=1'))                        # 旧版上不摆导读和操作
        self.assertNotIn('name="how"', self.page(ZHOU, f'/library/{raw}?rev=1'))

    def test_a_guide_without_pages(self):
        raw, _ = self.split('说明书', pages=())
        page = self.article(ZHOU, raw)
        self.assertIn('先断电', page)
        self.assertNotIn('class="shelf', page)
        self.assertIn('理了 1 份</p>', self.page(ZHOU, '/library'))

    def test_a_made_page_says_where_it_came_from(self):
        raw, made = self.split()
        doc = made['托盘尺寸']
        page = self.article(ZHOU, doc)
        self.assertIn('图书管理员整理</span>', page)
        self.assertIn('来自《流水账》', page)
        self.assertLess(page.index('托盘尺寸的结论'), page.index('<details class="lib-full'))
        self.assertLess(page.index('<details class="lib-full'), page.index('当时写的'))
        self.assertNotIn('<dt>来源</dt>', page)
        self.assertNotIn('name="how"', self.page(ZHOU, f'/library/{doc}'))
        self.assertNotIn('在原文上改给谁看', self.page(ZHOU, f'/library/{doc}'))
        self.assertIn(f'href="/library/{raw}/share"', self.page(MAN, f'/library/{doc}'))
        self.assertIn('不再自动更新', self.page(ZHOU, f'/library/{doc}/edit'))
        self.send(ZHOU, f'/library/{doc}/edit', title='托盘尺寸', body='老周重写的', rev='1')
        page = self.article(MAN, doc)
        self.assertIn('有人改过，以后不再自动更新', page)
        self.assertNotIn('图书管理员整理</span>', page)
        self.assertIn('老周重写的', page)

    def test_everything_follows_the_original(self):
        raw, made = self.split(f'{SECRET}账', word=SECRET, closed=True)
        self.split('说明书', pages=())
        urls = ['/library', '/library?queue=1', '/library?at=仓库盘点', '/library?at=仓库盘点/测量', '/library?at=仓库盘点/原文', '/library?at=仓库盘点&view=table', '/library?q=托盘尺寸', '/library?shelved=1']
        for url in urls:
            page = self.page(ZHOU, url)
            self.assertNotIn(SECRET, page, url)
            self.assertNotIn('aria-label="托盘尺寸"', page, url)
        self.assertNotIn('成了', self.page(ZHOU, '/library'))                                             # 数目也不露
        self.assertNotIn('测量', self.page(ZHOU, '/library'))
        for doc in (raw, *made.values()):
            for tail in ('', '/edit', '?rev=1'):
                self.page(ZHOU, f'/library/{doc}{tail}', 404)
            self.send(ZHOU, f'/library/{doc}/tidy', how='never')
            self.send(ZHOU, f'/library/{doc}/shelve', away='1', pages='1')
        self.assertIn('成了 2 篇', self.page(QING, '/library'))
        self.assertIn('只给主负责人看', self.article(QING, made['托盘尺寸']))
        library.share(self.path, MAN, [raw], False)
        self.assertIn(SECRET, self.article(ZHOU, made['托盘尺寸']))

    def test_originals_are_tucked_in_the_last_row(self):
        raw, made = self.split()
        page = self.page(ZHOU, '/library?at=仓库盘点')
        self.assertRegex(page, r'<b>原文</b><span class="num">1 份</span>')
        self.assertNotIn('aria-label="流水账"', page)                                                     # 不上架，只在那一行里
        self.assertLess(page.index('托盘尺寸的结论'), page.index('<details class="raws"'))
        self.assertIn(f'href="/library/{raw}"', page[page.index('<details class="raws"'):])
        self.assertIn('aria-label="流水账"', self.page(ZHOU, '/library?at=仓库盘点/原文'))                # 专门进来看的直接列
        self.assertIn('<details class="raws"', self.page(ZHOU, '/library?at=仓库盘点&view=table'))

    def test_asking_and_calling_it_off(self):
        doc = self.put('短的')
        self.assertIn('请图书管理员整理', self.page(ZHOU, f'/library/{doc}'))
        page = self.send(ZHOU, f'/library/{doc}/tidy', how='ask').text
        self.assertIn('排队中，图书管理员回来就理', page)
        self.assertIn('wait-books', page)
        self.assertIn('aria-label="短的"', self.page(NAN, '/library?queue=1'))
        self.assertIn('1 份在排队，等它回来', self.page(NAN, '/library'))
        for _ in range(tidy.TRIES):
            tidy.release(self.path, doc, 1, '没有能读的文字')
        page = self.page(ZHOU, f'/library/{doc}')
        self.assertIn('没整理成：试了几次没理成，原文还在，可以再试一次', page)
        self.assertIn('再试一次', page)
        self.assertNotIn('name="how"', self.send(ZHOU, f'/library/{doc}/shelve', away='1').text)
        self.send(ZHOU, f'/library/{doc}/shelve', away='0')
        self.assertIn('请图书管理员整理', self.send(ZHOU, f'/library/{doc}/tidy', how='never').text)
        self.assertIn('how 只能是', self.send(ZHOU, f'/library/{doc}/tidy', how='别的').text)
        task = self.task(project='仓库盘点')
        self.assertNotIn('name="how"', self.page(ZHOU, f"/library/{library.save(self.path, QING, '做到一半', task_id=task)}"))

    def test_a_picture_has_no_retry_button(self):
        self.send(MAN, '/library/drop', project='仓库盘点', to='all', attachments=[self.file(MAN, '照片.png')])
        with connect(self.path, write=True) as db:
            doc = db.execute("SELECT doc_id FROM attachments WHERE name='照片.png'").fetchone()[0]
            db.execute("UPDATE attachments SET filing='no_text',note='没有能读的文字，原件可以下载' WHERE doc_id=?", (doc,))
        page = self.page(ZHOU, f'/library/{doc}')
        for word in ('再试一次', '没整理成', '请图书管理员整理'):
            self.assertNotIn(word, page)

    def test_an_excerpt_says_how_long_the_original_is(self):
        self.send(MAN, '/library/drop', project='仓库盘点', to='all', attachments=[self.file(MAN, '长的.txt')])
        with connect(self.path, write=True) as db:
            doc = db.execute("SELECT doc_id FROM attachments WHERE name='长的.txt'").fetchone()[0]
            db.execute("UPDATE attachments SET filing='done',wrote=1,chars=90000,sent_at=? WHERE doc_id=?", (now(), doc))
            library.rewrite(db, doc, '摘录的字' * 4000, fresh=False)
        tidy.done(self.path, doc, 1, '讲盘点。', [], [], '', 0)
        fold = re.search(r'<details class="lib-full.*?</summary>', self.article(ZHOU, doc), re.S)[0]
        self.assertIn('摘录', fold)
        self.assertNotIn('全文', fold)
        self.assertRegex(fold, r'原件共 9 万 字')

    def test_a_new_name_only_mentions_pages_people_changed(self):
        raw, made = self.split()
        ours = self.put('我写的', body='见 [[流水账]]')
        page = self.send(MAN, f'/library/{raw}/edit', title='十一月流水账', body='# 乱记\r\n\r\n' + '现场量了三次。' * 400, rev='1').text
        self.assertIn('我写的', page)
        self.assertNotRegex(page, r'旧名字[^<]*托盘尺寸')
        with connect(self.path) as db:
            self.assertEqual([row[0] for row in db.execute("SELECT id FROM docs WHERE body LIKE '%[[流水账]]%'")], [ours])
            self.assertNotIn('\r', db.execute('SELECT body FROM docs WHERE id=?', (raw,)).fetchone()[0])
        self.assertNotIn('原文又改了', self.page(ZHOU, f'/library/{raw}'))

    def test_many_pages_are_also_listed_by_name(self):
        names = [f'第 {n} 件事' for n in range(12)]
        raw, _ = self.split(pages=names)
        page = self.article(ZHOU, raw)
        listed = re.search(r'<ol class="set-list">.*?</ol>', page, re.S)
        self.assertIsNotNone(listed)
        for name in names:
            self.assertIn(f'<span>{name}</span>', listed[0])
        few, _ = self.split('另一份', pages=names[:3])
        self.assertNotIn('set-list', self.article(ZHOU, few))

    def test_the_numbers_agree(self):
        self.split()
        self.put('手写的')
        page = self.page(ZHOU, '/library?at=仓库盘点')
        count, = {number for name, number in self.twigs(page) if name == '仓库盘点'}
        heading = page[page.index('class="place-h"'):]
        self.assertEqual((count, int(re.search(r'class="num">(\d+)<', heading)[1])), (4, 4))

    def test_the_front_page_shows_a_few_of_each(self):
        raw, _ = self.split(pages=[f'第 {n} 件事' for n in range(12)])
        page = self.page(ZHOU, '/library')
        lot = page[page.index('class="lot"'):page.index('shelf-note', page.index('class="lot"'))]
        self.assertEqual(lot.count('class="spine'), library_pages.BOOKS)
        self.assertIn('拆成 12 篇', lot)
        self.assertIn('成了 12 篇', page)

    def test_putting_away_asks_about_the_pages(self):
        raw, made = self.split()
        self.assertIn('连拆出来的 2 篇一起', self.page(ZHOU, f'/library/{raw}'))
        self.send(ZHOU, f'/library/{raw}/shelve', away='1')
        self.assertIn('aria-label="托盘尺寸"', self.page(ZHOU, '/library'))
        self.send(ZHOU, f'/library/{raw}/shelve', away='0')
        self.send(ZHOU, f'/library/{raw}/shelve', away='1', pages='1')
        self.assertNotIn('aria-label="托盘尺寸"', self.page(ZHOU, '/library'))
        self.send(ZHOU, f'/library/{raw}/shelve', away='0')
        self.assertIn('aria-label="托盘尺寸"', self.page(ZHOU, '/library'))

    def test_dropping_files_in(self):
        page = self.page(MAN, '/library')
        self.assertRegex(page, r'value="all" checked')                                                    # 不另外说，就跟着项目
        page = self.send(MAN, '/library/drop', project='巡检小车', to='leads', attachments=[self.file(MAN), self.file(MAN, '日志.txt')]).text
        self.assertIn('2 份交给图书管理员了', page)
        self.assertIn('aria-label="十月会议，只给部分人看"', page)
        self.assertIn('待整理', self.page(MAN, '/library?at=巡检小车'))
        self.assertNotIn('十月会议', self.page(ZHOU, '/library?queue=1'))
        doc = re.search(r'href="/library/(\d+)"[^>]*aria-label="十月会议', page)[1]
        self.assertIn('十月会议.docx', self.article(QING, doc))
        page = self.send(MAN, '/library/drop?at=仓库盘点', project='仓库盘点', to='all', attachments=[self.file(MAN, '公开的.md')]).text
        self.assertIn('aria-label="公开的"', self.page(ZHOU, '/library?queue=1'))

    def test_what_could_not_be_dropped_is_still_there(self):
        mine, others = self.file(MAN), self.file(QING, '别人的.txt')
        page = self.send(MAN, '/library/drop', project='', to='leads', people=['4'], attachments=[mine])
        self.assertEqual(page.status_code, 400)
        self.assertRegex(page.text, rf'data-picked data-id="{mine}"')
        self.assertRegex(page.text, r'name="people" value="4" checked')
        self.assertIn('还没有选文件', self.send(MAN, '/library/drop', project='仓库盘点').text)
        for odd in (others, '99999', 'x', str(10 ** 30)):
            page = self.send(MAN, '/library/drop', project='仓库盘点', to='all', attachments=[odd])
            self.assertEqual(page.status_code, 400, odd)
            self.assertNotIn('别人的', page.text)
        self.assertNotIn('别人的', self.page(MAN, '/library?queue=1'))
