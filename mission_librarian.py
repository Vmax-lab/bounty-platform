"""给图书管理员接上模型：在有模型的那台机器上一直跑。

取一个问题，先把本机的库和网站对一遍，再交给本机模型；模型说要查什么，就让 mission_find 的子进程在提问的人能看的那几个房间里查，
把结果给模型，直到它写出回答。用到了哪几份随时报给网站，交回答时由网站再核对一遍谁能看。机器主动去取，不开端口；也不执行模型说的任何命令。
模型接口用 OpenAI 兼容的 /chat/completions（llama.cpp、vLLM、SGLang 都有），要支持工具调用。

再给一个向量模型（/embeddings），就能按意思找：没有问题时把还没算过的段落算好，存在库里各个房间自己的「.找」里，内容相近的交给网站。

顺手整理附件：抽出文字交给网站，模型只写标题、文件夹、摘要和要点，正文用原文。
附件是别人传来的，只当数据读：压缩包限大小，XML 不收 DOCTYPE，PDF 只交给 pdftotext，读不了就当没有文字。"""
import base64
import html
import http.client
import io
import json
import math
import posixpath
import re
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from collections import Counter
from xml.parsers import expat

import mission_find
import mission_vault

GONE = '（前面查到的这一份为了省地方收起来了，还要用就再读一次。）'
LAST = '不能再查了。就用已经查到的内容回答；不够就说资料里没有写。'
AGAIN = '没有存上：{}。请重新调用一次 file_document，title、folder、summary、points 都要写。'

EXCERPT, HEAD, BIT = 18000, 12000, 1800   # 交给网站的摘录：开头一大段，再加中间两段和结尾一段
ALIKE = 20   # 样子一样的行超过这么多才收起来
MOST = 4_000_000                          # 一份附件最多抽这么多字
UNPACKED, ENTRIES = 60 * 1024 * 1024, 5000
PAIRS = 1500                              # 内容相近的，一次交给网站这么多对
PLAIN = set('txt md markdown csv tsv json jsonl ndjson yaml yml toml ini cfg conf log tex bib rst org srt vtt xml sql diff patch '
            'py pyi ipynb js mjs ts jsx tsx vue css scss c h cc cpp cxx hpp hh ino cu cs java kt go rs rb php sh bash zsh bat ps1 '
            'r m jl lua swift scala pl proto cmake gradle launch urdf xacro msg srv'.split())


class ModelError(Exception):
    pass


def model_url(raw, remote=False, path='/chat/completions'):
    parsed = urllib.parse.urlsplit(raw)
    if parsed.scheme not in ('http', 'https') or not parsed.hostname:
        raise ModelError('模型接口的地址要写成 http://127.0.0.1:8080/v1 这样。')
    if parsed.hostname not in ('127.0.0.1', 'localhost', '::1') and not remote:
        raise ModelError('模型不在本机，资料会发到别的机器上。确定要这样就加 --remote-llm。')
    return raw.rstrip('/') + path


def awake(url):
    """模型开着没有。没开、正在加载时不去取附件，免得白白用掉次数；没有这个接口的当它开着。"""
    try:
        urllib.request.urlopen(url.removesuffix('/chat/completions') + '/models', timeout=10).close()
    except urllib.error.HTTPError as error:
        error.close()
        return error.code not in (502, 503, 504)
    except (OSError, http.client.HTTPException):
        return False
    return True


def whole(text):
    """去掉半个字（拆开的代理对）：存不下，也发不出去。"""
    return text.encode('utf-8', 'ignore').decode('utf-8')


def complete(url, model, messages, tools=None, think=False, timeout=420):
    """问一次模型，返回 (文字, 要查的几样)。"""
    body = dict(model=model, messages=messages, temperature=0.2, max_tokens=8000 if think else 2000, chat_template_kwargs=dict(enable_thinking=think))
    if tools:
        body['tools'] = tools
    request = urllib.request.Request(url, data=json.dumps(body, ensure_ascii=False).encode('utf-8'), headers={'Content-Type': 'application/json'}, method='POST')
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            choice = json.loads(response.read())['choices'][0]
            message = choice['message']
            written = lambda value: whole(value if isinstance(value, str) else json.dumps(value))
            calls = [dict(id=whole(str(call.get('id') or f'call_{index}')), type='function',
                          function=dict(name=whole(str(call['function']['name'])), arguments=written(call['function'].get('arguments') or '{}')))
                     for index, call in enumerate(message.get('tool_calls') or [])]
            text = whole(message.get('content') or '')
    except (OSError, ValueError, RecursionError, KeyError, IndexError, TypeError, AttributeError, http.client.HTTPException) as error:
        raise ModelError(f'模型没有正常回答：{type(error).__name__}') from error
    text = re.sub(r'<think>.*?</think>', '', text, flags=re.S).strip()
    if not calls and (not text or '<think>' in text):
        raise ModelError('模型没有给出回答。')
    return text + ('\n\n（太长，后面没写完。）' if not calls and choice.get('finish_reason') == 'length' else ''), calls


class Meaning:
    """向量模型：把文字换成意思编码，每一维一个 -127 到 127 的整数，最多留前 1024 维。"""
    def __init__(self, url, model):
        self.url, self.model = url, model

    def codes(self, texts, timeout=120):
        request = urllib.request.Request(self.url, data=json.dumps(dict(model=self.model, input=texts), ensure_ascii=False).encode('utf-8'),
                                         headers={'Content-Type': 'application/json'}, method='POST')
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                rows = sorted(json.loads(response.read())['data'], key=lambda row: row['index'])
            vectors = [[float(x) for x in row['embedding'][:1024]] for row in rows]
        except (OSError, ValueError, KeyError, TypeError, OverflowError, RecursionError, http.client.HTTPException) as error:
            raise ModelError(f'向量模型没有正常回答：{type(error).__name__}') from error
        if len(vectors) != len(texts) or any(len(vector) < 128 for vector in vectors):
            raise ModelError('向量模型返回的数目不对。')
        if any(not all(map(math.isfinite, vector)) for vector in vectors):
            raise ModelError('向量模型返回了无效数值。')
        pack = lambda vector, top: bytes(round(x / top * 127) & 255 for x in vector)
        return [base64.b64encode(pack(vector, max(map(abs, vector)) or 1)).decode('ascii') for vector in vectors]

    def of(self, queries):
        """几种说法的编码，给 find 用；向量模型出错就只按字搜，不耽误回答。"""
        try:
            return dict(model=self.model, codes=self.codes(queries)) if queries else None
        except ModelError:
            return None


def fit(messages, budget):
    """对话太长就先收起最早查到的几份；规矩、问题和最近的留着。"""
    size = sum(len(str(message.get('content') or '')) for message in messages)
    for message in messages:
        if size <= budget:
            break
        if message['role'] == 'tool' and message is not messages[-1] and len(message['content']) > len(GONE):
            size -= len(message['content']) - len(GONE)
            message['content'] = GONE
    return messages


def converse(item, call, child, url, model, think=False, budget=90000, meaning=None):
    """一个问题从头到尾；返回 (回答, 查了几轮)。child 是只看得见提问的人那几个房间的子进程。"""
    question, project, rounds, tools = item['question'], item.get('project') or '', 0, mission_find.TOOLS

    reported, has_source = set(), False

    def post(did):
        return call('POST', f'/asks/{item["id"]}/step', dict(turn=item['turn'], did=did))['data']['more']

    def report(found):
        """查了什么、用到了哪几份，马上报给网站；返回还能不能再查。"""
        nonlocal has_source
        did = [dict(say=one['say'], refs=one['evidence']) for one in found]
        has_source = has_source or any(step['refs'] for step in did)
        reported.update(tuple(ref) for step in did for ref in step['refs'])
        context = {tuple(ref) for one in found for ref in one['refs']} - reported
        if context:
            did.append(dict(say='', refs=sorted(context), context=True))
            reported.update(context)
        # 一组最多 1000 份。大目录分批静默登记，工具的轮次只算一次。
        for step in did:
            refs = step['refs']
            for at in range(1000, len(refs), 1000):
                post([dict(step, say='', refs=refs[at:at + 1000])])
            step['refs'] = refs[:1000]
        return post(did)

    first = [child.open(question, project)]
    seed = first[0]['text']
    if codes := meaning and meaning.of(mission_find.vector_queries([question])):   # 先按字搜过一遍，这里补一遍按意思的
        first.append(child.use('find', dict(queries=[question], project=project), codes))
        seed += f'\n\n连同按意思找的又搜了一遍：\n\n{first[1]["text"]}'
    report([dict(say='', refs=[ref for one in first for ref in one['refs']],
                 evidence=[ref for one in first for ref in one['evidence']])])
    messages = [dict(role='system', content=mission_find.RULES.format(today=item.get('today') or time.strftime('%Y-%m-%d')))]
    for old in item.get('before') or []:
        messages += [dict(role='user', content=old['question']), dict(role='assistant', content=old['answer'])]
    scope = f'（问的是项目「{project}」）' if project else ''
    if item.get('before'):
        scope += '（前面的回答是历史记录，涉及现状请重查本轮可见的原文。）'
    messages.append(dict(role='user', content=f'{question}{scope}\n\n---\n{seed}'))
    while True:
        text, calls = complete(url, model, fit(messages, budget), tools, think)
        if not calls:
            if not has_source:
                return '在这次能查到的内容里没有找到依据，我不知道。', rounds
            return text, rounds
        if not tools:
            raise ModelError('模型不停地要查东西，没有给出回答。')
        found = [look(child, one['function'], meaning) if index < mission_find.CALLS else
                 dict(text=f'一次最多查 {mission_find.CALLS} 样，这一样没查。', refs=[], evidence=[], say='') for index, one in enumerate(calls)]
        rounds += 1
        more = report(found) and rounds < mission_find.ROUNDS
        messages.append(dict(role='assistant', content=text, tool_calls=calls))
        messages += [dict(role='tool', tool_call_id=one['id'], content=result['text']) for one, result in zip(calls, found)]
        if not more:
            tools = None
            messages.append(dict(role='user', content=LAST))


def look(child, wanted, meaning):
    """让子进程查一样；搜的时候连同关键词的意思一起给。"""
    codes = None
    if meaning and wanted['name'] == 'find':
        try:
            queries = mission_find.asked(mission_find.parse(wanted['arguments']))
            codes = meaning.of(mission_find.vector_queries(queries))
        except ValueError:
            pass
    return child.use(wanted['name'], wanted['arguments'], codes)


def respond(item, call, root, url, model, think=False, budget=90000, meaning=None):
    """先和网站对一遍，刚收回去的就查不到；再起子进程、问模型、交回答。返回 (收下没有, 查了几轮)。"""
    mission_vault.mirror(call, root)
    with mission_find.Child(root, item['rooms']) as child:
        text, rounds = converse(item, call, child, url, model, think, budget, meaning)
        note = f'\n\n{mission_find.ONLY}' if child.only else ''
    answered = call('POST', f'/asks/{item["id"]}/answer', dict(turn=item['turn'], answer=text[:10000 - len(note)] + note, model=model))['data']['answered']
    return answered, rounds


def decode(data):
    """文本的内容；不是文本就是 None。"""
    if data[:2] in (b'\xff\xfe', b'\xfe\xff'):
        codes = ('utf-16',)
    elif b'\0' in data:
        return None
    else:
        codes = ('utf-8-sig', 'gb18030')
    for code in codes:
        try:
            return data.decode(code)
        except UnicodeDecodeError:
            pass
    return None


class Full(Exception):
    pass


class Page:
    """攒抽出来的字，够多了就停：一小段文字被引用几百万次也撑不爆。"""
    def __init__(self):
        self.parts, self.size = [], 0

    def add(self, text):
        self.parts.append(text[:MOST - self.size])
        self.size += len(text)
        if self.size >= MOST:
            raise Full()


class Office:
    """docx、pptx、xlsx 都是装着 XML 的压缩包。只解要看的那几份，解出来的合计不超过 UNPACKED。"""
    def __init__(self, data):
        self.zip, self.left = zipfile.ZipFile(io.BytesIO(data)), UNPACKED
        if len(self.zip.infolist()) > ENTRIES:
            raise ValueError('条目太多')

    def names(self, pattern):
        found = [(int(match[1]), name) for name in self.zip.namelist() if (match := re.fullmatch(pattern, name))]
        return [name for _, name in sorted(found)]

    def walk(self, name, start=None, end=None, text=None):
        """边解边读；标签名去掉命名空间，属性也是。"""
        short = lambda tag: tag.rsplit(' ', 1)[-1]
        parser = expat.ParserCreate(namespace_separator=' ')

        def refuse(*_):
            raise ValueError('不收带 DOCTYPE 的')

        parser.StartDoctypeDeclHandler = parser.EntityDeclHandler = refuse
        parser.buffer_text = True
        if start:
            parser.StartElementHandler = lambda tag, attrs: start(short(tag), {short(key): value for key, value in attrs.items()})
        if end:
            parser.EndElementHandler = lambda tag: end(short(tag))
        if text:
            parser.CharacterDataHandler = text
        with self.zip.open(name) as handle:
            while chunk := handle.read(64 * 1024):
                self.left -= len(chunk)
                if self.left < 0:
                    raise ValueError('解开以后太大')
                parser.Parse(chunk, False)
        parser.Parse(b'', True)

    def prose(self, name, page):
        """Word 正文和一页幻灯片：t 里是字，段落换行，表格一行一行。"""
        state = dict(t=0, r=0, tc=0, Fallback=0)   # Fallback 是同一段内容的旧版写法，读了会重复

        def start(tag, _):
            if tag in state:
                state[tag] += 1
            elif (tag in ('br', 'cr') or tag == 'tab' and state['r']) and not state['Fallback']:   # 段落设置里的 tab 是制表位，不是字
                page.add('\t' if tag == 'tab' else '\n')

        def end(tag):
            if tag in state:
                state[tag] -= 1
            if state['Fallback']:
                return
            if tag == 'p':
                page.add(' ' if state['tc'] else '\n')
            elif tag in ('tc', 'tr'):
                page.add('\t' if tag == 'tc' else '\n')

        self.walk(name, start, end, lambda text: page.add(text) if state['t'] and not state['Fallback'] else None)

    def sheets(self, page):
        """每张表一个名字，一行一行，格子用制表符隔开。公式取上次算出的值。"""
        shared, names, targets = [], [], {}
        now = dict(on=False, skip=False, cell='', text=[], row=[])

        def words(begin, finish):
            """t、v 里的字攒进 now['text']；rPh 是注音，跳过。"""
            def start(tag, attrs):
                if tag == 'rPh':
                    now['skip'] = True
                elif tag in ('t', 'v'):
                    now['on'] = not now['skip']
                else:
                    begin(tag, attrs)

            def end(tag):
                if tag == 'rPh':
                    now['skip'] = False
                elif tag in ('t', 'v'):
                    now['on'] = False
                else:
                    finish(tag)

            return start, end, lambda text: now['text'].append(text) if now['on'] else None

        def string_end(tag):
            if tag == 'si':
                shared.append(''.join(now['text']))
                now['text'] = []

        def cell_start(tag, attrs):
            if tag == 'c':
                now.update(cell=attrs.get('t', ''), text=[])

        def cell_end(tag):
            if tag == 'c':
                value = ''.join(now['text'])
                if now['cell'] == 's' and value.isascii() and value.isdigit():
                    value = shared[int(value)] if int(value) < len(shared) else ''
                if value:
                    page.add(value.replace('\n', ' ') + '\t')
            elif tag == 'row':
                page.add('\n')

        if 'xl/sharedStrings.xml' in self.zip.namelist():
            self.walk('xl/sharedStrings.xml', *words(lambda *_: None, string_end))
        self.walk('xl/_rels/workbook.xml.rels', lambda tag, attrs: targets.update({attrs.get('Id'): attrs.get('Target', '')}) if tag == 'Relationship' else None)
        self.walk('xl/workbook.xml', lambda tag, attrs: names.append((attrs.get('name', ''), attrs.get('id'))) if tag == 'sheet' else None)
        for name, link in names:
            target = posixpath.normpath(posixpath.join('xl', targets.get(link, ''))).lstrip('/')
            if target.startswith('xl/worksheets/') and target in self.zip.namelist():
                page.add(f'\n【{name}】\n')
                self.walk(target, *words(cell_start, cell_end))


def web(text, page):
    """去掉标签。只从头走一遍，写坏的网页也不会卡住。"""
    skip = ''
    for index, piece in enumerate(text.split('<')):
        tag, closed, rest = piece.partition('>')
        name = re.match(r'/?[a-zA-Z][a-zA-Z0-9]*|!--|[!?]', tag) if index else None
        name = name[0].lower() if name else ''
        if skip == '!--' or not skip and name == '!--':
            before, ended, rest = piece.partition('-->')
            skip = '' if ended else '!--'
            page.add(html.unescape(rest))
        elif skip:
            if name == '/' + skip:
                skip = ''
                page.add(html.unescape(rest))
        elif not name:
            page.add(html.unescape('<' * bool(index) + piece))
        else:
            if name in ('script', 'style', 'noscript', 'template', 'svg') and not tag.endswith('/'):
                skip = name
                continue
            if name.lstrip('/') in ('p', 'div', 'br', 'li', 'tr', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'title', 'section', 'article', 'table', 'pre', 'ul', 'ol', 'blockquote'):
                page.add('\n')
            elif name in ('/td', '/th'):
                page.add('\t')
            page.add(html.unescape(rest))


def pdf(path, page, seconds=60):
    """有 pdftotext 就用，没有就当没有文字。时间和输出都有上限。"""
    program = shutil.which('pdftotext')
    if not program:
        return
    with subprocess.Popen([program, '-q', '-enc', 'UTF-8', str(path.resolve()), '-'], stdin=subprocess.DEVNULL,
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as process:
        timer = threading.Timer(seconds, process.kill)
        timer.start()
        try:
            data = process.stdout.read(MOST * 3)
        finally:
            timer.cancel()
            process.kill()
    page.add(data.decode('utf-8', 'ignore'))


def extract(path):
    """附件里的文字；没有或读不了就是空的。文件本身打不开（比如磁盘出错）才报错。"""
    kind, page = path.suffix.lower().lstrip('.'), Page()
    data = path.read_bytes() if kind in PLAIN or kind in ('docx', 'pptx', 'xlsx', 'html', 'htm') else b''
    try:
        if kind in PLAIN:
            page.add(decode(data) or '')
        elif kind in ('html', 'htm'):
            web(decode(data) or '', page)
        elif kind == 'docx':
            Office(data).prose('word/document.xml', page)
        elif kind == 'pptx':
            office = Office(data)
            for number, name in enumerate(office.names(r'ppt/slides/slide(\d{1,6})\.xml'), 1):
                page.add(f'\n【第 {number} 页】\n')
                office.prose(name, page)
        elif kind == 'xlsx':
            Office(data).sheets(page)
        elif kind == 'pdf':
            pdf(path, page)
    except Full:
        pass
    except Exception:   # 坏文件、加了密的、故意做大的：各种库报的错都不一样，一律当没有文字
        return ''
    text = re.sub(r'[\x00-\x08\x0b-\x1f\x7f\ud800-\udfff]', ' ', ''.join(page.parts).replace('\r\n', '\n').replace('\r', '\n').replace('\f', '\n'))
    return re.sub(r'\n{3,}', '\n\n', '\n'.join(line.rstrip() for line in text.split('\n'))).strip()


def squeeze(text):
    """日志和数据里只有数字不同的行，留头三行和最后一行，夹在中间的那句话就不会被挤掉。"""
    lines = text.split('\n')
    shapes = [re.sub(r'\d+(?:\.\d+)?', '#', line.strip()) for line in lines]
    often, seen, out, gone = Counter(shapes), Counter(), [], 0
    for line, shape in zip(lines + [''], shapes + ['']):
        seen[shape] += 1
        if shape and often[shape] > ALIKE and 3 < seen[shape] < often[shape]:
            gone += 1
            continue
        if gone:
            out.append(f'……（省略 {gone} 行，和前面的一样，只有数字不同）……')
            gone = 0
        out.append(line)
    return '\n'.join(out[:-1])


def excerpt(text):
    """不长就全给；长了先收起重复的行，还长就给开头、中间两段和结尾，写明省了多少。"""
    if len(text) <= EXCERPT:
        return text
    text = squeeze(text)
    if len(text) <= EXCERPT:
        return text
    gap = (len(text) - HEAD - BIT * 3) // 3
    parts, at = [text[:HEAD]], HEAD
    for start in (HEAD + gap, HEAD + gap * 2 + BIT, len(text) - BIT):
        parts.append(f'……（这里省略 {start - at} 字）……')
        parts.append(text[start:start + BIT])
        at = start + BIT
    return '\n\n'.join(parts)


def fields(calls):
    """模型交来的四样；不对就抛 ValueError，说清哪里不对。"""
    given = next((one['function']['arguments'] for one in calls if one['function']['name'] == 'file_document'), None)
    if given is None:
        raise ValueError('没有调用 file_document')
    try:
        given = json.loads(whole(json.dumps(json.loads(given), ensure_ascii=False)))
    except (ValueError, RecursionError):
        raise ValueError('参数不是完整的 JSON') from None
    if not isinstance(given, dict):
        raise ValueError('参数要是一个对象')
    title, folder, summary, points = given.get('title'), given.get('folder') or '', given.get('summary'), given.get('points') or []
    if not isinstance(title, str) or not title.strip() or len(title.strip()) > 120:
        raise ValueError('title 要写一个标题，不超过 120 字')
    if not isinstance(folder, str) or len(folder.strip()) > 200:
        raise ValueError('folder 要是文件夹的名字，不超过 200 字')
    if not isinstance(summary, str) or not summary.strip():
        raise ValueError('summary 要写一两句摘要')
    if not isinstance(points, list) or not all(isinstance(point, str) for point in points):
        raise ValueError('points 要是一条条文字')
    return dict(title=' '.join(title.split()), folder=folder.strip().strip('/'), summary=summary.strip(), points=[point.strip() for point in points if point.strip()][:6])


def decide(url, model, messages, tools, think=False):
    """让模型定标题、文件夹、摘要和要点；写错了告诉它一次。"""
    messages, why = list(messages), ''
    for _ in range(2):
        text, calls = complete(url, model, messages, tools, think, timeout=280)   # 两次合起来不到十分钟，网站还没把它放回去
        try:
            return fields(calls)
        except ValueError as error:
            why = str(error)
        messages.append(dict(role='assistant', content=text, **(dict(tool_calls=calls) if calls else {})))
        messages += [dict(role='tool', tool_call_id=one['id'], content=AGAIN.format(why)) for one in calls] or [dict(role='user', content=AGAIN.format(why))]
    raise ModelError(f'模型没有整理好：{why}。')


def tidy(call, url, model, store, think, say):
    """整理一个附件。没有要整理的返回 None，不然是 (编号, 成没成)。一份出了什么意外都只放回这一份，不让整个停下。
    整理完文件还在「暂存」，下次对库时按网站的清单挪到那篇旁边。"""
    if not awake(url):
        say('模型没开着，或者还在加载，附件先不取。')
        return None
    item = call('POST', '/filing/next', {})['data']['next']
    if not item:
        return None
    number = int(item['id'])

    def refused(why):
        say(f'附件 {number}：{why}')
        try:
            call('POST', f'/filing/{number}/release', {})
        except Exception as error:
            if getattr(error, 'exit_code', None) != 4:   # 已经删了或改成私密的，本来就不用放回去
                raise
        return number, False

    try:
        path = store.find(number)
        if not path:
            return refused('这台机器上没有原件，先放回去。看看 --vault 和保管员的 --dir 是不是同一个。')
        text = extract(path)
    except OSError as error:
        return refused(f'原件打不开（{type(error).__name__}），先放回去。')
    try:
        given = call('POST', f'/filing/{number}/text', dict(text=excerpt(text), total=len(text)))['data']
        if given.get('messages'):
            answer = decide(url, model, given['messages'], given['tools'], think)
            saved = call('POST', f'/filing/{number}/done', answer)['data']
            done = f"整理成资料 {saved['doc_id']} 了。" if saved['doc_id'] else '网站没有存成资料，原件收好了。'
        else:   # 没有文字，或者里面像有密码：网站已经记下了，不用模型
            done = '不用整理，原件收好了。'
    except ModelError as error:
        return refused(str(error))
    except Exception as error:
        if getattr(error, 'exit_code', 4) != 4:   # 断网、钥匙不对，由外面处理
            raise
        return refused(str(error) if hasattr(error, 'exit_code') else f'出了意外（{type(error).__name__}），先放回去。')
    say(f'附件 {number}：{done}')
    return number, True


def serve(call, url, model, interval=10, budget=90000, think=False, once=False, meaning=None, store=None):
    """call(method, path, data) 是已登录的 Mission 连接。模型出错就把问题放回去重排，网站最多让试三次。
    store 是库所在的文件夹（mission_keeper.Store）。先答问题，再整理附件，最后才算编码。"""
    last = []

    def say(text):
        if last != [text]:   # 同一句不连着说
            last[:] = [text]
            print(text, file=sys.stderr, flush=True)

    say(f'图书管理员上岗：{model}，每 {interval:g} 秒看一次有没有新问题。')
    index, left, checked = mission_find.Index(store.root, meaning) if meaning else None, False, None
    while True:
        item, filed, failed, answered = None, None, False, False
        try:
            item = call('POST', '/asks/next', dict(vault=1))['data']['next']
            if item:
                started = time.monotonic()
                try:
                    answered, rounds = respond(item, call, store.root, url, model, think, budget, meaning)
                except (ModelError, OSError, mission_vault.Trouble) as error:
                    failed = True
                    say(f'问题 {item["id"]}：{error}')
                    call('POST', f'/asks/{item["id"]}/release', dict(turn=item['turn']))
                else:
                    say(f'问题 {item["id"]} 答好了，查了 {rounds} 轮，用了 {time.monotonic() - started:.0f} 秒。' if answered else
                        f'问题 {item["id"]} 用到的内容刚刚改了谁能看，这次的回答不要了，重新答。')
            elif filed := tidy(call, url, model, store, think, say):
                failed = not filed[1]
            elif index and (left or checked is None or time.monotonic() - checked > 60):   # 闲着就把新写的算好，一次一批，有问题随时让开
                checked, left = time.monotonic(), False
                try:
                    left = index.turn()
                    if not left and index.changed and index.rooms():   # 库还没对过的不算，免得把网站上记着的清空
                        pairs = index.pairs()
                        for at in range(0, max(len(pairs), 1), PAIRS):
                            call('POST', '/vault/alike', dict(pairs=pairs[at:at + PAIRS], add=at > 0))
                        index.changed = False
                        say('新写的都算好了，可以按意思找。')
                except (ModelError, OSError, sqlite3.Error) as error:
                    failed = True
                    say(str(error) if isinstance(error, ModelError) else f'意思编码没存上（{type(error).__name__}），下次再算。')
        except Exception as error:
            if getattr(error, 'exit_code', None) not in (4, 5):   # 断网、被拒就下次再来；登录失效要停下
                raise
            failed = True
            say(str(error))
        if left and not item and not filed and not failed:
            continue
        if once:
            return dict(ok=True, data=dict(handled=item['id'] if item else None, answered=answered,
                                           filed=filed[0] if filed and filed[1] else None))
        if failed or not (item or filed):
            time.sleep(interval)
