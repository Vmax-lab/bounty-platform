"""论文简读的原图、图注和原文入口。只用本地样刊。"""
import re
import tempfile
import unittest

from bounty import daily
from bounty.db import connect
from mission_daily_demo import build


def figure(n):
    return dict(image=f'https://arxiv.org/html/0000.00001v1/x{n}.png',
                source=f'https://arxiv.org/html/0000.00001v1#S1.F{n}',
                label=f'图 {n}', caption=f'对照第 {n} 组结果。')


class DailyFigureView(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        root = tempfile.TemporaryDirectory()
        cls.addClassCleanup(root.cleanup)
        app, _ = build(None, root.name)
        cls.app = app
        cls.path = app.config['DATABASE']
        with connect(cls.path, write=True) as db:
            db.execute("INSERT INTO users(id,name,password) VALUES(1,'读者','!')")
        cls.client = app.test_client()
        with cls.client.session_transaction() as session:
            session['user_id'] = 1

    def item(self, *figures, number=41):
        with connect(self.path, write=True) as db:
            db.execute("""UPDATE daily_items SET brief_json=json_set(brief_json,'$.figures',json(?))
                          WHERE id=?""", (daily.encode(figures), number))
        reply = self.client.get(f'/daily/item/{number}')
        self.assertEqual(reply.status_code, 200)
        return reply.text

    def test_places_at_most_two_originals_beside_problem_and_method(self):
        page = self.item(figure(2), figure(6), figure(7))
        self.assertEqual(page.count('class="dl-zoom"'), 2)
        order = [page.index(s) for s in ('卡在哪', '对照第 2 组', '怎么做的', '对照第 6 组', '效果')]
        self.assertEqual(order, sorted(order))
        self.assertNotIn('x7.png', page)
        for part in ('data-save', '/41/talk', 'href="#deep"', 'dl-toc', '看原句', 'data-next'):
            self.assertIn(part, page)

    def test_caption_and_source_do_not_depend_on_image_loading(self):
        fig = dict(figure(2), label='图 2 <例>', caption='对照 <em>两组</em> & 结果')
        self.assertNotIn('dl-original', self.item(fig))
        # Exercise template escaping separately, even for text the reader rejects.
        with self.app.test_request_context():
            page = self.app.jinja_env.get_template('components/daily_read.html').module.paper_figure(fig)
        page = str(page)
        block = page.split('class="dl-fig dl-original">', 1)[1].split('</figure>', 1)[0]
        self.assertIn('<b>图 2 &lt;例&gt;</b>', block)
        self.assertIn('对照 &lt;em&gt;两组&lt;/em&gt; &amp; 结果', block)
        self.assertIn(f'src="{fig["image"]}"', block)
        self.assertIn('loading="lazy"', block)
        self.assertIn(f'href="{fig["image"]}"', block)
        self.assertIn(f'href="{fig["source"]}"', block)
        for tag in re.findall(r'<(?:img|a) [^>]+>', block):
            self.assertIn('referrerpolicy="no-referrer"', tag)
            if tag.startswith('<a '):
                self.assertIn('rel="noopener noreferrer"', tag)
                self.assertIn('target="_blank"', tag)

    def test_no_placeholder_for_missing_figures_or_other_kinds(self):
        self.assertNotIn('dl-original', self.item())
        for number in (42, 43):
            self.assertNotIn('dl-original', self.item(figure(2), number=number))
        for field in ('image', 'source'):
            self.assertNotIn('dl-original', self.item(dict(figure(2), **{field: 'https://example.org/sample'})))
            for foreign in ('0000.00002v1', '0000.00001v2'):
                value = figure(2)[field].replace('0000.00001v1', foreign)
                self.assertNotIn('dl-original', self.item(dict(figure(2), **{field: value})))
