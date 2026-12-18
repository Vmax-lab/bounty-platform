"""给图书管理员接上模型：在有模型的那台机器上一直跑。

图书管理员本身在 Mission 里：规矩、能用的工具、查什么都由网站给。这里只做转手：取一个问题，交给本机模型；模型说要查什么，
就请网站去查，再把结果给模型，直到它写出回答。机器主动去取，不开端口；这里不碰文件，也不执行模型说的任何命令。
模型接口用 OpenAI 兼容的 /chat/completions（llama.cpp、vLLM、SGLang 都有），要支持工具调用。

再给一个向量模型（/embeddings），就能按意思找：没有问题时把还没算过的段落算好交回去，搜的时候连同关键词的意思一起给。"""
import base64
import http.client
import json
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

GONE = '（前面查到的这一份为了省地方收起来了，还要用就再读一次。）'
LAST = '不能再查了。就用已经查到的内容回答；不够就说资料里没有写。'


class ModelError(Exception):
    pass


def model_url(raw, remote=False, path='/chat/completions'):
    parsed = urllib.parse.urlsplit(raw)
    if parsed.scheme not in ('http', 'https') or not parsed.hostname:
        raise ModelError('模型接口的地址要写成 http://127.0.0.1:8080/v1 这样。')
    if parsed.hostname not in ('127.0.0.1', 'localhost', '::1') and not remote:
        raise ModelError('模型不在本机，资料会发到别的机器上。确定要这样就加 --remote-llm。')
    return raw.rstrip('/') + path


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
            calls = [dict(id=str(call.get('id') or f'call_{index}'), type='function',
                          function=dict(name=str(call['function']['name']), arguments=call['function'].get('arguments') or '{}'))
                     for index, call in enumerate(message.get('tool_calls') or [])]
            text = message.get('content') or ''
    except (OSError, ValueError, KeyError, IndexError, TypeError, AttributeError, http.client.HTTPException) as error:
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
        except (OSError, ValueError, KeyError, TypeError, http.client.HTTPException) as error:
            raise ModelError(f'向量模型没有正常回答：{type(error).__name__}') from error
        if len(vectors) != len(texts) or any(len(vector) < 128 for vector in vectors):
            raise ModelError('向量模型返回的数目不对。')
        pack = lambda vector, top: bytes(round(x / top * 127) & 255 for x in vector)
        return [base64.b64encode(pack(vector, max(map(abs, vector)) or 1)).decode('ascii') for vector in vectors]

    def attach(self, asked):
        """给每次搜索配上编码；向量模型出错就只按字搜，不耽误回答。"""
        for one in asked:
            try:
                args = json.loads(one['arguments']) if one['name'] == 'search' else {}
                queries = args.get('queries') or args.get('query') or []
                queries = [str(query)[:200] for query in ([queries] if isinstance(queries, str) else queries)][:4]
                if queries:
                    one['meaning'] = dict(model=self.model, codes=self.codes(queries))
            except (ModelError, ValueError, TypeError, AttributeError):
                pass
        return asked

    def index(self, call, done=()):
        """交回算好的，取下一批来算；都算完了就是空的。"""
        found = call('POST', '/docs/index', dict(model=self.model, done=list(done)))['data']
        codes = self.codes([piece['text'] for piece in found['pieces']]) if found['pieces'] else []
        return [dict(kind=piece['kind'], id=piece['id'], part=piece['part'], stamp=piece['stamp'], code=code) for piece, code in zip(found['pieces'], codes)]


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


def converse(item, call, url, model, think=False, budget=90000, meaning=None):
    """一个问题从头到尾；返回 (回答, 查了几轮)。"""
    messages, tools, rounds = item['messages'], item['tools'], 0
    meaning = meaning if meaning and item.get('embed_model') == meaning.model else None
    if meaning:   # 网站先按字搜过一遍，这里补一遍按意思的
        first = meaning.attach([dict(name='search', arguments=json.dumps(dict(queries=[item['question']], project=item.get('project', '')), ensure_ascii=False))])
        if 'meaning' in first[0]:
            found = call('POST', f'/asks/{item["id"]}/step', dict(calls=first))['data']['results'][0]
            messages[-1]['content'] += f'\n\n连同按意思找的又搜了一遍：\n\n{found}'
    while True:
        text, calls = complete(url, model, fit(messages, budget), tools, think)
        if not calls:
            return text, rounds
        if not tools:
            raise ModelError('模型不停地要查东西，没有给出回答。')
        asked = [dict(name=one['function']['name'], arguments=one['function']['arguments']) for one in calls]
        found = call('POST', f'/asks/{item["id"]}/step', dict(calls=meaning.attach(asked) if meaning else asked))['data']
        rounds += 1
        messages.append(dict(role='assistant', content=text, tool_calls=calls))
        messages += [dict(role='tool', tool_call_id=one['id'], content=result) for one, result in zip(calls, found['results'])]
        if not found['more']:
            tools = None
            messages.append(dict(role='user', content=LAST))


def serve(call, url, model, interval=10, budget=90000, think=False, once=False, meaning=None):
    """call(method, path, data) 是已登录的 Mission 连接。模型出错就把问题放回去重排，网站最多让试三次。"""
    say = lambda text: print(text, file=sys.stderr, flush=True)
    say(f'图书管理员上岗：{model}，每 {interval:g} 秒看一次有没有新问题。')
    done, checked = [], None
    while True:
        item, failed = None, False
        try:
            item = call('POST', '/asks/next', {})['data']['next']
            if item:
                started = time.monotonic()
                try:
                    text, rounds = converse(item, call, url, model, think, budget, meaning)
                except ModelError as error:
                    failed = True
                    say(f'问题 {item["id"]}：{error}')
                    call('POST', f'/asks/{item["id"]}/release', {})
                else:
                    call('POST', f'/asks/{item["id"]}/answer', dict(answer=text[:10000], model=model))
                    say(f'问题 {item["id"]} 答好了，查了 {rounds} 轮，用了 {time.monotonic() - started:.0f} 秒。')
            elif meaning and (done or checked is None or time.monotonic() - checked > 60):   # 闲着就把新写的算好，一次一批，有问题随时让开
                batch, done, checked = done, [], time.monotonic()
                try:
                    done = meaning.index(call, batch)
                except ModelError as error:
                    failed = True
                    say(str(error))
                if batch and not done and not failed:
                    say('新写的都算好了，可以按意思找。')
        except Exception as error:
            if getattr(error, 'exit_code', None) not in (4, 5):   # 断网、被拒就下次再来；登录失效要停下
                raise
            failed = True
            say(str(error))
        if done and not item and not failed:
            continue
        if once:
            return dict(ok=True, data=dict(handled=item['id'] if item else None, answered=bool(item) and not failed))
        if failed or not item:
            time.sleep(interval)
