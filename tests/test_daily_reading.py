"""Synthetic first round, public origins and model. No real network or credentials."""
import argparse
import contextlib
from io import StringIO
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from bounty.daily_copy import _numbers
from bounty.daily_digest import CELLS, assess
from bounty.daily_evidence import Evidence, technical
from daily_writer import reading as reading

QUOTE = 'We measured 72% with control and 88% with joint training.'
DAY = '2026-12-25'


def review(kind='paper', score=4):
    data = dict(title_zh='联合训练：提高抓取成功率', tags=['机器人'], review=[
        dict(reason='有直接实验依据。', quote=QUOTE,score=score) for _ in range(5)],
        cells={k:dict(text='在对照实验中改进了抓取。',basis='claim',quote=QUOTE) for k,_,_ in CELLS[kind]})
    if kind!='news':
        data.update(flow=dict(input='输入图像',output='输出轨迹',quote=QUOTE,basis='claim',
                              steps=[dict(text='选取动作',new=i==1) for i in range(3)]))
    if kind=='paper':
        data.update(chart=dict(label='通过率',unit='%',higher=True,
                              rows=[dict(label=k,value=v,quote=QUOTE) for k,v in [('control',72),('joint training',88)]]))
    return data


def response(data):
    reply = dict(choices=[dict(finish_reason='stop',message=dict(content=json.dumps(data)))],
                 usage=dict(prompt_tokens=120,completion_tokens=90))
    return 200,{},reply


class Reading(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        root = Path(d.name)
        self.args = argparse.Namespace(first=root,raw=root/'raw.json',pool=root/'pool',out=root/'out',
                                      prices=reading.PRICES,policy=reading.QUALITY,execute=True)
        self.args.pool.write_text(json.dumps(dict(base_url='https://api.openai.com/v1',
            models=dict(fast='gpt-6-luna',standard='gpt-6.2-sol',pro='gpt-6.3-astra'),
            keys=[dict(name='fixture',key='not-a-real-key')])))
        self.args.pool.chmod(0o600)
        self.policy = reading.load(self.args.policy)
        self.rows = [dict(id=i,kind='paper',title='Joint training',abstract='Robots',source='arXiv',
                          url=f'https://arxiv.org/abs/0000.{i:05d}') for i in range(1,12)]
        self.rows += [dict(id=12,kind='github',url='https://github.com/example/project',
                           title='Project',source='GitHub',abstract='Robot code'),
                      dict(id=13,kind='news',url='https://research.google/blog/model/',source='Research',
                           title='Introducing a model',abstract='Research')]
        reading.write_json(root,'raw.json',dict(day=DAY,items=self.rows))
        reading.write_json(root,'inputs.json',dict(day=DAY,items=self.rows))
        reading.write_json(root,'daily-real.json',dict(issue=dict(day=DAY),
                           entries=[dict(r,score=91 if r['id']!=3 else None) for r in self.rows]))
        self.calls, self.fetched = [], []
        self.fail = False

    def fake(self,host,path,limit):
        self.fetched.append((host,path))
        if host=='api.openalex.org':
            return b'{"results":[]}'
        if host=='api.github.com' and path.endswith('/contents'):
            return b'[{"type":"dir","name":"src"}]'
        if path.endswith('0000.00011v1'):
            raise OSError()
        return ('<article><p>'+QUOTE*48+'</p></article>').encode()

    def model(self,key,path,body):
        self.assertEqual(body['model'],'gpt-6.2-sol')
        name = body['response_format']['json_schema']['name']
        self.calls.append(name)
        rows = json.loads(body['messages'][1]['content'])
        if name=='compare':
            return response(dict(items=[dict(id=r['id'],grade='值得看',reason='有充分材料。') for r in rows]))
        self.assertIn(QUOTE,rows['text'])
        if self.fail:
            raise TimeoutError()
        return response(review(rows['kind'],1 if rows['id']==10 else 4))

    def execute(self):
        with contextlib.redirect_stdout(StringIO()):
            return reading.run(self.args,self.model,Evidence(self.policy,get=self.fake,sleep=lambda _:None))

    def test_estimate_does_not_open_pool_or_fetch(self):
        self.args.execute = False
        with patch.object(reading,'Pool',side_effect=AssertionError()):
            self.assertTrue(self.execute())
        self.assertFalse(self.args.out.exists())
        self.assertFalse(self.fetched)

    def test_resume_after_interrupt_and_keep_all_over_threshold(self):
        self.fail = True
        self.assertFalse(self.execute())
        self.fail = False
        self.assertTrue(self.execute())
        out = self.args.out
        items = reading.load(out/'daily-real.json')
        self.assertEqual(items['issue']['counts'],dict(paper=9,github=1,news=1))
        self.assertEqual(len(items['picks']),5)
        self.assertIn(3,[i['id'] for i in items['entries']])
        self.assertTrue(any(p.endswith('/contents') for _,p in self.fetched))
        self.assertTrue(any(p.endswith('/readme') for _,p in self.fetched))
        decisions = reading.load(out/'decisions.json')
        self.assertEqual(decisions['10']['grade'],'不上')
        self.assertIn('未获取全文',decisions['11']['reason'])
        self.assertEqual(len(decisions['3']['review']),5)
        self.assertNotIn('abstract',str(items))
        entry = reading.load(out/'daily-items-real/3.json')['entry']
        self.assertTrue(entry['brief']['flow']['steps'][1]['new'])
        self.assertNotIn('review',entry)
        before = self.calls.copy()
        self.assertTrue(self.execute())
        self.assertEqual(before,self.calls)

    def test_flow_requires_exact_quote_covering_input_steps_and_output(self):
        row = dict(self.rows[0], text=QUOTE)
        for basis in ('experiment', 'claim'):
            for field in ('input', 'output', 'step'):
                raw = review()
                flow = raw['flow']
                flow['basis'] = basis
                if field == 'step':
                    flow['steps'][1]['text'] = '达到 88%'
                else:
                    flow[field] = '达到 88%'
                valid = assess(row, raw, self.policy)['brief']
                self.assertEqual(valid['flow']['basis'], basis)
                for quote in ('', 'We measured 72%', 'Invented result 88%.'):
                    with self.subTest(basis=basis, field=field, quote=quote):
                        flow['quote'] = quote
                        checked = assess(row, raw, self.policy)['brief']
                        self.assertEqual((checked['flow']['basis'], checked['flow']['quote']), ('uncertain', ''))
                        self.assertEqual(checked['omitted'], 1)

    def test_bad_numbers_and_quotes_cannot_pass_as_chart_data(self):
        row = dict(self.rows[0],text=QUOTE)
        for field,value in (('value',89),('quote','Unrelated text 88%')):
            data = review()
            data['chart']['rows'][1][field] = value
            checked = assess(row,data,self.policy)
            self.assertIsNone(checked['brief']['chart'])
            self.assertEqual(checked['brief']['omitted'],1)
        data = review()
        for criterion in data['review'][:2]:
            criterion['quote'] = 'Imaginary result.'
        self.assertNotIn('brief',assess(row,data,self.policy))

    def test_comparisons_keep_actual_model_names_and_unit_bound_evidence(self):
        row = dict(self.rows[0],text='GR00T was the control. FasterWAM used joint training. '+QUOTE)
        data = review()
        a,b = data['chart']['rows']
        a['label'],b['label'] = 'GR00T','FasterWAM'
        checked = assess(row,data,self.policy,verdict='值得看',named=True)
        self.assertEqual([r['label'] for r in checked['brief']['chart']['rows']],['GR00T','FasterWAM'])
        for name in ('甲策略','乙策略','inventedModel','GR00T2'):
            a['label'] = name
            self.assertIsNone(assess(row,data,self.policy)['brief']['chart'])
        a.update(label='GR00T',value=80)
        self.assertIsNone(assess(row,data,self.policy)['brief']['chart'])

    def test_intervals_and_compounds_are_not_negative_measurements(self):
        self.assertEqual(_numbers(r'93--95% 21--35\% near-100\%'),{'93','95%','21','35%','100%'})
        self.assertEqual(_numbers('-35% and −0.6'),{'-35%','-0.6'})

    def test_political_news_and_untrusted_redirects_are_not_fetched(self):
        for change in (dict(title='Election spending on AI models'),dict(url='https://example.org/models')):
            self.assertFalse(technical(dict(self.rows[-1],**change)))
        evidence = Evidence(self.policy,get=self.fake,sleep=lambda _:None)
        with self.assertRaises(ValueError):
            evidence.fulltext(dict(self.rows[0],url='https://example.org/abs/0000.00001'))
        self.assertFalse(self.fetched)
