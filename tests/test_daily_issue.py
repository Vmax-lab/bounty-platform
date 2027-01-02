"""Local-only sample: raw fixture in, invented provider replies out. Never load a real config."""
import argparse
import contextlib
import fcntl
from io import StringIO
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from daily_writer import issue as issue
from bounty.daily_sources import keep_news, keep_repository
from daily_writer.pool import PRICES, Unavailable


class Sample(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.args = argparse.Namespace(raw=root/'raw', pool=root/'pool', out=root/'out', prices=PRICES, execute=True)
        self.args.pool.write_text(json.dumps(dict(base_url='https://api.openai.com/v1',
            models=dict(fast='gpt-6-luna',standard='gpt-6.2-sol',pro='gpt-6.3-astra'),
            keys=[dict(name='fixture', key='not-a-real-key')])))
        self.args.pool.chmod(0o600)
        self.inputs = [dict(id=i,kind='paper',title='Joint method',abstract='Observed 42. <script>x</script>',
                            url=f'https://arxiv.org/abs/0000.{i:05d}',source='arXiv',text='private-test')
                       for i in range(1,43)]
        self.inputs += [dict(id=43,kind='github',title='demo/project',abstract='Instruments',
                             url='https://github.com/demo/project',language='Python',stars_per_day=22),
                        dict(id=44,kind='news',title='Robot dataset',abstract='Research',
                             url='https://research.google/blog/news')]
        self.args.raw.write_text(json.dumps(dict(day='2026-12-25',items=self.inputs)))
        self.calls, self.stop, self.barrier = [], False, None

    def model(self, key, route, body):
        self.assertEqual(route,'/chat/completions')
        self.assertNotIn('tools',body)
        self.assertNotIn('private-test',str(body))
        schema = body['response_format']['json_schema']
        self.assertTrue(schema['strict'])
        phase = schema['name']
        rows = json.loads(body['messages'][1]['content'])
        self.assertEqual(body['model'],'gpt-6-luna' if phase=='brief' else 'gpt-6.2-sol')
        self.calls.append((phase, [r['id'] for r in rows]))
        if self.stop and phase=='translate' and rows[0]['id']==7:
            raise TimeoutError()
        if self.barrier and phase=='brief' and rows[0]['id']<=18:
            self.barrier.wait(timeout=5)
        answers = []
        for r in rows:
            n = r['id']
            if phase=='brief':
                answers.append(dict(id=n,title_zh='测试条目',summary='一句话。',tags=['数据集'],
                                    abstract_zh='初译。',score=100-n))
            elif phase=='score':
                answers.append(dict(id=n,score=100 if n==5 else 80))
            else:
                self.assertEqual(phase,'translate')
                self.assertEqual(r['abstract'],self.inputs[n-1]['abstract'])
                self.assertNotIn('初译',str(body))
                self.assertNotIn('summary',r)
                answers.append(dict(id=n,abstract_zh='译自原文。'))
        content = json.dumps(dict(items=answers))
        return 200, {}, dict(choices=[dict(finish_reason='stop',message=dict(content=content))],
                             usage=dict(prompt_tokens=200,completion_tokens=90))

    def execute(self):
        with contextlib.redirect_stdout(StringIO()), contextlib.redirect_stderr(StringIO()):
            return issue.run(self.args, self.model)

    def test_estimate_only_no_pool_database_or_output(self):
        self.args.execute = False
        self.args.pool = self.args.raw.parent/'not-configured'
        with patch.object(issue,'Pool',side_effect=AssertionError('pool opened')):
            self.assertTrue(self.execute())
        self.assertFalse(self.calls)
        self.assertFalse(self.args.out.exists())
        self.assertFalse((self.args.raw.parent/'daily-usage.sqlite3').exists())

    def test_automatic_run_only_summaries_top_forty_from_original_and_replay(self):
        self.barrier = threading.Barrier(3)
        self.assertTrue(self.execute())
        first = self.calls.copy()
        self.assertTrue(self.execute())
        self.assertEqual(first,self.calls)
        book = issue.load(self.args.out/'daily-real.json')
        self.assertEqual(book['issue']['counts'],dict(paper=42,github=1,news=1))
        self.assertEqual(book['picks'][0]['id'],5)
        self.assertEqual(len(book['picks']),5)
        self.assertEqual(len([1 for op,_ in self.calls if op=='brief']),8)
        self.assertEqual([r for op,r in self.calls if op=='score'],[list(range(1,41))])
        self.assertEqual([i for op,r in self.calls if op=='translate' for i in r],list(range(1,41)))
        for n in range(1,45):
            row = issue.load(self.args.out/f'daily-items-real/{n}.json')['entry']
            self.assertEqual(row['abstract_zh'],'译自原文。' if n<=40 else '初译。')
            self.assertEqual(bool(row['abstract']),n<=42)
            self.assertEqual(row['detail_state'],'idle')
            self.assertIsNone(row['detail'])
        html = (self.args.out/'index.html').read_text()
        self.assertIn('&lt;script&gt;',html)
        for token in ('<script>', 'not-a-real-key', 'usage', 'gpt-6-'):
            self.assertNotIn(token,html)
        for path in self.args.out.rglob('*'):
            self.assertFalse(path.stat().st_mode & 0o077)

    def test_failure_then_same_command_only_fills_missing_work(self):
        self.stop = True
        self.assertFalse(self.execute())
        self.assertEqual(issue.load(self.args.out/'daily-real.json')['issue']['state'],'partial')
        self.stop = False
        self.assertTrue(self.execute())
        self.assertEqual(len([1 for op,_ in self.calls if op=='brief']),8)
        self.assertEqual(len([1 for op,_ in self.calls if op=='score']),1)
        self.assertEqual(len([1 for op,r in self.calls if op=='translate' and r[0]==1]),1)
        self.assertEqual(len([1 for op,r in self.calls if op=='translate' and r[0]==7]),2)
        self.assertEqual(sum(i['reserved'] for i in issue.load(self.args.out/'usage.json')),1)

    def test_held_directory_and_hard_cap(self):
        self.args.out.mkdir(mode=0o700)
        with (self.args.out/'.lock').open('wb') as held:
            fcntl.flock(held,fcntl.LOCK_EX)
            with self.assertRaises(Unavailable):
                self.execute()
        rates = issue.load(PRICES)
        self.assertEqual(rates['limits_usd'],dict(day=10,issue=4,demand=6,paper=1,key=5,trial=5))
        rates['limits_usd']['issue'] = 0
        self.args.prices = self.args.raw.parent/'rates'
        self.args.prices.write_text(json.dumps(rates))
        self.assertFalse(self.execute())
        self.assertFalse(self.calls)

    def test_centred_on_research_skip_shells_and_corporate_noise(self):
        repo = dict(full_name='demo/project',stars=330,language='Python',forks=5,description='Research')
        self.assertTrue(keep_repository(repo))
        for fields in [dict(full_name='demo/ollama'),dict(description='Reading-list'),
                       dict(language=None),dict(topics=['nsfw']),dict(forks=0),dict(archived=True),
                       dict(size=3),dict(forks=4,text='bare'),dict(full_name='demo/awesome-stuff')]:
            self.assertFalse(keep_repository(dict(repo,**fields)))
        self.assertFalse(keep_news('A finance app','Tips and prompts','Blog'))
        self.assertFalse(keep_news('Office in Canada','OpenAI','Blog'))
        self.assertTrue(keep_news('Robot dataset','Benchmark release','Blog'))
