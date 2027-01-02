"""Ballots, equal evidence, no publication quota. All data and all model calls are synthetic."""
import argparse
import contextlib
from io import StringIO
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from tests import test_daily_final as earlier
from tests.test_daily_reading import QUOTE, response
from daily_writer import selection as selection
from daily_writer import vote as vote


def answer(n, elected):
    return dict(id=n,grade='必看',change='换基线' if elected else '无',proof='真机',
                undermined=False,defect='无',reason='对照可以改变训练基线。' if elected else '只有局部进步。')


class Selection(unittest.TestCase):
    def test_no_forced_top_grade_or_minimum(self):
        for level in ('值得看','一般'):
            with tempfile.TemporaryDirectory() as root:
                pool = Mock()
                pool.call.return_value = response(dict(items=[dict(answer(1,True),grade=level)]))[2]
                result = vote.select(pool,[dict(id=1,kind='paper')],{},Path(root))
                self.assertEqual([r['grade'] for r in result],[level])
                self.assertEqual(pool.call.call_count,2)

    def test_even_groups_both_orders_only_disputes_and_replay(self):
        seen = {}
        batches = []
        def process(tier,body,**kwargs):
            rows = json.loads(body['messages'][1]['content'])
            batches.append([row['id'] for row in rows])
            self.assertLessEqual(len(rows),40)
            output = []
            for row in rows:
                n = row['id']
                self.assertEqual(set(row),{'id','kind'})
                seen[n] = seen.get(n,0)+1
                win = n<=60 or n==61 and seen[n]!=2 or n==62 and seen[n]==2
                a = answer(n,win)
                if n==63:
                    a.update(change='换训练方法',proof='无')
                if n==64:
                    a.update(change='换基线',undermined=True)
                output.append(a)
            return response(dict(items=output))[2]
        pool = Mock()
        pool.call.side_effect = process
        with tempfile.TemporaryDirectory() as root:
            args = pool,[dict(id=i,kind='paper') for i in range(1,68)],{},Path(root)
            result = vote.select(*args)
            self.assertNotEqual(batches[0]+batches[1],batches[2]+batches[3])
            self.assertEqual(sorted(batches[4]),[61,62])
            self.assertEqual(len(batches),5)
            self.assertEqual({r['id'] for r in result if r['grade']=='必看'},set(range(1,62)))
            self.assertEqual(result,vote.select(*args))
            self.assertEqual(len(batches),5)

    def setUp(self):
        self.calls = []
        self.chosen = {1,3,10}

    def previous(self):
        fixture = earlier.Final()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        self.assertTrue(fixture.execute())
        a = fixture.args
        return argparse.Namespace(first=a.first,previous=a.out,pool=a.pool,out=a.out.parent/'newest',
                                  execute=True,prices=a.prices)

    def model(self,key,path,body):
        tag = body['response_format']['json_schema']['name']
        self.calls.append(tag)
        data = json.loads(body['messages'][1]['content'])
        if tag=='selection':
            self.assertNotIn('published',str(data))
            self.assertNotIn('score',str(data))
            return response(dict(items=[answer(r['id'],r['id'] in self.chosen) for r in data]))
        self.assertEqual(tag,'headline')
        return response(dict(name='联合训练',conclusion='抓取成功率升至 88%',lead='对照组的成功率是 72%。',
                             quote=QUOTE,basis='experiment'))

    def test_only_title_and_lead_change_and_resume(self):
        args = self.previous()
        with contextlib.redirect_stdout(StringIO()):
            self.assertTrue(selection.run(args,self.model))
            self.assertTrue(selection.run(args,self.model))
        self.assertEqual(self.calls,['selection','selection','headline','headline','headline'])
        old = selection.load(args.previous/'1'/'result.json')
        new = selection.load(args.out/'1'/'result.json')
        self.assertIn('联合训练：',new['title_zh'])
        self.assertNotEqual(old['summary'],new['summary'])
        self.assertEqual(old['brief']['cells'][1:],new['brief']['cells'][1:])
        self.assertEqual(old['brief']['flow'],new['brief']['flow'])
        self.assertEqual(old['brief']['chart'],new['brief']['chart'])
        self.assertEqual({e['id'] for e in selection.load(args.out/'daily-real.json')['entries']},self.chosen)

    def test_hold_is_shared_and_unverified_headline_never_shown(self):
        self.assertEqual(selection.EXTRA,0.50)
        args = self.previous()
        with contextlib.redirect_stdout(StringIO()),patch.object(selection,'EXTRA',0.0001):
            self.assertFalse(selection.run(args,self.model))
            self.assertFalse(self.calls)
        def substitute(key,path,body):
            if body['response_format']['json_schema']['name']=='headline':
                return response(dict(name='联合训练',conclusion='抓取率为 99%',lead='同一批抓取。',quote=QUOTE,basis='experiment'))
            return self.model(key,path,body)
        with contextlib.redirect_stdout(StringIO()):
            self.assertFalse(selection.run(args,substitute))
        self.assertNotIn('99%',(args.out/'简读.txt').read_text())
