"""Local editor tests use a private temporary pool of invented credentials and a fake API."""
import argparse
import contextlib
from io import StringIO
import json
from pathlib import Path
import tempfile
import unittest

from bounty.daily_math import mathml
from bounty.daily_paper import validate
from mission_daily_paper import pilot, research
from mission_daily_pool import Budget, Pool, PRICES, Unavailable, price, retry_after


def sample():
    paragraph = dict(type='paragraph', text='测量误差减少。', basis='claim')
    eq = dict(type='formula', basis='inference', latex=r'\frac{x_i}{y}',
              symbols=[dict(symbol=s, meaning='观测量') for s in ('x','i','y')], intuition='分母越大，比例越小。')
    chart = dict(type='figure', kind='bar', mode='paper', quote='before 25, after 22', x_label='方案',
                 y_label='误差', title='室内误差', caption='越低越好。',
                 series=[dict(name='误差', points=[['前',25],['后',22]])])
    sections = [dict(label=k, blocks=[paragraph.copy()]) for k in ('研究问题','已有工作','核心直觉','方法')]
    sections[1]['blocks'][0].update(basis='literature', refs=[1])
    sections[2]['blocks'].append(eq)
    sections[3]['blocks'].append(chart)
    quick = [dict(label=k, basis='uncertain', text='文中没有') for k in ('关键数字','局限','代码与数据')]
    return dict(title_zh='如何减少误差', detail=dict(takeaway='仅限室内。', sections=sections, quick=quick))


class Review(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        path = Path(root.name)
        self.args = argparse.Namespace(raw=path/'raw', paper=8, out=path/'out', prices=PRICES,
                                       pool=path/'pool', prompt=path/'prompt')
        self.profile = dict(base_url='https://api.openai.com/v1',
                            models=dict(fast='gpt-6-luna', standard='gpt-6.2-sol', pro='gpt-6.3-astra'),
                            keys=[dict(name='a',key='fake-first'), dict(name='b',key='fake-next')])
        self.args.pool.write_text(json.dumps(self.profile))
        self.args.pool.chmod(0o600)
        self.args.prompt.write_bytes('原文。\r\n'.encode())
        self.paper = dict(id=8,kind='paper',title='Example',abstract='Abstract',text='before 25, after 22',
                          material='full',url='https://arxiv.org/abs/0000.00000',internal='no-private-data')
        self.args.raw.write_text(json.dumps(dict(day='2026-12-25',items=[self.paper])))
        self.sent = []
        self.delays = []
        self.replies = []

    def mock(self, key, path, body):
        self.sent.append((key, path, body))
        self.assertNotIn('no-private-data', json.dumps(body))
        if self.replies:
            return self.replies.pop(0)
        if path == '/responses':
            ref = dict(type='url_citation', title='Earlier study', url='https://arxiv.org/abs/0000.00001', start_index=5)
            output = [dict(type='web_search_call', status='completed'), dict(type='message', content=[
                dict(type='output_text', text='已有工作。', annotations=[ref,dict(ref,url='https://example.org')])])]
            return 200, {}, dict(output=output,usage=dict(input_tokens=100, output_tokens=30))
        return 200, {}, dict(choices=[dict(finish_reason='stop', message=dict(content=json.dumps(sample())))],
                             usage=dict(prompt_tokens=1000, prompt_tokens_details=dict(cached_tokens=200),
                                        completion_tokens=500))

    def pool(self):
        pool = Pool(self.args.pool, transport=self.mock, sleep=self.delays.append)
        self.addCleanup(pool.close)
        return pool

    def test_pilot(self):
        with contextlib.redirect_stdout(StringIO()):
            pilot(self.args, lambda *_: self.pool())
        self.assertEqual([r[1] for r in self.sent], ['/responses', '/chat/completions'])
        self.assertTrue(all(r[2]['model']=='gpt-6.3-astra' for r in self.sent))
        self.assertTrue(self.sent[-1][2]['messages'][0]['content'].startswith('原文。\r\n'))
        result = json.loads((self.args.out/'paper.json').read_text())
        ref = result['detail']['sections'][1]['blocks'][0]['refs'][0]
        self.assertEqual(ref['title'],'Earlier study')
        self.assertEqual([ref], result['search_sources'])
        html = (self.args.out/'preview.html').read_text()
        for token in ('<mfrac>', 'data-plot=', '1,630 token', '0.01200', '其中缓存'):
            self.assertIn(token, html)
        self.assertNotIn('fake-first',html)
        self.assertNotIn(b'fake-first', (self.args.pool.parent/'daily-usage.sqlite3').read_bytes())

    def test_no_completed_search(self):
        self.replies.append((200, {}, dict(output=[])))
        with self.assertRaises(Unavailable):
            research(self.pool(), self.paper, dict(issue='one'))
        self.assertEqual(len(self.sent), 1)

    def test_figures_math_and_citations(self):
        for path in ('fake-ref', 'number', 'quote', 'symbol', 'script', 'label'):
            with self.subTest(path):
                draft = sample()
                s = draft['detail']['sections']
                s[1]['blocks'][0]['refs'] = [dict(title='Unverified', url='https://arxiv.org/abs/0000.00001')]
                if path!='fake-ref':
                    draft['search_sources'] = s[1]['blocks'][0]['refs']
                if path=='quote':
                    s[3]['blocks'][1]['quote'] = 'before 25, after 22 invented'
                if path=='number':
                    s[3]['blocks'][1]['series'][0]['points'][0][1] = 18
                if path=='symbol':
                    s[2]['blocks'][1]['symbols'].pop()
                if path=='script':
                    s[2]['blocks'][1]['latex'] = r'\href{x}{click}'
                if path=='label':
                    s[0]['label'] = '方法'
                with self.assertRaises(ValueError):
                    validate(self.paper,draft)
        self.assertIn('<msubsup>',mathml(r'e_i^2'))
        self.assertNotIn('<img', mathml('<img>'))

    def test_meter_and_limits(self):
        p = self.pool()
        model = p.models['pro']
        self.assertEqual(price(p.rates,model,1000,200,500,1),36_480_000)
        self.assertEqual(price(p.rates,model,300000,0,100,0),4_806_000_000)
        self.replies = [(200, {}, {})]
        p.call('pro', dict(max_completion_tokens=15000), issue='i', paper='p')
        self.assertTrue(p.bill[0]['estimated'])
        self.assertGreaterEqual(p.bill[0]['usd'],.6)
        with self.assertRaises(Budget):
            p.call('pro', dict(max_completion_tokens=40000), issue='i', paper='p')
        self.assertEqual(len(self.sent), 1)
        p.limits['issue'] = 1
        with self.assertRaises(Budget):
            p.call('fast', dict(max_completion_tokens=1), issue='i')
        p.call('fast', dict(max_completion_tokens=20), issue='i', demand=True)
        self.assertEqual(len(self.sent), 2)

    def test_key_order_wait_and_config(self):
        p = self.pool()
        self.replies = [(401, {}, {}), (429,{'retry-after':'4'}, {})]
        p.call('fast',dict(max_completion_tokens=500),issue='i')
        self.assertEqual([r[0] for r in self.sent], ['fake-first','fake-next','fake-next'])
        self.assertEqual(self.delays,[4])
        self.assertEqual(retry_after({'x-ratelimit-reset-tokens':'1m20ms'}),61)
        self.profile['base_url']='https://example.org/v1'
        self.args.pool.write_text(json.dumps(self.profile))
        with self.assertRaises(ValueError):
            self.pool()
        self.args.pool.chmod(0o644)
        with self.assertRaises(ValueError):
            self.pool()
