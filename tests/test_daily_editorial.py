"""Mixed daily ballots and standalone briefs. No real publisher or model calls."""
from itertools import permutations
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock

from bounty import daily_digest as digest
from bounty.daily_evidence import technical
from daily_writer import judge as judge
from daily_writer.schema import complete
from daily_writer import vote as vote
from tests.test_daily_reading import QUOTE, response, review


CASES = {
    1: ('paper', '发现重要局限', '可核对的实验', '加上新功能后，原有说明消失了。'),
    2: ('github', '有趣的创作', '项目说明和代码目录', '能把旋律转换成可以打印的乐谱。'),
    3: ('news', '技术发布', '官方模型卡', '发布方开放了能同时读图和视频的模型。'),
}


def answer(n, **changes):
    _, value, proof, why = CASES[n]
    row = dict(id=n, grade='值得看', change=value, proof=proof,
               defect='无', undermined=False, reason=why)
    return row | changes


def packet(n):
    return dict(id=n, kind=CASES[n][0])


class Editorial(TestCase):
    def test_mixed_ballot_orders_independent_decisions_and_replay(self):
        def submit(tier, body, **kw):
            inputs = json.loads(body['messages'][1]['content'])
            # Rank by the same synthetic evidence, independent of the order sent.
            reply = dict(items=[answer(n) for n in sorted(i['id'] for i in inputs)])
            self.assertTrue(complete(reply, body['response_format']['json_schema']['schema']))
            return response(reply)[2]

        for order in permutations(CASES):
            with self.subTest(order=order), TemporaryDirectory() as root:
                pool = Mock()
                pool.call.side_effect = submit
                args = pool, [packet(n) for n in order], {}, Path(root)
                first = vote.select(*args)
                self.assertEqual([(i['id'], i['grade']) for i in first], [(n,'值得看') for n in CASES])
                self.assertEqual(vote.select(*args), first)
                self.assertEqual(pool.call.call_count, 2)

    def test_wrong_kind_proof_or_value_does_not_sink_neighbors(self):
        for n in CASES:
            for other in CASES:
                if other == n:
                    continue
                for field in ('proof', 'change'):
                    with self.subTest(n=n, other=other, field=field), TemporaryDirectory() as root:
                        pool = Mock()
                        replies = [answer(i) for i in CASES]
                        replies[n-1][field] = answer(other)[field]
                        pool.call.return_value = response(dict(items=replies))[2]
                        rows = vote.select(pool, [packet(i) for i in CASES], {}, Path(root))
                        self.assertEqual({r['id'] for r in rows if r['grade']=='值得看'}, CASES.keys()-{n})
                        self.assertIn('依据', next(r['reason'] for r in rows if r['id']==n))
                        self.assertEqual(pool.call.call_count, 2)

    def test_defect_or_no_evidence_still_blocks_admission(self):
        with TemporaryDirectory() as root:
            pool = Mock()
            pool.call.return_value = response(dict(items=[
                answer(1, undermined=True), answer(2, proof='无'), answer(3, defect='夸大')]))[2]
            rows = vote.select(pool, [packet(n) for n in CASES], {}, Path(root))
            self.assertTrue(all(r['grade'] in ('不上','一般') for r in rows))
            self.assertEqual(next(r['grade'] for r in rows if r['id']==3), '不上')

    def test_official_news_cannot_use_a_trending_repo_as_source(self):
        row = dict(kind='news', title='New model release', abstract='')
        self.assertFalse(technical(dict(row, url='https://github.com/example/project')))
        self.assertTrue(technical(dict(row, url='https://research.google/blog/model/')))

    def test_edit_schema_and_final_check_both_require_a_grounded_lead(self):
        for kind, _, _, _ in CASES.values():
            policy = dict(digest.POLICY, headline=vote.POLICY['headline'])
            prompt, spec = judge.review_prompt(kind, policy, edit=True)
            self.assertIn(judge.FOCUS[kind], prompt)
            row = dict(kind=kind, url='', text=QUOTE)
            raw = review(kind)
            values = dict(raw)
            values.pop('review')
            schema = spec['json_schema']['schema']
            self.assertTrue(complete(values, schema))
            digest.assess(row, raw, digest.POLICY, verdict='值得看', named=True)
            for key in (('one', 'what') if kind=='news' else ('one',)):
                for basis in ('inference','uncertain'):
                    raw['cells'][key].update(basis=basis, quote='')
                    self.assertFalse(complete(values, schema))
                    with self.assertRaises(ValueError):
                        digest.assess(row, raw, digest.POLICY, verdict='值得看', named=True)
                raw['cells'][key].update(basis='claim', quote=QUOTE)

    def test_do_not_silently_drop_context_or_publish_invented_numbers(self):
        for kind, key in [('paper','problem'), ('news','what'), ('github','one')]:
            row = dict(kind=kind, url='', text=QUOTE)
            raw = review(kind)
            raw['cells'][key]['text'] = '新方案达到 99%。'
            with self.assertRaises(ValueError):
                digest.assess(row, raw, digest.POLICY, verdict='值得看', named=True)
