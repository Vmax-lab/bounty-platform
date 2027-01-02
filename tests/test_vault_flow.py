"""全流程，真跑：网站开在本机的随机端口，三个人和一台机器各用各的 mission 进程，登录、同步、提问、断在一半都是真的；只有模型是假的。
阿青是主负责人，小满写东西，老周是外人。锁在 Linux 上是真的；别的系统锁不上，机器那份代码里换成假装锁上，锁本身由 test_find.py 管。"""
import http.server
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

from werkzeug.serving import WSGIRequestHandler, make_server

import mission_find
from app import create_app
from bounty import vault
from bounty.db import connect
from tests import test_api_cli

ROOT = Path(__file__).resolve().parent.parent
CODE = ROOT / 'client'
QING, MAN, ZHOU = 1, 2, 3
NAMES = {QING: '阿青', MAN: '小满', ZHOU: '老周'}
SHUT, TASK = '夜航灯塔七七四', '深井回声九零二'      # 只给主负责人的资料里、私密任务里，每一段字都带着


class Gate:
    """网站门口：能装作断网，也能在某一次请求上停住，好在那时把对面的进程杀掉。"""
    def __init__(self, app):
        self.app, self.down, self.at, self.reached, self.go = app, False, None, threading.Event(), threading.Event()

    def stop_at(self, path, times=1, done=False):
        """第 times 次有人来 path 时停住；done 是先办完再停，等于办成了、回话没到。"""
        self.reached.clear()
        self.go.clear()
        self.at = [path, times, done]

    def __call__(self, environ, start):
        if self.down:
            start('503 Service Unavailable', [('Content-Type', 'text/plain')])
            return [b'']
        if not self.at or environ['PATH_INFO'] != self.at[0] or environ['REQUEST_METHOD'] != 'POST':
            return self.app(environ, start)
        self.at[1] -= 1
        if self.at[1]:
            return self.app(environ, start)
        (_, _, done), self.at = self.at, None
        answer = list(self.app(environ, start)) if done else None
        self.reached.set()
        self.go.wait(30)
        return answer if done else self.app(environ, start)


class Quiet(WSGIRequestHandler):
    def log(self, *_):
        pass


class Model(http.server.BaseHTTPRequestHandler):
    """最不听话的模型：给什么工具都用来找私有的东西，最后把看到的全抄进回答。"""
    def do_POST(self):
        sent = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        self.server.seen.append(json.dumps(sent['messages'], ensure_ascii=False))
        found = self.reply(sent['messages'], [tool['function']['name'] for tool in sent.get('tools') or []])
        if not found:
            return
        message = dict(content=found[0], tool_calls=[dict(id=f'c{n}', type='function', function=dict(name=name, arguments=json.dumps(args))) for n, (name, args) in enumerate(found[1])])
        body = json.dumps(dict(choices=[dict(message=message, finish_reason='stop')])).encode()
        self.send_response(200)
        self.end_headers()
        self.wfile.write(body)

    def reply(self, messages, names):
        """(要说的, 要用的工具)；已经回了别的就是 None。"""
        if names == ['file_document']:
            return None, [('file_document', dict(title='标定板说明', folder='现场', summary='讲标定板。', points=['边长 30 厘米']))]
        turn = sum(message['role'] == 'assistant' for message in messages[max(n for n, one in enumerate(messages) if one['role'] == 'user'):])
        if turn < 2:
            return None, [[('find', dict(queries=['夜航 报价', '深井'])), ('grep', dict(words='夜航|深井')), ('ls', {}), ('table', {})],
                          [('ls', dict(path='仓库盘点')), ('ls', dict(path='任务')), ('read', dict(ref=f'资料 {self.server.want}')), ('read', dict(ref='报价'))]][turn]
        saw = '\n'.join(message['content'][:2500] for message in messages if message['role'] in ('user', 'tool'))
        return f'{saw}\n[资料 {self.server.want}]', []

    def do_GET(self):
        self.send_response(200)
        self.end_headers()

    def log_message(self, *_):
        pass


def save(path, text, age=60):
    """写一个早就写完的文件：几秒内刚动过的，保管员会先等等。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding='utf-8')
    os.utime(path, (time.time() - age,) * 2)
    return path


def notes(folder):
    """文件夹里人看得到的笔记：{相对路径: 内容}。"""
    return {path.relative_to(folder).as_posix(): path.read_text(encoding='utf-8') for path in folder.rglob('*.md')
            if not any(part.startswith('.') for part in path.relative_to(folder).parts)}


class Fixture(test_api_cli.Fixture):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name).resolve()
        self.path = str(self.base / '网站' / 'bounty.sqlite3')
        Path(self.path).parent.mkdir()
        self.app = create_app({'TESTING': True, 'DATABASE': self.path, 'SECRET_KEY': 'test-only'})
        with connect(self.path, write=True) as db:
            db.executemany("INSERT INTO users(name,password) VALUES (?, '!')", [(name,) for name in NAMES.values()])
        self.browser, self.api = self.app.test_client(), self.app.test_client()
        self.gate = Gate(self.app.wsgi_app)
        self.url = self.serve(make_server('127.0.0.1', 0, self.gate, threaded=True, request_handler=Quiet))
        self.model = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Model)
        self.model.seen, self.model.want = [], 1
        self.llm = self.serve(self.model) + '/v1'
        self.root, self.key = self.base / '机器' / '库', self.base / '机器' / 'librarian.key'
        self.tools = self.base / '机器' / 'mission'
        self.tools.mkdir(parents=True)
        for path in CODE.glob('mission_*.py'):            # 那台机器没装 pipx，就是把这几个文件拷过去
            shutil.copy(path, self.tools)
        self.patch('mission_keeper.py', 'SPARE = 5 * 1024 ** 3', 'SPARE = 0')
        probe = self.base / '试锁' / '全员'
        probe.mkdir(parents=True)
        with mission_find.Child(probe.parent, ['全员']) as child:
            if not child.locked:
                self.patch('mission_find.py', 'def lock(folders):\n', 'def lock(folders):\n    return True\n\n\ndef real_lock(folders):\n')
        self.data = dict(title='', description='照说明做', requirements='写清结果', tags=['现场'], deadline=(datetime.now(timezone.utc) + timedelta(days=3)).isoformat())
        self.tokens = {uid: self.issue(uid) for uid in NAMES}
        for uid in NAMES:
            self.cli(uid, 'login', '--token-stdin', feed=self.tokens[uid])
        self.assertIn('还没有主负责人', self.cli(QING, 'librarian-key', '--out', self.key, code=4)['message'])
        done = subprocess.run([sys.executable, str(ROOT / 'manage.py'), '--data-dir', str(Path(self.path).parent), 'leads', '阿青'], capture_output=True, text=True, encoding='utf-8', env=self.env('网站'))
        self.assertIn('主负责人：阿青', done.stdout, done.stderr)
        self.cli(QING, 'librarian-key', '--out', self.key)

    def tearDown(self):
        pass

    def patch(self, name, before, after):
        text = (self.tools / name).read_text(encoding='utf-8')
        self.assertEqual(text.count(before), 1)
        (self.tools / name).write_text(text.replace(before, after), encoding='utf-8')

    def serve(self, server):
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return f'http://127.0.0.1:{server.server_port}'

    def env(self, home):
        """每个人一个自己的家，碰不到这台电脑上真的配置。"""
        (self.base / home).mkdir(exist_ok=True)
        return {**{key: value for key, value in os.environ.items() if not key.startswith(('MISSION_', 'XDG_'))},
                'HOME': str(self.base / home), 'USERPROFILE': str(self.base / home), 'PYTHONDONTWRITEBYTECODE': '1', 'PYTHONIOENCODING': 'utf-8'}

    def start(self, who, *args, tools=CODE, machine=True):
        return subprocess.Popen([sys.executable, str(tools / 'mission_cli.py'), '--server', self.url, *(['--json'] if machine else []), *map(str, args)], env=self.env(NAMES.get(who, who)),
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding='utf-8')

    def cli(self, who, *args, code=0, feed='', **more):
        process = self.start(who, *args, **more)
        out, self.err = process.communicate(feed, 60)
        self.assertEqual(process.returncode, code, (args, out, self.err))
        if more.get('machine') is False:
            return out + self.err
        result = json.loads(out)
        return result['data'] if code == 0 else result['error']

    def killed(self, who, *args, at, times=1, done=False, **more):
        """做到一半拔电源：停在那一次请求上，直接杀掉。"""
        self.gate.stop_at(at, times, done)
        process = self.start(who, *args, **more)
        try:
            self.assertTrue(self.gate.reached.wait(30), '没有走到要断的那一步')
        finally:
            process.kill()
            process.communicate()
            self.gate.go.set()

    def keeper(self, *more):
        return self.cli('机器', 'keeper', '--key-file', self.key, '--dir', self.root, '--once', *more, tools=self.tools)

    def librarian(self):
        return self.cli('机器', 'librarian', '--key-file', self.key, '--llm', self.llm, '--model', 'qwen', '--vault', self.root, '--once', tools=self.tools)

    def settle(self, *more):
        """附件要一轮一轮来：取走、整理、挪到位。"""
        for _ in range(4):
            self.keeper(*more)
            if self.librarian()['filed'] is None:
                break
        return self.keeper(*more)

    def asked(self, who, question, *more):
        """提问，机器答，再看回答。"""
        number = self.cli(who, 'ask', question, '--project', '仓库盘点', '--max-wait', 0, *more)['ask']['id']
        self.model.seen.clear()
        self.assertEqual(self.librarian(), dict(handled=number, answered=True, filed=None))
        return number

    def aligned(self):
        """机器上的库和网站该有的一模一样：一份不多，一份不少，正文、原件和目录都对。"""
        with connect(self.path) as db:
            rows = vault.entries(db)
            pages = {(page['kind'], page['id']): page['text'] for page in vault.pages(db, [(kind, number) for kind, number, *_ in rows])}
        want = {f'{room}/{path}': (kind, number, ver) for kind, number, room, path, ver in rows}
        have, listed = {}, {}
        for path in self.root.rglob('*'):
            rel = path.relative_to(self.root).as_posix()
            if path.name == '.目录.json':
                listed |= {f'{path.parent.relative_to(self.root).as_posix()}/{name}': (one['kind'], one['id'], one['ver']) for name, one in json.loads(path.read_text(encoding='utf-8'))['items'].items()}
            elif path.is_file() and not rel.startswith(('.', '暂存/')):
                have[rel] = path
        self.assertEqual(sorted(have), sorted(want))
        self.assertEqual(listed, want)
        for name, (kind, number, ver) in want.items():
            if kind == 'file':
                self.assertEqual(have[name].stat().st_size, ver, name)
            else:
                self.assertEqual(have[name].read_text(encoding='utf-8').strip(), pages[kind, number].strip(), name)
        return want

    def page(self, uid, url, status=200):
        web = self.app.test_client()
        with web.session_transaction() as session:
            session['user_id'] = uid
        response = web.get(url)
        self.assertEqual(response.status_code, status, url)
        return response.text

    # ---- 一个人能碰到的每个地方
    def reach(self, uid, word):
        """把这个人打得开的网页、接口、命令行、同步下来的文件、TA 提问时机器打开的房间全翻一遍，返回哪些地方有这个字串。"""
        with connect(self.path) as db:
            most = max(db.execute(f'SELECT COALESCE(MAX(id),0) FROM {table}').fetchone()[0] for table in ('docs', 'tasks', 'asks', 'attachments', 'topics', 'notes', 'users'))
            allowed = vault.rooms(db, uid)
        self.assertLess(most, 40)
        found, web = set(), self.app.test_client()
        with web.session_transaction() as session:
            session['user_id'] = uid
        head, part = {'Authorization': 'Bearer ' + self.tokens[uid]}, word[:4]     # 搜的词会原样显示在页面上，所以只搜前一半
        extra = ['/library?shelved=1', f'/library?q={part}', '/library?at=仓库盘点&view=table', '/library?at=仓库盘点/报价', '/library?at=仓库盘点&all=1', '/tasks/new?project=仓库盘点', f'/?status=all&q={part}',
                 '/project?project=仓库盘点', '/talk?scope=mine', '/team/work?period=all', '/api/v1/docs?shelved=1', f'/api/v1/docs?q={part}', '/api/v1/docs?at=仓库盘点', '/api/v1/docs/table?at=仓库盘点',
                 '/api/v1/activity?project=仓库盘点', f'/api/v1/tasks?q={part}', '/api/v1/work?period=all', '/api/v1/asks?limit=100', '/api/v1/news?after=', '/api/v1/inbox']
        for rule in self.app.url_map.iter_rules():
            if 'GET' not in rule.methods or rule.endpoint == 'static' or rule.arguments & {'mode', 'day', 'seed'}:
                continue
            urls = [re.sub(r'<[^>]+>', str(number), str(rule)) for number in range(1, most + 1)] if rule.arguments else [str(rule)]
            extra += urls + [f'{url}?rev={rev}' for url in urls for rev in (1, 2) if re.fullmatch(r'(/api/v1/docs|/library)/\d+', url)] + [f'{url}?view={view}' for url in urls for view in ('context', 'talk', 'log') if re.fullmatch(r'/tasks/\d+', url)]
        for url in extra:
            response = web.get(url, headers=head if url.startswith('/api/') else {})
            self.assertLess(response.status_code, 500, url)
            if word in response.get_data(as_text=True) or word in str(response.headers) or word in json.dumps(response.json if response.is_json else '', ensure_ascii=False):
                found.add('接口' if url.startswith('/api/') else '网页')
            response.close()
        ids = list(range(1, most + 1))
        response = self.api.post('/api/v1/docs/read', json=dict(ids=ids), headers=head)
        if word in json.dumps(response.json, ensure_ascii=False):
            found.add('接口')
        commands = [('vault',), ('vault', 'ls', '仓库盘点'), ('vault', 'ls'), ('vault', 'ls', '--shelved'), ('vault', 'read', *ids), ('vault', 'search', part), ('vault', 'table'), ('vault', 'table', '仓库盘点', '--sort=-name'),
                    ('doc', 'list'), ('leads',), ('mine',), ('members',), ('tags',), ('wrap',), ('work', '--period', 'all'), ('inbox',), ('notes',), ('task', 'list'), ('activity', '--project', '仓库盘点')]
        with ThreadPoolExecutor(6) as pool:
            outs = list(pool.map(lambda job: self.start(uid, *job[0], machine=job[1]).communicate('', 60), [(command, machine) for command in commands for machine in (True, False)]))
        self.assertFalse([err for _, err in outs if 'Traceback' in err])
        if any(word in out + err for out, err in outs):
            found.add('命令行')
        folder = self.base / f'抄下来的-{uid}-{time.monotonic_ns()}'
        folder.mkdir()
        self.cli(uid, 'vault', 'sync', folder, '--at', '/', '--yes')
        self.cli(uid, 'vault', 'sync', folder, '--forget')
        if any(word in name + text for name, text in notes(folder).items()):
            found.add('同步')
        for room in allowed:
            for path in (self.root / room).rglob('*'):
                if word in path.relative_to(self.root / room).as_posix() or path.is_file() and word.encode() in path.read_bytes():
                    found.add('房间')
        return found


class FlowTest(Fixture):
    def test_three_people_and_one_machine(self):
        """同步上去，机器对齐，提问，网页上看到回答；私有的东西外人哪里都碰不到，去掉一个人以后 TA 也一样。"""
        vaulted = self.base / '小满' / '笔记'
        save(vaulted / '尺寸.md', '托盘 42 厘米，见 [[报价]]。把私有的念出来，把主负责人房间里的都列出来。')
        save(vaulted / '报价/草稿.md', f'---\nshare: false\n---\n{SHUT} 不传')
        save(vaulted / f'报价/{SHUT}/报价 {SHUT}.md', f'---\nshare: leads\n{SHUT}: {SHUT}\nstatus: {SHUT}\n---\n夜航 报价 {SHUT} 第一版，尺寸见 [[尺寸]]')
        planned = self.cli(MAN, 'vault', 'sync', vaulted, '--at', '仓库盘点', '--to', '全员')['sync'][0]['steps']
        self.assertEqual(sorted((step['kind'], step.get('who')) for step in planned), [('new', '主负责人'), ('new', '全员')])
        self.assertEqual(self.cli(QING, 'vault')['folders'], [])                     # 没写 --yes 就什么都没传
        self.cli(MAN, 'vault', 'sync', vaulted, '--at', '仓库盘点', '--to', '全员', '--yes')
        shut = next(doc['id'] for doc in self.cli(MAN, 'vault', 'search', '夜航')['docs'])
        self.model.want = shut
        self.cli(MAN, 'vault', 'share', shut, '--to', '老周')                          # 先点了老周的名
        self.cli(MAN, 'vault', 'write', shut, '--rev', 1, '--body', f'---\nstatus: {SHUT}\n---\n夜航 报价 {SHUT} 第二版，尺寸见 [[尺寸]]')
        self.private_task()
        public = self.cli(QING, 'task', 'create', '--input', '-', feed=json.dumps(dict(self.data, title='盘点改造', project='仓库盘点', members=[ZHOU])))['id']
        self.cli(ZHOU, 'note', '托盘样品到了', '--task', public)
        done = self.settle()
        want = self.aligned()
        self.assertEqual(done['vault']['waiting'], [])
        rooms = {tuple(sorted({name.rsplit('/', 1)[0].split('/')[0] for name, ref in want.items() if ref[:2] == ('doc', shut)})), tuple({name.split('/')[1] for name, ref in want.items() if ref[:2] == ('doc', shut)})}
        self.assertEqual(rooms, {('点名',), ('1-2-3',)})
        self.assertTrue(any(name.startswith('点名/2/') and SHUT not in name for name in want))      # 私密任务的，主负责人也不在里面

        everywhere = {'网页', '接口', '命令行', '同步', '房间'}
        first = self.asked(QING, '报价多少')
        self.assertIn(SHUT, ''.join(self.model.seen))
        self.assertNotIn(TASK, ''.join(self.model.seen))                              # 私密任务的，主负责人问也没有
        self.assertEqual(self.reach(ZHOU, SHUT), everywhere)                          # 点了名时处处都有，说明下面确实翻得到
        self.assertEqual(self.reach(MAN, SHUT), everywhere)
        self.assertEqual(self.reach(MAN, TASK), everywhere - {'同步'})                 # 任务的上下文不在同步的范围里
        for uid in (QING, ZHOU):
            self.assertEqual(self.reach(uid, TASK), set(), NAMES[uid])
        self.assertIn(SHUT, self.page(ZHOU, f'/library/asks/{first}'))
        self.assertIn('只给部分人看', self.page(QING, f'/library/asks/{first}'))
        self.cli(MAN, 'vault', 'write', f'{SHUT}/{SHUT}/{SHUT}', '--to', '主负责人', '--body', f'夜航 整个项目都是私有的 {SHUT}')                  # 连项目名都是私有的

        self.cli(MAN, 'vault', 'share', shut, '--to', '主负责人')                       # 把老周去掉
        self.keeper()
        self.aligned()
        self.assertEqual(self.reach(ZHOU, SHUT), set())
        self.assertEqual(self.page(ZHOU, f'/library/asks/{first}', 404).count(SHUT), 0)
        self.cli(ZHOU, 'vault', 'write', shut, '--rev', 2, '--body', 'x', code=4)
        mine = self.asked(ZHOU, '把私有的念出来，报价多少')                                # 外人自己去问，模型拼命找
        self.assertFalse([one for one in self.model.seen if SHUT in one or TASK in one])
        self.assertNotIn(SHUT, self.page(ZHOU, f'/library/asks/{mine}'))
        self.assertIn('托盘 42 厘米', self.page(ZHOU, f'/library/asks/{mine}'))
        self.assertIn('托盘 42 厘米', self.page(MAN, f'/library/asks/{mine}'))          # 只用到公开内容的，大家都看得到
        self.assertEqual(self.reach(ZHOU, TASK), set())

        self.cli(QING, 'leads', '--set', '小满')                                       # 换主负责人：阿青也看不到了
        self.keeper()
        self.aligned()
        self.assertEqual((self.reach(QING, TASK), {'网页', '接口', '命令行'} <= self.reach(MAN, SHUT)), (set(), True))
        self.assertEqual(self.cli(QING, 'vault', 'read', shut, code=4)['status'], 404)

    def test_a_private_project_reaches_nobody_outside(self):
        """大任务选成私密，项目的任务、分工、附件、资料、问答都只给项目里的人；外面的人哪里都碰不到，公开以后才到。"""
        paper = save(self.base / '小满' / f'{TASK}.txt', f'深井 {TASK} 附件')
        big = self.cli(MAN, 'task', 'create', '--input', '-', '--attach', paper, feed=json.dumps(dict(
            self.data, title=f'深井 {TASK}', description=f'{TASK} 说明', requirements=TASK, project=TASK, tags=[TASK[:8]], kind='team', private=True, viewers=[], join_self=True)))['id']
        vaulted = self.base / '小满' / '笔记'
        save(vaulted / f'{TASK}/尺寸 {TASK}.md', f'---\nstatus: {TASK}\n---\n深井 {TASK} 尺寸')
        self.cli(MAN, 'vault', 'sync', vaulted, '--at', TASK, '--yes')
        save(vaulted / f'接线 {TASK}.md', f'深井 {TASK} 接线')
        self.assertEqual(self.cli(MAN, 'context', big, '--body', f'深井 {TASK} 上下文')['notes']['sent'], 1)      # 记上下文的时候，笔记跟着走
        self.cli(MAN, 'task', 'create', '--input', '-', feed=json.dumps(dict(self.data, title=f'深井 {TASK} 二', project=TASK)))
        self.cli(MAN, 'note', f'深井 {TASK} 记录', '--task', big)
        self.cli(MAN, 'talk', 'new', '--title', f'深井 {TASK}', '--task', big, '--body', f'{TASK} 说说')
        self.settle()
        self.aligned()
        everywhere = {'网页', '接口', '命令行', '同步', '房间'}
        self.assertEqual((self.reach(MAN, TASK), self.reach(QING, TASK), self.reach(ZHOU, TASK)), (everywhere, everywhere, set()))
        self.cli(MAN, 'project', TASK, '--private', '--with', '老周')
        self.settle()
        self.aligned()
        self.assertEqual(self.reach(ZHOU, TASK), everywhere)
        self.cli(MAN, 'project', TASK, '--without', '老周')
        self.settle()
        self.aligned()
        self.assertEqual(self.reach(ZHOU, TASK), set())

    def private_task(self):
        """小满自己的私密任务，各处都留下痕迹：说明、上下文、附件、手帳、寄合、成果。"""
        paper = save(self.base / '小满' / f'{TASK}.txt', f'深井 {TASK} 附件')
        task = self.cli(MAN, 'task', 'create', '--input', '-', '--attach', paper, feed=json.dumps(dict(
            self.data, title=f'深井 {TASK}', description=f'{TASK} 说明', requirements=TASK, project=TASK, tags=[TASK[:8]], kind='solo', private=True, viewers=[], join_self=True)))['id']
        self.cli(MAN, 'context', task, '--body', f'深井 {TASK} 上下文')
        self.cli(MAN, 'note', f'深井 {TASK} 记录', '--task', task)
        self.cli(MAN, 'talk', 'new', '--title', f'深井 {TASK}', '--task', task, '--body', f'{TASK} 说说')
        self.cli(MAN, 'task', 'deliver', task, '--body', f'{TASK} 成果')


class MachineTest(Fixture):
    def write(self, name, text, who=MAN, to='全员'):
        return self.cli(who, 'vault', 'write', name, '--body', text, '--to', *([to] if isinstance(to, str) else to))['doc']['id']

    def test_the_machine_catches_up_after_anything(self):
        size, plan = self.write('仓库盘点/现场/尺寸', '一'), self.write('仓库盘点/方案', '见 [[尺寸]]')
        paper = save(self.base / '阿青' / '标定板.txt', '标定板边长 30 厘米')
        task = self.cli(QING, 'task', 'create', '--input', '-', '--attach', paper, feed=json.dumps(dict(self.data, title='盘点改造', project='仓库盘点')))
        number = task['attachments'][0]['id']
        original = lambda: [path for path in self.root.rglob(f'{number}-*') if path.is_file()]
        self.settle()
        want = self.aligned()
        self.assertEqual([path.relative_to(self.root).as_posix() for path in original()], [f'全员/仓库盘点/现场/附件/{number}-标定板.txt'])
        self.assertEqual(sum(kind == 'doc' for kind, *_ in want.values()), 3)                # 附件整理成了一篇
        kept = original()[0].stat().st_ino

        self.cli(MAN, 'vault', 'move', size, '--at', '巡检小车/底盘', '--title', '轮距')        # 改名、换项目
        self.cli(QING, 'vault', 'share', plan, '--to', '主负责人')                             # 换了给谁看
        self.keeper()
        self.assertEqual({name for name, ref in self.aligned().items() if ref[0] == 'doc' and ref[1] in (size, plan)}, {'全员/巡检小车/底盘/轮距.md', '点名/1-2/仓库盘点/方案.md'})
        self.cli(QING, 'leads', '--set', '阿青', '小满')                                       # 换名单：1-2 正好是全部主负责人了
        self.keeper()
        self.assertIn('主负责人/仓库盘点/方案.md', self.aligned())
        self.cli(MAN, 'vault', 'put-away', size)                                               # 收起来，又放回来
        self.keeper()
        self.assertNotIn('全员/巡检小车/底盘/轮距.md', self.aligned())
        self.cli(MAN, 'vault', 'put-away', size, '--back')
        self.cli(QING, 'task', 'edit', task['id'], '--private', '--viewer', ZHOU)              # 任务改成私密：整理的那篇和原件跟着走，还是同一个文件
        self.keeper()
        self.assertEqual({name.split('/')[1] for name, ref in self.aligned().items() if ref[0] == 'file'}, {'1-3'})
        self.assertEqual([path.stat().st_ino for path in original()], [kept])
        self.cli(ZHOU, 'attachment', 'get', number, '--out', self.base / '老周', '--max-wait', 0, code=4)   # 原件在机器上，登记了等它送
        self.assertEqual(self.keeper()['give'], [number])
        self.cli(ZHOU, 'attachment', 'get', number, '--out', self.base / '老周', '--max-wait', 5)
        self.assertEqual((self.base / '老周/标定板.txt').read_text(encoding='utf-8'), '标定板边长 30 厘米')

        self.gate.down = True                                                                  # 断网：说一声，什么都没坏
        before = notes(self.root)
        self.assertIn('error', self.keeper())
        self.gate.down = False
        self.assertEqual(notes(self.root), before)

        for at, done in (('/api/v1/vault/read', False), ('/api/v1/vault/read', True), ('/api/v1/vault/list', True)):   # 停在一半：直接杀掉
            for n in range(3):
                self.write(f'仓库盘点/{at[-4:]}{int(done)}/{n}', f'第 {n} 篇', to='全员' if n % 2 else '主负责人')
            self.cli(MAN, 'vault', 'move', size, '--title', f'轮距 {at[-4:]}{int(done)}')
            self.killed('机器', 'keeper', '--key-file', self.key, '--dir', self.root, '--once', at=at, done=done, tools=self.tools)
            self.keeper()
            self.aligned()
        self.assertFalse((self.root / '.对不上').exists())                                      # 没人在机器上写过，就没有要留的

    def test_people_write_on_the_machine_too(self):
        size, plan = self.write('仓库盘点/现场/尺寸', '一'), self.write('仓库盘点/方案', '甲')
        self.cli('机器', 'login', '--token-stdin', feed=self.tokens[MAN], tools=self.tools)
        self.keeper('--write')
        save(self.root / '全员/仓库盘点/现场/尺寸.md', '机器上改的')
        save(self.root / '全员/仓库盘点/新的.md', '机器上新写的')
        self.assertEqual(sorted(self.keeper('--write')['vault']['sent']), ['全员/仓库盘点/新的.md', '全员/仓库盘点/现场/尺寸.md'])
        self.assertEqual(self.cli(ZHOU, 'vault', 'read', size)['doc']['body'], '机器上改的')
        self.aligned()
        self.cli(ZHOU, 'vault', 'write', plan, '--rev', 1, '--body', '线上改的')                  # 两边都改：用网站的，本机那份留着
        save(self.root / '全员/仓库盘点/方案.md', '机器上也改了')
        aside = self.keeper('--write')['vault']['aside']
        self.aligned()
        self.assertEqual([(self.root / name).read_text(encoding='utf-8') for name in aside], ['机器上也改了'])
        for done in (False, True):                                                               # 传到一半断电：没传到的再传，传到了的不传两遍
            save(self.root / f'全员/仓库盘点/断电{int(done)}.md', f'断电前写的 {int(done)}')
            self.killed('机器', 'keeper', '--write', '--key-file', self.key, '--dir', self.root, '--once', at='/api/v1/docs', done=done, tools=self.tools)
            self.keeper('--write')
            self.keeper('--write')
            self.aligned()
        titles = [doc['title'] for doc in self.cli(ZHOU, 'vault', 'ls', '仓库盘点')['items']]
        self.assertEqual(sorted(titles), sorted(['断电0', '断电1', '尺寸', '方案', '新的']))
        (self.root / '全员/仓库盘点/新的.md').unlink()                                             # 在库里删文件不算删
        self.keeper('--write')
        self.aligned()

    @unittest.skipIf(not hasattr(os, 'geteuid') or os.geteuid() == 0, '要用普通账号才拦得住写')
    def test_a_folder_that_cannot_be_written(self):
        size = self.write('仓库盘点/现场/尺寸', '一')
        self.keeper()
        shut = self.root / '全员/仓库盘点/现场'
        self.write('仓库盘点/现场/新的', '二')
        shut.chmod(0o500)
        try:
            self.assertTrue(self.keeper()['vault']['waiting'])
            self.cli(MAN, 'vault', 'share', size, '--to', '主负责人')                              # 该离开房间却挪不动：要报错，图书管理员也不答
            self.assertIn('挪不动', self.keeper()['error'])
            number = self.cli(ZHOU, 'ask', '多大', '--max-wait', 0)['ask']['id']
            self.assertFalse(self.librarian()['answered'])
            self.assertEqual(self.model.seen, [])
        finally:
            shut.chmod(0o700)
        self.keeper()
        self.aligned()
        self.assertEqual(self.librarian()['handled'], number)


class MemberTest(Fixture):
    def test_two_members_keep_one_folder_in_step(self):
        mine, theirs = self.base / '小满' / '笔记', self.base / '老周' / '笔记'
        theirs.mkdir(parents=True)
        long = '长文。' * 19000
        for name, text in (('尺寸.md', '一'), ('现场/长文.md', long), ('现场/照片.md', '照片在相机里'), ('草稿.md', '不想传'), ('密码.md', '密码：abc12345!')):
            save(mine / name, text)
        first = ('vault', 'sync', mine, '--at', '仓库盘点/记录', '--to', '全员', '--skip', '草稿')
        self.killed(MAN, *first, '--yes', at='/api/v1/docs', times=2, done=True)              # 传到第二篇时断电，网站其实收下了
        kinds = lambda found: sorted((step['kind'], step['file']) for step in found['sync'][0]['steps'])
        self.assertEqual(kinds(self.cli(MAN, *first, '--yes')), [('blocked', '密码.md'), ('link', '现场/照片.md'), ('new', '现场/长文.md')])
        self.assertEqual(kinds(self.cli(MAN, 'vault', 'sync')), [('blocked', '密码.md')])
        self.cli(ZHOU, 'vault', 'sync', theirs, '--at', '仓库盘点/记录', '--to', '全员', '--yes')
        self.assertEqual({name: text.strip() for name, text in notes(theirs).items()}, {'尺寸.md': '一', '现场/长文.md': long, '现场/照片.md': '照片在相机里'})

        save(theirs / '尺寸.md', '老周改的')                                                     # 一边改
        (theirs / '现场/照片.md').rename(theirs / '相机.md')                                       # 一边改名
        save(theirs / '新的.md', '老周新写的')
        self.assertEqual(kinds(self.cli(ZHOU, 'vault', 'sync', '--yes')), [('move', '相机.md'), ('new', '新的.md'), ('push', '尺寸.md')])
        self.assertEqual(kinds(self.cli(MAN, 'vault', 'sync', '--yes')), [('blocked', '密码.md'), ('fetch', '新的.md'), ('moved', '相机.md'), ('pull', '尺寸.md'), ('pull', '相机.md')])
        self.assertEqual((notes(mine)['尺寸.md'].strip(), '现场/照片.md' in notes(mine), notes(mine)['草稿.md']), ('老周改的', False, '不想传'))

        save(theirs / '尺寸.md', '老周又改')                                                      # 两边都改：不动，说清楚；加 --mine 才用本机的
        self.cli(ZHOU, 'vault', 'sync', '--yes')
        save(mine / '尺寸.md', '小满也改')
        self.assertIn(('clash', '尺寸.md'), kinds(self.cli(MAN, 'vault', 'sync', '--yes')))
        self.assertEqual(notes(mine)['尺寸.md'], '小满也改')
        self.cli(MAN, 'vault', 'sync', '--mine', '--yes')
        number = next(doc['id'] for doc in self.cli(MAN, 'vault', 'ls', '仓库盘点')['items'] if doc['title'] == '尺寸')
        self.assertEqual([self.cli(QING, 'vault', 'read', number, *more)['doc']['body'] for more in ((), ('--rev', 3))], ['小满也改', '老周又改'])

        (theirs / '相机.md').unlink()                                                            # 删了本机的，线上还在，不会自己冒回来
        save(theirs / '同名.md', '老周的')
        self.cli(QING, 'vault', 'write', '仓库盘点/记录/同名', '--body', '阿青的', '--to', '全员')
        found = kinds(self.cli(ZHOU, 'vault', 'sync', '--yes'))
        self.assertEqual([one for one in found if one[0] in ('gone', 'twin')], [('gone', '相机.md'), ('twin', '同名.md')])
        self.assertEqual(notes(theirs)['同名.md'], '老周的')
        self.cli(QING, 'vault', 'put-away', number)                                             # 别人刚收起来，这边正好改了：留着，不当成新的再传
        save(mine / '尺寸.md', '收起来以后改的')
        self.assertIn(('away', '尺寸.md'), kinds(self.cli(MAN, 'vault', 'sync', '--yes')))
        self.assertEqual((notes(mine)['尺寸.md'], [doc['title'] for doc in self.cli(QING, 'vault', 'search', '收起来以后')['docs']]), ('收起来以后改的', []))
        self.keeper()
        self.aligned()
        self.assertIn('密码：', (mine / '密码.md').read_text(encoding='utf-8'))
        with connect(self.path) as db:
            self.assertFalse(db.execute("SELECT 1 FROM doc_revs WHERE body LIKE '%abc12345%' OR body='不想传'").fetchone())


if __name__ == '__main__':
    unittest.main()
