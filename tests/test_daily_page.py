"""早报的三个页面和「发现」页上的入口：照接口约定的字段画，不经过抓取和写作。"""
import copy
import html
from pathlib import Path
import re
import tempfile
import unittest

from flask import Blueprint, render_template
from app import create_app
from bounty.db import connect

EVIL = '<img src=x onerror=alert(1)>{{7*7}}"><script>1</script>'
CARD = dict(id=41, day='2026-12-25', kind='paper', title='一段手机视频分出衣服', original_title='Layered Clothing', summary='误差从 5.9 mm 降到 4.1 mm。',
            score=91, tags=['数字人与服装'], source='arXiv', url='https://example.org/41', sources=[dict(name='arXiv', url='https://example.org/41')],
            authors=['Example A'], published_at='2026-12-24T19:10:00+00:00', stars=None, stars_per_day=None, growth_basis='', license='',
            saved=False, brief_state='ready', detail_state='ready', featured=True)
DETAIL = dict(takeaway='手机拍一圈就够。', sections=[
    dict(label='问题', basis='source', text='要几十台相机。', quote='Dense capture is required.'),
    dict(label='关键结果', basis='experiment', text='误差降低 31%。', quote='Error is reduced by 31%.'),
    dict(label='局限', basis='source', text='文中没有', quote=''),
    dict(label='启发', basis='inference', text='可以拿来对比初始化。', quote='')])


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
        change.setdefault('detail', copy.deepcopy(DETAIL))
        return self.look('daily_item', dict(issue=edition()['issue'], entry=dict(card(**change), material=change.get('material', 'full'), talk_url=change.get('talk_url'))))

    def test_text_from_outside_never_becomes_markup(self):
        bad = card(title=EVIL, original_title=EVIL, summary=EVIL, source=EVIL, tags=[EVIL, 'VLA'], authors=[EVIL], license=EVIL,
                   sources=[dict(name=EVIL, url='https://example.org/41')] * 2)
        rows = [dict(bad, id=n, kind=kind) for n, kind in enumerate(('paper', 'github', 'news'), 1)]
        detail = dict(takeaway=EVIL, sections=[dict(label=EVIL, basis=EVIL, text=EVIL, quote=EVIL)])
        pages = [self.look('daily', edition(rows, rows, rows, notice=EVIL, state='partial')), self.item(**{**bad, 'detail': detail}),
                 self.look('daily_archive', dict(q=EVIL, kind='', tag=EVIL, saved=False, page=1, pages=1, total=3, issues=[], entries=rows))]
        for page in pages:
            self.assertNotIn('<img src=x', page)
            self.assertNotIn('<script>1', page)
            self.assertNotIn('49&#34;&gt;', page)
            self.assertIn(html.escape(EVIL, quote=False).split('"')[0], page)

    def test_original_links_open_apart_without_telling_where_from(self):
        page = self.item(sources=[dict(name='arXiv', url='https://example.org/41'), dict(name='另一处', url='https://example.org/42')])
        links = re.findall(r'<a [^>]*https://example\.org[^>]*>', page)
        self.assertGreaterEqual(len(links), 2)
        for link in links:
            self.assertIn('rel="noopener noreferrer"', link)

    def test_every_paragraph_says_where_it_comes_from(self):
        page = self.item()
        says = re.findall(r'<div class="dl-say (\w+)">.*?(原文事实|作者的说法|实验结果|模型推断)', page, re.S)
        self.assertEqual(says, [('source', '原文事实'), ('experiment', '实验结果'), ('inference', '模型推断')])
        self.assertIn('<p class="dl-gap">文中没有</p>', page)
        self.assertNotIn('只读到了摘要', page)
        self.assertIn('只读到了摘要', self.item(material='abstract'))

    def test_progress_and_failure_are_told_as_they_are(self):
        words = dict(idle='还没有详解', queued='排上队了', fetching='正在读原文', writing='正在写详解', failed='没写成')
        for state, word in words.items():
            page = self.item(detail_state=state, detail=None)
            self.assertIn(f'data-state="{state}"', page)
            self.assertIn(word, page)
            self.assertNotIn('dl-say', page)
            self.assertNotRegex(page, r'\d+\s*%')      # 不编百分比

    def test_day_without_papers_and_day_that_failed_are_different(self):
        news = [card(id=2, kind='news')]
        none, failed = (self.look('daily', edition(news, paper_state=state)) for state in ('none', 'failed'))
        self.assertIn('今天没有新论文', none)
        self.assertIn('论文没抓到', failed)
        self.assertNotIn('今天没有新论文', failed.replace('不代表今天没有新论文', ''))
        for page in (none, failed):
            self.assertNotIn('0</b>篇论文', page)
        waiting = self.look('daily', edition(state='waiting', paper_state='waiting'))
        self.assertIn('还没来', waiting)
        self.assertIn('/daily/2026-12-24', waiting)

    def test_unknown_numbers_are_left_out(self):
        page = self.look('daily', edition([card(id=1, score=None), card(id=2, kind='github', tags=[]), card(id=3, brief_state='queued', score=None, summary='', tags=[])]))
        self.assertNotIn('None', page)
        self.assertNotIn('很相关', page)
        self.assertNotIn('颗星', page)
        self.assertIn('还没写好', page)
        self.assertNotIn('None', self.item(score=None, published_at=None, authors=[]))

    def test_front_never_leaves_one_story_alone_in_a_row(self):
        for n, below in {1: 0, 4: 0, 5: 0, 6: 2, 7: 3, 8: 4, 9: 4, 10: 6}.items():
            rows = [card(id=i) for i in range(1, n + 1)]
            front = self.look('daily', edition(rows, rows)).split('class="dl-front', 1)[1].split('</section>', 1)[0]
            self.assertEqual(front.count('class="dl-top'), n)
            rest = front.split('class="dl-rest', 1)[1] if 'class="dl-rest' in front else ''
            self.assertEqual(rest.count('class="dl-top'), below, n)
            self.assertEqual(rest.startswith(' two'), below % 3 > 0, n)

    def test_every_paper_is_on_the_page_once_below_the_front(self):
        rows = [card(id=i, tags=[tag]) for i, tag in enumerate(['三维重建', 'VLA', '没听过的', '高斯泼溅'] * 5, 1)]
        page = self.look('daily', edition(rows, rows[:3])).split('data-groups', 1)[1]
        self.assertEqual(sorted(map(int, re.findall(r'data-item="(\d+)"', page))), list(range(1, 21)))
        self.assertEqual(sorted(map(int, re.findall(r'data-at="(\d+)"', page))), list(range(20)))

    def test_archive_keeps_the_other_choices_when_one_changes(self):
        page = self.look('daily_archive', dict(q='布料', kind='paper', tag='VLA', saved=True, page=1, pages=3, total=70, issues=[], entries=[card()]))
        later = html.unescape(re.search(r'href="([^"]*page=2[^"]*)"', page)[1])
        for part in ('kind=paper', 'tag=VLA', 'saved=1', 'q='):
            self.assertIn(part, later)

    def test_entrance_follows_the_switch(self):
        self.app.jinja_env.globals['daily_enabled'] = True
        page = self.browser.get('/').text
        self.assertRegex(page, r'<a class="dl-door" href="/daily"')
        self.assertIn('daily.css', page)
        self.app.jinja_env.globals['daily_enabled'] = False
        page = self.browser.get('/').text
        self.assertNotIn('dl-door', page)
        self.assertNotIn('daily.css', page)


if __name__ == '__main__':
    unittest.main()
