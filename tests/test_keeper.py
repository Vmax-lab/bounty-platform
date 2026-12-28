"""附件在机器这一侧：取来、送回、删除、抽文字、整理，以及命令行上传下载。网站用一个按接口约定写的假的。
对库、挪到位在 test_sync.py。"""
import contextlib
import http.server
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.parse
import zipfile
from pathlib import Path
from unittest.mock import patch

from werkzeug.serving import make_server

import mission_cli
import mission_keeper
import mission_librarian
import mission_vault
from bounty import library
from bounty.db import connect
from tests import test_api_cli

CHUNK = mission_keeper.CHUNK
ROOT = Path(mission_cli.__file__).parent
TOKEN = dict(value='t')
GOOD = dict(title='托盘尺寸', folder='现场/测量', summary='量了托盘。', points=['长 42 厘米'])


class Quiet(http.server.BaseHTTPRequestHandler):
    def reply(self, status, body, **headers):
        self.send_response(status)
        for name, value in headers.items():
            self.send_header(name.replace('_', '-'), value)
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_):
        pass


class Site:
    """假的网站，只有附件要用的那几个接口。"""
    def __init__(self):
        self.files, self.back, self.sent, self.log, self.posted = {}, {}, {}, [], {}
        self.next = dict(fetch=[], give=[], gone=[])
        self.asks, self.filing, self.released, self.done, self.texts = [], [], [], {}, {}
        self.held, self.fail, self.drop, self.reject_done = set(), [], [], False
        self.up, self.here, self.keeper, self.mark, self.vault = {}, True, True, 'site-a', []

    def answer(self, method, path, query, body):
        """返回 (状态, 数据或字节, 头)。"""
        at = int(query.get('at', 0))
        parts = path.strip('/').split('/')
        data = json.loads(body) if body and not query else {}
        if path == '/keeper/next':
            self.room = data['room']
            return 200, dict({key: [item for item in items if (item if key == 'gone' else item['id']) not in self.sent] for key, items in self.next.items()}, site=self.mark)
        if parts[0] in ('keeper', 'attachments') and parts[-1] == 'bytes':
            number = int(parts[1])
            if method == 'GET':
                whole = self.files[number]
                return 200, whole[at:at + CHUNK], dict(X_Size=str(len(whole)))
            store = self.back if parts[0] == 'keeper' else self.up
            have = store.setdefault(number, b'')
            if at != len(have):
                return 409, dict(code='offset', message='位置对不上。', got=len(have))
            store[number] = have + body
            if self.drop:   # 收下了，但回话丢了
                self.drop.pop()
                return 503, dict(code='down', message='断了')
            return 200, dict(got=len(store[number]), done=False)
        if parts[0] == 'keeper':
            self.sent[int(parts[1])] = data.get('size', 'gone')
            return 200, {}
        if path == '/asks/next':
            return 200, dict(next=self.asks.pop(0) if self.asks else None)
        if parts[0] == 'asks':
            return 200, dict(more=True, answered=True)
        if path == '/vault/list':
            return 200, dict(site=self.mark, mark='m', entries=self.vault)
        if path == '/vault/read':
            return 200, dict(items=[dict(kind=kind, id=number, ver='1', text='托盘 42 厘米', name='量好了', project='仓库', who='阿青', at='2026-12-18') for kind, number in data['want']], more=[])
        if path == '/vault/alike':
            return 200, dict(pairs=0)
        if path == '/docs/rules':
            return 200, library.rules()
        if path == '/filing/next':
            return 200, dict(next=self.filing.pop(0) if self.filing else None)
        if parts[0] == 'filing':
            number = int(parts[1])
            if parts[2] == 'text':
                self.texts[number] = data
                if not data['text'] or number in self.held:
                    return 200, dict(messages=None, tools=None)
                return 200, dict(messages=[dict(role='system', content='规矩'), dict(role='user', content=data['text'])], tools=[dict(type='function')])
            if parts[2] == 'done':
                if self.reject_done:
                    return 400, dict(code='invalid_action', message='附件已经删了。')
                self.done[number] = data
                return 200, dict(doc_id=77)
            self.released.append(number)
            return 200, {}
        if path == '/attachments':
            number = len(self.up) + 1
            self.up[number], self.posted[number] = b'', data
            return 201, dict(id=number, got=0, chunk=CHUNK)
        if parts[0] == 'attachments' and parts[-1] == 'want':
            self.here = self.keeper
            return 200, dict(here=False, keeper=self.keeper)
        if parts[0] == 'attachments':
            return 200, dict(id=int(parts[1]), name='../原件.bin', size=len(self.files[int(parts[1])]), here=self.here)
        self.posted[path] = data
        return 201, dict(id=9)


class Handler(Quiet):
    def handle_one(self):
        site, parsed = self.server.site, urllib.parse.urlsplit(self.path)
        body = self.rfile.read(int(self.headers.get('Content-Length') or 0))
        path = parsed.path.removeprefix('/api/v1')
        site.log.append(f'{self.command} {path}' + (f'?{parsed.query}' if parsed.query else ''))
        if site.fail and site.fail[0] in site.log[-1]:
            site.fail.pop(0)
            return self.reply(503, b'{}')
        status, data, *more = site.answer(self.command, path, dict(urllib.parse.parse_qsl(parsed.query)), body)
        if isinstance(data, bytes):
            return self.reply(status, data, **more[0])
        self.reply(status, json.dumps(dict(ok=status < 400, **{'data' if status < 400 else 'error': data})).encode())

    do_GET = do_POST = do_DELETE = handle_one


class Model(Quiet):
    """假模型：照 replies 一句句回；broken 就是坏了。"""
    def do_POST(self):
        sent = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        self.server.seen.append(sent)
        if self.path.endswith('/embeddings'):
            return self.reply(200, json.dumps(dict(data=[dict(index=n, embedding=[n % 7 - 3 for n in range(1024)]) for n, _ in enumerate(sent['input'])])).encode())
        if not self.server.replies:
            return self.reply(500, b'')
        message = self.server.replies.pop(0)
        self.reply(200, json.dumps(dict(choices=[dict(message=message, finish_reason='stop')])).encode())


def use(args, name='file_document'):
    return dict(content=None, tool_calls=[dict(id='c', type='function', function=dict(name=name, arguments=args if isinstance(args, str) else json.dumps(args)))])


def packed(**files):
    out = io.BytesIO()
    with zipfile.ZipFile(out, 'w', zipfile.ZIP_DEFLATED) as bundle:
        for name, text in files.items():
            bundle.writestr(name, text)
    return out.getvalue()


class Fixture(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.temp = Path(temp.name).resolve()
        self.dir, self.key = self.temp / 'files', self.temp / 'key'
        self.key.write_text('librarian.test\n')
        self.store = mission_keeper.Store(self.dir).open()
        self.site = Site()
        self.url = self.serve(Handler, site=self.site)
        self.llm = self.serve(Model, seen=[], replies=[]) + '/v1'
        for mock in (patch('mission_keeper.time.sleep'), patch.object(mission_keeper, 'SPARE', 0)):
            mock.start()
            self.addCleanup(mock.stop)

    def serve(self, handler, **more):
        server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), handler)
        vars(server).update(more)
        threading.Thread(target=server.serve_forever, kwargs=dict(poll_interval=.01), daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.last = server
        return f'http://127.0.0.1:{server.server_port}'

    @property
    def model(self):
        return self.last

    def cli(self, *args):
        out, self.err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(self.err), patch.dict(os.environ, MISSION_TOKEN=TOKEN['value']):
            code = mission_cli.main(['--server', self.url, '--config', str(self.temp / 'c.json'), '--json', *map(str, args)])
        result = json.loads(out.getvalue())
        return code, result.get('data', result.get('error'))

    def keep(self):
        code, data = self.cli('keeper', '--dir', self.dir, '--key-file', self.key, '--once')
        self.assertEqual(code, 0)
        return data

    def librarian(self, *more):
        code, data = self.cli('librarian', '--key-file', self.key, '--llm', self.llm, '--model', 'qwen', '--files', self.dir, '--once', *more)
        self.assertEqual(code, 0, data)
        return data

    def offer(self, number, content, name='笔记.txt', **more):
        self.site.files[number] = content
        self.site.next['fetch'].append(dict(dict(id=number, name=name, size=len(content), project='仓库', task_id=1), **more))

    def put(self, number, content, name='笔记.txt', project='仓库'):
        path = self.store.waiting / f'{number}-{name}'
        path.write_bytes(content if isinstance(content, bytes) else content.encode())
        self.site.filing.append(dict(id=number, name=name, project=project))
        return path

    def everything(self):
        return sorted(path.relative_to(self.dir).as_posix() for path in self.dir.rglob('*') if path.is_file() and path.name not in ('.网站', '.同步', '.状态.json'))


class KeeperTest(Fixture):
    def test_it_continues_where_it_stopped(self):
        content = os.urandom(CHUNK * 3 + 5)
        self.offer(7, content)
        self.store.part(7).write_bytes(content[:CHUNK + 10])
        self.site.fail = [f'at={CHUNK * 2 + 10}'] * 9   # 取到一半断网
        self.assertEqual(self.keep()['failed'], [7])
        self.assertEqual((self.site.sent, self.store.part(7).stat().st_size), ({}, CHUNK * 2 + 10))
        self.assertIsNone(self.store.find(7))
        self.site.fail, self.site.log = [], []
        self.assertEqual(self.keep()['fetch'], [7])
        self.assertEqual([line for line in self.site.log if 'bytes' in line], [f'GET /keeper/7/bytes?at={CHUNK * 2 + 10}'])
        self.assertEqual((self.store.find(7).read_bytes(), self.site.sent), (content, {7: len(content)}))
        self.site.sent, self.site.log = {}, []   # 收齐了但没说上话：不重取，只再说一次
        self.keep()
        self.assertEqual((self.site.sent, [line for line in self.site.log if 'bytes' in line]), ({7: len(content)}, []))

    def test_a_wrong_size_is_never_taken_as_complete(self):
        for number, size in ((1, 50), (2, 200)):
            self.offer(number, b'x' * 100, size=size)
        self.offer(3, b'')
        self.site.next['fetch'][-1]['size'] = 9
        self.offer(4, b'good')
        result = self.keep()
        self.assertEqual((result['failed'], result['fetch']), ([1, 2, 3], [4]))
        self.assertEqual((self.site.sent, self.everything()), ({4: 4}, ['暂存/4-笔记.txt']))

    def test_names_cannot_leave_the_folder(self):
        names = ['../../外面.txt', '/etc/passwd', '..\\..\\win.txt', '..', 'a\x00b\n\u202ec.md', '.env', '长' * 120 + '.docx', '', 'x.part']
        for number, name in enumerate(names, 1):
            self.offer(number, b'data', name)
        self.assertEqual(self.keep()['failed'], [])
        self.assertEqual({path.stat().st_mode & 0o777 for path in self.store.waiting.iterdir()}, {0o600})
        kept = {int(path.name.split('-')[0]): path.name for path in self.store.waiting.iterdir()}
        self.assertEqual([path.name for path in self.temp.iterdir() if path.name not in ('files', 'key')], [])
        self.assertEqual([kept[n] for n in (1, 2, 3, 4, 5, 6, 8, 9)], ['1-外面.txt', '2-passwd', '3-win.txt', '4-未命名', '5-abc.md', '6-env', '8-未命名', '9-x.part'])
        self.assertTrue(kept[7].endswith('长.docx') and len(kept[7].encode()) < 200)

    def test_a_full_disk_takes_nothing(self):
        self.offer(1, b'data')
        with patch.object(mission_keeper, 'SPARE', 1 << 62):
            self.assertEqual(self.keep()['failed'], [1])
        self.assertEqual((self.site.room, self.site.sent, self.everything()), (0, {}, []))
        self.assertFalse([line for line in self.site.log if 'bytes' in line])

    def test_it_gives_back_and_forgets(self):
        content = os.urandom(CHUNK * 2 + 9)
        self.put(12, content, 'a.bin')
        self.put(112, b'other', 'b.bin')
        self.site.back[12] = content[:CHUNK]
        self.site.next['give'] = [dict(id=5, size=3, got=0), dict(id=12, size=len(content), got=0)]   # got 过时了，网站会说它有多少
        self.site.drop = [1]
        result = self.keep()
        self.assertEqual((result['give'], result['failed'], self.site.back[12] == content), ([12], [5], True))
        self.assertEqual(self.site.sent, {})                                 # 5 号没找到：只在这里说，不告诉网站丢了
        self.assertIn('--dir', self.err.getvalue())
        self.site.next = dict(give=[], fetch=[], gone=[12, 999])
        self.assertEqual(self.keep()['gone'], [12, 999])
        self.assertEqual((self.everything(), self.site.sent), (['暂存/112-b.bin'], {12: 'gone', 999: 'gone'}))

    def test_a_reused_number_never_costs_the_older_file(self):
        """网站的库退回过，编号会重来：名字或大小对不上的挪到一边，不当成这一份，也不删。"""
        old = self.dir / '归档' / '仓库'
        old.mkdir(parents=True)
        for number, before, after in ((1, b'old', b'new'), (2, b'old', b'longer')):
            (old / f'{number}-甲.bin').write_bytes(before)
            self.offer(number, after, '乙.bin')
        self.put(3, b'cut', '笔记.txt')                                      # 名字一样、大小不对
        self.offer(3, b'whole', '笔记.txt')
        self.assertEqual(self.keep()['fetch'], [1, 2, 3])
        self.assertEqual([self.store.find(number).read_bytes() for number in (1, 2, 3)], [b'new', b'longer', b'whole'])
        aside = lambda: sorted(path.read_bytes() for path in (self.dir / '.对不上').rglob('*') if path.is_file())
        self.assertEqual(aside(), [b'cut', b'old', b'old'])
        self.site.sent = {}
        self.offer(3, b'again!', '笔记.txt')                                 # 又撞了名字，也不盖掉
        self.site.next['fetch'] = self.site.next['fetch'][-1:]
        self.keep()
        self.assertEqual(aside(), [b'cut', b'old', b'old', b'whole'])

    def test_a_folder_belongs_to_one_site(self):
        self.offer(1, b'data')
        self.keep()
        self.site.mark, self.site.sent, self.site.next = 'site-b', {}, dict(fetch=[], give=[], gone=[1])
        code, error = self.cli('keeper', '--dir', self.dir, '--key-file', self.key, '--once')
        self.assertEqual((code, self.site.sent, self.everything()), (2, {}, ['暂存/1-笔记.txt']))
        self.assertIn('.网站', error['message'])
        (self.dir / '.网站').unlink()                                        # 看过了，确定要接着用
        self.assertEqual(self.keep()['gone'], [1])

    def test_two_keepers_do_not_share_a_folder(self):
        with self.store.hold():
            code, error = self.cli('keeper', '--dir', self.dir, '--key-file', self.key, '--once')
        self.assertEqual((code, '已经有一个' in error['message'], self.site.log), (2, True, []))
        self.keep()

    def test_a_site_that_is_down_is_not_the_end(self):
        self.site.fail = ['/keeper/next']
        self.assertIn('error', self.keep())


class TextTest(Fixture):
    W = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
    A = 'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"'

    def read(self, name, content):
        path = self.temp / name
        path.write_bytes(content if isinstance(content, bytes) else content.encode())
        return mission_librarian.extract(path)

    def word(self, inside, head=''):
        return packed(**{'word/document.xml': f'{head}<w:document {self.W}><w:body>{inside}</w:body></w:document>'})

    def book(self, shared, cells):
        return packed(**{
            'xl/workbook.xml': '<workbook xmlns:r="urn:r"><sheets><sheet name="尺寸表" sheetId="1" r:id="rId3"/></sheets></workbook>',
            'xl/_rels/workbook.xml.rels': '<Relationships><Relationship Id="rId3" Target="worksheets/sheet1.xml"/></Relationships>',
            'xl/sharedStrings.xml': f'<sst>{shared}</sst>', 'xl/worksheets/sheet1.xml': f'<worksheet><sheetData>{cells}</sheetData></worksheet>'})

    def test_plain_text_in_either_encoding(self):
        for code in ('utf-8', 'utf-8-sig', 'gb18030', 'utf-16'):
            self.assertEqual(self.read('a.txt', '托盘长四十二厘米\r\n第二行'.encode(code)), '托盘长四十二厘米\n第二行')
        self.assertEqual(self.read('a.csv', b'\x00\x01\x02\xff'), '')
        self.assertEqual(self.read('a.PY', 'print(1)  \n\n\n\n\x07x'), 'print(1)\n\n x')
        self.assertEqual([self.read('a.png', 'text'), self.read('noext', 'text')], ['', ''])

    def test_office_files(self):
        cell = lambda text: f'<w:tc><w:p><w:r><w:t>{text}</w:t></w:r></w:p></w:tc>'
        self.assertEqual(self.read('a.docx', self.word(
            '<w:p><w:pPr><w:tabs><w:tab w:val="left"/></w:tabs></w:pPr><w:r><w:t>第一</w:t></w:r><w:r><w:tab/><w:t>段</w:t></w:r><w:r><w:instrText>PAGE</w:instrText></w:r></w:p>'
            f'<w:tbl><w:tr>{cell("长")}{cell("42")}</w:tr></w:tbl>'
            '<w:p><x:Fallback xmlns:x="urn:x"><w:r><w:t>重复</w:t></w:r></x:Fallback></w:p>')), '第一\t段\n长 \t42')
        slide = lambda text: f'<p:sld xmlns:p="urn:p" {self.A}><a:p><a:r><a:t>{text}</a:t></a:r></a:p></p:sld>'
        self.assertEqual(self.read('a.pptx', packed(**{'ppt/slides/slide10.xml': slide('最后'), 'ppt/slides/slide2.xml': slide('开头')})), '【第 1 页】\n开头\n\n【第 2 页】\n最后')
        self.assertEqual(self.read('a.xlsx', self.book(
            '<si><t>长度</t><rPh><t>zhu yin</t></rPh></si><si><r><t>分</t></r><r><t>段</t></r></si>',
            '<row><c t="s"><v>0</v></c><c><f>40+2</f><v>42</v></c></row><row><c t="s"><v>1</v></c><c t="inlineStr"><is><t>直接写</t></is></c><c t="s"><v>99</v></c></row>')),
            '【尺寸表】\n长度\t42\n分段\t直接写')

    def test_web_pages(self):
        self.assertEqual(self.read('a.html', '<title>标题</title><style>p{}</style><script>if (a<b) x("</p>")</script><!-- 不看 <p>里面 --><p class="x">甲&amp;乙</p><p>3 < 5</p>'), '标题\n\n甲&乙\n\n3 < 5')
        self.assertEqual(self.read('b.htm', '<p>国标</p>'.encode('gb18030')), '国标')
        self.assertEqual(self.read('c.html', '<a ' * 300000 + '<!-- ' * 100000), '')   # 写坏的也不会卡住

    def test_bombs_and_doctypes_are_refused(self):
        good = '<w:p><w:r><w:t>字</w:t></w:r></w:p>'
        self.assertEqual(self.read('a.docx', self.word(good)), '字')
        evil = '<!DOCTYPE x [<!ENTITY a "AAAA">]>'
        self.assertEqual(self.read('a.docx', self.word(good, evil)), '')
        wide = f'<?xml version="1.0" encoding="UTF-16"?>{evil}<w:document {self.W}>{good}</w:document>'.encode('utf-16')
        self.assertEqual(self.read('a.docx', packed(**{'word/document.xml': wide})), '')
        with patch.object(mission_librarian, 'UNPACKED', 1 << 20):
            bomb = self.word(good + ' ' * (3 << 20))
            self.assertLess(len(bomb), 20000)
            self.assertEqual(self.read('a.docx', bomb), '')
        with patch.object(mission_librarian, 'ENTRIES', 3):
            self.assertEqual(self.read('a.docx', packed(**{'word/document.xml': good, '1': '', '2': '', '3': ''})), '')
        with patch.object(mission_librarian, 'MOST', 5000):   # 一小段被引用很多次
            self.assertLessEqual(len(self.read('a.xlsx', self.book(f'<si><t>{"长" * 1000}</t></si>', '<row>' + '<c t="s"><v>0</v></c>' * 5000 + '</row>')).removesuffix(mission_librarian.SHORT).strip()), 5000)
        for broken in (b'', b'not a zip', self.word(good)[:60]):
            self.assertEqual(self.read('a.docx', broken), '')

    def test_long_ones_are_read_to_the_end_or_say_so(self):
        with patch.object(mission_librarian, 'MOST', 1000):
            text = self.read('a.txt', '开头' + '字' * 5000 + '最后一句')                      # 本来就是文字的，再长也读完
            self.assertTrue(text.endswith('最后一句') and len(text) == 5006)
            paper = self.read('a.docx', self.word('<w:p><w:r><w:t>' + '字' * 5000 + '</w:t></w:r></w:p>'))
            self.assertTrue(paper.endswith(mission_librarian.SHORT))
            self.assertNotIn(mission_librarian.SHORT, self.read('b.docx', self.word('<w:p><w:r><w:t>短</w:t></w:r></w:p>')))

    def test_pdf_needs_its_program(self):
        with patch('mission_librarian.shutil.which', return_value=None):
            self.assertEqual(self.read('a.pdf', b'%PDF-1.4'), '')
        tool = self.temp / 'pdftotext'
        tool.write_text('#!/bin/sh\nprintf "%s|" "$@"\n')
        tool.chmod(0o755)
        with patch('mission_librarian.shutil.which', return_value=str(tool)):
            self.assertEqual(self.read('a;b.pdf', b'%PDF-1.4'), f'-q|-enc|UTF-8|{self.temp}/a;b.pdf|-|')
            tool.write_text('#!/bin/sh\nexec yes\n')   # 写个没完的：读够就停
            with patch.object(mission_librarian, 'MOST', 1000):
                self.assertLessEqual(len(self.read('a.pdf', b'%PDF-1.4').removesuffix(mission_librarian.SHORT).strip()), 1000)
            tool.write_text('#!/bin/sh\nexec sleep 30\n')   # 不出声的：到时停掉
            page = mission_librarian.Page()
            mission_librarian.pdf(self.temp / 'a.pdf', page, seconds=.2)
            self.assertEqual(''.join(page.parts), '')

    def test_long_text_is_cut_and_says_so(self):
        self.assertEqual(mission_librarian.excerpt('短' * 18000), '短' * 18000)
        steps = [f'step {n} loss {2 - n / 2000:.3f}' for n in range(3000)]
        log = '\n'.join(['实验 41', *steps[:1400], '验证集 81.2%', *steps[1400:], '跑完了'])
        short = mission_librarian.excerpt(log)
        self.assertGreater(len(log), 18000)
        self.assertLess(len(short), 400)   # 只有数字不同的行收起来，夹在中间的那句还在
        for line in ('实验 41', steps[0], '验证集 81.2%', steps[-1], '跑完了', '省略 1397 行'):
            self.assertIn(line, short)
        for size in (18001, 400000):
            text = ''.join(chr(0x4e00 + n % 20000) for n in range(size))
            short = mission_librarian.excerpt(text)
            self.assertLessEqual(len(short), 18000)
            self.assertTrue(short.startswith(text[:12000]) and short.endswith(text[-1800:]))
            left = sum(int(part.split(' 字）')[0]) for part in short.split('（这里省略 ')[1:])
            self.assertEqual(left + 12000 + 1800 * 3, size)


class FilingTest(Fixture):
    def test_a_file_is_filed(self):
        self.put(3, '托盘长 42 厘米', '量.txt')
        self.model.replies = [use(dict(GOOD, points=GOOD['points'] * 9, folder='/现场/测量/'))]
        self.assertEqual(self.librarian()['filed'], 3)
        self.assertEqual(self.site.texts[3], dict(text='托盘长 42 厘米', total=9))
        self.assertEqual(self.site.done[3], dict(GOOD, points=GOOD['points'] * 6))
        self.assertEqual(self.everything(), ['暂存/3-量.txt'])               # 放哪由网站的清单说，对库时再挪

    def test_nothing_readable_or_held_skips_the_model(self):
        self.put(3, b'\x89PNG\x00', '图.png', project='')
        self.put(4, '留着', '密.txt')
        self.site.held = {4}
        self.assertEqual([self.librarian()['filed'], self.librarian()['filed']], [3, 4])
        self.assertEqual((self.site.texts[3], self.model.seen, self.site.released), (dict(text='', total=0), [], []))

    def test_a_broken_model_puts_it_back(self):
        self.put(3, '字')
        self.assertIsNone(self.librarian()['filed'])
        self.assertEqual((self.site.released, self.site.done, self.everything()), ([3], {}, ['暂存/3-笔记.txt']))

    def test_files_wait_while_the_model_is_away(self):
        """模型停着、正在加载时不取，免得白白用掉次数。"""
        self.put(3, '字')
        away = ('librarian', '--key-file', self.key, '--model', 'qwen', '--files', self.dir, '--once', '--llm')
        for _ in range(2):
            self.assertIsNone(self.cli(*away, 'http://127.0.0.1:9/v1')[1]['filed'])
        loading = self.model.RequestHandlerClass
        with patch.object(loading, 'do_GET', lambda handler: handler.reply(503, b''), create=True):
            self.assertIsNone(self.librarian()['filed'])
        self.assertEqual((self.site.released, 'POST /filing/next' in self.site.log), ([], False))
        self.assertIn('模型', self.err.getvalue())
        self.model.replies = [use(GOOD)]
        self.assertEqual(self.librarian()['filed'], 3)

    def test_a_secret_cut_in_half_does_not_slip_through(self):
        """长的只交开头、中间、结尾：密码正好在截断的地方，留下的半截认不出来。先去掉再截。"""
        secret = 'password: Zq9xKf7LmT2wRb5Yc8Nd'
        for shift in range(0, 34, 3):
            text = '甲' * (mission_librarian.HEAD - shift) + '\n' + secret + '\n' + ''.join(f'第 {n} 行，{n * 37}\n' for n in range(3000))
            self.put(40 + shift, text)
            self.site.filing[-1].update(own=True, rules=library.rules())
            self.model.replies = [use(GOOD)]
            self.librarian()
            self.assertEqual([secret[n:n + 5] for n in range(10, len(secret) - 5) if secret[n:n + 5] in self.site.texts[40 + shift]['text']], [], shift)

    def test_the_log_says_what_happened_to_the_file(self):
        self.put(5, '')
        self.librarian()
        self.assertNotIn('不用整理', self.err.getvalue())
        self.assertIn('原件收好了', self.err.getvalue())

    def test_strange_replies_do_not_stop_the_librarian(self):
        half = chr(0xd83d)
        with self.subTest('半个字去掉'):
            self.put(1, '字')
            self.model.replies = [use(dict(GOOD, title='托盘' + half, folder=half + '现场', points=['长' + half]))]
            self.assertEqual(self.librarian()['filed'], 1)
            self.assertEqual(self.site.done[1], dict(GOOD, title='托盘', folder='现场', points=['长']))
        deep = '{"title":"a","summary":"b","points":' + '[' * 100000 + ']' * 100000 + '}'
        for number, bad in enumerate((use(deep), dict(content=['一段']), use('{"title": "' + half), dict(content='好' + half)), 2):
            with self.subTest(number=number):
                self.put(number, '字')
                self.model.replies = [bad, bad]
                self.assertIsNone(self.librarian()['filed'])
                self.assertEqual(self.site.released[-1], number)
        with self.subTest('别的意外也只算这一份没成'), patch('mission_librarian.decide', side_effect=RuntimeError):
            self.put(9, '字')
            self.assertIsNone(self.librarian()['filed'])
            self.assertEqual(self.site.released[-1], 9)

    def test_a_careless_model_gets_one_more_try(self):
        for number, bad in enumerate((dict(content='我整理好了'), use(GOOD, 'other'), use('{"title": "没写完'), use('[]'), use(dict(GOOD, title='')),
                                      use(dict(GOOD, title='长' * 121)), use(dict(GOOD, points='一条')), use(dict(GOOD, summary=None)), use(dict(GOOD, folder=3))), 1):
            with self.subTest(bad=bad):
                self.put(number, '字')
                self.model.seen.clear()
                self.model.replies = [bad, use(GOOD)]
                self.assertEqual(self.librarian()['filed'], number)
                self.assertIn('没有存上', self.model.seen[1]['messages'][-1]['content'])
                self.put(number + 50, '字')
                self.model.replies = [bad, bad]
                self.assertIsNone(self.librarian()['filed'])
                self.assertEqual((self.site.released[-1], number + 50 in self.site.done), (number + 50, False))

    def test_questions_come_first_then_files_then_meaning(self):
        self.put(3, '字')
        self.site.asks = [dict(id=1, turn=1, question='多大', project='', rooms=['全员'], before=[], today='2026-12-18')]
        self.site.vault = [['note', 1, '全员', '手帳/2026-12/阿青 12-18 1.md', '1']]
        self.model.replies = [dict(content='42 厘米'), use(GOOD)]
        more = ('--embed', self.llm, '--embed-model', 'e')
        first, second, third = self.librarian(*more), self.librarian(*more), self.librarian(*more)
        self.assertEqual([(one['handled'], one['filed']) for one in (first, second, third)], [(1, None), (None, 3), (None, None)])
        work = [line for line in self.site.log if line.endswith(('/answer', '/done', '/alike'))]
        self.assertEqual(work, ['POST /asks/1/answer', 'POST /filing/3/done', 'POST /vault/alike'])

    def test_refused_or_missing_files_go_back(self):
        self.put(3, '字')
        self.site.reject_done, self.model.replies = True, [use(GOOD)]
        self.assertIsNone(self.librarian()['filed'])
        self.assertEqual((self.site.released, self.everything()), ([3], ['暂存/3-笔记.txt']))
        self.site.filing = [dict(id=8, name='没有.txt', project='仓库')]
        self.assertIsNone(self.librarian()['filed'])
        self.assertEqual(self.site.released, [3, 8])
        self.assertEqual(self.cli('librarian', '--key-file', self.key, '--llm', self.llm, '--model', 'q', '--once')[0], 2)   # 要写库在哪


class MemberTest(Fixture):
    def file(self, name, content):
        path = self.temp / name
        path.write_bytes(content if isinstance(content, bytes) else content.encode())
        return path

    def test_secrets_are_stopped_before_anything_is_sent(self):
        good = self.file('好.md', '托盘')
        for name, text in (('a.txt', '\n\n说明\npassword: abc123!x'), ('.env', 'A=1\nB=2\n\nAPI_KEY=abcd1234efgh'), ('gbk.csv', '\n甲\n\n密码：abc123!x'.encode('gb18030')), ('长.log', '行\n' * 3 + 'token=abc123456' + '\n' + '字' * 30000)):
            code, error = self.cli('attach', 5, good, self.file(name, text))
            self.assertEqual(code, 2)
            self.assertIn('第 4 行', error['message'])
            self.assertNotIn('abc', error['message'])
        for bad in (self.file('空.txt', ''), self.temp / '没有.txt', self.temp, self.file('大.bin', b'\0' * (20 * 1024 * 1024 + 1))):
            self.assertEqual(self.cli('attach', 5, good, bad)[0], 2)
        self.assertEqual(self.cli('attach', 5, *[good] * 21)[0], 2)
        self.assertEqual(set(self.site.log), {'GET /docs/rules'})

    def test_create_split_and_attach_carry_files(self):
        big, note = self.file('数据.bin', b'\0' + os.urandom(CHUNK * 2)), self.file('说明.md', '字' * 30000)
        self.site.drop = [1]   # 第一块收下了，回话丢了
        must = ('--title', '盘点', '--tag', '代码')
        self.assertEqual(self.cli('task', 'create', *must, '--requirements', 'x', '--deadline', 'd', '--private', '--attach', big, '--attach', note)[0], 0)
        self.assertEqual((self.site.up, self.site.posted['/tasks']['attachments']), ({1: big.read_bytes(), 2: note.read_bytes()}, [1, 2]))
        self.assertEqual(self.site.posted[1], dict(name='数据.bin', size=CHUNK * 2 + 1))
        self.assertEqual(self.cli('task', 'split', 4, *must, '--kind', 'light-normal', '--attach', note)[0], 0)
        self.assertEqual(self.site.posted['/tasks/4/pieces']['attachments'], [3])
        self.assertEqual(self.cli('attach', 4, note)[0], 0)
        self.assertEqual(self.site.posted['/tasks/4/attachments'], dict(ids=[4]))
        self.cli('task', 'create', *must, '--requirements', 'x', '--deadline', 'd')
        self.assertNotIn('attachments', self.site.posted['/tasks'])

    def test_download_waits_for_the_machine(self):
        content = self.site.files[6] = os.urandom(CHUNK + 3)
        self.site.here = False
        out = self.temp / 'out'
        out.mkdir()
        with patch('mission_cli.time.sleep') as sleep:
            code, data = self.cli('attachment', 'get', 6, '--out', out)
        sleep.assert_called_once()
        self.assertEqual((code, data['downloaded'], (out / '原件.bin').read_bytes() == content), (0, str(out / '原件.bin'), True))
        self.assertEqual(self.cli('attachment', 'get', 6, '--out', out)[0], 2)   # 不覆盖
        self.site.here = self.site.keeper = False
        code, error = self.cli('attachment', 'get', 6, '--out', out / 'b')
        self.assertEqual((code, '机器现在不在' in error['message'], len(list(out.iterdir()))), (4, True, 1))
        self.assertEqual(self.cli('attachment', 'remove', 6)[0], 0)
        self.assertEqual(self.site.log[-1], 'DELETE /attachments/6')

    def test_copied_files_run_without_installing(self):
        copy = self.temp / 'copied'
        copy.mkdir()
        for name in ('mission_cli.py', 'mission_find.py', 'mission_job.py', 'mission_keeper.py', 'mission_librarian.py', 'mission_priority.py', 'mission_recap.py', 'mission_tidy.py', 'mission_vault.py'):
            shutil.copy(ROOT / name, copy)
        self.offer(3, '托盘'.encode())
        self.site.filing = [dict(id=3, name='笔记.txt', project='仓库')]
        self.model.replies = [use(GOOD)]
        run = lambda *args: subprocess.run([sys.executable, '-S', str(copy / 'mission_cli.py'), '--server', self.url, '--config', str(self.temp / 'c'), '--json', *map(str, args), '--key-file', str(self.key), '--once'],
                                           cwd=self.temp, env=dict(PATH='/usr/bin:/bin', PYTHONDONTWRITEBYTECODE='1', PYTHONIOENCODING='utf-8'), capture_output=True, text=True, timeout=30)
        with patch.object(mission_keeper, 'SPARE', 0):
            first = run('keeper', '--dir', self.dir)
        if json.loads(first.stdout)['data']['failed']:   # 这台机器磁盘剩不到 5 GB
            self.skipTest('磁盘剩得太少')
        self.assertEqual((first.returncode, json.loads(first.stdout)['data']['fetch']), (0, [3]), first.stderr)
        second = run('librarian', '--llm', self.llm, '--model', 'qwen', '--files', self.dir)
        self.assertEqual((second.returncode, json.loads(second.stdout)['data']['filed']), (0, 3), second.stderr)


class RealSiteTest(test_api_cli.Fixture):
    """和真的网站走一遍：带附件发布、取走、整理、送回、删除；私密的不离开网站。"""
    serve, cli, model = Fixture.serve, Fixture.cli, Fixture.model

    def setUp(self):
        super().setUp()
        self.temp_dir, self.temp = self.temp, Path(self.temp.name).resolve()
        server = make_server('127.0.0.1', 0, self.app, threaded=True)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.url, self.dir, self.key = f'http://127.0.0.1:{server.server_port}', self.temp / 'files', self.temp / 'key'
        self.llm = self.serve(Model, seen=[], replies=[]) + '/v1'
        self.store = mission_keeper.Store(self.dir)
        mock = patch.object(mission_keeper, 'SPARE', 0)
        mock.start()
        self.addCleanup(mock.stop)
        with connect(self.path, write=True) as db:
            db.execute('INSERT INTO leads (user_id) VALUES (1)')
        self.member('librarian-key', '--out', self.key)

    def tearDown(self):
        self.temp_dir.cleanup()

    def member(self, *args, uid=1, code=0):
        with patch.dict(TOKEN, value=self.tokens[uid]):
            got, data = self.cli(*args)
        self.assertEqual(got, code, data)
        return data

    def keep(self):
        return self.member('keeper', '--dir', self.dir, '--key-file', self.key, '--once')

    def test_round_trip(self):
        must = ('--requirements', 'x', '--tag', '代码', '--project', '仓库', '--deadline', self.data['deadline'])
        note, blob = self.temp / '量托盘.md', self.temp / '数据.bin'
        note.write_text('托盘长 42 厘米', encoding='utf-8')
        blob.write_bytes(b'\0' + os.urandom(CHUNK * 2 + 7))
        task = self.member('task', 'create', '--title', '盘点', *must, '--attach', note, '--attach', blob)
        first, second = [item['id'] for item in task['attachments']]
        secret = self.member('task', 'create', '--title', '秘密', *must, '--private', '--attach', note)
        hidden = secret['attachments'][0]['id']
        self.assertEqual(self.keep()['fetch'], [first, second])
        self.assertEqual(self.store.find(second).read_bytes(), blob.read_bytes())
        self.assertIsNone(self.store.find(hidden))

        self.model.replies = [use(GOOD)]
        machine = ('librarian', '--key-file', self.key, '--llm', self.llm, '--model', 'qwen', '--files', self.dir, '--once')
        self.assertEqual([self.member(*machine)['filed'] for _ in range(3)], [first, second, None])
        self.assertIn('量托盘.md', self.model.seen[0]['messages'][-1]['content'])
        self.keep()
        self.assertEqual(self.store.find(first).relative_to(self.store.root).as_posix(), f'全员/仓库/现场/测量/附件/{first}-量托盘.md')
        shown = self.member('task', 'show', task['id'])['attachments']
        self.assertEqual([item['state'] for item in shown], ['done', 'no_text'])
        doc = self.member('doc', 'show', shown[0]['doc_id'])['doc']
        self.assertEqual((doc['title'], doc['folder']), ('托盘尺寸', '现场/测量'))
        self.assertIn('托盘长 42 厘米', doc['body'])

        out = self.temp / 'back.bin'
        self.member('attachment', 'get', second, '--out', out, '--max-wait', 0, code=4)
        self.assertEqual(self.keep()['give'], [second])
        self.member('attachment', 'get', second, '--out', out)
        self.assertEqual(out.read_bytes(), blob.read_bytes())
        self.member('attachment', 'get', hidden, '--out', self.temp / 'mine.md')
        self.member('attachment', 'get', hidden, '--out', self.temp / 'theirs.md', uid=3, code=4)

        self.member('attachment', 'remove', second)
        self.assertEqual(self.keep()['gone'], [])   # 先留几天
        with connect(self.path, write=True) as db:
            db.execute("UPDATE attachments SET deleted_at='2020-01-01T00:00:00+00:00' WHERE id=?", (second,))
        self.assertEqual(self.keep()['gone'], [second])
        self.assertIsNone(self.store.find(second))
        done = self.keep()
        self.assertEqual([done[kind] for kind in ('give', 'gone', 'fetch', 'failed')], [[]] * 4)


if __name__ == '__main__':
    unittest.main()
