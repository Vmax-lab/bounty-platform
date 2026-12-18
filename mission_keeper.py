"""附件保管员：在存文件的那台机器上一直跑，不用显卡，也不用登录。

机器主动去网站取，不开端口。刚取来的放在「暂存」，图书管理员整理完挪到「归档/项目/文件夹」；有人要下载原件时再送回网站。
文件名前面都带附件编号，找的时候只认编号；文件夹里的「.网站」记着编号是哪个网站的，对不上就停下。取来的文件只存放，不打开，也不执行；写到哪里都先确认还在指定的文件夹里。"""
import json
import os
import shutil
import sys
import time
import unicodedata
from contextlib import contextmanager
from pathlib import Path

try:
    import fcntl
except ImportError:   # Windows
    fcntl = None
    import msvcrt

CHUNK = 96 * 1024
SPARE = 5 * 1024 ** 3     # 磁盘至少留这么多，不够就先不取
TRIES = 3


class Trouble(Exception):
    """这一个文件没办成；别的照常。"""


def safe(name, limit=180):
    """只留最后一段名字，去掉控制字符和不能做文件名的字；按字节截短，后缀留着。"""
    name = unicodedata.normalize('NFC', str(name)).replace('\\', '/').rsplit('/', 1)[-1]
    name = ''.join('-' if char in ':*?"<>|' else char for char in name if unicodedata.category(char) not in ('Cc', 'Cf', 'Cs', 'Co', 'Cn', 'Zl', 'Zp')).strip(' .')
    stem, tail = os.path.splitext(name)
    tail = tail if len(tail.encode('utf-8')) <= 20 else ''
    stem = stem if tail else name
    return (stem.encode('utf-8')[:limit - len(tail.encode('utf-8'))].decode('utf-8', 'ignore').rstrip(' .') + tail) or '未命名'


class Store:
    """指定的那个文件夹：暂存、归档，和还没挪成的记号。"""
    def __init__(self, root):
        self.root = Path(root).expanduser().resolve()
        self.waiting, self.archive = self.root / '暂存', self.root / '归档'

    def open(self):
        for folder in (self.waiting, self.archive):
            folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        return self

    @contextmanager
    def hold(self):
        """占住这个文件夹：两个保管员一起写会写坏。锁跟着进程走，退出就没了；网络盘不支持锁的就不锁。"""
        with (self.root / '.网站').open('a+', encoding='utf-8') as self.tag:
            try:
                if fcntl:
                    fcntl.flock(self.tag, fcntl.LOCK_EX | fcntl.LOCK_NB)
                else:
                    self.tag.seek(1 << 20)   # 锁在内容后面，不挡着读
                    msvcrt.locking(self.tag.fileno(), msvcrt.LK_NBLCK, 1)
            except (BlockingIOError, PermissionError):
                raise Trouble('已经有一个保管员在用这个文件夹了，先停掉那个。') from None
            except OSError:
                pass
            yield self

    def check(self, site):
        """编号只在一个网站的一个库里管用：换了库还往这里写，会把旧文件当成新的。第一次用就记下来。"""
        self.tag.seek(0)
        known = self.tag.read().strip()
        if not known:
            self.tag.write(site)
            self.tag.flush()
        elif known != site:
            raise Trouble(f'{self.root} 是给另一个网站（或者换掉以前的数据库）存的，编号对不上，什么都没动。给 --dir 换个空文件夹；确定要接着用，就删掉里面的「.网站」再运行。')

    def room(self):
        return max(0, shutil.disk_usage(self.root).free - SPARE)

    def inside(self, path):
        if not path.resolve().is_relative_to(self.root):
            raise Trouble('要放的位置不在指定的文件夹里，没有动。')
        return path

    def part(self, number):
        return self.waiting / f'.{number}.part'

    def mark(self, number):
        return self.waiting / f'.{number}.归档'

    def find(self, number):
        for found in (self.waiting.glob(f'{number}-*'), self.archive.rglob(f'{number}-*')):
            for path in found:
                if path.is_file() and not path.is_symlink() and path.resolve().is_relative_to(self.root):
                    return path
        return None

    def aside(self, path):
        """编号一样、却不是这一份的：挪到「对不上」，不删，重名就加编号。"""
        place, n = self.root / '对不上', 1
        place.mkdir(exist_ok=True, mode=0o700)
        while (target := place / (path.name if n == 1 else f'{path.stem} ({n}){path.suffix}')).exists():
            n += 1
        os.replace(path, self.inside(target))

    def empty(self):
        return not any(path.is_file() for path in (*self.waiting.glob('[0-9]*-*'), *self.archive.rglob('[0-9]*-*')))

    def remove(self, number):
        while path := self.find(number):   # 图书管理员可能正好在挪，找到没有为止
            path.unlink(missing_ok=True)
        self.part(number).unlink(missing_ok=True)
        self.mark(number).unlink(missing_ok=True)

    def plan(self, number, project, folder):
        """记下要挪到哪里；挪不成或者中途断了，下次照着补。连记都记不下（磁盘满了）就留在暂存，编号还找得到。"""
        try:
            self.mark(number).write_text(json.dumps(dict(project=project, folder=folder), ensure_ascii=False), encoding='utf-8')
        except OSError:
            pass

    def settle(self):
        """把记了要挪的都挪好，返回没挪成的编号。"""
        left = []
        for mark in self.waiting.glob('.*.归档'):
            number = mark.name.split('.')[1]
            try:
                try:
                    where = json.loads(mark.read_text(encoding='utf-8'))
                except ValueError:   # 写到一半磁盘满了：不知道放哪，就放进「未归项目」
                    where = dict(project='', folder='')
                path = self.find(number)
                if path:
                    parts = [safe(part, 120) for part in str(where['folder'] or '').replace('\\', '/').split('/') if part.strip(' .')]
                    target = self.archive.joinpath(safe((where['project'] or '未归项目').replace('/', '-'), 120), *parts[:8])
                    self.inside(target).mkdir(parents=True, exist_ok=True, mode=0o700)
                    os.replace(path, target / path.name)
                mark.unlink(missing_ok=True)
            except (OSError, ValueError, KeyError, TypeError, Trouble):
                left.append(number)
        return left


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
    while (ready := store.find(number)) and (unicodedata.normalize('NFC', ready.name) != name or ready.stat().st_size != size):
        store.aside(ready)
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
        os.replace(part, store.inside(store.waiting / name))
    call('POST', f'/keeper/{number}/stored', dict(size=size))


def give(call, store, item):
    number, size = int(item['id']), int(item['size'])
    path = store.find(number)
    if not path or path.stat().st_size != size:
        if store.empty():   # 一份都没有，多半是文件夹指错了，别告诉网站丢了
            raise Trouble('有人要取回，但这个文件夹里什么附件都没有。看看 --dir 是不是指对了。')
        call('POST', f'/keeper/{number}/gone', {})
        raise Trouble('有人要取回，但没找到原件，或者它被改过。已经告诉网站；找回来以后，再点一次下载就会送。')
    with path.open('rb') as handle:
        send(call, f'/keeper/{number}/bytes', handle, size, int(item.get('got') or 0))


def drop(call, store, number):
    store.remove(int(number))
    call('POST', f'/keeper/{int(number)}/gone', {})


def turn(call, store, say):
    """问一次网站，把这一批办完。有人等着下载的先送。"""
    found = call('POST', '/keeper/next', dict(room=store.room()))['data']
    if found.get('site'):
        store.check(found['site'])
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


def serve(call, root, interval=10, once=False):
    """call 是拿着图书管理员钥匙的 Mission 连接。"""
    store, told = Store(root).open(), {}

    def say(key, text):
        if told.get(key) != text:   # 同一句不反复说
            told[key] = text
            print(text, file=sys.stderr, flush=True)

    with store.hold():
        say('', f'保管员上岗：文件放在 {store.root}，每 {interval:g} 秒看一次。')
        return watch(call, store, say, told, interval, once)


def watch(call, store, say, told, interval, once):
    while True:
        try:
            result = turn(call, store, say)
            told.pop('site', None)
        except Exception as error:
            if getattr(error, 'exit_code', None) not in (4, 5):   # 断网、被拒就下次再来；钥匙不对要停下
                raise
            say('site', str(error))
            result = dict(give=[], gone=[], fetch=[], failed=[], error=str(error))
        if once:
            return dict(ok=True, data=result)
        if result['failed'] or not (result['give'] or result['gone'] or result['fetch']):
            time.sleep(interval)
