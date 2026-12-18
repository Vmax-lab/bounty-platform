"""保管员：在存文件的那台机器上一直跑，不用显卡。管两件事：附件原件的存取，和把整个库跟网站对上（mission_vault.mirror）。

机器主动去网站取，不开端口。刚取来的附件放在「暂存」，对库的时候按网站的清单挪到位；有人要下载原件时再送回网站。
原件只有一份：文件名前面都带附件编号，找的时候只认编号；找不到就说现在找不到，不说丢了：网站手里正好还有一份的，会再给一次。
取来的文件只存放，不打开，也不执行；写到哪里都先确认还在指定的文件夹里。"""
import os
import shutil
import sys
import time
import unicodedata
from contextlib import contextmanager
from pathlib import Path

import mission_vault
from mission_vault import Trouble

CHUNK = 96 * 1024
SPARE = 5 * 1024 ** 3     # 磁盘至少留这么多，不够就先不取
TRIES = 3
EVERY = 60                # 多少秒对一次库


def safe(name, limit=180):
    """只留最后一段名字，去掉控制字符和不能做文件名的字；按字节截短，后缀留着。"""
    name = unicodedata.normalize('NFC', str(name)).replace('\\', '/').rsplit('/', 1)[-1]
    name = ''.join('-' if char in ':*?"<>|' else char for char in name if unicodedata.category(char) not in ('Cc', 'Cf', 'Cs', 'Co', 'Cn', 'Zl', 'Zp')).strip(' .')
    stem, tail = os.path.splitext(name)
    tail = tail if len(tail.encode('utf-8')) <= 20 else ''
    stem = stem if tail else name
    return (stem.encode('utf-8')[:limit - len(tail.encode('utf-8'))].decode('utf-8', 'ignore').rstrip(' .') + tail) or '未命名'


class Store:
    """指定的那个库。刚取来的附件在「暂存」；0.6.0 留在「归档」里的也找得到，对库时会挪走。"""
    def __init__(self, root):
        self.root = Path(root).expanduser().resolve()
        self.waiting = self.root / mission_vault.WAITING
        self.lost = {}   # 该在这里、现在却没找到原件的：{编号: 大小}

    def open(self):
        self.waiting.mkdir(parents=True, exist_ok=True, mode=0o700)
        for mark in self.waiting.glob('.*.归档'):   # 0.6.0 记着要挪到哪里的，现在听网站的清单
            mark.unlink(missing_ok=True)
        return self

    @contextmanager
    def hold(self):
        """占住这个文件夹：两个保管员一起写会写坏。"""
        with mission_vault.alone(self.root / '.网站', '已经有一个保管员在用这个文件夹了，先停掉那个。'):
            yield self

    def room(self):
        return max(0, shutil.disk_usage(self.root).free - SPARE)

    def part(self, number):
        return self.waiting / f'.{number}.part'

    def find(self, number, size=None):
        """原件在哪。有几份时，先要大小对得上的。"""
        found = [path for path in mission_vault.originals(self.root).get(number, []) if path.is_file()]
        return next((path for path in found if path.stat().st_size == size), found[0] if found else None)

    def remove(self, number):
        while paths := mission_vault.originals(self.root, sure=True).get(number):   # 对库的可能正好在挪，找到没有为止
            for path in paths:
                path.unlink(missing_ok=True)
        self.part(number).unlink(missing_ok=True)


def send(call, path, handle, size, at=0):
    """一块块传上去。网站按位置认账，同一块重发不会坏，所以断了可以接着传。"""
    tries = bounced = 0
    while at < size:
        handle.seek(at)
        try:
            got = call('POST', f'{path}?at={at}', blob=handle.read(CHUNK))['data']['got']
            if got <= at:
                raise Trouble('网站没有收下这一块。')
            tries = 0
        except Exception as error:
            if getattr(error, 'exit_code', None) == 5 and tries < TRIES:
                tries += 1
                time.sleep(tries)
                continue
            got, bounced = getattr(error, 'got', None), bounced + 1
            if got is None or bounced > 5:
                raise
        if not 0 <= got <= size:
            raise Trouble('网站收到的大小对不上。')
        at = got


def receive(call, path, handle, size, at=0):
    """一块块取下来，从 at 接着写。"""
    tries = 0
    while at < size:
        try:
            blob, total = call('GET', f'{path}?at={at}', raw=True)
        except Exception as error:
            if getattr(error, 'exit_code', None) != 5 or tries >= TRIES:
                raise
            tries += 1
            time.sleep(tries)
            continue
        if not blob or at + len(blob) > size or total not in (None, size):
            raise Trouble('大小对不上，没有收下。')
        handle.seek(at)
        handle.write(blob)
        at, tries = at + len(blob), 0
    handle.flush()
    os.fsync(handle.fileno())


def take(call, store, item):
    """取一个。大小对了才换成正式的名字，再告诉网站收齐了。已经有的，名字和大小都对才算取过。"""
    number, size = int(item['id']), int(item['size'])
    name = f'{number}-{safe(item["name"])}'
    while (ready := store.find(number, size)) and (unicodedata.normalize('NFC', ready.name) != name or ready.stat().st_size != size):
        mission_vault.aside(store.root, ready)
    if not ready:
        part = store.part(number)
        have = part.stat().st_size if part.exists() else 0
        have = have if have <= size else 0
        if store.room() < size - have:
            raise Trouble('磁盘剩得不多了，先不取。清出地方会接着取。')
        flags = os.O_RDWR | os.O_CREAT | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_BINARY', 0)
        try:
            with os.fdopen(os.open(part, flags, 0o600), 'r+b') as handle:
                handle.truncate(have)
                receive(call, f'/keeper/{number}/bytes', handle, size, have)
            if part.stat().st_size != size:
                raise Trouble('大小对不上，没有收下。')
        except Exception as error:
            if isinstance(error, Trouble) or getattr(error, 'exit_code', None) == 4:   # 内容不可信，或者网站不给了；断网的留着接着取
                part.unlink(missing_ok=True)
            raise
        os.replace(part, store.waiting / name)
    call('POST', f'/keeper/{number}/stored', dict(size=size))


def give(call, store, item):
    number, size = int(item['id']), int(item['size'])
    path = store.find(number, size)
    if not path or path.stat().st_size != size:
        store.lost[number] = size
        raise Trouble('有人要下载，' + ('但原件的大小变了，可能被改过' if path else '但这里没找到原件') + '。看看硬盘挂上没有、--dir 是不是指对了，找回来会接着送。')
    with path.open('rb') as handle:
        send(call, f'/keeper/{number}/bytes', handle, size, int(item.get('got') or 0))


def drop(call, store, number):
    store.remove(int(number))
    call('POST', f'/keeper/{int(number)}/gone', {})


def turn(call, store, say):
    """问一次网站，把这一批附件办完。有人等着下载的先送。"""
    here = mission_vault.originals(store.root) if store.lost else {}
    store.lost = {number: size for number, size in store.lost.items() if all(path.stat().st_size != size for path in here.get(number, ()))}
    found = call('POST', '/keeper/next', dict(room=store.room(), without=list(store.lost)))['data']   # 没找到的先让后面的过，找回来再送
    if found.get('site'):
        mission_vault.claim(store.root, found['site'], found.get('stored'))
    result = dict(give=[], gone=[], fetch=[], failed=[])
    for kind, act in (('give', give), ('gone', drop), ('fetch', take)):
        for item in found.get(kind) or []:
            number = item if kind == 'gone' else item['id']
            try:
                act(call, store, item)
            except Exception as error:
                code = getattr(error, 'exit_code', None)
                if not isinstance(error, (Trouble, OSError)) and code not in (4, 5):
                    raise
                result['failed'].append(number)
                say(number, f'附件 {number}：{error}')
                if code == 5:   # 断网了，剩下的下次再说
                    return result
            else:
                result[kind].append(number)
                say(number, f'附件 {number}：' + dict(give='送回网站了。', gone='删掉了。', fetch='取来了。')[kind])
    return result


def serve(call, root, interval=10, once=False, member=None):
    """call 是拿着图书管理员钥匙的 Mission 连接；给了 member（登录的成员），库里改的就用它传回网站。"""
    store, told = Store(root).open(), {}

    def say(key, text):
        if told.get(key) != text:   # 同一句不反复说
            told[key] = text
            print(text, file=sys.stderr, flush=True)

    with store.hold():
        say('', f'保管员上岗：库在 {store.root}，每 {interval:g} 秒看一次附件，每 {EVERY} 秒对一次库。' + ('这里改的会传回网站。' if member else '这里改的不会传回网站。'))
        synced = None
        while True:
            result = dict(give=[], gone=[], fetch=[], failed=[])
            try:
                result = turn(call, store, say)
                if synced is None or time.monotonic() - synced >= EVERY or result['fetch'] or result['gone']:
                    synced = time.monotonic()
                    result['vault'] = mission_vault.mirror(call, store.root, member, bool(member))
                    store.lost.update(result['vault'].get('lost') or {})
                    if once and result['vault'].get('lost'):         # 跑一次就走的记不到下一次：趁网站那份还在，现在就取回来
                        result.update({kind: result[kind] + more for kind, more in turn(call, store, say).items()})
                told.pop('site', None)
            except Exception as error:
                if isinstance(error, mission_vault.Elsewhere) or not isinstance(error, (Trouble, OSError)) and getattr(error, 'exit_code', None) not in (4, 5):
                    raise   # 断网、被拒就下次再来；文件夹或钥匙不对要停下
                say('site', str(error))
                result['error'] = str(error)
            if once:
                return dict(ok=True, data=result)
            if result['failed'] or not (result['give'] or result['gone'] or result['fetch']):
                time.sleep(interval)
