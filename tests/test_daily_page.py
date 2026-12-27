"""早报的三个页面和「发现」页上的入口：照接口约定的字段画，不经过抓取和写作。"""
import copy
import html
from pathlib import Path
import re
import tempfile
import unittest

from flask import Blueprint, render_template
from app import create_app
from bounty import library
from bounty.db import connect

EVIL = '<img src=x onerror=alert(1)>{{7*7}}"><script>1</script>'
CARD = dict(id=41, day='2026-12-25', kind='paper', title='一段手机视频分出衣服', original_title='Layered Clothing', summary='误差从 5.9 mm 降到 4.1 mm。',
            score=None, grade='值得看', tags=['数字人与服装'], source='arXiv', url='https://example.org/41', sources=[dict(name='arXiv', url='https://example.org/41')],
            authors=['Example A'], published_at='2026-12-24T19:10:00+00:00', stars=None, stars_per_day=None, growth_basis='', license='', notice='',
            saved=False, brief_state='ready', detail_state='idle', can_generate=True, featured=True)
BRIEF = dict(cells=[
    dict(key='one', label='一句话', basis='claim', text='手机拍一圈就能分出衣服。', quote=''),
    dict(key='why', label='为什么选它', basis='experiment', text='不用相机阵列。', quote='A single phone video is enough.'),
    dict(key='problem', label='卡在哪', basis='inference', text='衣服和身体粘在一起。', quote=''),
    dict(key='trust', label='别全信', basis='uncertain', text='只测了室内。', quote=''),
    dict(key='use', label='对我们有什么用', basis='inference', text='可以拿来对比初始化。', quote='')],
    flow=dict(input='一段视频', steps=[dict(text='估计身体', new=False), dict(text='分层优化', new=True), dict(text='导出网格', new=False)], output='能动的衣服', basis='claim', quote=''),
    chart=dict(label='表面误差', unit='mm', higher=False, rows=[dict(label='旧做法', value=5.9, quote='5.9 mm'), dict(label='这篇', value=4.1, quote='4.1 mm')]),
    chart_note='', links=[dict(name='原文', url='https://example.org/41'), dict(name='代码', url='https://example.org/code')], omitted=0)
PAPER = dict(takeaway='手机拍一圈就够。', sections=[
    dict(label='研究问题', blocks=[dict(type='paragraph', basis='claim', text='要几十台相机。', quote='Dense capture is required.', refs=[])]),
    dict(label='已有工作', blocks=[dict(type='paragraph', basis='literature', text='前人固定了相机。', quote='', refs=[dict(title='Earlier Study', url='https://arxiv.org/abs/2601.00001')])]),
    dict(label='核心直觉', blocks=[
        dict(type='formula', basis='inference', latex='e=mc^2', symbols=[dict(symbol='e', meaning='误差')], intuition='越远越贵。', quote='', refs=[]),
        dict(type='figure', mode='illustration', kind='interactive', title='拖一拖', caption='只演示直觉。', x_label='位置', y_label='代价', fn='quadratic', x_min=-2, x_max=2, quote='',
             sliders=[dict(name='a', label='权重', min=0, max=2, step=0.5, value=1)])]),
    dict(label='方法', blocks=[
        dict(type='paragraph', heading='先分层', basis='experiment', text='误差降低 31%。', quote='Error is reduced by 31%.', refs=[]),
        dict(type='figure', mode='paper', kind='bar', title='误差', caption='', x_label='设置', y_label='毫米', quote='5.9 and 4.1', series=[dict(name='误差', points=[['旧', 5.9], ['新', 4.1]])])])],
    quick=[dict(label='局限', basis='uncertain', text='只测了室内。', quote='', refs=[])], omitted=2)
SHORT = dict(takeaway='能直接用。', sections=[
    dict(label='用途', basis='source', text='把扫描变成网格。', quote='Turns scans into meshes.'),
    dict(label='上手', basis='claim', text='装一个包就行。', quote=''),
    dict(label='局限', basis='source', text='文中没有', quote='')])


def card(**change):
    return dict(copy.deepcopy(CARD), **change)


def edition(entries=(), picks=(), weekly=(), **issue):
    entries = list(entries)
    counts = {kind: sum(x['kind'] == kind for x in entries) for kind in ('paper', 'github', 'news')}
    done = sum(x['brief_state'] == 'ready' for x in entries)
    return dict(issue=dict(dict(day='2026-12-25', state='published', paper_state='ready', published_at=None, counts=counts,
                                completed=done, total=len(entries), notice=''), **issue),
                previous='2026-12-24', following=None, picks=list(picks), weekly=list(weekly), entries=entries)


class DailyPage(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        path = str(Path(self.temp.name) / 'business.sqlite3')
        self.app = create_app({'TESTING': True, 'DAILY_ENABLED': True, 'DATABASE': path, 'SECRET_KEY': 'test-only'})
        if 'daily' not in self.app.blueprints:      # 只有页面、还没有接口时，网址照约定占位
            page = Blueprint('daily', __name__)
            for name, rule in dict(today='/daily', issue='/daily/<day>', item='/daily/item/<int:item_id>', archive='/daily/archive',
                                   status='/daily/item/<int:item_id>/status', task='/daily/item/<int:item_id>/task').items():
                page.add_url_rule(rule, name, lambda **_: '')
            for name, rule in dict(request_detail='detail', save='save', discuss='talk').items():
                page.add_url_rule(f'/daily/item/<int:item_id>/{rule}', name, lambda **_: '', methods=['POST'])
            self.app.register_blueprint(page)
        self.app.add_url_rule('/_look/<name>', 'daily.look', lambda name: render_template(name + '.html', daily=self.data))
        with connect(path, write=True) as db:
            db.execute("INSERT INTO users(name,password) VALUES ('owner','!')")
        self.browser = self.app.test_client()
        with self.browser.session_transaction() as session:
            session['user_id'] = 1

    def look(self, name, data):
        self.data = data
        reply = self.browser.get('/_look/' + name)
        self.assertEqual(reply.status_code, 200)
        return reply.text.split('<main', 1)[1].split('</main>', 1)[0]

    def item(self, **change):
        shown = dict(brief=copy.deepcopy(BRIEF), detail=None, material='full', talk_url=None)
        return self.look('daily_item', dict(issue=edition()['issue'], entry=card(**{**shown, **change})))

    def test_text_from_outside_never_becomes_markup(self):
        bad = card(title=EVIL, original_title=EVIL, summary=EVIL, source=EVIL, tags=[EVIL, 'VLA'], authors=[EVIL], license=EVIL, notice=EVIL,
                   sources=[dict(name=EVIL, url='https://example.org/41'), dict(name=EVIL, url='https://example.org/42')])
        rows = [dict(bad, id=n, kind=kind) for n, kind in enumerate(('paper', 'github', 'news'), 1)]
        said = dict(basis=EVIL, text=EVIL, quote=EVIL)
        brief = dict(cells=[dict(said, key=EVIL, label=EVIL), dict(said, key='one', label=EVIL)], flow=dict(input=EVIL, steps=[dict(text=EVIL, new=True)], output=EVIL, basis=EVIL, quote=EVIL),
                     chart=dict(label=EVIL, unit=EVIL, higher=True, rows=[dict(label=EVIL, value=1, quote=EVIL), dict(label=EVIL, value=2, quote=EVIL)]), chart_note=EVIL, links=[dict(name=EVIL, url='https://example.org/41')], omitted=1)
        plot = dict(type='figure', mode='paper', title=EVIL, caption=EVIL, x_label=EVIL, y_label=EVIL, quote=EVIL)
        detail = dict(takeaway=EVIL, omitted=0, quick=[dict(said, label=EVIL, refs=[])], sections=[dict(label=EVIL, blocks=[
            dict(said, type='paragraph', heading=EVIL, refs=[dict(title=EVIL, url='javascript:alert(1)')]), dict(plot, kind='bar', series=[dict(name=EVIL, points=[[EVIL, 1]])]), dict(plot, kind='flow', steps=[EVIL, EVIL])])])
        pages = [self.look('daily', edition(rows, rows, rows, notice=EVIL, state='partial')), self.item(**{**bad, 'brief': brief, 'detail': detail, 'detail_state': 'ready'}),
                 self.look('daily_archive', dict(q=EVIL, kind='', tag=EVIL, saved=False, page=1, pages=1, total=3, issues=[], entries=rows))]
        for page in pages:
            self.assertNotIn('<img src=x', page)
            self.assertNotIn('<script>1', page)
            self.assertNotIn('49&#34;&gt;', page)
            self.assertNotIn('href="javascript:', page)
            self.assertIn(html.escape(EVIL, quote=False).split('"')[0], page)
            for plotted in re.findall(r"data-plot='([^']*)'", page):
                self.assertNotIn('<', plotted)

    def test_links_out_open_apart_without_telling_where_from(self):
        page = self.item(sources=[dict(name='arXiv', url='https://example.org/41'), dict(name='另一处', url='https://example.org/42')], detail=copy.deepcopy(PAPER), detail_state='ready')
        links = re.findall(r'<a [^>]*href="https://[^>]*>', page)
        self.assertEqual(len(links), 4)
        for link in links:
            self.assertIn('rel="noopener noreferrer"', link)

    def test_a_missing_address_leaves_no_dead_link(self):
        page = self.item(url='', sources=[dict(name='名单外', url='')], brief=dict(BRIEF, links=[dict(name='原文', url='')]))
        self.assertNotIn('href=""', page)
        self.assertNotIn('看原文', page)
        self.assertNotIn('看原文', self.item(url='', sources=[], brief=None, brief_state='failed'))

    def test_brief_reads_in_order_and_says_where_each_part_comes_from(self):
        page = self.item()
        spots = [page.index(word) for word in ('手机拍一圈就能分出衣服。', '为什么选它', '卡在哪', '怎么做的', '效果', '别全信', '对我们有什么用')]
        self.assertEqual(spots, sorted(spots))
        self.assertEqual(re.findall(r'<section class="dl-cell b-(\w+)', page), ['experiment', 'inference', 'uncertain', 'inference'])
        self.assertIn('A single phone video is enough.', page)
        self.assertIn('模型写的，未经人工核对', page)
        self.assertIn('/daily/item/41/task', page)
        project = self.item(kind='github', brief=dict(BRIEF, cells=BRIEF['cells'][:1]))
        self.assertIn('作者主张', project)
        self.assertNotIn('论文声称', project)        # 仓库里没有论文
        self.assertIn('有 3 处没能核实，已去掉', self.item(brief=dict(BRIEF, omitted=3)))
        self.assertNotIn('没能核实', page)

    def test_flow_marks_the_new_step_even_when_there_is_none_or_several(self):
        self.assertEqual(re.findall(r'<li class="([\w ]+)">', self.item().split('dl-flow', 1)[1].split('</ol>', 1)[0]), ['end in', 'step', 'new', 'step past', 'end out past'])
        for marks in ([0, 0, 0], [1, 1, 0]):
            steps = [dict(text=str(n), new=bool(new)) for n, new in enumerate(marks)]
            page = self.item(brief=dict(BRIEF, flow=dict(BRIEF['flow'], steps=steps)))
            self.assertEqual(page.count('新的一步'), sum(marks))
        self.assertNotIn('dl-flow', self.item(brief=dict(BRIEF, flow=None)))

    def bars(self, **chart):
        page = self.item(brief=dict(BRIEF, chart=dict(BRIEF['chart'], **chart)))
        part = page.split('class="dl-vs', 1)[1].split('</div>', 1)[0]
        return part, re.findall(r'<li class="([\w ]*)" style="--v:([\d.]+);--z:([\d.]+)">', part)

    def test_chart_starts_at_zero_and_colours_the_better_one(self):
        part, bars = self.bars()
        self.assertIn('越低越好', part)
        self.assertEqual(bars, [('', '1.0000', '0.0000'), ('best', '0.6949', '0.0000')])
        part, bars = self.bars(unit='%', higher=True, rows=[dict(label='a', value=26.67, quote=''), dict(label='b', value=40, quote='')])
        self.assertEqual([bar[1] for bar in bars], ['0.2667', '0.4000'])     # 百分比按满分一百画
        part, bars = self.bars(unit='无', higher=True, rows=[dict(label='a', value=-1, quote=''), dict(label='b', value=3, quote='')])
        self.assertEqual(bars, [(' minus', '0.2500', '0.0000'), ('best', '0.7500', '0.2500')])
        self.assertIn('−1', part)
        self.assertNotIn('无', part)
        _, bars = self.bars(rows=[dict(label='a', value=0, quote=''), dict(label='b', value=0, quote='')])
        self.assertEqual([bar[0] for bar in bars], ['', ''])                 # 一样就不分高下
        page = self.item(brief=dict(BRIEF, chart=None, chart_note='只给了柱状图。'))
        self.assertIn('只给了柱状图。', page)
        self.assertNotIn('dl-vs', page)

    def test_long_reading_of_a_paper(self):
        page = self.item(detail=copy.deepcopy(PAPER), detail_state='ready').split('id="deep"', 1)[1]
        self.assertEqual(re.findall(r'href="#part-(\d)"', page), ['1', '2', '3', '4'])
        self.assertEqual(re.findall(r'<div class="dl-say b-(\w+)', page), ['claim', 'literature', 'inference', 'experiment'])
        for words in ('论文声称', '文献已有结论', '合理推断', '实验结果', '不确定的猜测', 'Earlier Study', '示意，不是实测', '论文里的数据', '有 2 处没能核实，已去掉', '<math'):
            self.assertIn(words, page)
        self.assertRegex(page, r'<td>旧</td><td>5\.9</td>')      # 画不出图时数字也在
        self.assertNotIn('生成精读', page)
        self.assertNotIn('只读到了摘要', page)
        self.assertIn('只读到了摘要', self.item(detail=copy.deepcopy(PAPER), detail_state='ready', material='abstract'))

    def test_long_reading_of_a_project(self):
        page = self.item(kind='github', detail=copy.deepcopy(SHORT), detail_state='ready').split('id="deep"', 1)[1]
        self.assertEqual(re.findall(r'<div class="dl-say b-(\w+)', page), ['source', 'claim'])
        self.assertIn('原文事实', page)
        self.assertIn('<p class="dl-gap">文中没有</p>', page)
        self.assertNotIn('dl-toc', page)

    def test_progress_and_failure_are_told_as_they_are(self):
        words = dict(idle='生成精读', queued='大约 5 分钟', fetching='大约 5 分钟', writing='大约 5 分钟', failed='这次没写成')
        for state, word in words.items():
            page = self.item(detail_state=state, can_generate=state in ('idle', 'failed'))
            deep = page.split('id="deep"', 1)[1]
            self.assertIn(f'data-state="{state}"', deep)
            self.assertIn(word, deep)
            self.assertEqual('data-ask' in deep, state in ('idle', 'failed'))
            self.assertNotIn('dl-say', deep)
            self.assertNotRegex(deep, r'\d+\s*%')      # 不编百分比
        full = self.item(can_generate=False, notice='今天的精读额度用完了，明天再来')
        self.assertIn('今天的精读额度用完了，明天再来', full)
        self.assertNotIn('data-ask', full)

    def test_old_items_without_a_brief_still_open(self):
        page = self.item(brief=None)
        self.assertIn('误差从 5.9 mm 降到 4.1 mm。', page)
        self.assertIn('看原文', page)
        self.assertIn('没写成', self.item(brief=None, brief_state='failed'))
        self.assertIn('还在写', self.item(brief=None, brief_state='writing'))
        self.assertNotIn('None', self.item(brief=None, published_at=None, authors=[], grade=None))

    def test_day_keeps_the_given_order_and_shows_each_story_once(self):
        rows = [card(id=1, kind='news'), card(id=2, grade='必看'), card(id=3), card(id=4, kind='github', grade='必看'), card(id=5)]
        page = self.look('daily', edition(rows, rows[1:2]))
        self.assertEqual(re.findall(r'data-item="(\d)"', page), ['2', '3', '5', '4', '1'])
        self.assertEqual(re.findall(r'<b class="(?:dl-n )?num">(\d)</b>(?!篇|个|条)', page.split('id="papers"', 1)[1]), ['1', '2', '3', '4', '5'])
        self.assertEqual(re.findall(r'class="dl-plane"[^>]*data-item="(\d)"', page), ['2'])
        self.assertEqual(page.split('class="dl-glints"', 1)[1].split('</span>', 1)[0].count('<i '), 5)      # 倒影一条一道
        self.assertIn('模型写的，未经人工核对', page)

    def test_day_without_papers_and_day_that_failed_are_different(self):
        news = [card(id=2, kind='news')]
        none, failed = (self.look('daily', edition(news, paper_state=state, state='published' if state == 'none' else 'partial')) for state in ('none', 'failed'))
        self.assertIn('arXiv 今天没有公布新论文', none)
        self.assertIn('论文没抓全', failed)
        self.assertNotIn('没有公布新论文', failed)
        self.assertIn('今天没有特别值得看的', self.look('daily', edition(news)))
        for page in (none, failed):
            self.assertNotIn('0</b>篇论文', page)
        for state, words in dict(waiting='还没来', writing='正在写', published='今天没有特别值得看的').items():
            page = self.look('daily', edition(state=state, paper_state='waiting' if state == 'waiting' else 'ready'))
            self.assertIn(words, page)
            self.assertIn('/daily/2026-12-24', page)
            self.assertNotIn('模型写的', page)
        self.assertIn('没抓到', self.look('daily', edition(state='partial', paper_state='failed')))
        self.assertIn('写好 1 条，一共 2 条', self.look('daily', edition([card(id=1), card(id=2, brief_state='writing')], state='writing')))

    def test_unknown_numbers_are_left_out(self):
        page = self.look('daily', edition([card(id=1), card(id=2, kind='github', tags=[]), card(id=3, brief_state='queued', summary='', tags=[], grade=None)]))
        self.assertNotIn('None', page)
        self.assertNotIn('颗星', page)
        self.assertIn('还在写', page)
        speed = self.look('daily', edition([card(kind='github', stars=900, stars_per_day=58.2, growth_basis='since_creation')]))
        self.assertIn('+58</b>', speed)
        self.assertIn('建库以来平均', speed)

    def test_sunday_brings_the_week_back(self):
        week = [card(id=7, day='2026-12-22')]
        page = self.look('daily', edition([card(id=1)], weekly=week)).split('id="week"', 1)[1]
        self.assertIn('data-item="7"', page)
        self.assertIn('12 月 22 日', page)

    def test_archive_keeps_the_other_choices_when_one_changes(self):
        page = self.look('daily_archive', dict(q='布料', kind='paper', tag='VLA', saved=True, page=1, pages=3, total=70, issues=[], entries=[card()]))
        later = html.unescape(re.search(r'href="([^"]*page=2[^"]*)"', page)[1])
        for part in ('kind=paper', 'tag=VLA', 'saved=1', 'q='):
            self.assertIn(part, later)
        self.assertNotIn('page=', html.unescape(re.search(r'class="chip keep" href="([^"]*)"', page)[1]))

    def test_archive_goes_by_month(self):
        counts = dict(paper=2, github=0, news=1)
        issues = [dict(day=day, state='published', paper_state=papers, counts=counts if papers == 'ready' else dict(counts, paper=0, news=0), lead=lead)
                  for day, papers, lead in (('2027-01-02', 'ready', '头条'), ('2026-12-31', 'none', ''), ('2026-12-30', 'ready', '另一条'))]
        page = self.look('daily_archive', dict(q='', kind='', tag='', saved=False, page=1, pages=1, total=3, issues=issues, entries=[]))
        self.assertEqual(re.findall(r'<h2><b class="num">(\d+)</b>月', page), ['1', '12'])
        self.assertEqual(page.count('class="dl-day"'), 3)
        self.assertIn('没有新论文', page)
        self.assertIn('没有特别值得看的', page)

    def test_a_library_page_written_by_the_paper_offers_no_edits(self):
        with connect(self.app.config['DATABASE'], write=True) as db:
            mine = library.put(db, 1, '一篇正文', '自己写的', '样例项目')
            db.execute("INSERT OR IGNORE INTO daily_issues(day) VALUES ('2026-12-25')")
            item = db.execute("INSERT INTO daily_items(day,kind,source_key,original_title,meta,abstract,tags) VALUES ('2026-12-25','paper','2612.00001','A','{}','','[]')").lastrowid
            made = library.put(db, 1, '另一篇正文', '早报写的', '样例项目')
            db.execute('UPDATE docs SET daily_item_id=? WHERE id=?', (item, made))
        for doc, shown in ((mine, True), (made, False)):
            page = self.browser.get(f'/library/{doc}').text
            for act in ('edit', 'tidy', 'shelve'):
                self.assertEqual(bool(re.search(rf'(?:href|action)="/library/{doc}/{act}', page)), shown, (doc, act))

    def test_entrance_follows_the_switch(self):
        self.assertRegex(self.browser.get('/').text, r'<a class="dl-door" href="/daily"')
        self.app.jinja_env.globals['daily_enabled'] = False
        self.assertNotIn('dl-door', self.browser.get('/').text)
