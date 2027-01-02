"""Replay approved synthetic sample data. No calls to public feeds or live services."""
import argparse
import contextlib
from io import StringIO
import json
import unittest
from unittest.mock import patch

from bounty.daily_digest import _quote
from tests import test_daily_reading as source
from daily_writer import final as final


class Final(unittest.TestCase):
    def setUp(self):
        self.old = source.Reading()
        self.old.setUp()
        self.addCleanup(self.old.doCleanups)
        self.assertTrue(self.old.execute())
        a = self.old.args
        self.args = argparse.Namespace(first=a.out,out=a.out.parent/'new',pool=a.pool,prices=a.prices,
                                       execute=True,policy=a.policy)
        self.calls = []

    def fake(self,key,path,body):
        tag = body['response_format']['json_schema']['name']
        self.calls.append(tag)
        data = json.loads(body['messages'][1]['content'])
        if tag=='decide':
            ids = [r['id'] for r in data]
            self.assertEqual(sorted(ids),[i for i in range(1,14) if i!=11])
            self.assertNotIn('points',str(data))
            self.assertNotIn('score',str(data))
            self.assertNotIn('previously_selected',str(data))
            self.assertEqual([r for r in data if r['id']==10][0]['evidence'],source.QUOTE)
            items = [dict(id=n,grade='必看' if n in (1,2,10) else '一般',reason='直接改变训练方式。',
                          defect='数据泄漏' if n==2 else '无',title_zh='训练效果更稳',lead='训练成功率达到 88%。')
                     for n in sorted(ids,reverse=True)]
            return source.response(dict(items=items))
        self.assertEqual(tag,'edit_paper')
        self.assertNotIn('review',body['response_format']['json_schema']['schema']['properties'])
        self.assertIn(source.QUOTE,data['excerpts'])
        manuscript = source.review()
        del manuscript['review']
        return source.response(manuscript)

    def execute(self, provider=None):
        with contextlib.redirect_stdout(StringIO()):
            return final.run(self.args,provider or self.fake)

    def test_summary_and_execution_reuse_all_reviews_no_secrets_in_estimate(self):
        a = self.args
        before = (a.first/'decisions.json').read_bytes()
        a.execute = False
        with patch.object(final,'Pool',side_effect=AssertionError):
            self.assertTrue(self.execute())
        self.assertFalse(a.out.exists())
        a.execute = True
        self.assertTrue(self.execute())
        self.assertTrue(self.execute())
        self.assertEqual(self.calls,['decide','edit_paper'])
        issue = final.load(a.out/'daily-real.json')
        self.assertEqual([x['id'] for x in issue['entries']],[10,1])
        self.assertIsNone(issue['entries'][0]['score'])
        self.assertEqual(issue['entries'][1]['summary'],'训练成功率达到 88%。')
        decisions = final.load(a.out/'decisions.json')
        self.assertEqual(decisions['2']['grade'],'不上')
        self.assertIn('未获取全文',decisions['11']['reason'])
        self.assertFalse(decisions['10']['previously_selected'])
        self.assertTrue(decisions['10']['selected'])
        self.assertEqual((a.first/'decisions.json').read_bytes(),before)

    def test_resume_does_not_repeat_final_or_reset_allowance(self):
        def partial(key,path,body):
            if self.calls:
                raise TimeoutError()
            return self.fake(key,path,body)
        self.assertFalse(self.execute(partial))
        baseline = final.load(self.args.out/'limit.json')
        self.assertTrue(self.execute())
        self.assertEqual(self.calls,['decide','edit_paper'])
        self.assertEqual(final.load(self.args.out/'limit.json'),baseline)

    def test_limit_stops_before_reserving_and_no_partial_vote_is_accepted(self):
        self.assertEqual(final.EXTRA,0.75)
        with patch.object(final,'EXTRA',0.00001):
            self.assertFalse(self.execute())
            self.assertFalse(self.calls)
        def partial(key,path,body):
            return source.response(dict(items=[]))
        self.assertFalse(self.execute(partial))
        self.assertEqual(final.load(self.args.out/'daily-real.json')['entries'],[])

    def test_canonical_quote_and_bounded_retitle(self):
        self.assertEqual(_quote('it works.','It works.'),'It works.')
        self.assertEqual(_quote('Z'*400,'Z'*400,512),'Z'*400)
        for text in ('It fails.','zzzz','It Works.'):
            with self.assertRaises(ValueError):
                _quote(text,'It works. ZZZZ')
        old = dict(title_zh='机器人训练',brief=dict(cells=[dict(quote=source.QUOTE)]))
        self.assertEqual(final.retitle(old,dict(title_zh='成功率 97%',lead='结论'))['title_zh'],'机器人训练')
