"""Local editor tests use a private temporary pool of invented credentials and a fake API."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import contextlib
from io import StringIO
import json
from pathlib import Path
import sqlite3
import tempfile
from threading import Event
import unittest
from unittest.mock import patch

from bounty.daily_links import SITES
from bounty.daily_math import mathml
from bounty.daily_paper import validate
from mission_daily_cache import Checkpoints
from mission_daily_edit import review
from mission_daily_paper import compose, pilot, research
from mission_daily_pool import Budget, PaidStep, Pool, PRICES, Unavailable, amount, day, encode, price, retry_after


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
            pilot(self.args, lambda *_: self.pool(), lambda _: '')
        self.assertEqual([r[1] for r in self.sent], ['/responses', '/chat/completions'])
        self.assertEqual([r[2]['model'] for r in self.sent], ['gpt-6.2-sol','gpt-6.3-astra'])
        self.assertTrue(self.sent[-1][2]['messages'][0]['content'].startswith('原文。\r\n'))
        result = json.loads((self.args.out/'paper.json').read_text())
        ref = result['detail']['sections'][1]['blocks'][0]['refs'][0]
        self.assertEqual(ref['title'],'Earlier study')
        self.assertEqual([ref], result['search_sources'])
        html = (self.args.out/'preview.html').read_text()
        for token in ('<mfrac>', 'data-plot=', '1,630 token', '0.01050', '其中缓存'):
            self.assertIn(token, html)
        self.assertNotIn('fake-first',html)
        self.assertNotIn(b'fake-first', (self.args.pool.parent/'daily-usage.sqlite3').read_bytes())

    def test_three_defects_repair_only_bad_blocks_offline_replay(self):
        self.args.trial = True
        full = 'before 25, after 22\n' + ('X ' * 20000) + '\n## Methods\nA new observation.'
        first = sample()
        first['detail']['sections'][0]['blocks'][0].update(type='body-copy',text='未出错的独有正文。')
        first['detail']['sections'][2]['blocks'].append(dict(type='paragraph',basis='experiment',
                    text='错误数字 41。',quote='before 25, after 22'))
        first['detail']['quick'][1].update(basis='claim',quote='invented citation')
        bad = dict(type='paragraph',basis='experiment',text='修订仍有错误 41。',quote='before 25, after 22')
        fixes = dict(repairs=[dict(location='核心直觉第3块',block=bad),
                              dict(location='局限',block=dict(type='paragraph',basis='uncertain',text='测试范围不确定。')),
                              dict(location='研究问题第1块',block=dict(type='paragraph',basis='claim',text='擅自篡改。'))])
        self.replies = [self.mock('test','/responses',{}),
                        (200,{},dict(choices=[dict(message=dict(content=json.dumps(first)))],
                                     usage=dict(prompt_tokens=1000,completion_tokens=500))),
                        (200,{},dict(choices=[dict(message=dict(content=json.dumps(fixes)))],
                                     usage=dict(prompt_tokens=500,completion_tokens=200)))]
        self.sent.clear()
        with contextlib.redirect_stdout(StringIO()):
            pilot(self.args,lambda *_:self.pool(),lambda _:full)
        self.assertEqual(len(self.sent),3)
        search, write, edit = [r[2] for r in self.sent]
        self.assertEqual(search['max_tool_calls'],4)
        self.assertEqual(write['reasoning_effort'],'high')
        self.assertEqual([r['model'] for r in (search,write,edit)], ['gpt-6.2-sol','gpt-6.3-astra','gpt-6.3-astra'])
        self.assertEqual(write['max_completion_tokens'],12000)
        self.assertEqual(edit['max_completion_tokens'],5600)
        for call in (write, edit):
            self.assertTrue(call['response_format']['json_schema']['strict'])
        self.assertIn('A new observation.',write['messages'][1]['content'])
        self.assertNotIn('未出错的独有正文',str(edit))
        self.assertIn('错误数字 41',str(edit))
        self.assertIn('invented citation',str(edit))
        directory = self.args.out
        for name in ('search.json','draft-1.json','draft-2.json','preview.html','paper.json'):
            self.assertEqual((directory/name).stat().st_mode & 0o777,0o600)
        draft = json.loads((directory/'draft-1.json').read_text())
        self.assertEqual(json.loads(draft['raw']['choices'][0]['message']['content']),first)
        self.assertEqual([r['location'] for r in draft['problems']],['核心直觉第3块','局限'])
        self.assertIn('数字',draft['problems'][0]['reason'])
        self.assertIn('短引',draft['problems'][1]['reason'])
        result = json.loads((directory/'paper.json').read_text())
        self.assertIn('未出错的独有正文',str(result))
        self.assertNotIn('擅自篡改',str(result))
        self.assertNotIn('错误 41',str(result))
        self.assertNotIn('invented citation',str(result))
        self.assertEqual(result['detail']['quick'][1]['text'],'测试范围不确定。')
        html = (directory/'preview.html').read_text()
        reader = (directory/'reader.html').read_text()
        self.assertIn('有 1 处没能核实，已去掉',reader)
        for hidden in ('核对说明','本篇用量','token','原稿','已单独修订','格式已在本机修正'):
            self.assertNotIn(hidden,reader)
        self.assertIn('格式已在本机修正',html)
        self.assertIn('核心直觉第3块未通过核对',html)
        for n in (1,2):
            args = argparse.Namespace(out=directory/f'replay{n}',from_draft=directory/f'draft-{n}.json')
            with contextlib.redirect_stdout(StringIO()):
                pilot(args, self.fail, self.fail)
            content = (args.out/'preview.html').read_text()
            self.assertIn('移除',content)
            if n==2:
                self.assertEqual(html,content)
            else:
                self.assertIn('已标为不确定',content)

    def test_invalid_response_saved_before_failing_on_missing_body(self):
        self.replies = [self.mock('test','/responses',{}),
                        (200,{},dict(choices=[dict(message=dict(content='unfinished'))],
                                     usage=dict(prompt_tokens=1000,completion_tokens=500)))]
        with self.assertRaises(Unavailable), contextlib.redirect_stdout(StringIO()):
            pilot(self.args,lambda *_:self.pool(),lambda _: '')
        first = json.loads((self.args.out/'draft-1.json').read_text())
        self.assertEqual(first['raw']['choices'][0]['message']['content'],'unfinished')
        self.assertEqual(len(first['missing']),4)

    def test_long_paper_fits_one_dollar_even_if_search_usage_is_missing(self):
        pool = self.pool()
        pool.limits.update(paper=amount(1), demand=amount(6))
        pool.rates['paper']['max_completion_tokens'] = 24000  # Existing local price file.
        paper = dict(self.paper, text='## Methods\nbefore 25, after 22\n' + 'evidence ' * 16000
                     + '\n## Experiments\nMeasured results.\n## Limitations\nIndoor only.')
        budget = dict(issue='old', demand=day(), paper=day()+'/8')
        holds = []
        def unmetered(key, path, body):
            holds.append(pool.db.execute('SELECT cost FROM calls ORDER BY id DESC LIMIT 1').fetchone()[0])
            status, headers, reply = self.mock(key, path, body)
            reply.pop('usage')
            return status, headers, reply
        pool.transport = unmetered
        result = compose(pool, '原文。'*300, paper, budget, 'old')
        search, write = [body for _,_,body in self.sent]
        self.assertGreaterEqual(write['max_completion_tokens'],8000)
        self.assertLess(write['max_completion_tokens'],12000)
        self.assertEqual(search['tools'][0]['filters']['allowed_domains'], sorted(SITES))
        self.assertEqual((search['tool_choice'],search['max_tool_calls']), ('required',4))
        self.assertEqual(holds, [
            price(pool.rates,pool.models['standard'],len(encode(search))+1024+131072,0,4800,4),
            price(pool.rates,pool.models['pro'],len(encode(write))+1024,0,write['max_completion_tokens'],0)])
        self.assertLessEqual(sum(holds),amount(1))
        self.assertEqual(pool.remaining(**budget),amount(1)-sum(holds))
        self.assertEqual(pool.remaining(issue='old'),amount(4))
        text = json.loads(write['messages'][1]['content'])['text']
        self.assertGreater(len(text.encode()),15000)
        for part in ('before 25, after 22','Measured results.','Indoor only.'):
            self.assertIn(part,text)
        self.assertEqual(len(result['detail']['sections']),4)
        self.assertEqual(result['detail']['sections'][3]['blocks'][1]['type'],'figure')

    def test_paid_search_without_allowed_citation_and_invalid_paid_draft_stop(self):
        pool = self.pool()
        self.args.out.mkdir()
        for case in ('uncited','outside','broken'):
            with self.subTest(case):
                search = self.mock('test','/responses',{})
                part = search[2]['output'][1]['content'][0]
                part['text'] = 'https://arxiv.org/abs/0000.00001'
                self.replies = [search]
                if case == 'broken':
                    self.paper['text'] += '\n' + 'Methods. ' * 8000
                    self.replies.append((200,{},dict(choices=[dict(finish_reason='length',message=dict(content='{'))],
                                                     usage=dict(prompt_tokens=24000,completion_tokens=12000))))
                else:
                    part['annotations'] = [] if case=='uncited' else part['annotations'][1:]
                self.sent.clear()
                checks = Checkpoints(self.args.out,case,pool)
                budget = dict(issue=case,demand=day(),paper=case,checkpoints=checks)
                for _ in range(2):
                    with self.assertRaises(PaidStep), checks.locked():
                        compose(pool,'原文。',self.paper,budget,case,checks.root)
                self.assertEqual(len(self.sent),2 if case=='broken' else 1)
                self.assertTrue((checks.root/'search.json').is_file())

    def test_day_and_paper_are_independent_and_two_keys_share_all_phases(self):
        self.profile['keys'][0]['daily_usd'] = 20
        self.args.pool.write_text(json.dumps(self.profile))
        pool = self.pool()
        today = day()
        with pool.db:
            pool.db.executemany("INSERT INTO calls(day,alias,issue,demand,paper,cost) VALUES(?,?,?,?,?,?)", [
                (today,'a','issue','','',amount(4)), (today,'a','',today,'one',amount(1))])
        payload = dict(max_completion_tokens=1000)
        with self.assertRaisesRegex(Budget,'paper'):
            pool.call('pro',payload,issue='issue',demand=today,paper='one')
        with self.assertRaisesRegex(Budget,'issue'):
            pool.call('fast',payload,issue='issue')
        pool.call('pro',payload,issue='issue',demand=today,paper='two')
        self.assertEqual(self.sent[0][0],'fake-next')
        with pool.db:
            pool.db.execute("INSERT INTO calls(day,alias,demand,cost) VALUES(?,?,?,?)",
                            (today,'b',today,pool.remaining(issue='issue',demand=today)))
        with self.assertRaisesRegex(Budget,'demand'):
            pool.call('pro',payload,issue='other',demand=today,paper='three')
        with self.assertRaisesRegex(Budget,'key'):
            pool.call('fast',payload,issue='other')
        self.assertEqual(len(self.sent),1)
        with patch('mission_daily_pool.day',return_value='next'):
            with self.assertRaisesRegex(Budget,'demand'):
                pool.call('pro',payload,issue='issue',demand=today,paper='one')
            pool.call('pro',payload,issue='issue',demand='next',paper='next/one')
        self.assertEqual([row[0] for row in self.sent],['fake-next','fake-first'])

    def test_legacy_spend_and_holds_survive_renamed_and_extra_keys(self):
        self.profile['keys'].append(dict(name='extra',key='synthetic-extra'))
        self.args.pool.write_text(json.dumps(self.profile))
        rates = json.loads(PRICES.read_bytes())
        rates['limits_usd'].pop('day',None)
        prices = self.args.pool.parent/'old-prices'
        prices.write_text(json.dumps(rates))
        with contextlib.closing(Pool(self.args.pool,prices,transport=self.mock)) as pool:
            today = day()
            with pool.db:
                pool.db.executemany("INSERT INTO calls(day,alias,issue,demand,cost,inputs) VALUES(?,?,?,?,?,?)",[
                    (today,'retired','',today,amount(6),1200),
                    (today,'b','sample/old','',amount(2),100),
                    (today,'b','earlier','',amount(2),None)])
            with self.assertRaisesRegex(Budget,'key'):
                pool.call('pro',dict(max_completion_tokens=1000),issue='another',step='not-sent')
            self.assertEqual(pool.remaining(issue='another'),0)
            self.assertFalse(self.sent)
            self.assertEqual(pool.db.execute("SELECT COUNT(*) FROM calls").fetchone()[0],3)
            pool.check_step('not-sent')

    def test_old_high_limits_cannot_raise_ceilings_and_lower_day_limit_wins(self):
        rates = json.loads(PRICES.read_bytes())
        rates['limits_usd'].update(day=50,issue=8,demand=12,paper=2,key=20,trial=10)
        prices = self.args.pool.parent/'prices'
        prices.write_text(json.dumps(rates))
        with contextlib.closing(Pool(self.args.pool,prices,transport=self.mock)) as pool:
            self.assertEqual(pool.limits, {k:amount(v) for k,v in dict(day=10,issue=4,demand=6,paper=1,key=5,trial=5).items()})
        rates['limits_usd']['day'] = .01
        prices.write_text(json.dumps(rates))
        with contextlib.closing(Pool(self.args.pool,prices,transport=self.mock)) as pool:
            with self.assertRaisesRegex(Budget,'key'):
                pool.call('pro',dict(max_completion_tokens=1000),issue='sample/other')
            self.assertFalse(self.sent)

    def test_day_limit_includes_inflight_other_writer_and_releases_only_unused_cost(self):
        first, second = self.pool(), self.pool()
        payload = dict(max_completion_tokens=1000)
        size = len(encode(dict(payload,model=first.models['pro'],store=False)))+1024
        hold = price(first.rates,first.models['pro'],size,0,1000,0)
        with first.db:
            first.db.execute("INSERT INTO calls(day,alias,issue,cost) VALUES(?,?,?,?)",
                             (day(),'former','old',amount(10)-hold))
        def while_reserved(key,path,body):
            with self.assertRaisesRegex(Budget,'key'):
                second.call('fast',dict(max_completion_tokens=1),issue='trial')
            return self.mock(key,path,body)
        first.transport = while_reserved
        first.call('pro',payload,issue='yesterday',step='paid')
        self.assertEqual(second.remaining(issue='next'),hold-amount(.02648))
        with self.assertRaises(PaidStep):
            second.call('pro',payload,issue='yesterday',step='paid')
        second.call('fast',dict(max_completion_tokens=1000),issue='trial')
        self.assertEqual(len(self.sent),2)
        self.assertEqual(first.db.execute("SELECT count(*) FROM warnings WHERE scope='day' AND bucket=?",
                                         (day(),)).fetchone()[0],1)

    def test_midnight_while_waiting_for_write_lock(self):
        pool = self.pool()
        old, new = '2026-12-27','2026-12-28'
        for demand in (old,False):
            with self.subTest(demand=demand):
                locked, waiting = Event(), Event()
                def hold_until_writer_waits():
                    with contextlib.closing(sqlite3.connect(self.args.pool.parent/'daily-usage.sqlite3')) as db:
                        db.execute('BEGIN IMMEDIATE')
                        locked.set()
                        self.assertTrue(waiting.wait(5))
                        clock.return_value = new
                        db.commit()
                pool.db.set_trace_callback(lambda sql: waiting.set() if sql=='BEGIN IMMEDIATE' else None)
                self.addCleanup(pool.db.set_trace_callback,None)
                with patch('mission_daily_pool.day',return_value=old) as clock, ThreadPoolExecutor(1) as workers:
                    lock = workers.submit(hold_until_writer_waits)
                    self.assertTrue(locked.wait(5))
                    with self.assertRaisesRegex(Budget,'demand') if demand else contextlib.nullcontext():
                        pool.call('pro',dict(max_completion_tokens=1000),issue=old,demand=demand)
                    lock.result()
                if demand:
                    self.assertFalse(self.sent)
        self.assertEqual(pool.db.execute('SELECT day,issue FROM calls').fetchall(),[(new,old)])
        self.assertEqual(len(self.sent),1)

    def test_paper_with_no_room_for_minimum_draft_skips_paid_search(self):
        pool = self.pool()
        today = day()
        checks = Checkpoints(self.args.pool.parent,'short',pool)
        budget = dict(issue='old',demand=today,paper=today+'/8',checkpoints=checks)
        with pool.db:
            pool.db.execute("INSERT INTO calls(day,alias,demand,paper,cost) VALUES(?,?,?,?,?)",
                            (today,'a',today,budget['paper'],amount(.62)))
        with self.assertRaisesRegex(Budget,'paper'), checks.locked():
            compose(pool,'原文。',self.paper,budget,'old',checks.root)
        self.assertFalse(self.sent)
        self.assertFalse((checks.root/'search.json').exists())
        self.assertEqual(pool.db.execute("SELECT COUNT(*) FROM paid_steps").fetchone()[0],0)

    def test_search_skips_fragmented_channel_balances_before_any_charge(self):
        pool = self.pool()
        today = day()
        # Both calls are still reserved. The combined balance can fund a draft
        # but neither channel can reserve even its smallest single request.
        with pool.db:
            pool.db.executemany("INSERT INTO calls(day,alias,cost) VALUES(?,?,?)",
                                [(today,alias,amount(4.62)) for alias in ('a','b')])
        budget = dict(issue='old',demand=today,paper=today+'/8')
        with self.assertRaisesRegex(Budget,'key'):
            compose(pool,'原文。',self.paper,budget,'old')
        self.assertEqual(self.sent,[])
        self.assertEqual(pool.db.execute('SELECT COUNT(*) FROM calls').fetchone(),(2,))
        self.assertEqual(pool.db.execute('SELECT COUNT(*) FROM paid_steps').fetchone(),(0,))

    def test_search_does_not_count_a_blocked_draft_channel(self):
        pool = self.pool()
        today = day()
        pool.blocked.add((today,'b',pool.models['pro']))
        with pool.db:
            pool.db.execute("INSERT INTO calls(day,alias,cost) VALUES(?,?,?)",
                            (today,'a',amount(4.62)))
        with self.assertRaisesRegex(Budget,'key'):
            compose(pool,'原文。',self.paper,dict(issue='old',demand=today,paper=today+'/8'),'old')
        self.assertFalse(self.sent)

    def test_search_and_long_draft_can_use_different_channels(self):
        self.profile['keys'][0]['daily_usd'] = .38
        self.profile['keys'][1]['daily_usd'] = .65
        self.args.pool.write_text(json.dumps(self.profile))
        pool = self.pool()
        paper = dict(self.paper, text='before 25, after 22\n' + 'evidence ' * 16000)
        budget = dict(issue='old',demand=day(),paper=day()+'/8')
        result = compose(pool,'原文。',paper,budget,'old')
        self.assertEqual([(key,path) for key,path,_ in self.sent],
                         [('fake-first','/responses'),('fake-next','/chat/completions')])
        draft = self.sent[-1][2]
        self.assertGreaterEqual(draft['max_completion_tokens'],8000)
        self.assertLessEqual(price(pool.rates,pool.models['pro'],len(encode(draft))+1024,
                                   0,draft['max_completion_tokens'],0),amount(.65))
        self.assertEqual(len(result['detail']['sections']),4)

    def test_search_protects_only_viable_draft_channel_when_usage_is_unknown(self):
        self.profile['keys'][0]['daily_usd'] = .65
        self.profile['keys'][1]['daily_usd'] = .38
        self.args.pool.write_text(json.dumps(self.profile))
        pool = self.pool()
        def unmetered(key, path, body):
            status, headers, reply = self.mock(key, path, body)
            reply.pop('usage')
            return status, headers, reply
        pool.transport = unmetered
        paper = dict(self.paper, text='before 25, after 22\n' + 'evidence ' * 16000)
        result = compose(pool,'原文。',paper,dict(issue='old',demand=day(),paper=day()+'/8'),'old')
        self.assertEqual([(key,path) for key,path,_ in self.sent],
                         [('fake-next','/responses'),('fake-first','/chat/completions')])
        self.assertEqual(len(result['detail']['sections']),4)
        self.assertLessEqual(pool.db.execute('SELECT SUM(cost) FROM calls').fetchone()[0],amount(1))

    def test_known_prompt_can_rule_out_draft_before_search(self):
        pool = self.pool()
        with pool.db:
            pool.db.executemany("INSERT INTO calls(day,alias,cost) VALUES(?,?,?)",
                                [(day(),alias,amount(4.55)) for alias in ('a','b')])
        self.assertLess(pool._paper_floor(),amount(.45))
        with self.assertRaisesRegex(Budget,'key'):
            compose(pool,'原文。'*1300,self.paper,dict(issue='old',demand=day(),paper=day()+'/8'),'old')
        self.assertFalse(self.sent)

    def test_tight_daily_balance_after_search_stops_draft_and_preserves_search(self):
        pool = self.pool()
        pool.limits.update(demand=amount(6),paper=amount(1))
        today = day()
        with pool.db:
            pool.db.execute("INSERT INTO calls(demand,cost) VALUES(?,?)",(today,amount(5.30)))
        search = self.mock('test','/responses',{})
        search[2].pop('usage')
        self.replies = [search]
        self.sent.clear()
        checks = Checkpoints(self.args.pool.parent,'close',pool)
        budget = dict(issue='old',demand=today,paper=today+'/8',checkpoints=checks)
        for _ in range(2):
            with self.assertRaisesRegex(Budget,'demand'), checks.locked():
                compose(pool,'原文。',self.paper,budget,'old',checks.root)
        self.assertEqual([path for _,path,_ in self.sent],['/responses'])

    def test_trial_counts_previous_pilot_and_caps_each_run(self):
        p = self.pool()
        with p.db:
            p.db.execute("INSERT INTO calls(issue, cost) VALUES('sample/2026-12-26',1070000000)")
        self.assertEqual(p.remaining(issue='trial'),3_930_000_000)
        self.assertEqual(p.remaining(issue='2026-12-26'),4_000_000_000)
        self.replies = [(200,{},{}), (200,{},{})]
        payload = dict(max_completion_tokens=16000)
        p.call('pro',payload,issue='trial',paper='run-1')
        with self.assertRaisesRegex(Budget,'paper'):
            p.call('pro',payload,issue='trial',paper='run-1')
        p.call('pro',payload,issue='trial',paper='run-2')
        with p.db:
            p.db.execute("INSERT INTO calls(issue,cost) VALUES('sample/next',2100000000)")
        with self.assertRaisesRegex(Budget,'trial'):
            p.call('pro',payload,issue='trial',paper='run-3')
        with self.assertRaisesRegex(Budget,'trial'):
            p.call('pro',payload,issue='sample/other')
        self.assertEqual(len(self.sent),2)
        self.assertEqual(p.remaining(issue='2026-12-26'),4_000_000_000)

    def test_html_and_budgeted_sections(self):
        from bounty.daily_text import extract, excerpt
        text = extract(('<html><head><style>hidden</style></head><article><script>hidden</script>' +
                        '<h2>Introduction</h2><p>' + 'filler '*8000 + '</p><h2>Method</h2>' +
                        '<p>Keep method <math alttext="z_i">hidden</math></p>' +
                        '<h2>Experiment</h2><p>Keep results</p><h2>Limitations</h2><p>Keep boundary</p>' +
                        '<h2>References</h2>' + '末尾'*5000 + '</article></html>').encode())
        self.assertNotIn('hidden', text)
        self.assertEqual(excerpt(text,100000), text)
        selected = excerpt(text,5000)
        self.assertLessEqual(len(selected.encode()),5000)
        for expected in ('Keep method','z_i','Keep results','Keep boundary'):
            self.assertIn(expected, selected)

    def test_exact_number_spellings_only(self):
        from bounty.daily_copy import _numbers
        self.assertEqual(_numbers(r'77.0 2{,}076.8 +0.20 6.3\%'),{'77','2076.8','0.2','6.3%'})
        self.assertEqual(_numbers(r'500,1{,}500,3{,}000'),{'500','1500','3000'})
        for a,b in [('56.3%','56.3'),('56.3%','0.563'),('1.2','1.21'),('-0.2','0.2'),('1e2','1e3')]:
            self.assertNotEqual(_numbers(a),_numbers(b))

    def test_local_shortening_keeps_only_complete_sentences_with_evidence(self):
        from mission_daily_edit import review
        draft = sample()
        quote = 'First sentence. ' + 'b'*430 + '. ' + 'c'*100
        paragraph = draft['detail']['sections'][0]['blocks'][0]
        paragraph.update(quote=quote)
        ref = dict(title='Earlier study',url='https://arxiv.org/abs/0000.00001')
        source = dict(self.paper,text=quote+' '+self.paper['text'])
        result, problems, _, _ = review(source,[ref],draft)
        self.assertFalse(problems)
        self.assertTrue(result[1]['detail']['sections'][0]['blocks'][0]['quote'].endswith('b.'))
        paragraph['quote'] += 'added'
        self.assertTrue(review(source,[ref],draft)[1])

    def test_nested_strict_schema(self):
        from mission_daily_schema import paper_schema
        found = set()
        def check(schema, depth=0):
            self.assertLessEqual(depth,10)
            if 'anyOf' in schema:
                for branch in schema['anyOf']:
                    check(branch,depth)
            elif schema['type']=='object':
                self.assertFalse(schema['additionalProperties'])
                self.assertEqual(schema['required'],list(schema['properties']))
                for key,value in schema['properties'].items():
                    if key in ('type','basis','kind') or (key=='label' and 'step' not in schema['properties']):
                        self.assertTrue(value['enum'])
                        found.add(key)
                    check(value,depth+1)
            elif schema['type']=='array':
                check(schema['items'],depth+1)
        check(paper_schema())
        check(paper_schema(['局限']))
        self.assertEqual(found,{'type','kind','label','basis'})

    def test_no_completed_search(self):
        self.replies.append((200, {}, dict(output=[])))
        with self.assertRaises(Unavailable):
            research(self.pool(), self.paper, dict(issue='one'))
        self.assertEqual(len(self.sent), 1)

    def test_formula_and_symbol_values_need_source_and_local_quote(self):
        sources = [dict(title='Earlier study', url='https://arxiv.org/abs/0000.00001')]
        for field, value in (('latex', r'\text{99.9\%}'), ('symbol', 'x_{77}'), ('meaning', '上升 77%'),
                             ('latex', r'\text{https://github.com/example/paper}'),
                             ('meaning', '参看 example.org'), ('intuition', '见 www.example.org')):
            with self.subTest(field=field):
                draft = sample()
                eq = draft['detail']['sections'][2]['blocks'][1]
                target = eq if field in eq else eq['symbols'][0]
                target[field] = value
                (_, checked), issues, _, missing = review(self.paper, sources, draft)
                self.assertFalse(missing)
                self.assertEqual(len(issues), 1)
                self.assertEqual(checked['detail']['omitted'], 1)
                self.assertEqual([b['type'] for b in checked['detail']['sections'][2]['blocks']], ['paragraph'])
                draft['search_sources'] = sources
                draft['detail']['sections'][1]['blocks'][0]['refs'] = sources
                with self.assertRaises(ValueError):
                    validate(self.paper, draft)
        for basis in ('claim', 'experiment'):
            draft = sample()
            draft['search_sources'] = sources
            draft['detail']['sections'][1]['blocks'][0]['refs'] = sources
            eq = draft['detail']['sections'][2]['blocks'][1]
            eq.update(basis=basis, quote='before 25')
            eq['symbols'][0]['meaning'] = '观测 22'
            with self.assertRaises(ValueError):
                validate(self.paper, draft)
            eq['quote'] = self.paper['text']
            self.assertEqual(validate(self.paper, draft)['detail']['omitted'], 0)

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
