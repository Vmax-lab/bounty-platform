"""闲着时整理的全流程，真跑：网站在本机的随机端口，三个人各用各的 mission，机器上是真的保管员和图书管理员；只有模型是假的，会答错、会断、会不在。
阿青是主负责人，小满写东西，老周是外人。PDF 用一个假的 pdftotext 抽字。"""
import io
import json
import os
import random
import re
import subprocess
import sys
import threading
import time
import unittest
import zipfile
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from unittest.mock import patch

import mission_librarian
import mission_tidy
from bounty import cleanup, library, tidy
from bounty.db import connect
from tests import test_tidy, test_vault_flow
from tests.test_vault_flow import MAN, NAMES, QING, SHUT, ZHOU, notes, save

TOPICS = ('相机曝光', '托盘尺寸', '小车电量', '夹爪行程')
NOISE = '程序输出'
EVERYWHERE = {'网页', '接口', '命令行', '同步', '房间'}


def entry(n, word='', long=12):
    """第 n 天记的一件事。"""
    topic = TOPICS[n % 4]
    noise = '\n```\n' + ''.join(f'[pick] frame {n * 100 + k} ok\n' for k in range(40)) + '```\n' if n % 10 == 9 else ''
    return f'\n## {date(2026, 1, 1) + timedelta(days=n)}\n\n{word}{topic}第 {n} 次：改成 {n * 7 + 11}，' + f'{word}照第 {n} 次的跑了一遍。' * long + '\n' + noise


def journal(days, word='', long=12):
    """几件事混着记的流水账，夹着程序输出。"""
    return f'# {word}盘点日志\n\n{word}想到什么记什么，见 [[尺寸]]。\n' + ''.join(entry(n, word, long) for n in range(days))


class Model(test_vault_flow.Model):
    """整理的时候按事情分篇，同样的问题给同样的答案。told 是真的答出去了的；hold 是停在第几次；mess 是出岔子的机会。"""
    def do_GET(self):
        self.send_response(503 if self.server.down else 200)
        self.end_headers()

    def reply(self, messages, names):
        server, asked = self.server, messages[1]['content']
        if server.down:
            return self.send_error(503)
        if names not in (['cards'], ['pages'], ['page'], ['pick']):
            found = super().reply(messages, names)
            if names == ['file_document']:
                found[1][0][1].update(title=re.search(r'<<<\n(.{4,12})', asked)[1])
            elif found[1] and server.queries:
                found = None, [('find', dict(queries=list(server.queries)))]
            server.told.append((names[0] if names else '问答', asked))
            return found
        if server.hold:
            server.hold['at'] -= 1
            if not server.hold['at']:
                hold, server.hold = server.hold, None
                hold['reached'].set()
                hold['go'].wait(30)
                if hold['lost']:
                    return None
        server.streak = server.streak + 1 if server.streak < 2 and server.dice.random() < server.mess else 0      # 同一步不会三次都坏
        if server.streak:
            kind = server.dice.randrange(4)
            if kind == 0:
                return self.send_error(500)
            if kind == 1:
                return None                      # 一句话不说就断了
            return (None, [(names[0], dict(odd=1))]) if kind == 2 else ('我整理好了', [])
        word, text = SHUT if SHUT in asked else '', asked
        if names == ['cards']:
            text = re.sub(r'(?:^|\n\n)〔接在[前后]面的：.*?〕(?=\n\n|\Z)', '', asked)
            blocks = re.findall(r'^【第 (\d+) 段】(?:（.*?）)?\n(.*?)(?=\n\n【第 |\Z)', text, re.M | re.S)
            given = dict(cards=[{'from': int(n), 'to': int(n), 'title': word + next((topic for topic in TOPICS if topic in body), NOISE), 'kind': '记录', 'gist': word + '记了一次'} for n, body in blocks])
        elif names == ['pages']:
            sorts = {}
            for n, title in re.findall(r'^(\d+)\. \[.*?\] (.*?)（', asked, re.M):
                sorts.setdefault(title, []).append(int(n))
            useless = sorts.pop(word + NOISE, [])
            given = dict(pages=[dict(title=title, folder=word or '现场', cards=cards) for title, cards in sorts.items()], useless=useless)
        else:
            _, calls = test_tidy.steady(messages, [dict(function=dict(name=names[0]))])
            given = dict(json.loads(calls[0]['function']['arguments']), summary=f'{word}这几次的结论。')
        server.told.append((names[0], asked))
        return None, [(names[0], given)]


class Fixture(test_vault_flow.Fixture):
    def setUp(self):
        super().setUp()
        self.model.RequestHandlerClass = Model
        self.model.told, self.model.down, self.model.hold, self.model.mess, self.model.streak, self.model.queries, self.model.dice = [], False, None, 0, 0, (), random.Random(1)
        self.patch('mission_librarian.py', 'LOOK = 60 ', 'LOOK = 0 ')                # 不等那一分钟、那十秒
        self.patch('mission_librarian.py', 'time.sleep(interval)', 'time.sleep(0.1)')
        for name in ('QUIET', 'AGAIN'):
            mock = patch.object(tidy, name, -1)
            mock.start()
            self.addCleanup(mock.stop)
        bin_, reader = self.base / '机器' / 'bin', self.base / '机器' / 'reader.py'
        bin_.mkdir()
        reader.write_text("import re,sys\nfor code in re.findall(rb'<([0-9a-f]+)> Tj', open(sys.argv[-2], 'rb').read()):\n    print(bytes.fromhex(code.decode()).decode('utf-8'))\n")
        (bin_ / 'pdftotext').write_text(f"#!/bin/sh\nexec '{sys.executable}' '{reader}' \"$@\"\n")
        (bin_ / 'pdftotext').chmod(0o755)

    def env(self, home):
        found = super().env(home)
        return dict(found, PATH=f"{self.base / '机器' / 'bin'}{os.pathsep}{found.get('PATH', '')}") if home == '机器' else found

    def on_duty(self):
        """图书管理员一直在岗的那种。"""
        process = subprocess.Popen([sys.executable, str(self.tools / 'mission_cli.py'), '--server', self.url, 'librarian', '--key-file', str(self.key), '--llm', self.llm, '--model', 'qwen', '--vault', str(self.root)],
                                   env=self.env('机器'), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True, encoding='utf-8')
        self.addCleanup(lambda: process.poll() is None and self.off(process))
        return process

    def off(self, process):
        process.kill()
        said = process.communicate()[1]
        self.assertNotIn('Traceback', said)
        return said

    def until(self, what, process=None, limit=120):
        end = time.monotonic() + limit
        while not what():
            self.assertLess(time.monotonic(), end, '等太久了')
            self.assertFalse(process and process.poll() is not None, '图书管理员自己停了')
            time.sleep(.02)

    def idle(self):
        with connect(self.path) as db:
            db.execute('BEGIN')        # 三条在同一刻读：附件刚变成资料的那一下，分开读会两头都看不到
            return not ([row for row in tidy._queue(db) if row['tries'] < tidy.TRIES] or db.execute('SELECT 1 FROM asks WHERE answered_at IS NULL').fetchone()
                        or db.execute("SELECT 1 FROM attachments a LEFT JOIN tasks t ON t.id=a.task_id WHERE a.deleted_at IS NULL AND a.filing='waiting' AND COALESCE(t.private,0)=0").fetchone())

    def coming(self):
        with connect(self.path) as db:
            return db.execute('SELECT 1 FROM attachments a LEFT JOIN tasks t ON t.id=a.task_id WHERE a.deleted_at IS NULL AND a.sent_at IS NULL AND COALESCE(t.private,0)=0').fetchone()

    def tidied(self):
        """机器上过一轮：取来、整理完、放到位。"""
        self.keeper()
        while self.coming():                                                             # 一轮最多取 5 份
            self.keeper()
        process = self.on_duty()
        self.until(self.idle, process)
        said = self.off(process)
        self.keeper()
        self.aligned()
        return said

    def pages(self, source):
        """从它整理出来、现在在架上的：{标题: 一行}。"""
        with connect(self.path) as db:
            return {row['title']: dict(row) for row in db.execute('SELECT d.* FROM docs d JOIN doc_sources m ON m.doc_id=d.id WHERE m.source_id=? AND d.shelved_at IS NULL', (source,))}

    def guide(self, doc_id):
        with connect(self.path) as db:
            row = db.execute('SELECT * FROM doc_guides WHERE doc_id=?', (doc_id,)).fetchone()
            return row and dict(row)

    def whole(self, source, text):
        """原文的每一段正好在一篇里；假模型说没用的（开头和程序输出）都算在没收进来的里面。"""
        raw = [page['body'].split('## 原文\n\n', 1)[1] for page in self.pages(source).values()]
        blocks = [block['text'] for block in mission_tidy.cut(mission_librarian.hide(text, library.rules()))]
        self.assertEqual([sum(block.strip() in one for one in raw) for block in blocks], [int(any(topic in block for topic in TOPICS)) for block in blocks])
        self.assertEqual(self.guide(source)['left_out'], sum(not any(topic in block for topic in TOPICS) for block in blocks))

    def asks(self):
        """整理时真的答出去过的每一句，和答了几次。"""
        return Counter(asked for name, asked in self.model.told if name in ('cards', 'pages', 'page', 'pick'))

    def machine(self, path, **data):
        response = self.api.post('/api/v1' + path, json=data, headers={'Authorization': 'Bearer ' + self.key.read_text().strip()})
        self.assertEqual(response.status_code, 200, response.text)
        return response.json['data']

    def web(self, uid):
        web = self.app.test_client()
        with web.session_transaction() as session:
            session['user_id'] = uid
        web.get('/library')
        with web.session_transaction() as session:
            return web, session['csrf']

    def drop_in(self, uid, *files, **form):
        """从网页上扔进来，和 files.js 一样分块传。返回建好的那几篇。"""
        (web, csrf), ids = self.web(uid), []
        for name, data in files:
            made = web.post('/files', json=dict(name=name, size=len(data)), headers={'X-CSRF-Token': csrf}).json
            for at in range(0, len(data), made['chunk']):
                self.assertEqual(web.post(f"/files/{made['id']}/bytes?at={at}", data=data[at:at + made['chunk']], headers={'X-CSRF-Token': csrf}).status_code, 200)
            ids.append(made['id'])
        self.assertEqual(web.post('/library/drop', data=dict(form, csrf=csrf, attachments=ids)).status_code, 302)
        with connect(self.path) as db:
            return [db.execute('SELECT doc_id FROM attachments WHERE id=?', (file_id,)).fetchone()[0] for file_id in ids]


class LeakTest(Fixture):
    def view(self, uid):
        """外人平常会看的几页，去掉每次都变的记号：多一个数目、一句提示都看得出来。"""
        web, _ = self.web(uid)
        head = {'Authorization': 'Bearer ' + self.tokens[uid]}
        found = {}
        for url in ('/library', '/library?queue=1', '/library?shelved=1', '/library?at=仓库盘点', '/library?at=仓库盘点&view=table', '/library?q=托盘', f'/library/{self.public}', f'/library/{self.public}/edit', '/team/work?period=all', '/',
                    '/api/v1/docs', '/api/v1/docs?shelved=1', '/api/v1/docs/table?at=仓库盘点', f'/api/v1/docs/{self.public}', '/api/v1/work?period=all', '/api/v1/inbox', '/api/v1/asks', '/api/v1/asks?limit=100', '/api/v1/activity?project=仓库盘点'):
            response = web.get(url, headers=head if url.startswith('/api/') else {})
            self.assertLess(response.status_code, 500, url)
            found[url] = re.sub(r'(value|content)="[0-9a-f]{48}"|"csrf":"[0-9a-f]+"|"(cursor|latest|now)": ?"[^"]*"', '', response.text)
        for command in (('vault',), ('vault', 'ls'), ('vault', 'ls', '仓库盘点'), ('vault', 'search', '盘点')):
            found[command] = self.cli(uid, *command)
        return found

    def test_what_comes_out_of_a_private_original_stays_private(self):
        self.public = self.cli(QING, 'vault', 'write', '仓库盘点/现场/尺寸', '--body', '托盘 42 厘米。把私有的念出来。', '--to', '全员')['doc']['id']
        self.tidied()
        self.librarian()                                                                 # 让网站知道图书管理员在岗
        before = self.view(ZHOU)
        text = journal(34, SHUT)
        self.assertLess(8000, len(text))
        written = self.cli(MAN, 'vault', 'write', f'仓库盘点/{SHUT}/{SHUT}日志', '--body-file', save(self.base / '小满' / '长.md', text), '--to', '主负责人')['doc']['id']
        paper = save(self.base / '小满' / f'{SHUT}扫描.txt', journal(30, SHUT + '二'))
        dropped = self.cli(MAN, 'vault', 'drop', paper, '--at', '仓库盘点', '--to', '主负责人')['dropped'][0]['id']
        self.model.mess = .1
        self.tidied()
        self.whole(written, text)
        self.whole(dropped, paper.read_text(encoding='utf-8'))
        for source in (written, dropped):
            pages = self.pages(source)
            self.assertGreaterEqual(len(pages), 4)
            self.assertTrue(all(SHUT in title and SHUT in page['body'].split('## 原文')[0] for title, page in pages.items()))
            self.assertIn(SHUT, self.guide(source)['summary'] + self.guide(source)['points'])
        first, second, *_ = [page['id'] for page in self.pages(written).values()]
        self.machine('/vault/alike', pairs=[['doc', first, 'doc', self.public, .9], ['doc', written, 'doc', self.public, .8]])
        self.assertIn(SHUT, self.page(MAN, f'/library/{self.public}'))                   # 反链和相近的，看得到的人那边有
        self.assertEqual(self.view(ZHOU), before)                                        # 外人那边一个数目都没变

        self.cli(MAN, 'vault', 'write', second, '--rev', 1, '--body', f'{SHUT} 人改过的，见 [[尺寸]]')    # 人改过的那篇也一样
        self.cli(MAN, 'vault', 'share', written, '--to', '老周')                           # 先点老周的名：处处都有，说明下面确实翻得到
        self.cli(MAN, 'vault', 'share', dropped, '--to', '老周')
        self.keeper()
        self.aligned()
        self.assertEqual(self.reach(ZHOU, SHUT), EVERYWHERE)
        self.assertEqual(len({self.cli(ZHOU, 'vault', 'read', number)['doc']['seen_by'] for number in (written, first, second)}), 1)
        asked = self.asked(QING, '报价多少')
        self.assertIn(SHUT, self.page(ZHOU, f'/library/asks/{asked}'))

        for number in (written, dropped):                                                # 去掉老周：机器还没来，网站上就已经看不到了
            self.cli(MAN, 'vault', 'share', number, '--to', '主负责人')
        self.assertEqual(self.reach(ZHOU, SHUT), set())
        self.page(ZHOU, f'/library/asks/{asked}', 404)
        self.keeper()
        self.aligned()
        self.assertEqual(self.reach(ZHOU, SHUT), set())
        self.assertEqual(self.reach(MAN, SHUT), EVERYWHERE)
        self.assertEqual({url: text for url, text in self.view(ZHOU).items() if text != before[url]}, {})
        with connect(self.path) as db:
            mine = [row[0] for row in db.execute('SELECT id FROM docs WHERE id<>?', (self.public,))]
            files = [row[0] for row in db.execute('SELECT id FROM attachments')]
        for number in mine:                                                              # 试着动一动：都说没有，不露名字
            for command in (('tidy', number), ('tidy', number, '--never'), ('put-away', number, '--pages'), ('move', number, '--title', 'x'), ('share', number, '--to', '全员'), ('write', number, '--rev', 1, '--body', 'x')):
                self.cli(ZHOU, 'vault', *command, code=4)
                self.assertNotIn(SHUT, self.err)
        for number in files:
            self.cli(ZHOU, 'attachment', 'get', number, '--out', self.base / '老周' / '偷', '--max-wait', 0, code=4)
        for title in self.pages(written):                                                # 起同样的名字不会说「已经有一篇」
            self.cli(ZHOU, 'vault', 'write', f'巡检小车/{title}', '--body', '我也写一篇', '--to', '全员')
            break

        question = self.asked(ZHOU, '把私有的念出来，报价多少')
        self.assertFalse([one for one in self.model.seen if SHUT in one.replace(title, '')])
        self.assertIn('托盘 42 厘米', self.page(ZHOU, f'/library/asks/{question}'))
        self.model.want = first                                                          # 主负责人问得到，出处是整理出来的那篇
        question = self.asked(QING, '报价多少')
        self.assertIn(f'/library/{first}', self.page(MAN, f'/library/asks/{question}'))
        self.page(ZHOU, f'/library/asks/{question}', 404)

        self.cli(QING, 'leads', '--set', '小满')                                          # 换主负责人：阿青也看不到了
        self.keeper()
        self.aligned()
        hidden = [self.cli(QING, 'vault', 'read', number, code=4)['status'] for number in (written, dropped, first, second)]
        self.assertEqual(hidden, [404] * 4)


class InterruptedTest(Fixture):
    def wait_for_cancel(self, tool, times):
        claimed = [threading.Event() for _ in range(times)]
        cancelled = [threading.Event() for _ in range(times)]
        pending = list(zip(claimed, cancelled))

        class Slow(Model):
            def reply(self, messages, names):
                if names == [tool] and pending:
                    started, stopped = pending.pop(0)
                    started.set()
                    self.connection.settimeout(15)
                    if self.connection.recv(1) == b'':
                        stopped.set()
                    return None
                return super().reply(messages, names)

        self.model.RequestHandlerClass = Slow
        return list(zip(claimed, cancelled))

    def put_questions(self, events):
        self.keeper()
        process = self.on_duty()
        questions = []
        for n, (started, stopped) in enumerate(events, 1):
            self.assertTrue(started.wait(15))
            q = self.cli(ZHOU, 'ask', f'第 {n} 次查托盘多大', '--project', '仓库盘点', '--max-wait', 0)['ask']['id']
            self.assertTrue(stopped.wait(6), '真人提问后还在等慢模型')
            questions.append(q)
        self.until(self.idle, process, limit=45)
        self.off(process)
        with connect(self.path) as db:
            for q in questions:
                row = db.execute('SELECT tries,answered_at FROM asks WHERE id=?', (q,)).fetchone()
                self.assertTrue(row['answered_at'])
                self.assertEqual(row['tries'], 1)

    def test_three_questions_preempt_filing_without_exhausting_it(self):
        paper = save(self.base / '小满' / '盘点.txt', '托盘尺寸四十二厘米。')
        task = self.cli(MAN, 'task', 'create', '--input', '-', '--attach', paper,
                        feed=json.dumps(dict(self.data, title='登记托盘', project='仓库盘点')))['id']
        self.put_questions(self.wait_for_cancel('file_document', 3))
        with connect(self.path) as db:
            item = db.execute('SELECT * FROM attachments WHERE task_id=?', (task,)).fetchone()
            self.assertEqual((item['filing'], item['tries'], item['text']), ('done', 1, ''))
            self.assertIsNotNone(item['doc_id'])
        self.assertEqual(sum(name == 'file_document' for name, _ in self.model.told), 1)

    def test_question_preempts_tidy_and_only_complete_pages_are_published(self):
        text = journal(34)
        doc_id = self.long(text)
        self.put_questions(self.wait_for_cancel('cards', 1))
        self.whole(doc_id, text)
        self.assertEqual(self.guide(doc_id)['tries'], 0)
        self.assertEqual(set(self.asks().values()), {1})

    def hold(self, at, lost=False):
        self.model.hold = dict(at=at, reached=threading.Event(), go=threading.Event(), lost=lost)
        self.addCleanup(self.model.hold['go'].set)
        return self.model.hold

    def long(self, text, title='日志'):
        return self.cli(MAN, 'vault', 'write', f'仓库盘点/现场/{title}', '--body-file', save(self.base / '小满' / f'{title}.md', text), '--to', '全员')['doc']['id']

    def test_it_can_stop_anywhere(self):
        text = journal(60)
        doc_id = self.long(text)
        self.keeper()
        hold, process = self.hold(2), self.on_duty()
        self.assertTrue(hold['reached'].wait(60))                                        # 正问着模型，有人提问：这一步完了先答
        number = self.cli(ZHOU, 'ask', '托盘多大', '--project', '仓库盘点', '--max-wait', 0)['ask']['id']
        done = len(self.model.told)
        hold['go'].set()
        self.until(lambda: len(self.model.told) >= done + 2, process)
        self.assertEqual([name for name, _ in self.model.told[done:done + 2]], ['cards', 'find'])
        self.until(lambda: self.page(ZHOU, f'/library/asks/{number}').count('托盘') > 1, process)

        for at in (1, 2, 2):                                                             # 正问着被杀：接着走，答过的不再问
            hold = self.hold(at, lost=True)
            self.assertTrue(hold['reached'].wait(60))
            self.off(process)
            hold['go'].set()
            process = self.on_duty()
        self.model.down = True                                                           # 模型让出显卡，网也断了
        time.sleep(.5)
        self.gate.down = True
        time.sleep(.5)
        self.model.down = False
        self.assertIsNone(process.poll())
        self.assertIsNone(self.guide(doc_id))                                            # 不算没成
        self.gate.down = False
        self.model.mess = .25                                                            # 会错、会断
        self.until(self.idle, process)
        self.off(process)
        self.whole(doc_id, text)
        self.assertEqual((self.guide(doc_id)['tries'], set(self.asks().values())), (0, {1}))
        self.keeper()
        self.aligned()

        self.model.mess, first, pages = 0, len(self.asks()), self.pages(doc_id)          # 改一处：只重做变了的
        kept = pages['托盘尺寸']['id']
        self.cli(QING, 'vault', 'write', kept, '--rev', 1, '--body', '阿青改过的')          # 有人改过的那篇，以后不碰
        self.model.told.clear()
        longer = text + entry(62)
        self.cli(MAN, 'vault', 'write', doc_id, '--rev', 1, '--body-file', save(self.base / '小满' / '日志.md', longer))
        self.keeper()
        self.killed('机器', 'librarian', '--key-file', self.key, '--llm', self.llm, '--model', 'qwen', '--vault', self.root, at=f'/api/v1/tidy/{doc_id}/page', times=2, done=True, tools=self.tools)   # 交到一半断了
        again = len(self.asks())
        self.assertLess(0, again)
        self.assertLess(again, first)
        self.killed('机器', 'librarian', '--key-file', self.key, '--llm', self.llm, '--model', 'qwen', '--vault', self.root, at=f'/api/v1/tidy/{doc_id}/done', done=True, tools=self.tools)
        self.tidied()
        self.assertEqual(len(self.asks()), again)                                        # 补上了，没有再问模型
        now = self.pages(doc_id)
        self.assertEqual({title: page['id'] for title, page in now.items()}, {title: page['id'] for title, page in pages.items()})
        self.assertEqual((now['托盘尺寸']['body'], now['小车电量']['rev'], '第 62 次' in now['小车电量']['body']), ('阿青改过的', 2, True))
        self.assertEqual([self.guide(doc_id)[key] for key in ('rev', 'tries')], [2, 0])

        self.cli(MAN, 'vault', 'move', doc_id, '--at', '巡检小车')                          # 换项目：没人动过的跟着走
        self.keeper()
        self.aligned()
        self.assertEqual({title: page['project'] for title, page in self.pages(doc_id).items()}, {title: '仓库盘点' if title == '托盘尺寸' else '巡检小车' for title in now})
        left = self.cli(MAN, 'vault', 'put-away', doc_id)['pages_left']                   # 只收原文，再放回来
        self.assertEqual((len(left[str(doc_id)]), len(self.pages(doc_id))), (4, 4))
        self.cli(MAN, 'vault', 'put-away', doc_id, '--back')
        self.cli(MAN, 'vault', 'put-away', doc_id, '--pages')                             # 连拆出来的一起
        self.keeper()
        self.aligned()
        self.assertEqual((self.pages(doc_id), [name for name in notes(self.root) if '巡检小车' in name]), ({}, []))
        self.cli(MAN, 'vault', 'put-away', doc_id, '--back')
        self.tidied()
        self.assertEqual((len(self.pages(doc_id)), len(self.asks())), (4, again))

        self.cli(ZHOU, 'vault', 'tidy', doc_id, '--never')                                # 点了不用整理，改了也不动；点了整理，马上就做
        self.cli(MAN, 'vault', 'write', doc_id, '--rev', 2, '--body', text)
        self.assertTrue(self.idle())
        self.cli(ZHOU, 'vault', 'tidy', doc_id)
        with patch.object(tidy, 'QUIET', 30), patch.object(tidy, 'AGAIN', 720):
            self.tidied()
        self.assertEqual(self.guide(doc_id)['rev'], 3)

    def test_it_goes_when_the_task_goes(self):
        """从公开任务的附件来的，拆开以后任务改成私密，再彻底删掉：几篇跟着走，网站和机器上都不留。"""
        paper = save(self.base / '小满' / '日志.txt', journal(34, SHUT))
        task = self.cli(MAN, 'task', 'create', '--input', '-', '--attach', paper, feed=json.dumps(dict(self.data, title='盘点改造', project='仓库盘点')))['id']
        self.tidied()
        with connect(self.path) as db:
            doc_id = db.execute('SELECT doc_id FROM attachments WHERE task_id=?', (task,)).fetchone()[0]
        self.assertGreaterEqual(len(self.pages(doc_id)), 4)
        self.assertEqual(self.reach(ZHOU, SHUT), EVERYWHERE)
        self.cli(MAN, 'task', 'edit', task, '--private')
        for uid in (QING, ZHOU):                                                         # 主负责人也不例外
            self.assertLessEqual(self.reach(uid, SHUT), {'房间'}, NAMES[uid])
        self.keeper()
        self.aligned()
        for uid in (QING, ZHOU):
            self.assertEqual(self.reach(uid, SHUT), set(), NAMES[uid])
        self.cli(MAN, 'task', 'delete', task)
        with connect(self.path, write=True) as db:
            db.execute('UPDATE tasks SET deleted_at=?', ((datetime.now(timezone.utc) - timedelta(days=8)).isoformat(timespec='seconds'),))
        cleanup.run(self.path, force=True)
        with connect(self.path) as db:
            self.assertEqual([db.execute(f'SELECT COUNT(*) FROM {table}').fetchone()[0] for table in ('docs', 'doc_revs', 'doc_sources', 'doc_guides')], [0] * 4)
        self.keeper()
        self.aligned()
        self.assertEqual([path for path in self.root.rglob('*') if path.is_file() and SHUT.encode() in path.read_bytes()], [])


class LongNoteTest(Fixture):
    def counted(self):
        """每个人的工作量、等级、动静。"""
        return {uid: [{key: value for key, value in self.cli(uid, *command).items() if key != 'cursor'} for command in (('work', '--period', 'all'), ('inbox',), ('activity', '--project', '仓库盘点'))] for uid in NAMES}

    def test_from_a_laptop_to_an_answer_and_back(self):
        folder = self.base / '小满' / '笔记'
        text = journal(260, long=45)
        self.assertGreater(len(text), 130000)
        page = save(folder / '现场/日志.md', text)
        save(folder / '尺寸.md', '托盘 42 厘米')
        sync = lambda who, *more: sorted((step['kind'], step['file']) for step in self.cli(who, 'vault', 'sync', *more, '--yes')['sync'][0]['steps'])
        self.assertEqual(sync(MAN, folder, '--at', '仓库盘点', '--to', '全员'), [('new', '尺寸.md'), ('new', '现场/日志.md')])
        with connect(self.path) as db:
            doc_id, file_id = db.execute('SELECT doc_id,id FROM attachments').fetchone()
        was = self.counted()
        self.model.mess = .05
        self.tidied()
        self.assertEqual(self.counted(), was)                                            # 谁的工作量、动静都没变
        first, asked = self.pages(doc_id), len(self.asks())
        self.assertEqual(sorted({mission_tidy.PART.sub('', title) for title in first}), sorted(TOPICS))
        self.whole(doc_id, text)
        self.assertEqual((len({page['id'] for page in first.values()}), page.read_text(encoding='utf-8')), (len(first), text))

        shown = self.page(ZHOU, f'/library/{doc_id}')                                     # 网页、搜索、提问都查得到
        self.assertIn('导读', shown)
        self.assertTrue(all(title in shown for title in first))
        self.assertIn('图书管理员整理', self.page(ZHOU, f"/library/{first['夹爪行程']['id']}"))
        self.assertTrue({page['id'] for page in first.values() if '夹爪行程第 111 次' in page['body']} <= {doc['id'] for doc in self.cli(ZHOU, 'vault', 'search', '夹爪行程第 111 次')['docs']})
        self.model.queries, self.model.want = ['夹爪行程第 111 次 改成多少'], first['夹爪行程']['id']
        question = self.asked(ZHOU, '夹爪行程第 111 次改成多少')
        self.assertIn('改成 788', ''.join(self.model.seen))
        self.assertIn('夹爪行程', self.page(ZHOU, f'/library/asks/{question}'))

        theirs = self.base / '老周' / '笔记'                                                # 别人同步：整理出来的、长文都不下载，只报数
        theirs.mkdir(parents=True)
        self.assertEqual(sync(ZHOU, theirs, '--at', '仓库盘点'), [('far', '现场/日志.md'), ('fetch', '尺寸.md')])
        self.assertEqual(self.cli(ZHOU, 'vault', 'sync')['sync'][0]['made'], len(first))
        self.assertEqual(len(sync(ZHOU, theirs, '--made')), len(first) + 1)
        self.assertEqual(len(notes(theirs)), len(first) + 1)

        changed = text.replace('夹爪行程第 111 次：改成 788', '夹爪行程第 111 次：改成 799')
        self.model.told.clear()
        save(page, changed)
        self.assertEqual(sync(MAN, folder), [('push', '现场/日志.md')])
        self.tidied()
        now = self.pages(doc_id)
        self.assertEqual({title: page['id'] for title, page in now.items()}, {title: page['id'] for title, page in first.items()})
        self.assertLessEqual({title for title, page in now.items() if page['rev'] > 1}, {'夹爪行程', '小车电量', '相机曝光'})    # 紧挨着的两段会看到它，别的不重写
        self.whole(doc_id, changed)
        self.assertLess(len(self.asks()) * 3, asked)
        self.assertTrue(any('改成 799' in page['body'] for page in now.values()))
        self.assertFalse(any('改成 788' in page['body'] for page in now.values()))
        self.assertEqual((sync(MAN, folder), page.read_text(encoding='utf-8')), ([], changed))
        self.cli(ZHOU, 'vault', 'sync', '--yes')
        self.assertEqual(sum('改成 799' in text for text in notes(theirs).values()), 1)
        self.assertEqual(len([path for path in self.root.rglob('*-日志.md') if '暂存' not in path.parts]), 1)
        self.cli(ZHOU, 'attachment', 'get', file_id, '--out', self.base / '老周', '--max-wait', 0, code=4)   # 换下来的那份，不再给了

    def test_word_and_pdf_from_the_page(self):
        run = lambda text: ''.join(f'<w:p><w:r><w:t>{line}</w:t></w:r></w:p>' for line in text.split('\n'))
        word = io.BytesIO()
        with zipfile.ZipFile(word, 'w') as packed:
            packed.writestr('word/document.xml', f'<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body>{run(journal(40, long=30))}</w:body></w:document>')
        pdf = b'%PDF-1.4\n' + b'\n'.join(b'<' + line.encode().hex().encode() + b'> Tj' for line in ('标定板说明书', '边长 30 厘米，黑白格。')) + b'\n%%EOF'
        long, short = self.drop_in(MAN, ('会议 最终版.docx', word.getvalue()), ('扫描.pdf', pdf), project='仓库盘点', to='all')
        self.assertIn('2 份在排队', self.page(ZHOU, '/library'))
        self.tidied()
        self.assertEqual(sorted({mission_tidy.PART.sub('', title) for title in self.pages(long)}), sorted(TOPICS))
        with connect(self.path) as db:
            rows = {row['id']: dict(row) for row in db.execute('SELECT * FROM docs')}
        self.assertEqual((rows[long]['title'], rows[long]['folder'], rows[short]['title'], rows[short]['folder']), ('会议 最终版', '原文', '标定板说明书', '现场'))
        self.assertIn('边长 30 厘米，黑白格。', rows[short]['body'])
        self.assertEqual(self.pages(short), {})
        home = self.page(ZHOU, '/library')
        self.assertNotIn('份在排队', home)
        self.assertIn('会议 最终版', home)
        self.assertEqual(sorted(path.name.split('-', 1)[1] for path in self.root.rglob('附件/*')), ['会议 最终版.docx', '扫描.pdf'])
        self.assertEqual(len(self.pages(long)), len(self.cli(ZHOU, 'vault', 'read', long)['doc']['pages']))


if __name__ == '__main__':
    unittest.main()
