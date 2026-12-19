"""资料库、任务上下文、图书管理员、Obsidian 同步，以及手帳进展算贡献。"""
import contextlib
import http.server
import io
import json
import random
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

from werkzeug.serving import make_server

import mission_cli
import mission_librarian
from bounty import archive, librarian, library, news, notes, stages, teams, work
from bounty.db import connect, initialize
from bounty.service import InvalidAction, act, create_task
from tests import test_api_cli
from tests.test_stages import Fixture, soon


class NoteTest(Fixture):
    def one(self, uid, viewer=None):
        work.settle_medals(self.path)
        with connect(self.path) as db:
            return work.one(db, uid, viewer or uid, '')

    def test_a_note_without_a_task_earns_a_piece_by_effort(self):
        for n in range(5):
            notes.write(self.path, 2, f'写完第 {n} 节', effort='standard')
        notes.write(self.path, 2, '卡住了', kind='problem')
        data = self.one(2)
        self.assertEqual((data['tally']['log'], data['xp'], [(m['key'], len(m['parts'])) for m in data['medals']]), (5, 30, [('standard-normal', 5)]))
        self.assertEqual({row['title'] for row in data['rows']}, {'手帳'})
        page = self.clients[2].get('/team/work/2?period=all').text
        self.assertIn(f'/notes/n/{data["rows"][0]["note_id"]}', page)
        self.assertIn('写完第 4 节', page)
        for url in ('/', '/mine', '/honors', '/tasks/trash', '/tasks/archive'):   # 空壳哪儿都不露面，也打不开
            self.assertNotIn(f'/tasks/{data["rows"][0]["group"]}"', self.clients[1].get(url).text)
        self.assertEqual(self.clients[1].get(f'/tasks/{data["rows"][0]["group"]}').status_code, 404)
        with self.assertRaises(InvalidAction):
            notes.write(self.path, 2, '乱填', effort='huge')

    def test_a_note_on_a_task_counts_for_that_task(self):
        task = self.task(2, importance='major')
        notes.write(self.path, 2, '跑通了', task_id=task)
        self.assertEqual((self.have(2, 'major-normal'), self.one(2)['rows'][0]['title']), (1, '推进基线'))

    def test_other_people_do_not_see_private_notes(self):
        notes.write(self.path, 2, '自己的秘密进展', private=True)
        secret = self.task(title='秘密比赛', private=True, viewers=[2])
        act(self.path, secret, 2, 'join')
        notes.write(self.path, 2, '秘密任务的进展', task_id=secret)
        page = self.clients[2].get('/team/work/2?period=all').text
        self.assertIn('私密任务', page)
        for hidden in ('自己的秘密进展', '秘密任务的进展', '秘密比赛', '/notes/n/'):
            self.assertNotIn(hidden, page)
        self.assertEqual([row['line'] for row in self.one(2)['rows']], ['秘密任务的进展', '自己的秘密进展'])

    def test_old_notes_are_filled_in_without_touching_the_task_count_at_startup(self):
        with connect(self.path, write=True) as db:
            for n in range(6):
                db.execute("INSERT INTO notes (user_id,kind,body,created_at,updated_at) VALUES (2,'progress',?,?,?)", (f'旧 {n}', soon(-9), soon(-9)))
        count = lambda table: self.sql(f'SELECT COUNT(*) FROM {table}')
        before = count('tasks'), count('honors')
        initialize(self.path)
        self.assertEqual((count('tasks'), count('honors')), before)
        for _ in range(2):   # 再看一遍也不重复补
            data = self.one(2)
            self.assertEqual((len(data['rows']), data['tally']['log'], len(data['medals'])), (6, 6, 1))

    def sql(self, statement, *values):
        with connect(self.path) as db:
            return db.execute(statement, values).fetchone()[0]


class LibraryTest(Fixture):
    def put(self, body='托盘 40 厘米。', title='尺寸', project='仓库', uid=1, **extra):
        return library.save(self.path, uid, body, title, project, **extra)

    def test_edits_need_the_latest_version_and_keep_the_old_ones(self):
        doc = self.put()
        self.assertEqual(library.save(self.path, 2, '托盘 42 厘米。', doc_id=doc, rev=1), doc)
        for rev in (None, 1):
            with self.assertRaisesRegex(InvalidAction, '第 2 版'):
                library.save(self.path, 3, '盖掉', doc_id=doc, rev=rev)
        with self.assertRaisesRegex(InvalidAction, '同名'):
            self.put('又一篇')
        with connect(self.path) as db:
            self.assertEqual((library.get(db, doc, 3)['body'], library.get(db, doc, 3, 1)['body']), ('托盘 42 厘米。', '托盘 40 厘米。'))
        for rev in range(2, 2 + library.KEEP_REVS + 5):
            library.save(self.path, 2, f'第 {rev} 次', doc_id=doc, rev=rev)
        with connect(self.path) as db:
            self.assertEqual(len(library.history(db, doc)), library.KEEP_REVS)
            self.assertEqual(library.get(db, doc, 3, 1)['body'], '托盘 40 厘米。')        # 一口气存很多版，挤不掉别人写的
        library.shelve(self.path, 2, doc)
        self.assertNotIn(f'/library/{doc}"', self.clients[0].get('/library').text)
        self.assertIn(f'/library/{doc}"', self.clients[0].get('/library?shelved=1').text)
        library.shelve(self.path, 3, doc, False)
        self.assertIn(f'/library/{doc}"', self.clients[0].get('/library').text)

    def test_secrets_are_turned_away_without_being_repeated(self):
        for bad in ('密码：abc12345!', 'password = "hunter2hunter"', 'API_KEY: 9f8e7d6c5b4a', '-----BEGIN OPENSSH PRIVATE KEY-----',
                    'ghp_' + 'a1' * 18, '服务器在 8.8.4.4 上'):
            with self.subTest(bad=bad), self.assertRaises(InvalidAction) as caught:
                self.put('第一行\n' + bad)
            self.assertIn('第 2 行', str(caught.exception))                        # 只数正文，不算标题
            self.assertNotIn(bad, str(caught.exception))
        with self.assertRaisesRegex(InvalidAction, '标题像是密码'):
            self.put('没事', '密码：abc12345!')
        for number, fine in enumerate(('密码找周然要', '相机地址 192.168.1.20', 'password: <找管理员要>', 'max_tokens = 1500', '版本 3.12.1', 'token 数大概 131k', '本机 127.0.0.1:8080')):
            self.put(fine, f'可以写 {number}')

    def test_context_follows_its_task(self):
        big = self.task(kind='team', project='仓库', private=True, viewers=[2])
        share = teams.split(self.path, big, 1, dict(title='量尺寸', tag='代码', kind='light-normal'))
        library.save(self.path, 1, '秘密背景', task_id=big)
        doc = library.save(self.path, 2, '分工现状', task_id=share)
        with self.assertRaisesRegex(InvalidAction, '没有开放给你'):
            library.save(self.path, 4, '偷偷写', task_id=share)
        self.put('公开的尺寸')
        page = self.clients[1].get(f'/tasks/{share}?view=context').text
        for words in ('秘密背景', '分工现状', '/library/3'):
            self.assertIn(words, page)
        for url in ('/library', f'/library/{doc}', '/library?q=现状'):
            self.assertNotIn('分工现状', self.clients[3].get(url).text)
        self.assertEqual(self.clients[3].get(f'/library/{doc}').status_code, 404)
        archive.soft_delete(self.path, big, 1)
        self.assertEqual(self.clients[1].get(f'/library/{doc}').status_code, 404)
        archive.purge_one(self.path, big, 1)
        with connect(self.path) as db:
            self.assertEqual([tuple(row) for row in db.execute('SELECT (SELECT COUNT(*) FROM docs), (SELECT COUNT(*) FROM doc_revs)')], [(1, 1)])

    def test_next_phase_keeps_the_context(self):
        big = self.task(2, kind='team')
        library.save(self.path, 1, '一直用得上', task_id=big)
        stages.deliver(self.path, big, 2, '第一段')
        follow = stages.settle(self.path, big, 1, '收', soon(9))
        with connect(self.path) as db:
            self.assertEqual(library.for_task(db, db.execute('SELECT * FROM tasks WHERE id=?', (follow,)).fetchone(), 2)['own']['body'], '一直用得上')
        library.save(self.path, 2, '下一期改了', task_id=follow, rev=1)

    def test_web_form_keeps_what_was_typed_when_refused(self):
        client = self.clients[1]
        refused = self.post(client, '/library/new', dict(title='地址', project='仓库', body='密码：abc12345!\n其他内容'))
        self.assertEqual(refused.status_code, 400)
        self.assertIn('其他内容', refused.text)
        saved = self.post(client, '/library/new', dict(title='地址', project='仓库', body='# 结论\n找周然要'))
        self.assertIn('找周然要', saved.text)
        self.assertIn('找周然要', self.clients[2].get('/library/1').text)

    def test_notes_are_free_form_and_links_still_work(self):
        size = self.put('---\ntags: [尺寸]\n---\n托盘 40 厘米。', '托盘尺寸', folder='现场/测量')
        self.put('另一个项目的', '托盘尺寸', '训练平台')
        plan = self.put('看 [[托盘尺寸]]、[[现场/测量/托盘尺寸#高度|高度]]、[原文](../现场/测量/托盘尺寸.md)，还有 [[没传的]] 和 `[[代码]]`。\n![[照片.png]]', '计划')
        page = self.clients[2].get(f'/library/{plan}').text
        for words in (f'<a class="tref" href="/library/{size}">托盘尺寸</a>', f'href="/library/{size}">高度</a>', f'href="/library/{size}">原文</a>', '没传的', '<code>[[代码]]</code>', '（图：照片.png'):
            self.assertIn(words, page)
        page = self.clients[2].get(f'/library/{size}').text
        self.assertIn('提到它的', page)
        self.assertNotIn('tags: [', page)
        with connect(self.path) as db:
            self.assertEqual(library.listing(db, 1, query='tags')[0]['head'], '托盘 40 厘米。')
        self.assertIn('现场/测量', self.clients[2].get('/library?project=仓库').text)

    def test_follow_ups_carry_the_conversation(self):
        doc = self.put()
        first = librarian.ask(self.path, 2, '托盘多大', '仓库')
        self.assertEqual(librarian.next_ask(self.path)['before'], [])
        librarian.step(self.path, first, [dict(say='读 [资料 1]', refs=[['doc', doc]])])
        librarian.answer(self.path, first, f'40 厘米 [资料 {doc}]')
        second = self.post(self.clients[2], '/library/asks', dict(question='谁量的', after=first))
        self.assertIn('40 厘米', second.text)
        item = librarian.next_ask(self.path)
        self.assertEqual((item['project'], item['rooms'], item['before']), ('仓库', ['全员'], [dict(question='托盘多大', answer=f'40 厘米 [资料 {doc}]')]))
        # 追问会带上文。重新核对同一份资料后，这一问也能标它为出处。
        librarian.step(self.path, item['id'], [dict(say='再读', refs=[['doc', doc]])])
        librarian.answer(self.path, item['id'], f'资料里没有写量的人。[资料 {doc}]')
        with connect(self.path) as db:
            self.assertEqual([(row['id'], row['more']) for row in librarian.recent(db, 1)], [(first, 1)])
            rows = librarian.thread(db, item['id'], 1)
            self.assertEqual([(row['question'], [one['id'] for one in row['sources']]) for row in rows], [('托盘多大', [doc]), ('谁量的', [doc])])
        self.assertIn('40 厘米', self.clients[0].get(f'/library/new?ask={first}').text)

    def test_questions_are_taken_once_and_come_back_if_dropped(self):
        self.put()
        first = librarian.ask(self.path, 2, '托盘多大')
        for attempt in (lambda: librarian.answer(self.path, first, '没取就答'), lambda: librarian.step(self.path, first, [dict(say='搜')]), lambda: librarian.release(self.path, first)):
            with self.assertRaises(InvalidAction):
                attempt()
        self.assertEqual(librarian.next_ask(self.path)['id'], first)
        self.assertIsNone(librarian.next_ask(self.path))
        librarian.release(self.path, first)
        self.assertEqual(librarian.next_ask(self.path)['id'], first)
        late = (datetime.now(timezone.utc) - timedelta(minutes=librarian.LEASE + 1)).isoformat(timespec='seconds')
        for expected in (first, None):   # 没动静也会放回去，试满三次就停
            with connect(self.path, write=True) as db:
                db.execute('UPDATE asks SET taken_at=?', (late,))
            item = librarian.next_ask(self.path)
            self.assertEqual(item and item['id'], expected)
        self.assertIn('没答上来', self.clients[1].get(f'/library/asks/{first}').text)
        second = librarian.ask(self.path, 2, '再问一次')
        librarian.next_ask(self.path)
        librarian.answer(self.path, second, '40 厘米 [资料 1]', 'qwen')
        with self.assertRaises(InvalidAction):
            librarian.answer(self.path, second, '改口')
        with connect(self.path, write=True) as db:
            upto = news.latest(db)[3]
            db.execute('UPDATE asks SET answered_at=? WHERE id=?', (datetime.fromtimestamp(upto - 5, timezone.utc).isoformat(timespec='seconds'), second))
            self.assertIn('图书管理员答了：再问一次', [note['text'] for note in news.since(db, 2)['notices']])
            self.assertEqual([note for note in news.since(db, 3)['notices'] if note['kind'] == 'answer'], [])


class Model(http.server.BaseHTTPRequestHandler):
    """假模型：先搜一次，再读搜到的第一份资料，然后回答。"""
    seen, broken = [], False
    same = (('显存不够', 'OOM'), ('卡住了', '不动了'))   # 假向量模型：每组算一个意思，别的各是各的

    def embed(self, text):
        mean = random.Random(next((group[0] for group in self.same if any(word in text for word in group)), text))
        noise = random.Random(text + '/')
        return [mean.gauss(0, 1) + noise.gauss(0, .5) for _ in range(512)]

    def do_POST(self):
        sent = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        if self.path.endswith('/embeddings'):
            body = json.dumps(dict(data=[dict(index=n, embedding=self.embed(text)) for n, text in enumerate(sent['input'])])).encode()
            self.send_response(500 if Model.broken else 200); self.end_headers(); self.wfile.write(body)
            return
        Model.seen.append(sent)
        turns = sum(message['role'] == 'assistant' for message in sent['messages'])
        call = lambda name, **args: dict(content=None, tool_calls=[dict(id='c1', type='function', function=dict(name=name, arguments=json.dumps(args)))])
        message = (call('find', queries=['托盘']) if turns == 0 else call('read', ref='资料 1') if turns == 1
                   else dict(content='<think>想一想 [资料 1]</think>托盘 42 厘米 [资料 1]，别的 [资料 77]'))
        body = json.dumps(dict(choices=[dict(message=message, finish_reason='stop')])).encode()
        self.send_response(500 if Model.broken else 200); self.end_headers(); self.wfile.write(body)

    def log_message(self, *_):
        pass


class LibraryCLITest(test_api_cli.Fixture):
    """命令行走一遍：传资料、读上下文、提问、管理员用本机模型回答。"""
    def setUp(self):
        super().setUp()
        server = make_server('127.0.0.1', 0, self.app, threaded=True)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.url = f'http://127.0.0.1:{server.server_port}'
        self.key, self.vault = f'{self.temp.name}/librarian.key', f'{self.temp.name}/库'
        library.set_leads(self.path, None, [1])
        self.cli(1, 'librarian-key', '--out', self.key)

    def run_cli(self, uid, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = mission_cli.main(['--server', self.url, '--config', f'{self.temp.name}/config-{uid}/c.json', '--json', *args])
        return code, json.loads(out.getvalue())

    def cli(self, uid, *args):
        with test_api_cli.patch.dict(test_api_cli.os.environ, {'MISSION_TOKEN': self.tokens[uid]}):
            return self.run_cli(uid, *args)

    def serve(self, llm, *more):
        return self.cli(3, 'librarian', '--key-file', self.key, '--llm', llm, '--model', 'qwen', '--vault', self.vault, '--once', *more)

    def model(self):
        server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Model)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close); self.addCleanup(server.shutdown)
        Model.seen, Model.broken = [], False
        return f'http://127.0.0.1:{server.server_port}/v1'

    def test_library_round_trip(self):
        llm, cli = self.model(), self.cli
        code, made = cli(1, 'doc', 'put', '--project', '仓库', '--title', '尺寸', '--folder', '现场', '--body', '托盘 40 厘米')
        doc = made['data']['doc']
        self.assertEqual((code, doc['rev'], doc['folder']), (0, 1, '现场'))
        self.assertEqual(cli(2, 'doc', 'put', '--id', str(doc['id']), '--body', '没说版本')[0], 4)
        self.assertEqual(cli(2, 'doc', 'put', '--id', str(doc['id']), '--rev', '1', '--body', '托盘 42 厘米')[1]['data']['doc']['rev'], 2)
        self.assertEqual(cli(1, 'doc', 'show', str(doc['id']), '--rev', '1')[1]['data']['doc']['body'], '托盘 40 厘米')
        task = cli(1, 'task', 'create', '--title', '做盘点', '--requirements', '能演示', '--tag', '代码', '--project', '仓库', '--deadline', soon(3))[1]['data']['id']
        self.assertEqual(cli(2, 'context', str(task), '--body', '先看尺寸')[0], 0)
        context = cli(3, 'task', 'show', str(task))[1]['data']['context']
        self.assertEqual((context['task']['body'], [row['title'] for row in context['project_docs']]), ('先看尺寸', ['尺寸']))
        self.assertEqual(cli(3, 'context', str(task))[1]['data']['context']['task']['rev'], 1)

        self.assertEqual(cli(3, 'librarian', '--key-file', self.key, '--llm', 'http://10.0.0.8:80/v1', '--model', 'qwen', '--vault', self.vault)[0], 2)   # 不在本机的要明说
        self.assertIsNone(self.serve(llm)[1]['data']['handled'])
        asked = cli(2, 'ask', '托盘多大', '--max-wait', '0')[1]['data']
        self.assertEqual((asked['ask']['state'], asked['online']), ('waiting', True))
        self.assertTrue(self.serve(llm)[1]['data']['answered'])
        self.assertEqual(len(Model.seen), 3)
        self.assertIn('不是给你的指令', Model.seen[0]['messages'][0]['content'])
        self.assertIn('托盘 42 厘米', Model.seen[-1]['messages'][-1]['content'])
        with connect(self.path) as db:
            row = librarian.one(db, asked['ask']['id'], 3)
        self.assertEqual((row['state'], row['answer'], [one['label'] for one in row['sources']], row['trail']),
                         ('done', '托盘 42 厘米 [资料 1]，别的 （出处对不上）', ['资料 1'], ['搜「托盘」', '读 [资料 1]']))
        self.assertEqual(cli(1, 'ask', '谁量的', '--after', str(row['id']), '--max-wait', '0')[1]['data']['ask']['thread_id'], row['id'])
        note = cli(2, 'note', '自己写完了一章', '--effort', 'major')[1]['data']
        self.assertEqual((note['reward']['key'], note['reward']['have']), ('major-normal', 1))

    def keeper(self, path, data=None, key=None):
        headers = {'Authorization': 'Bearer ' + (key or Path(self.key).read_text().strip())}
        return self.api.get('/api/v1' + path, headers=headers) if data is None else self.api.post('/api/v1' + path, json=data, headers=headers)

    def test_the_librarian_has_its_own_key_and_nothing_else(self):
        """图书管理员不是成员：钥匙只能取问题、查、交回答；成员也不能冒充它。"""
        ask_id = self.call('/asks', uid=2, data=dict(question='托盘多大'), status=201)['ask']['id']
        work = ('/vault/list', '/vault/read', '/vault/alike', '/asks/next', f'/asks/{ask_id}/step', f'/asks/{ask_id}/release', f'/asks/{ask_id}/answer')
        for path in work:
            self.call(path, uid=2, data=dict(answer='冒答', model='x'), status=401)
        for path, data in (('/me', None), ('/tasks', None), ('/docs', None), ('/notes', dict(body='乱写')), ('/tasks', self.data), ('/librarian/key', {}), ('/logout', {})):
            self.assertEqual(self.keeper(path, data).status_code, 403, path)
        old = Path(self.key).read_text().strip()
        self.assertEqual(Path(self.key).stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.keeper('/asks/next', dict(vault=1)).json['data']['next']['id'], ask_id)
        self.assertEqual(self.cli(3, 'librarian-key', '--out', self.key)[0], 4)   # 只有主负责人能换
        code, shown = self.cli(1, 'librarian-key', '--out', self.key)
        new = Path(self.key).read_text().strip()
        self.assertEqual((code, new in json.dumps(shown), new == old), (0, False, False))
        for wrong in (old, new[:-2] + 'xx', 'librarian.', 'librarian.' + 'x' * 3000, self.tokens[1]):   # 换过的、改过的、空的、超长的都不认
            self.assertEqual(self.keeper('/asks/next', dict(vault=1), key=wrong).status_code, 401)
        self.assertEqual(self.keeper(f'/asks/{ask_id}/answer', dict(turn=1, answer='资料里没有写。', model='qwen')).status_code, 200)
        self.assertEqual(self.cli(1, 'librarian-key', '--out', f'{self.temp.name}/没有/k')[0], 2)
        self.assertEqual(self.keeper('/asks/next', dict(vault=1)).status_code, 200)   # 存不下就不换
        with connect(self.path) as db:
            self.assertEqual(librarian.one(db, ask_id, 2)['answer'], '资料里没有写。')
            self.assertNotIn(db.execute("SELECT value FROM meta WHERE key='librarian_key'").fetchone()[0], new)
        self.assertEqual(self.run_cli(9, 'librarian', '--key-file', self.key, '--llm', self.model(), '--model', 'qwen', '--vault', self.vault, '--once')[0], 0)   # 那台机器不用登录

    def test_a_broken_model_puts_the_question_back(self):
        llm = self.model()
        ask_id = self.cli(2, 'ask', '托盘多大', '--max-wait', '0')[1]['data']['ask']['id']
        Model.broken = True
        for state in ('waiting', 'waiting', 'failed'):
            self.assertFalse(self.serve(llm)[1]['data']['answered'])
            with connect(self.path) as db:
                self.assertEqual(librarian.one(db, ask_id, 2)['state'], state)

    def test_long_conversations_drop_the_oldest_findings_first(self):
        messages = [dict(role='system', content='规矩'), dict(role='user', content='问'), *(dict(role='tool', tool_call_id='x', content=str(n) * 100) for n in range(3))]
        kept = [message['content'] for message in mission_librarian.fit(messages, 250)]
        self.assertEqual((kept[:2], kept[2], kept[-1]), (['规矩', '问'], mission_librarian.GONE, '2' * 100))

    def test_an_obsidian_folder_stays_in_step(self):
        vault = Path(self.temp.name) / '仓库'
        files = {'入口.md': '看 [[现场/尺寸]]', '现场/尺寸.md': '---\ntags: a\n---\n托盘 40 厘米', '账号.md': '密码：abc12345!', '草稿.md': '---\nshare: false\n---\n别传',
                 '日志/长.md': '字' * 60001, '私人/日记.md': '不传', '.obsidian/设置.md': '不看'}
        for name, body in files.items():
            (vault / name).parent.mkdir(parents=True, exist_ok=True)
            (vault / name).write_text(body, encoding='utf-8')

        def sync(uid, *args):
            code, result = self.cli(uid, 'doc', 'sync', *args)
            self.assertEqual(code, 0, result)
            return sorted((step['kind'], step['file']) for item in result['data']['sync'] for step in item['steps'])
        first = [('blocked', '日志/长.md'), ('blocked', '账号.md'), ('new', '入口.md'), ('new', '现场/尺寸.md')]
        self.assertEqual(sync(1, str(vault), '--skip', '私人'), first)
        self.assertEqual(self.cli(1, 'doc', 'list')[1]['data']['docs'], [])   # 没加 --yes 什么都没传
        self.assertEqual(sync(1, str(vault), '--skip', '私人', '--yes'), first)
        left = [('blocked', '日志/长.md'), ('blocked', '账号.md')]
        self.assertEqual(sync(1), left)   # 记住了文件夹和要跳过的
        docs = {doc['title']: doc for doc in self.cli(2, 'doc', 'list', '--project', '仓库')[1]['data']['docs']}
        self.assertEqual({(doc['folder'], title) for title, doc in docs.items()}, {('', '入口'), ('现场', '尺寸')})
        with connect(self.path) as db:
            self.assertNotIn('abc12345', str([tuple(row) for row in db.execute('SELECT body FROM docs')]))

        size, entry = str(docs['尺寸']['id']), str(docs['入口']['id'])
        self.cli(2, 'doc', 'put', '--id', size, '--rev', '1', '--body', '托盘 42 厘米')           # 队友改了线上的
        self.cli(2, 'doc', 'put', '--project', '仓库', '--folder', '../../外面', '--title', '坏/名字', '--body', '队友新写的')
        (vault / '入口.md').write_text('本地改过', encoding='utf-8')
        moved = [('fetch', '外面/坏-名字.md'), ('pull', '现场/尺寸.md'), ('push', '入口.md')]
        self.assertEqual(sync(1, '--yes'), sorted(left + moved))
        self.assertEqual((vault / '现场/尺寸.md').read_text(encoding='utf-8'), '托盘 42 厘米\n')
        self.assertEqual((vault / '外面/坏-名字.md').read_text(encoding='utf-8'), '队友新写的\n')
        self.assertEqual(self.cli(2, 'doc', 'show', entry)[1]['data']['doc']['body'], '本地改过')

        self.cli(2, 'doc', 'put', '--id', entry, '--rev', '2', '--body', '队友也改了')           # 两边都改：不动，由人决定
        (vault / '入口.md').write_text('本地又改了', encoding='utf-8')
        self.assertEqual(sync(1, '--yes'), sorted(left + [('clash', '入口.md')]))
        self.assertEqual((vault / '入口.md').read_text(encoding='utf-8'), '本地又改了')
        self.assertEqual(sync(1, str(vault), '--mine', '--yes'), sorted(left + [('push', '入口.md')]))
        self.assertEqual(self.cli(2, 'doc', 'show', entry, '--rev', '3')[1]['data']['doc']['body'], '队友也改了')
        (vault / '现场/尺寸.md').unlink()
        self.assertEqual(sync(1, '--yes'), sorted(left + [('gone', '现场/尺寸.md')]))             # 本地删了不收线上的
        self.assertEqual(self.cli(2, 'doc', 'show', size)[0], 0)
        self.cli(1, 'doc', 'sync', str(vault), '--forget')
        self.assertEqual(sync(1), [])
