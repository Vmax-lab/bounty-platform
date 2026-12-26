"""把库和一个文件夹对上：存文件的机器上是整个库（mirror），成员电脑上是自己选的一部分（sync）。

- 两边都是「网站给的清单 + 本机记着的状态」比一遍，列出要动哪些，再照着做。网站是总账，文件里不写任何记号。
- 不丢人写的东西：本机改过的文件从不直接盖掉或删掉。成员电脑上两边都改了就停下来问人；机器上挪进「.对不上」。
- 附件原件只有一份，只用改名来挪；找不到就说找不到，不删也不补。
- 写文件都是先写到旁边再换上去。记录在动手之前先记下要动哪些，断在哪一步，下次都接得上。"""
import base64
import errno
import gzip
import io
import ipaddress
import json
import os
import re
import shutil
import sys
import tempfile
import time
import unicodedata
import urllib.parse
from contextlib import contextmanager, suppress
from pathlib import Path

try:
    import fcntl
except ImportError:   # Windows
    fcntl = None
    import msvcrt

UNSAFE = re.compile(r'[\\/:*?"<>|\x00-\x1f\x7f]')
BATCH, PLAIN = 100, 100_000      # 一次读几篇；正文编成 JSON 超过这么多字节就压缩了再传
WHOLE = 20 * 1024 * 1024         # 一份原件最多多大，和网站一样
HEAP = '待整理'                   # 扔在这里的，图书管理员理好会挪走


class Trouble(Exception):
    """没办成，原因可以直接给人看。"""


class Elsewhere(Trouble):
    """文件夹是给别的网站存的：再试也没用，要人来看。"""


# ---------------- 两边都用的 ----------------
@contextmanager
def alone(path, busy, wait=0):
    """同一时间只让一个进程进来。锁跟着进程走，退出就没了；网络盘不支持锁的就不锁。"""
    with open(path, 'a+', encoding='utf-8') as handle:
        until = time.monotonic() + wait
        while True:
            try:
                if fcntl:
                    fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                else:
                    handle.seek(1 << 20)   # 锁在内容后面，不挡着读
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            except (BlockingIOError, PermissionError):
                if time.monotonic() >= until:
                    raise Trouble(busy) from None
                time.sleep(.2)
                continue
            except OSError:
                pass
            break
        yield handle


def load(path):
    """读记录；没有就是空的。坏了要停下：当成空的会把传过的当新的再传一遍。"""
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
    except FileNotFoundError:
        return {}
    except ValueError:
        data = None
    if not isinstance(data, dict):
        raise Trouble(f'{path} 坏了，读不出来，什么都没动。把它挪开再运行，会按名字和内容重新对上。')
    return data


def write(path, text, mode=0o644):
    """先写到旁边再换上去，中途断了也不会留下半篇。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix='.mission-', dir=path.parent)
    try:
        with os.fdopen(fd, 'wb') as handle:
            handle.write(text if isinstance(text, bytes) else text.encode('utf-8'))
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temporary, path.stat().st_mode & 0o777 if path.exists() else mode)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def read(path):
    return path.read_text(encoding='utf-8-sig')


def stamp(path):
    info = path.stat()
    return [info.st_mtime_ns, info.st_size]


def prose(data):
    """一份文件里的文字；不是文本就是 None。"""
    import mission_librarian
    return mission_librarian.decode(data)


def flat(text):
    """比内容时不算换行的写法和头尾的空白，网站存的时候也不留。"""
    return text.replace('\r\n', '\n').replace('\r', '\n').strip()


def inside(root, path):
    """要写的位置确实在这个文件夹里，不会顺着链接写到外面。"""
    return path.parent.resolve().is_relative_to(root)


def renamed(known, now):
    """改了名的：{哪一篇: 现在的名字}。known 是 {哪一篇: (记着的名字, 时间和大小)}，now 是 {名字: 时间和大小}。
    时间和大小都一样就是它，不管原来的名字上又写了什么。有两个都像的不猜。"""
    away = {key: tuple(mark) for key, (name, mark) in known.items() if mark and now.get(name) != mark}
    still = {name for name, mark in known.values() if mark and now.get(name) == mark}      # 好好待在原处的
    places, wanted = {}, list(away.values())
    for name, mark in now.items():
        if name not in still:
            places.setdefault(tuple(mark), []).append(name)
    return {key: places[mark][0] for key, mark in away.items() if len(places.get(mark, ())) == 1 and wanted.count(mark) == 1}


def same_file(one, other):
    """是不是同一个文件：名字只差大小写时，有的系统上是同一个，有的是两个，问系统才准。"""
    try:
        return os.path.samefile(one, other)
    except OSError:
        return False


def readable(name):
    """文件名是不是正常的文字。旧压缩包里解出来的可能不是，传不了，也显示不出来。"""
    try:
        return bool(name.encode('utf-8'))
    except UnicodeEncodeError:
        return False


def spelled(name):
    return name.encode('utf-8', 'replace').decode('utf-8')


def sweep(folder):
    """上次写到一半就断了的，留着整篇的内容，清掉。要在占着锁的时候做。"""
    for path in folder.rglob('.mission-*'):
        if re.fullmatch(r'\.mission-[a-z0-9_]{8}', path.name) and path.is_file() and not path.is_symlink():
            with suppress(OSError):
                path.unlink()


def trouble(text, rules):
    """不能传的原因；能传就是空的。只说第几行像什么，不重复原文。"""
    if not text.strip():
        return '是空的'
    if len(text.strip()) > rules['limit']:
        return f"有 {len(text.strip())} 字，超过 {rules['limit']} 字。用 mission vault drop 当原件传，图书管理员会整理"
    patterns = [(name, re.compile(pattern)) for name, pattern in rules['secrets']]
    address = re.compile(rules['address'])
    for number, line in enumerate(text.strip().splitlines(), 1):
        kind = next((name for name, pattern in patterns if pattern.search(line)), None)
        for found in address.findall(line) if not kind else ():
            try:
                kind = '公网地址' if ipaddress.ip_address(found).is_global else kind
            except ValueError:
                pass
        if kind:
            return f'第 {number} 行像是{kind}，改成写找谁要'
    return ''


def lines(text):
    """一篇里的句子，只留文字：改几个数、换个符号还认得出来。标题、属性、链接地址、表头这些哪篇都可能有，不算。"""
    rows, found = FRONT.sub('', text.replace('\r\n', '\n')).split('\n'), set()
    for row, after in zip(rows, [*rows[1:], '']):
        if not row.lstrip().startswith('#') and not (re.fullmatch(r'[\s:|-]*-[\s:|-]*', after) and '|' in row):
            found |= {re.sub(r'[\W\d_]+', '', part) for part in re.split(r'[。！？!?；;]|\.\s', re.sub(r'https?://\S+', '', row))}
    return found - {''}


def shared(mine, theirs):
    """两篇的句子里一样的，够不够说一篇里有另一篇的内容：有一句十个字以上的，几句不太短的凑起来二十个字，或者占了短短一篇的一半。返回是哪几句。"""
    same = mine & theirs
    size = sorted(map(len, same))
    return same if size and (size[-1] >= 10 or sum(n for n in size if n > 4) >= 20 or sum(map(len, theirs)) <= sum(size) * 2) else set()


class Pairs(dict):
    """每篇的字两两一对，只算一次：长文要和很多篇比。"""
    def of(self, key, found):
        if key not in self:
            self[key] = {line[n:n + 2] for line in found if len(line) > 4 for n in range(len(line) - 1)}
        return self[key]


def alike(one, two):
    """每句都改过，但大半还是那些字。"""
    same = len(one & two)
    return same * 5 >= len(one) + len(two) - same > 0


def parcel(text):
    """正文怎么放进请求：长的压缩了再放，免得超过网站一次能收的。"""
    if len(json.dumps(text, ensure_ascii=False).encode('utf-8')) <= PLAIN:
        return dict(body=text)
    return dict(body_gz=base64.b64encode(gzip.compress(text.encode('utf-8'), 9)).decode('ascii'))


def bodies(call, ids, brief=False):
    """成批读正文：{编号: 资料}。看不到的就没有；旧网站没有这个接口，一篇篇读。brief 只问在不在、在哪儿，不要正文。"""
    found, left, one_by_one = {}, list(dict.fromkeys(ids)), False
    while left:
        batch, left = left[:BATCH], left[BATCH:]
        if not one_by_one:
            try:
                data = call('POST', '/docs/read', dict(ids=batch, **({'brief': True} if brief else {})))['data']
            except Exception as error:
                if getattr(error, 'status', None) not in (404, 405):
                    raise
                one_by_one = True
            else:
                found.update({doc['id']: doc for doc in data['docs']})
                more = [doc_id for doc_id in data.get('more') or [] if doc_id not in found]
                if more and not data['docs']:
                    raise Trouble('网站没有把正文给全，过一会儿再运行一次。')
                left = more + left
                continue
        for doc_id in batch:
            try:
                found[doc_id] = call('GET', f'/docs/{doc_id}')['data']['doc']
            except Exception as error:
                if getattr(error, 'exit_code', None) != 4:
                    raise
    return found


# ---------------- 太长的笔记：线上是一份原件，加一篇说明 ----------------
class Kept:
    """传过的长文各留一份压缩的在设置旁边：线上那篇只是说明，以后改了哪几句、去掉了哪几句，要靠这份来比。"""
    def __init__(self, store, server):
        self.folder = store.with_name('长文') / tidy(server)

    def put(self, number, text):
        write(self.folder / f'{number}.gz', gzip.compress(text.encode('utf-8')), 0o600)

    def get(self, number):
        try:
            return gzip.decompress((self.folder / f'{number}.gz').read_bytes()).decode('utf-8') if number else ''
        except (OSError, EOFError, ValueError):
            return ''

    def clear(self, used):
        for path in self.folder.glob('*.gz'):
            if path.stem not in used:
                path.unlink(missing_ok=True)


def status(call, number):
    """一份原件现在怎么样；没有了就是 None。"""
    try:
        return call('GET', f'/attachments/{number}')['data']
    except Exception as error:
        if getattr(error, 'exit_code', None) != 4:
            raise


def haul(call, name, data, mark, going, keep):
    """把一份原件传上去，返回编号。going 记着传到一半的：文件没再动过，就从断的地方接着传。"""
    import mission_keeper
    old = going.get(name)
    item = status(call, old['file']) if old and old['stamp'] == mark else None
    if not item or item['size'] != len(data) or item['doc_id'] or item['state'] == 'deleted':
        item = call('POST', '/attachments', dict(name=name.rpartition('/')[2], size=len(data)))['data']
        going[name] = dict(file=item['id'], stamp=mark)
        keep()
    if not item.get('here'):
        mission_keeper.send(call, f"/attachments/{item['id']}/bytes", io.BytesIO(data), len(data), item.get('got') or 0)
    return item['id']


def landed(call, entry, scope):
    """上次其实传到了、只是回话丢了的：认回来，不再传一遍。"""
    files, online = entry['files'], {doc['id']: doc for doc in scope.docs}
    for name, one in list(entry['sending'].items()):
        item = status(call, one['file'])
        if not item:
            del entry['sending'][name]
        elif item['doc_id']:
            del entry['sending'][name]
            doc = online.get(item['doc_id'])
            for other in [other for other, known in files.items() if known['id'] == item['doc_id']]:
                del files[other]
            if name in files:
                files[f"{name}/{files[name]['id']}"] = files[name]
            files[name] = dict(id=item['doc_id'], rev=doc['rev'] if doc else 0, stamp=one['stamp'], home=scope.home(doc) if doc else name, file=one['file'])


def identical(call, number, data):
    """线上那份原件和本机的是不是一模一样；还没取到、没法比就是 None。"""
    import mission_keeper
    item = status(call, number)
    if not item or item['size'] != len(data):
        return False
    if not item['here']:
        try:
            call('POST', f'/attachments/{number}/want', {})
        except Exception as error:
            if getattr(error, 'exit_code', None) != 4:
                raise
        return None
    with tempfile.TemporaryFile() as handle:
        mission_keeper.receive(call, f'/attachments/{number}/bytes', handle, item['size'])
        handle.seek(0)
        return handle.read() == data


# ---------------- 成员电脑：自己选的一部分 ----------------
SAYS = dict(new='新的，传上去', push='本机改的，传上去', move='本机改了名，线上跟着改', fetch='线上新的，拿回来', pull='线上改的，拿回来', moved='线上改了名，本机跟着改',
            link='两边一样，认上', clash='两边都改了，没动', twin='名字撞了，没动', blocked='传不了', away='线上看不到了，没动', gone='本机没有了，没动', keep='不传，线上还有',
            stale='线上换了一份长的，本机的没动', far='线上的长文和原件，只列出来，没有下载')
MOVES = ('new', 'push', 'move', 'fetch', 'pull', 'moved', 'link')
FRONT = re.compile(r'\A---[ \t]*\n(.*?)(?:^---[ \t]*$|\Z)', re.S | re.M)
SHARE = re.compile(r'^share[ \t]*:[ \t]*["\']?([^\s"\'#]*)', re.I | re.M)
SHARES = {**dict.fromkeys(('false', 'no', '否', '不'), 'no'), **dict.fromkeys(('all', '全员'), 'all'), **dict.fromkeys(('leads', '主负责人'), 'leads'),
          **dict.fromkeys(('', 'true', 'yes', '是'), '')}


def wish(text):
    """笔记开头的 share 写了什么：no 不传，all、leads 听笔记的，空的跟着文件夹走；None 是认不出。"""
    front = FRONT.match(text)
    found = SHARE.search(front[1]) if front else None
    return SHARES.get(found[1].lower()) if found else ''


def skipped(name, skip):
    path = Path(name)
    return any(part in skip for part in (*path.parts, path.stem, name, *(parent.as_posix() for parent in path.parents)))


def local(folder, skip):
    """文件夹里要对上的笔记：{相对路径: 路径}，特意不传的，和名字认不出来的。"""
    found, kept, odd = {}, set(), []
    for path in sorted(folder.rglob('*.md')):
        rel = path.relative_to(folder)
        if any(part.startswith('.') for part in rel.parts) or path.is_symlink() or not path.is_file():
            continue
        name = unicodedata.normalize('NFC', rel.as_posix())
        if not readable(name):
            odd.append(spelled(name))
        elif skipped(name, skip):
            kept.add(name)
        else:
            found[name] = path
    return found, kept, odd


def place(name):
    folder, _, last = name.rpartition('/')
    return folder, last.removesuffix('.md')


def tidy(part, limit=200):
    """做文件名：不能用的字换掉，太长的截短（按字节，各种系统都放得下）。"""
    part = UNSAFE.sub('-', unicodedata.normalize('NFC', part)).strip(' .')
    return part.encode('utf-8')[:limit].decode('utf-8', 'ignore').strip(' .') or '未命名'


def spread(folder):
    return [tidy(part) for part in folder.split('/') if part not in ('', '.', '..')]


class Scope:
    """本机文件夹对着库里的哪一段。project 是 None 时，最外层每个文件夹是一个项目。"""
    def __init__(self, project, folder='', docs=(), mine=()):
        """mine 是已经对上的 {编号: 相对路径}：对着「待整理」的，理好以后线上挪走了，也还是它。"""
        self.project, self.folder = project, folder.strip('/')
        self.astray = {doc['id']: mine[doc['id']] for doc in docs if doc['id'] in mine and not self.holds(doc)} if self.folder.split('/')[0] == HEAP else {}
        self.docs = [doc for doc in docs if not doc['task_id'] and (doc['id'] in self.astray or self.holds(doc))]
        self.projects = {tidy(doc['project']): doc['project'] for doc in self.docs if doc['project']}
        self.folders = {(doc['project'], '/'.join(spread(doc['folder']))): doc['folder'] for doc in self.docs}

    def holds(self, doc):
        if self.project is None:
            return bool(doc['project'])
        return (doc['project'] or '') == self.project and (doc['folder'] == self.folder or not self.folder or doc['folder'].startswith(self.folder + '/'))

    def home(self, doc):
        """线上的一篇放在本机哪里：不会写到文件夹外面。"""
        if doc['id'] in self.astray:
            return self.astray[doc['id']]
        folder = doc['folder'][len(self.folder):] if self.project is not None else doc['project'].replace('/', '-') + '/' + doc['folder']
        return '/'.join([*spread(folder), tidy(doc['title']) + '.md'])

    def target(self, name):
        """本机的一篇传到哪里：(项目, 文件夹, 标题)；名字换过字的，认回线上原来的写法。"""
        folder, title = place(name)
        project = self.project
        if project is None:
            first, _, folder = folder.partition('/')
            project = self.projects.get(first, first)
        folder = '/'.join(part for part in (self.folder, folder) if part)
        return project, self.folders.get((project, folder), folder), title

    def homes(self, mine):
        """每篇在本机叫什么：{编号: 相对路径}。撞名的后面加编号，已经对上的优先用原名，整理出来的排在最后。"""
        found, taken = {}, set()
        for doc in sorted(self.docs, key=lambda doc: (doc['id'] not in mine, bool(doc.get('source')), doc['id'])):
            name = self.home(doc)
            if name.casefold() in taken:
                name = f"{name.removesuffix('.md')}（资料 {doc['id']}）.md"
            taken.add(name.casefold())
            found[doc['id']] = name
        return found


def audience(to, people=(), everyone=''):
    """给谁看的一句。everyone 是私密项目里的「全员」：项目里的人。"""
    if to == 'all':
        return everyone or '全员'
    return '主负责人' + ('和 ' + '、'.join(one['name'] for one in people) if people else '')


def standing(call, entry):
    """这个文件夹对着的项目现在怎样：名字照网站的写法，私密的记下「全员」是谁。旧网站、还没有的项目就是公开的。"""
    try:
        if entry['project'] is None:
            here = [one for one in call('GET', '/projects')['data']['projects'] if one['private']]
        else:
            here = [call('GET', '/project?' + urllib.parse.urlencode(dict(name=entry['project'], brief=1)))['data']['project']] if entry['project'] else []
            entry['project'] = here[0]['name'] if here else entry['project']
    except Exception as error:
        if getattr(error, 'status', None) != 404:
            raise
        here = []
    entry['crowds'] = {tidy(one['name']): f"「{one['name']}」里的人" for one in here if one['private']}


def given(entry, name, to=None, people=None):
    """这一篇传上去给谁看。name 是它在文件夹里的位置：对着全部项目时，最外层的文件夹是项目。"""
    top = tidy(entry['project']) if entry['project'] is not None else name.partition('/')[0]
    return audience(to or entry['to'], (entry.get('people') or []) if to is None else people or [], entry.get('crowds', {}).get(top, ''))


def said(note, who, seen):
    """停下来问的那句话：给谁看随时会变，说的时候再填。"""
    return note.replace('{to}', who).replace('{seen}', seen).replace('{share}', 'leads' if who.startswith('主负责人') else 'all')


def real(name):
    """记着的名字去掉后面的编号：被别的一篇占了名字、自己又没对上的，记成「名字/编号」。"""
    return re.sub(r'\.md/\d+$', '.md', name)


def wider(to, seen):
    """要传给的人（to），是不是比原来能看的（seen）多。"""
    return seen != '全员' and to != seen and not (to == '主负责人' and (seen.startswith('主负责人') or seen.endswith('」里的人')))


def remember(held, why, seen, words, source=None):
    """停着的那篇没了、那几句删了，句子还记着：说不定挪到别的笔记里去了。source 是原来那篇的编号。"""
    if words:
        one = held.setdefault(f'{why} {source}' if source else why, dict(seen=seen, words=[], note=why, source=source))
        one['words'] = sorted({*one['words'], *words})


def recheck(call, entry, online):
    """停着的里面，原来那篇后来改了给谁看：照现在的算；已经给全员的不用再问。"""
    waiting = [one for memory in (entry['asked'], entry['held']) for one in memory.values() if one.get('source')]
    there = {**online, **(bodies(call, [one['source'] for one in waiting if one['source'] not in online], True) if waiting else {})}
    for one in waiting:
        one['seen'] = there.get(one['source'], one).get('seen_by', one['seen'])
    for memory in (entry['asked'], entry['held']):
        for key in [key for key, one in memory.items() if one['seen'] == '全员']:
            del memory[key]


def question(call, folder, entry, scope, going, fresh, others, copies):
    """要传给更多人的里面，有没有只给部分人看的内容：改名又改了内容、另存、拆开、盖在别的名字上、互换了名字，不猜是哪一种，停下来问。
    going 是要传的 (那一步, 给谁, 新添的句子)；fresh 是新冒出来、这次还传不了的 {名字: 时间和大小}。
    问过的记在 asked 里，那几句还在就一直等着：那篇自己的改动这时可能已经传上去了，再比就比不出来。写明给谁看才放行。"""
    asked, shut = entry['asked'], entry['shut']

    def hold(name, mark, seen, words, note, source=None):
        asked[name] = dict(stamp=mark, seen=seen, words=sorted(words), note=note, source=source)

    waiting = [*asked.values(), *(dict(one, note=one.get('note') or note) for note, one in entry['held'].items())]     # 停着的可能互换了名字、删了又写在别处，记下的句子在哪篇里都算
    for step, who, words in going:
        own = asked.get(step['file'])
        one = own if own and (not own['words'] or words & set(own['words'])) else next((one for one in waiting if shared(words, set(one['words'])) and wider(who, one['seen'])), None)
        if one and wider(who, one['seen']):
            hold(step['file'], step['mark'], one['seen'], one['words'], one['note'], one.get('source'))
            step.update(kind='blocked', note=said(one['note'], who, one['seen']))
        elif own := asked.pop(step['file'], None):
            remember(entry['held'], own['note'], own['seen'], own['words'], own.get('source'))
    seens = {int(number): one['seen'] for memory in (*(other.get('shut', {}) for _, other in others), shut) for number, one in memory.items()}
    seens.update((doc['id'], doc['seen_by']) for doc in scope.docs)
    aims = {*(who for _, who, _ in going), *(given(entry, name) for name in fresh)}
    guard = {number: seen for number, seen in seens.items() if any(wider(who, seen) for who in aims)}
    here, whole = {}, {}                              # 本机现在的：{编号: (正文, 是不是没动过)}；是长文的，线上那份原件的编号
    for root, one in ((folder, entry), *others) if guard else ():
        for name, known in one['files'].items():
            if known['id'] in guard:
                whole[known['id']] = known.get('file')
                with suppress(OSError, UnicodeError):
                    here[known['id']] = read(Path(root) / name), stamp(Path(root) / name) == known['stamp']
    guided = {doc['id'] for doc in scope.docs if (doc.get('tidy') or {}).get('state') in ('done', 'stale')}      # 有导读的，本机没动过也要取：抄的可能是导读里的话
    listed = {doc['id'] for doc in scope.docs}                   # 收起来的不在里面，也去取一次：导读还在
    there, pairs = bodies(call, [number for number in guard if number in guided or number not in listed or not here.get(number, ('', False))[1]]) if guard else {}, Pairs()
    for number, seen in guard.items():
        memory, doc, (text, same) = shut.get(str(number), {}), there.get(number), here.get(number, ('', False))
        if memory and doc and (heard := lines(told(dict(doc, body='')))):      # 导读会重写，见过的都记着
            memory['guide'] = sorted({*memory.get('guide', ()), *heard})
        theirs = lines(text) | lines(told(doc) if doc else '') | set(memory.get('words', ())) | set(memory.get('guide', ()))
        if not same:                                  # 长文在线上只有一篇说明，原来的句子看留底
            theirs |= lines(copies.get(whole.get(number) or memory.get('file')))
        name, seen = doc['title'] if doc else memory.get('name') or f'资料 {number}', doc['seen_by'] if doc else seen
        blind = bool(memory) and not doc and not same and not memory.get('words') and not memory.get('told')   # 线上看不到了，本机也没有原样的，没法比
        for step, who, words in going:
            if step['kind'] == 'blocked' or step.get('id') == number or not wider(who, seen):
                continue
            found = shared(words, theirs) or (words if not same and alike(pairs.of(step['file'], words), pairs.of(number, theirs)) else set())
            if found and not doc and not blind and number not in {one['id'] for one in scope.docs}:     # 记着的是上次对的时候，别的文件夹里的：要停之前先看它现在给谁看
                if fresh_look := bodies(call, [number], True).get(number):
                    doc, name, seen = fresh_look, fresh_look['title'], fresh_look['seen_by']
                if not wider(who, seen):
                    continue
            if found:
                note = f'里面有「{name}」的内容，那篇只给{{seen}}看，这篇要给{{to}}看'
            elif blind and step['kind'] == 'new':
                found, note = words, f'「{name}」线上看不到了，它只给{{seen}}看，这篇说不定是它改的'
            else:
                continue
            note += '。真要给，就在开头写明 share: {share}；弄混了名字就改回去'
            step.update(kind='blocked', note=said(note, who, seen))
            hold(step['file'], step['mark'], seen, found, note, number)
        if blind and (fresh or any(step['file'] in asked for step, _, _ in going)):     # 这一批都问到了，以后新写的不再为它停
            memory['told'] = True
            for other, mark in fresh.items():
                if other not in asked and wider(given(entry, other), seen):
                    hold(other, mark, seen, (), f'「{name}」线上看不到了，它只给{{seen}}看，这篇说不定是它改的。真要给别人，就在开头写明 share: all 或者 share: leads', number)
    held = [(step, words) for step, _, words in going if step['kind'] == 'blocked']
    for source, theirs in held:                       # 从停着的那几篇里抄出来、拆出来的，也停
        seen = asked[source['file']]['seen']
        for step, who, words in going:
            if step['kind'] != 'blocked' and wider(who, seen) and (found := shared(words, theirs)):
                note = f"和停着的「{place(source['file'])[1]}」有一样的内容。真要给{{to}}看，就在开头写明 share: {{share}}"
                step.update(kind='blocked', note=said(note, who, seen))
                hold(step['file'], step['mark'], seen, found, note, asked[source['file']].get('source'))
                held.append((step, words))


def told(doc):
    """一篇里所有能读的：正文，加上图书管理员写的导读。"""
    guide = doc.get('guide') or {}
    return '\n'.join([doc['body'], guide.get('summary') or '', *(point['text'] for point in guide.get('points') or ())])


def plan(call, folder, entry, mine, others, copies):
    """两边比一遍，列出每篇该怎么办；不改任何东西。others 是这台电脑上别的文件夹：(文件夹, 记着的)。"""
    entry.setdefault('asked', {})
    entry.setdefault('sending', {})                   # 传到一半的长文
    entry.setdefault('held', {})                      # 停下来问过、后来文件没了的那几句
    entry.setdefault('shut', {})                      # 对过的里面只给部分人看的：线上看不到了、本机哪个文件都不是它了，也记着
    files, people = entry['files'], entry.get('people') or []
    standing(call, entry)
    rules = call('GET', '/docs/rules')['data']
    query = '' if entry['project'] is None else '?' + urllib.parse.urlencode(dict(project=entry['project']))
    every = call('GET', '/docs' + query)['data']['docs']
    scope = Scope(entry['project'], entry.get('folder', ''), every, {known['id']: real(name) for name, known in files.items()})
    online = {doc['id']: doc for doc in scope.docs}
    landed(call, entry, scope)
    tracked = {known['id']: name for name, known in files.items()}
    homes = scope.homes(tracked)
    exact, folded = {name: doc_id for doc_id, name in homes.items()}, {name.casefold(): doc_id for doc_id, name in homes.items()}
    found, kept, odd = local(folder, entry['skip'])
    steps, matched, unsure, going, fresh, made = [], set(), [], [], {}, 0
    for name, known in files.items():
        seen = online[known['id']]['seen_by'] if known['id'] in online else None
        if seen and seen != '全员':
            heard = entry['shut'].get(str(known['id']), {}).get('guide')
            entry['shut'][str(known['id'])] = dict(seen=seen, name=place(name)[1], **({'file': known['file']} if known.get('file') else {}), **({'guide': heard} if heard else {}))
        elif seen:
            entry['shut'].pop(str(known['id']), None)

    def add(kind, name, note='', **more):
        steps.append(dict(kind=kind, file=name, note=note, **more))

    for name in odd:
        add('blocked', name, '文件名不是正常的文字（多半是旧压缩包里来的），改个名字再传')
    marks = {}
    for name, path in found.items():
        with suppress(OSError):
            marks[name] = stamp(path)
    was = {new: old for old, new in renamed({name: (name, known['stamp']) for name, known in files.items() if name not in kept}, marks).items()}
    left = {old: new for new, old in was.items()}     # 原来叫这个的，现在到了别处：这个名字上的是新写的
    before = {name: known for name, known in files.items() if name not in kept and (name not in found or name in was)}
    asked, at = entry['asked'], {tuple(mark): name for name, mark in marks.items()}
    for name in [name for name in asked if name not in marks]:      # 停下来问过的，改了名也还是它
        one = asked.pop(name)
        if tuple(one['stamp']) in at:
            asked.setdefault(at[tuple(one['stamp'])], one)
        else:
            remember(entry['held'], one['note'], one['seen'], one['words'], one.get('source'))
    recheck(call, entry, online)

    def send(kind, name, text, want, note='', whole=False, **more):
        """能传就列成要传的，不能传的写明为什么。太长的，和线上已经是原件的（whole），当原件传。"""
        whole = whole or len(text.strip()) > rules['limit']
        why = trouble(text, dict(rules, limit=float('inf')) if whole else rules)
        if whole and marks[name0][1] > WHOLE:
            why = f'超过 {WHOLE >> 20} MB，拆小一点再传'
        if whole:
            note = '，'.join(part for part in ('太长，当原件传，图书管理员会整理' if kind == 'new' or len(text.strip()) > rules['limit'] else '线上是原件，换一份新的', note) if part)
        add('blocked' if why else kind, name, why or note, **more, **({} if why else dict(text=text, mark=marks[name0], whole=whole, **want)))
        return not why

    def settled(name, text, path):
        """「待整理」里的一篇，线上早就有、理好挪走了（换了电脑，或者断开又重新对）：同一个项目里同名、内容也一样的就是它，不再传一遍。"""
        project, at, title = scope.target(name)
        for doc in every if at.split('/')[0] == HEAP else ():
            if (doc['project'] == project and tidy(doc['title']) == title and doc['folder'].split('/')[0] != HEAP and not doc['task_id'] and not doc.get('source')
                    and doc['id'] not in tracked and homes.get(doc['id']) not in found):
                if identical(call, doc['file'], path.read_bytes()) is not False if doc.get('file') else flat(bodies(call, [doc['id']]).get(doc['id'], {}).get('body', '')) == flat(text):
                    return doc

    for name0, path in found.items():
        name, old = name0, was.get(name0)
        known = files[old] if old else None if name in left else files.get(name)
        if known:
            matched.add(known['id'])
        else:
            fresh[name] = marks.get(name)
        try:
            text = read(path)
            if stamp(path) != marks.get(name):
                add('clash', name, '刚才又改了，再运行一次')
                continue
        except (OSError, UnicodeError):
            add('blocked', name, '读不出来，要是 UTF-8 文本')
            continue
        share, doc = wish(text), online.get(known['id']) if known else None
        if share:
            asked.pop(name, None)
            fresh.pop(name, None)
        if share == 'no':
            kept.add(name)
            if doc:
                add('keep', name, f"不想留在线上就 mission vault put-away {doc['id']}", id=doc['id'])
            continue
        if share is None:
            add('blocked', name, '开头的 share 认不出来，只认 false、leads、all')
            continue
        if known and not doc:
            add('away', name, '', id=known['id'], text=text, changed=marks[name0] != known['stamp'], **(dict(old=old) if old else {}))
            continue
        if not known:
            doc_id = exact.get(name) or folded.get(name.casefold())
            if doc_id and (tracked.get(doc_id) in found or tracked.get(doc_id) in kept or homes[doc_id] != name and homes[doc_id] in found):
                doc_id = None
            doc = online.get(doc_id) or settled(name, text, path)
        if not doc:
            to = share or entry['to']
            who = given(entry, name, to, [] if share else people)
            if name in left and not share and wider(who, seen := entry['shut'].get(str(files[name]['id']), {}).get('seen', '全员')):
                asked.setdefault(name, dict(stamp=marks[name], seen=seen, words=[], source=files[name]['id'], note=f"这个名字原来是只给{{seen}}看的那篇，它现在叫「{place(left[name])[1]}」了。这篇要给谁看，在开头写明：share: leads 或者 share: all"))
            if entry['project'] is None and '/' not in name:
                add('blocked', name, '最外层的文件夹是项目，把它放进一个项目的文件夹里')
            elif send('new', name, text, dict(to=to, people=[] if share else people), who=who) and not share:
                going.append((steps[-1], who, lines(text)))
                fresh.pop(name)
            continue
        fresh.pop(name, None)
        matched.add(doc['id'])
        want = dict(to=share, people=[]) if share and (share == 'leads') != bool(doc.get('closed')) else {}   # 跟着私密项目的，closed 是假的
        if known:
            home, base = homes[doc['id']], known.get('home') or homes[doc['id']]
            other = exact.get(name) or folded.get(name.casefold())
            if old and other not in (None, doc['id']):
                add('clash', name, f'这是原来的 {old}，可是线上另有一篇叫这个（资料 {other}）。换个名字再运行', id=doc['id'], old=old)
                continue
            if old and home != name:
                if home == base or mine:
                    add('move', name, f'原来叫 {old}', old=old, id=doc['id'])
                else:
                    add('clash', name, f'两边都改了名，线上叫 {home}。本机改成一样的，或者加 --mine 用本机的', id=doc['id'], old=old)
                    continue
            elif old:
                add('link', name, '', old=old, id=doc['id'], rev=known['rev'], mark=known['stamp'], original=known.get('file'))
            elif home != base and home != name and HEAP in base.split('/')[:-1] and HEAP not in home.split('/')[:-1]:
                known['home'] = home        # 图书管理员理好挪走的，本机的不跟着挪
            elif home != base and home != name:
                if (folder / home).exists() and not same_file(folder / home, path):
                    add('clash', name, f'线上改名叫 {home}，本机已经有一篇叫这个的。把本机的 {home} 改个名字，再运行两次', id=doc['id'])
                    continue
                add('moved', home, f'原来叫 {name}', old=name, id=doc['id'])
                name = home
            same, changed = known['rev'] == doc['rev'], marks[name0] != known['stamp']
            if same and not changed and known.get('file') == doc.get('file'):
                continue
            if not changed and not known.get('file') and not doc.get('file'):
                add('pull', name, f"{'图书管理员更新' if doc.get('made') else doc['writer'] + ' 改'}到了第 {doc['rev']} 版", id=doc['id'])
                continue
        far, near = doc.get('file'), known.get('file') if known else None
        if far or near:                               # 线上那篇只是说明，不拿它和本机的比，更不拿它盖掉本机的：只看原件换没换过
            changed = not known or marks[name0] != known['stamp']
            if known and near == far:
                known['rev'] = doc['rev']             # 说明改了几版都没关系
                if not changed:
                    continue
            elif known and not changed:
                add('stale', name, f"{doc['writer']} 传的。看新的：{fetched(far, name)}，要用它就换掉本机这份" if far else f"现在是一篇普通的。看线上的：mission vault read {doc['id']}", id=doc['id'])
                continue
            else:
                same = identical(call, far, path.read_bytes()) if far else False
                if same and not want:
                    add('link', name, id=doc['id'], rev=doc['rev'], mark=marks[name0], text=text, original=far)
                    continue
                if not same and not (mine and near):
                    how = ('正在把线上那份取回来比，过一会儿再运行一次' if same is None else
                           f"要合在一起，先把线上那份下载到别处：{fetched(far, name)}。" + ('并好后加 --mine 用本机的' if near else '不是同一件事就换个名字') if far else
                           f"线上现在是一篇普通的：mission vault read {doc['id']}。并好后加 --mine 用本机的")
                    add('clash' if known else 'twin', name, how if known or same is None else f"资料 {doc['id']} 是一份长文原件，{doc['writer']} 传的。{how}", id=doc['id'])
                    continue
            over = f"换掉线上的，{'那份原件过 7 天清掉' if far else '旧版还能找回'}" if near != far else ''
            if send('push', name, text, want, over, whole=True, id=doc['id'], rev=doc['rev'], **(dict(who=given(entry, name, want['to'])) if want else {})) and not share:
                going.append((steps[-1], doc['seen_by'], lines(text) - lines(copies.get(near))))
            continue
        unsure.append((name0, name, text, doc, want, known))

    texts = bodies(call, [doc['id'] for _, _, _, doc, _, _ in unsure])
    for name0, name, text, doc, want, known in unsure:
        number, there, base = doc['id'], texts.get(doc['id']), given(entry, name)
        if not there:
            add('away', name, '刚刚收起来了，或者不再给你看', id=number)
        elif flat(there['body']) == flat(text) and not want:
            add('link', name, id=number, rev=there['rev'], mark=marks[name0])
        elif not known and doc.get('source') and not entry.get('made'):
            add('twin', name, f'图书管理员整理出来的一篇也叫这个（资料 {number}），换个名字就能传', id=number)
        elif mine and not known and not wish(text) and wider(doc['seen_by'], base):
            add('twin', name, f"线上有一篇同名的（资料 {number}），{doc['seen_by']}看得到，这个文件夹只传给{base}。换个名字；真要换掉它，就在开头写明 share: {'all' if doc['seen_by'] == '全员' else 'leads'}", id=number)
        elif mine or known and known['rev'] == there['rev'] or flat(there['body']) == flat(text):
            over = not (known and known['rev'] == there['rev'] or flat(there['body']) == flat(text))
            if send('push', name, text, want, f"用本机的换掉第 {there['rev']} 版，旧版还能找回" if over else '', id=number, rev=there['rev'],
                    **(dict(who=given(entry, name, want['to'])) if want else {})) and not wish(text):
                going.append((steps[-1], doc['seen_by'], lines(text) - lines(there['body'])))
        else:
            how = f"看线上的：mission vault read {number}。并好后加 --mine 用本机的"
            add('clash' if known else 'twin', name, f"线上是第 {there['rev']} 版。{how}" if known else f"线上有一篇同名的（资料 {number}），内容不一样。{how}，或者改个名字", id=number)

    question(call, folder, entry, scope, going, fresh, others, copies)
    for name, known in before.items():
        if name not in left and known['id'] not in matched and known['id'] in online:
            matched.add(known['id'])
            add('gone', real(name), f"线上还在。不要了就 mission vault put-away {known['id']}；想拿回来，加 --forget 断开再重新对一次", id=known['id'])
    for number, name in homes.items():
        if number in matched or number in tracked or name in kept or skipped(name, entry['skip']):
            continue
        if online[number].get('source') and not entry.get('made'):
            made += 1
        elif online[number].get('file'):
            kind = Path(online[number].get('file_name') or '.md').suffix        # 照片、PDF 按原来的样子说，别写成 .md
            add('far', name if kind == '.md' else name.removesuffix('.md') + kind, f"{online[number]['writer']} 传的，资料 {number}", id=number, original=online[number]['file'])
        elif (folder / name).exists() or not inside(folder, folder / name):
            add('blocked', name, f'本机这个位置有别的了，没有拿回资料 {number}。把本机的 {name} 改个名字再运行')
        else:
            add('fetch', name, '图书管理员整理的' if online[number].get('made') else f"{online[number]['writer']} 写的", id=number)
    lost = [step for step in steps if step['kind'] == 'away' and not step['note']]
    there = bodies(call, [step['id'] for step in lost], True) if lost else {}
    for step in lost:
        step['note'], gone = whereabouts(step['id'], there.get(step['id']))
        if gone and (memory := entry['shut'].get(str(step['id']))):     # 以后没法和线上比了，记下本机这份里的句子
            memory['words'] = sorted(lines(step['text']) | set(memory.get('words', ())))
        if not gone and step.get('changed'):
            step['note'] += '。本机后来改的没有传'
    steps.sort(key=lambda step: step['kind'] != 'move')       # 先把名字让出来，再传占了那个名字的
    return steps, scope, homes, made


def fetched(number, name):
    return f"mission attachment get {number} --out '{place(name)[1]}（线上）.md'"


def whereabouts(number, doc):
    """清单里没有的一篇哪去了：(说给人听的, 是不是真的再也读不到)"""
    if not doc:
        return f'资料 {number} 不在了，或者不再给你看。本机的留着，不会再传', True
    if doc.get('shelved'):
        return f'资料 {number} 收起来了，放回来用 mission vault put-away {number} --back', False
    return f"资料 {number} 挪到了 {'/'.join(part for part in (doc['project'] or '未归项目', doc['folder']) if part)}", False


def apply(call, folder, entry, steps, scope, homes, keep, copies):
    """照单子做；被网站拒绝的改成「传不了」，其余照常。每做完一篇就记下来。"""
    files = entry['files']
    texts = bodies(call, [step['id'] for step in steps if step['kind'] in ('fetch', 'pull')])
    tracked = {known['id']: known for known in files.values()}
    def track(name, known):
        for other in [other for other, one in files.items() if one['id'] == known['id']]:
            del files[other]
        if name in files:                             # 占着这个名字的另一篇还没对上，换个地方记着，不然下次会当成新的
            files[f"{name}/{files[name]['id']}"] = files[name]
        files[name] = known
        keep()

    def record(name, doc, mark, original=None):
        track(name, dict(id=doc['id'], rev=doc['rev'], stamp=mark, home=homes.get(doc['id']) or (scope.home(doc) if 'folder' in doc else name), **({'file': original} if original else {})))
        seen = doc.get('seen_by') or next((one['seen_by'] for one in scope.docs if one['id'] == doc['id']), '全员')
        if seen != '全员':
            heard = entry['shut'].get(str(doc['id']), {}).get('guide')
            entry['shut'][str(doc['id'])] = dict(seen=seen, name=doc.get('title') or place(name)[1], **({'file': original} if original else {}), **({'guide': heard} if heard else {}))

    for step in steps:
        kind, name, path = step['kind'], step['file'], folder / step['file']
        step['done'] = False
        try:
            if kind in ('new', 'push'):
                number = None
                if step['whole']:
                    data = path.read_bytes()
                    if stamp(path) != step['mark']:
                        step.update(kind='clash', note='刚才又改了，再运行一次')
                        continue
                    number = haul(call, name, data, step['mark'], entry['sending'], keep)
                    copies.put(number, step['text'])
                data = dict(dict(file=number) if number else parcel(step['text']), **({'to': step['to'], 'people': [one['id'] for one in step['people']]} if 'to' in step else {}))
                if kind == 'push':
                    data.update(id=step['id'], rev=step['rev'])
                else:
                    data.update(zip(('project', 'folder', 'title'), scope.target(name)))
                doc = call('POST', '/docs', data)['data']['doc']
                entry['sending'].pop(name, None)
                record(name, doc, step['mark'], number)
                step['id'] = doc['id']
            elif kind == 'move':
                new, was = (dict(zip(('project', 'folder', 'title'), scope.target(one))) for one in (name, step['old']))
                data = call('POST', f"/docs/{step['id']}/move", {key: new[key] for key in new if new[key] != was[key]})['data']
                doc, known = data.get('doc') or {}, tracked[step['id']]
                current = next(one for one in scope.docs if one['id'] == step['id'])
                track(name, dict(known, rev=doc.get('rev', known['rev']) if known['rev'] == current['rev'] else known['rev'], home=scope.home(doc) if 'folder' in doc else name))
                if data.get('linked'):
                    step['note'] += '。' + '、'.join(f"「{one['title']}」" for one in data['linked'][:5]) + '里写的还是旧名字，那里的链接要跟着改'
            elif kind == 'moved':
                source = folder / step['old']
                if not inside(folder, path) or path.exists() and not same_file(source, path):
                    step.update(kind='clash', note=f"线上改名叫 {name}，本机这个位置有别的了")
                    continue
                path.parent.mkdir(parents=True, exist_ok=True)
                os.rename(source, path)
                track(name, dict(tracked[step['id']], home=name))
                bare(source.parent, folder)
            elif kind in ('fetch', 'pull'):
                doc = texts.get(step['id'])
                if not doc:
                    step.update(kind='away', note='刚刚收起来了，或者不再给你看')
                    continue
                if kind == 'pull' and (name not in files or stamp(path) != files[name]['stamp']) or kind == 'fetch' and path.exists():
                    step.update(kind='clash', note='刚才本机又改了，再运行一次')
                    continue
                if kind == 'fetch' or flat(read(path)) != flat(doc['body']):     # 只是换过名字的，不重写
                    write(path, doc['body'] + '\n')
                record(name, doc, stamp(path))
            elif kind == 'link':
                if 'text' in step:
                    copies.put(step['original'], step['text'])
                record(name, step, step['mark'], step.get('original'))
            elif kind == 'away' and 'old' in step:   # 改了名也记得是它，不会当成新的再传
                track(name, tracked[step['id']])
            step['done'] = kind in MOVES
        except OSError as error:
            step.update(kind='blocked', note=f'本机写不进去（{error.strerror or type(error).__name__}）')
        except Exception as error:
            if getattr(error, 'exit_code', None) != 4 and not isinstance(error, Trouble):
                raise
            step.update(kind='blocked', note=str(error))


def bare(folder, root):
    """空下来的文件夹去掉，一直往上到 root 为止。"""
    while folder != root and folder.is_relative_to(root):
        try:
            folder.rmdir()
        except OSError:
            return
        folder = folder.parent


def where(call, at):
    """「项目/文件夹」拆成两样。项目名里可能有斜杠，先认线上有的、最长的；「/」是全部项目。"""
    at = '/'.join(part.strip() for part in at.split('/') if part.strip())
    if not at:
        return dict(project=None, at_folder='')
    names = {doc['project'] for doc in call('GET', '/docs?' + urllib.parse.urlencode(dict(at=at)))['data']['docs'] if doc['project']}
    project = max((name for name in names if at == name or at.startswith(name + '/')), key=len, default=at.split('/')[0])
    return dict(project=project, at_folder=at[len(project) + 1:])


def place_text(entry):
    return '/' if entry['project'] is None else '/'.join(part for part in (entry['project'], entry.get('folder')) if part)


def spell(project):
    """同一个项目，大小写写得不一样也认得出来。"""
    return project if project is None else project.casefold()


def sync(call, server, store, folder=None, yes=False, mine=False, forget=False, **now):
    """返回每个文件夹的单子。不写文件夹就把记住的都对一遍。now 是这次写明的 project、at_folder、to、people、skip、made，没写的照记住的。"""
    if not yes and not forget:
        return _sync(call, server, store, folder, False, mine, False, now)
    store.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with alone(store.with_suffix('.lock'), '这台电脑上另一个同步正在跑，等它完了再运行。'):
        return _sync(call, server, store, folder, yes, mine, forget, now)


def _sync(call, server, store, folder, yes, mine, forget, now):
    state = load(store)
    mapped = state.setdefault(server, {})
    keep = lambda: write(store, json.dumps(state, ensure_ascii=False, indent=1), 0o600)
    if folder:
        root = Path(folder).expanduser().resolve()
        if forget:
            found = mapped.pop(str(root), None)
            if found:
                keep()
            return dict(sync=[], forgot=bool(found))
        if not root.is_dir():
            raise Trouble(f'没有这个文件夹：{root}')
        old = mapped.get(str(root))
        if not old:
            near = next((other for other in mapped if root.is_relative_to(other) or Path(other).is_relative_to(root)), None)
            if near:
                raise Trouble(f'这个文件夹和已经对过的 {near} 套在一起，同一篇会传两份。只留一个，另一个用 --forget。')
            if 'project' not in now:
                raise Trouble('第一次要写 --at，说明对着库里的哪里，例如 --at 仓库盘点 或 --at 仓库盘点/现场；--at / 表示最外层每个文件夹是一个项目。')
            old = dict(project=now['project'], folder=now.get('at_folder', ''), to=now.get('to') or ('leads' if now.get('people') else 'all'), people=now.get('people', []), skip=now.get('skip') or [], made=bool(now.get('made')), files={})
        elif 'project' in now and (spell(now['project']), now.get('at_folder', '')) != (spell(old['project']), old.get('folder', '')):
            raise Trouble(f'这个文件夹已经对着 {place_text(old)} 了。要换地方，先用 --forget 断开，再重新对。')
        else:
            old = dict(old, **{key: now[key] for key in ('to', 'people', 'skip', 'made') if now.get(key) is not None})
        mapped[str(root)] = old
        wanted = [str(root)]
    else:
        wanted = list(mapped)
        for entry in mapped.values() if now.get('made') is not None else ():
            entry['made'] = now['made']
    result, copies = [], Kept(store, server)
    for key in wanted:
        entry, root = mapped[key], Path(key)
        entry.setdefault('to', 'all')   # 0.6.0 记下的都是传给全员的
        shown = lambda: dict(folder=key, project=entry['project'], at=place_text(entry),
                             to=given(entry, '') + ('（私密项目里的只给项目里的人）' if entry['project'] is None and entry['to'] == 'all' and entry.get('crowds') else ''))
        if not root.is_dir():
            result.append(dict(shown(), steps=[], missing=True))
            continue
        if yes:
            sweep(root)
        steps, scope, homes, made = plan(call, root, entry, mine, [(other, mapped[other]) for other in mapped if other != key], copies)
        if yes:
            keep()
            try:
                apply(call, root, entry, steps, scope, homes, keep, copies)
            except Exception as error:
                error.steps = steps
                raise
            finally:
                keep()
        hide = ('text', 'mark', 'people', 'to', 'done', 'whole', 'original', 'changed')
        result.append(dict(shown(), made=made, steps=[{k: v for k, v in step.items() if k not in hide} for step in steps]))
    if yes:
        copies.clear({str(one.get('file')) for entry in mapped.values() for part in ('files', 'shut', 'sending') for one in entry.get(part, {}).values()})
    return dict(sync=result, done=yes)


def carry(call, server, store, project):
    """做这个项目的事，它的笔记也跟着走：对过的文件夹顺手对一遍。没对成也不影响前面办好的事，只说一声。"""
    done, left = dict(sent=0, fetched=0, left=[]), []
    tell = lambda file, note: left.append(dict(file=file, note=note))

    def count(steps):
        for step in steps:
            if step['kind'] in ('new', 'push', 'move'):
                done['sent'] += 1
                if step['kind'] == 'new':
                    done['to'] = sorted({*done.get('to', ()), step['who']})
            elif step['kind'] in ('fetch', 'pull', 'moved'):
                done['fetched'] += 1

    try:
        pairs = load(store).get(server, {})
    except (Trouble, OSError) as error:
        return dict(done, left=[dict(file=str(store), note=str(error))])
    folders = [key for key, entry in pairs.items() if entry['project'] is None or spell(entry['project']) == spell(project)]
    if not folders:
        return dict(next=f'这台电脑还没有对上「{project}」的笔记文件夹。对一次，以后发任务、记进展时就自动跟着走：mission vault sync <本机文件夹> --at {project}')
    for folder in folders:
        try:      # 整个空了、打不开，多半是硬盘没挂上：一句话说完，不一篇篇劝人收起来
            why = '现在是空的' if not any(Path(folder).iterdir()) and pairs[folder].get('files') else ''
        except OSError as error:
            why = '不在了' if isinstance(error, FileNotFoundError) else '打不开'
        if why:
            tell(folder, f'文件夹{why}，没有动线上的')
            continue
        try:
            items = sync(call, server, store, folder, True)['sync']
        except Exception as error:   # 任务那边已经写好了，这里不能让人以为没写成
            count([step for step in getattr(error, 'steps', ()) if step.get('done')])
            if getattr(error, 'exit_code', None) == 5:
                tell(folder, '网断了，没有对完。做好的都记下了，下次会接着来，不会重复传')
                break
            tell(folder, str(error) if isinstance(error, (Trouble, OSError)) or hasattr(error, 'exit_code') else '没有对完，再运行一次 mission vault sync --yes')
            continue
        for item in items:
            count(item['steps'])
            for step in item['steps']:
                if step['kind'] not in (*MOVES, 'keep', 'far'):
                    tell(step['file'], step['note'] or SAYS[step['kind']])
    return dict(done, left=left[:5], **(dict(more=len(left) - 5) if len(left) > 5 else {}))


# ---------------- 把文件扔进来 ----------------
def gather(paths, folder):
    """要扔的文件：[(路径, 放进哪个文件夹)]。文件夹里的照原来的样子放，点开头的和链接不要。"""
    found = []
    for path in paths:
        if path.is_dir():
            found += [(one, '/'.join([folder, path.name, *one.relative_to(path).parent.parts])) for one in sorted(walk(path))]
        elif path.is_file():
            found.append((path, folder))
        else:
            raise Trouble(f'没有这个文件：{path}')
    return found


def drop(call, server, store, paths, at='', to='', people=()):
    """什么文件都能扔，原样当原件传；图书管理员读完再起名字、归类、整理。记着传到哪了，断了再运行一次会接着来。"""
    store.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    log = store.with_name('drops.json')
    with alone(log.with_suffix('.lock'), '这台电脑上正有一批在传，等它完了再运行。'):
        return _drop(call, server, store, log, [Path(path).expanduser().resolve() for path in paths], at, to, list(people))


def _drop(call, server, store, log, paths, at, to, people):
    from mission_librarian import extract
    spot = where(call, at)
    if not spot['project']:
        raise Trouble('写上是哪个项目的，例如 --at 仓库盘点。放在项目里的哪里不用管。')
    entry = dict(project=spot['project'], files={}, shut={}, asked={}, held={}, to=to or ('leads' if people else 'all'), people=people)
    standing(call, entry)
    project, folder, to = entry['project'], spot['at_folder'] or HEAP, entry['to']
    state, result = load(log), []
    going = state.setdefault(server, {})
    for key in [key for key, one in going.items() if time.time() - one.get('at', 0) > 30 * 86400]:
        del going[key]
    keep = lambda: write(log, json.dumps(state, ensure_ascii=False, indent=1), 0o600)
    rules = dict(call('GET', '/docs/rules')['data'], limit=float('inf'))
    scope = Scope(project, '', call('GET', '/docs?' + urllib.parse.urlencode(dict(project=project)))['data']['docs'])
    taken = {(doc['folder'], doc['title']) for doc in scope.docs}
    steps, sending = [], []
    for path, goal in gather(paths, folder):
        step = dict(kind='new', file=str(path), note='', folder=goal, key=f'{project}/{goal}\n{path}')
        steps.append(step)
        try:
            step['mark'] = stamp(path)
            why = '是空的' if not step['mark'][1] else f'超过 {WHOLE >> 20} MB，拆小一点再传' if step['mark'][1] > WHOLE else ''
            text = '' if why else prose(path.read_bytes())
        except OSError:
            why, text = '读不出来', ''
        if not readable(path.name):
            why = '文件名不是正常的文字，改个名字再传'
        note = path.suffix.lower() in PROSE
        share = wish(text) if text and note else ''
        why = why or (trouble('|' + text, rules) if text and text.strip() else '') or ('开头写了 share: false' if share == 'no' else '开头的 share 认不出来，只认 false、leads、all' if share is None else '')
        if why:
            step.update(kind='blocked', note=why)
            continue
        step.update(to=share or to, people=[] if share else people)
        step['who'], old = given(entry, '', step['to'], step['people']), going.get(step['key'])
        item = status(call, old['file']) if old and old['stamp'] == step['mark'] else None
        if item and item['doc_id']:                   # 上次传过了，文件没再动过
            step.update(kind='same', id=item['doc_id'], note=f"已经传过了，资料 {item['doc_id']}")
            continue
        if not share and step['who'] != '主负责人':     # 给更多人看的，Word 这些也读出来查一遍
            sending.append((step, step['who'], lines(text if note else extract(path) or text or '')))
    mapped = list(load(store).get(server, {}).items())
    for _, one in mapped:
        entry['shut'].update({number: dict(shut, told=True) for number, shut in one.get('shut', {}).items()})
        for held in one.get('asked', {}).values():
            remember(entry['held'], held['note'], held['seen'], held['words'], held.get('source'))
        for note, held in one.get('held', {}).items():
            remember(entry['held'], held.get('note') or note, held['seen'], held['words'], held.get('source'))
    recheck(call, entry, {})
    question(call, Path('/'), entry, scope, sending, {}, mapped, Kept(store, server))
    for step in steps:
        if step['kind'] == 'blocked' and 'who' in step and not step['file'].lower().endswith(PROSE):
            step['note'] = step['note'].split('。真要')[0] + '。真要给，先传给主负责人，再用 mission vault share 改'
        path, title = Path(step['file']), Path(step['file']).stem
        if step['kind'] == 'new':
            try:
                data = path.read_bytes()
                if stamp(path) != step['mark']:
                    raise Trouble('刚才又改了，再运行一次')
                title = next(name for name in (title, *(f'{title} ({n})' for n in range(2, len(taken) + 3))) if (step['folder'], name) not in taken)
                number = haul(call, step['key'], data, step['mark'], going, keep)
                going[step['key']]['at'] = time.time()
                doc = call('POST', '/docs', dict(file=number, project=project, folder=step['folder'], title=title, to=step['to'], people=[one['id'] for one in step['people']]))['data']['doc']
                taken.add((step['folder'], title))
                step.update(id=doc['id'], who=doc.get('seen_by') or step['who'])
            except OSError as error:
                step.update(kind='blocked', note=f'读不出来（{error.strerror or type(error).__name__}）')
            except Exception as error:
                if getattr(error, 'exit_code', None) != 4 and not isinstance(error, Trouble):
                    raise
                step.update(kind='blocked', note=str(error))
        result.append({key: step[key] for key in ('kind', 'file', 'note', 'folder', 'id', 'who') if key in step})
    keep()
    return dict(dropped=result, at='/'.join(part for part in (project, folder) if part), to=given(entry, ''))


# ---------------- 存文件的机器：整个库 ----------------
ROOM = re.compile(r'全员|主负责人|点名/(?:\d+(?:-\d+)*|\d+ 人 [0-9a-f]+)')   # 人太多的房间，名字是人数加一串记号
MADE = ('任务', '手帳', '寄合')          # 从 Mission 生成的，只读
LOOSE = '未归项目'
PROSE = ('.md', '.markdown', '.txt')
CATALOG, STATE, ASIDE, WAITING, OLD = '.目录.json', '.状态.json', '.对不上', '暂存', '归档'
SETTLE = 5                              # 几秒内刚动过的可能还没写完，等下一轮
FACTS = ('name', 'project', 'who', 'at')
MORE = ('raw', 'guide', 'made', 'source', 'daily')   # 整理来源及早报标记，随资料同步，不由托管人的身份推断
_told = {}


def claim(root, site, stored=False):
    """编号只在一个网站的一个库里管用：换了库还往这里写，会把旧文件当成新的。第一次用就记下来。
    stored 是网站上有没有附件的原件早就取来了：有，这里却是空的，多半是硬盘没挂上，不能当新库接着用。"""
    tag = root / '.网站'
    known = tag.read_text(encoding='utf-8').strip() if tag.exists() else ''
    if not known and stored and not originals(root):
        raise Elsewhere(f'{root} 是空的，可是附件的原件早就取到这台机器上了。多半是硬盘没挂上，挂上再运行，什么都没动。确定要从头来，就在里面新建一个「.网站」文件，写上 {site}。')
    if not known:
        with tag.open('a', encoding='utf-8') as handle:
            handle.write(site)
    elif known != site:
        raise Elsewhere(f'{root} 是给另一个网站（或者换掉以前的数据库）存的，编号对不上，什么都没动。换个空文件夹；确定要接着用，就删掉里面的「.网站」再运行。')


def aside(root, path):
    """对不上的挪到一边，不删；照原来的文件夹放，重名就加编号。"""
    try:
        rel = path.relative_to(root)
    except ValueError:
        rel = Path(path.name)
    target, n = root / ASIDE / rel, 1
    while target.exists() or target.is_symlink():
        n += 1
        target = root / ASIDE / rel.with_name(f'{rel.stem} ({n}){rel.suffix}')
    target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.rename(path, target)
    return target.relative_to(root).as_posix()


def edition(ver):
    """第几版。资料的 ver 里除了版本，还可能带着导读的记号。"""
    found = re.match(r'\d+', str(ver))
    return int(found[0]) if found else None


def rooms(root):
    named = root / '点名'
    names = ['全员', '主负责人'] + ([f'点名/{one.name}' for one in sorted(named.iterdir())] if named.is_dir() and not named.is_symlink() else [])
    return [room for room in names if ROOM.fullmatch(room) and (root / room).is_dir() and not (root / room).is_symlink()]


def room_of(name):
    return '/'.join(name.split('/')[:2 if name.startswith('点名/') else 1])


def walk(folder, odd=None):
    """文件夹里的文件；跳过点开头的、链接，和名字认不出来的（记在 odd 里）。"""
    for at, folders, names in os.walk(folder):
        if odd is not None:
            odd += [Path(at, name) for name in [*folders, *names] if not readable(name)]
        folders[:] = [one for one in folders if not one.startswith('.') and readable(one) and not os.path.islink(os.path.join(at, one))]
        for name in names:
            path = Path(at, name)
            if not name.startswith('.') and readable(name) and not path.is_symlink() and path.is_file():
                yield path


def scan(root, odd=None):
    """每个房间里现在有的文件：{从库算起的路径: 路径}"""
    found = {}
    for room in rooms(root):
        for path in walk(root / room, odd):
            rel = path.relative_to(root).as_posix()
            name = unicodedata.normalize('NFC', rel)
            found[rel if name in found else name] = path
    return found


def tracked(root):
    """记着的：(状态, 完不完整)。状态丢了或坏了，就从每个房间的目录里捡回来，能捡多少算多少。"""
    try:
        state = json.loads((root / STATE).read_text(encoding='utf-8'))
        if isinstance(state, dict) and isinstance(state.get('items'), dict):
            return state, True
    except (OSError, ValueError):
        pass
    items = {}
    for room in rooms(root):
        try:
            for rel, one in json.loads((root / room / CATALOG).read_text(encoding='utf-8'))['items'].items():
                items[f"{one['kind']}:{one['id']}"] = dict(one, path=f'{room}/{rel}', stamp=None)
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            pass
    return dict(items=items), False


def originals(root, here=None, items=None, sure=False):
    """附件原件都在哪：{编号: [路径]}。只认文件名前面的编号；房间里只看「附件」文件夹，别把资料认成附件。
    sure 只要我们自己放的：房间里没记着的，可能是别人放进去、碰巧也这样起名的。"""
    here = scan(root) if here is None else here
    items = tracked(root)[0]['items'] if items is None else items
    pages = {one['path'] for key, one in items.items() if not key.startswith('file:')}
    found = {}
    places = [path for folder in (root / WAITING, root / OLD) if folder.is_dir() for path in walk(folder)]
    places += [path for name, path in here.items() if path.parent.name == '附件' and name not in pages and not sure]
    for path in places:
        number = re.match(r'(\d+)-', path.name)
        if number:
            found.setdefault(int(number[1]), []).append(path)
    for key, one in items.items():
        if key.startswith('file:') and one['path'] in here and here[one['path']] not in found.get(int(one['id']), ()):
            found.setdefault(int(one['id']), []).insert(0, here[one['path']])
    return found


def mirror(call, root, member=None, write_back=None):
    """把整个库和网站对上一次，返回做了什么；没对完就报错，这时别拿库里的东西回答问题。

    call 拿的是图书管理员的钥匙。member 是这台机器上登录的成员的连接，只有保管员带 --write 时才给：本机改的用它传回网站。
    write_back 由保管员定（传不传），图书管理员不写：保管员会传的，它碰都不碰，留给保管员。"""
    root = Path(root).expanduser().resolve()
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    with alone(root / '.同步', '另一个同步一直没有完，这次先不动。', 300):
        return _Mirror(call, root, member, write_back).run()


class _Mirror:
    def __init__(self, call, root, member, write_back):
        self.call, self.root, self.member = call, root, member
        self.state, self.had = tracked(root)
        self.items = self.state['items']
        if write_back is not None:
            self.state['write'] = bool(write_back)
        self.mode = 'aside' if not self.state.get('write') else 'send' if member else 'leave'
        self.done = dict(got=0, moved=0, removed=0, sent=[], aside=[], waiting=[])
        self.stuck, self.rules, self.crew = [], None, None

    def run(self):
        known = self.state.get('mark') if self.state.get('entries') is not None else None
        data = self.call('POST', '/vault/list', dict(known=known) if known else {})['data']
        claim(self.root, data['site'], any(one[0] == 'file' for one in data.get('entries') or ()))
        if not data.get('same'):
            self.state.update(entries=data['entries'], mark=data['mark'])
        self.want = self.wanted(self.state['entries'])
        sweep(self.root)
        odd = []
        self.here = scan(self.root, odd)
        for path in odd:
            name = spelled(path.relative_to(self.root).as_posix())
            self.wait(f'odd {name}', f'{name}：名字不是正常的文字，没有传，也没有动它。改个名字就行。')
        if self.mode == 'send':
            for path in sorted(self.root.iterdir()):
                if not path.name.startswith('.') and readable(path.name) and path.name not in ('全员', '主负责人', '点名', WAITING, OLD):
                    self.wait(f'out {path.name}', f'{path.name}：放在房间外面，没有传，也没有动它。要传就放进「全员/项目名」或「主负责人/项目名」里。')
        self.recover()
        self.save()                         # 磁盘满了在这里就停下，什么都还没动
        try:
            self.look()
            self.leave()
            self.move()
            self.files()
            self.screen()
            self.texts()
            self.fresh()
        finally:                            # 断在哪里都把做到的记下来
            self.state['doing'] = {}
            self.catalogs()
            self.save()
        if self.stuck:
            raise Trouble('这几份该拿走，但挪不动：' + '、'.join(self.stuck) + '。看看文件夹的权限。')
        return self.done

    # ---- 小东西
    def say(self, text, key=None):
        if key is None or _told.get((self.root, key)) != text:   # 一直没好的事不反复说
            _told[self.root, key] = text
            print(text, file=sys.stderr, flush=True)

    def save(self):
        path, text = self.root / STATE, json.dumps(self.state, ensure_ascii=False, separators=(',', ':'))
        if text != getattr(self, 'saved', None):
            write(path, text, 0o600)
            self.saved = text

    def wait(self, key, text):
        self.done['waiting'].append(text)
        self.say(text, key)

    def put_aside(self, name, why):
        """本机有人写的，留一份在「.对不上」。空文件没有东西可丢，直接去掉。"""
        path = self.here.pop(name)
        if not path.stat().st_size:
            path.unlink()
            return
        kept = aside(self.root, path)
        self.done['aside'].append(kept)
        self.say(f'{name}：{why}本机的放在 {kept}。')

    def rename(self, name, goal):
        """只改名，不复制。扫过之后才有人在目标位置写了东西，就先挪到一边，不盖掉。"""
        source, target = self.here[name], self.root / goal
        if not inside(self.root, target):
            raise OSError('要放的位置不在库里')
        target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        if os.path.lexists(target) and not same_file(source, target):
            kept = aside(self.root, target)
            self.done['aside'].append(kept)
            self.say(f'{goal}：线上有一份要放在这里，本机刚写的放在 {kept}。')
        os.rename(source, target)
        del self.here[name]
        self.here[goal] = target
        if source.parent != self.root / WAITING:
            bare(source.parent, self.root)

    def wanted(self, entries):
        """清单里能放的：{'doc:12': …}。路径不对的跳过，说一声。"""
        folds = (self.root / STATE.upper()).exists()
        found, taken = {}, set()
        for kind, number, room, rel, ver, *_ in entries:
            parts = rel.split('/')
            if not ROOM.fullmatch(room) or any(not part or part.startswith('.') or re.search(r'[\\\x00-\x1f]', part) or len(part.encode('utf-8')) > 255 for part in parts):
                self.wait(f'bad {kind}:{number}', f'网站给的位置不能用，跳过了：{kind} {number}')
                continue
            path = unicodedata.normalize('NFC', f'{room}/{rel}')
            seat = path.casefold() if folds else path
            if seat in taken:
                self.wait(f'bad {kind}:{number}', f'{path} 有两份，只放了一份，{kind} {number} 跳过了。')
                continue
            taken.add(seat)
            found[f'{kind}:{number}'] = dict(kind=kind, id=number, path=path, ver=ver, room=room)
        return found

    def recover(self):
        """上次断在半路：当时正要放到哪里都记着，放好了的认回来。"""
        ours = {one['path'] for one in self.items.values()}
        for path, key in (self.state.get('doing') or {}).items():
            if path in self.here and path not in ours:
                if key not in self.items:
                    kind, number = key.split(':')
                    self.items[key] = dict(kind=kind, id=int(number), path=path, ver=None, stamp=None)
                elif self.items[key]['path'] not in self.here:
                    self.items[key]['path'] = path
        placed = {one['path'] for one in self.items.values()}
        self.state['doing'] = {one['path']: key for key, one in self.want.items() if one['path'] not in placed}

    def touched(self, key):
        """动手删之前再看一眼：对库的这会儿工夫，也可能有人正好在改。"""
        one = self.items[key]
        if one['path'] in self.here and stamp(self.here[one['path']]) != one['stamp']:
            self.dirty.add(key)
        return key in self.dirty

    def resting(self, name):
        return not 0 <= time.time() - self.here[name].stat().st_mtime < SETTLE

    # ---- 先看本机动过什么
    def look(self):
        """改了名的认出来，动过的记下来。"""
        self.dirty, self.held = set(), set()
        for key, name in renamed({key: (one['path'], one['stamp']) for key, one in self.items.items()}, {name: stamp(path) for name, path in self.here.items()}).items():
            one, want = self.items[key], self.want.get(key)
            stays = want and want['path'] == one['path'] and one['kind'] == 'doc' and name.startswith(want['room'] + '/')
            if stays and self.mode == 'leave':   # 留给保管员去说
                self.held.add(key)
                continue
            if stays and self.mode == 'send' and self.retitle(one, name):
                self.held.add(key)
            elif stays and self.mode == 'leave':   # 正好断网了：名字先留着，下次再传
                self.held.add(key)
                continue
            elif want and want['path'] == one['path'] and self.mode != 'leave':
                self.say(f"{name}：放回 {one['path']} 了。" + ('' if stays else f"要改给谁看，用 mission vault share {one['id']}。" if one['kind'] == 'doc' else ''))
            one['path'] = name
        for key, one in self.items.items():
            if one['path'] in self.here and stamp(self.here[one['path']]) != one['stamp']:
                self.dirty.add(key)

    def retitle(self, one, name):
        """在同一个房间里改了名或换了文件夹：线上跟着改。只说变了的那几样，免得把换过的字写回去。"""
        old, new = (path[len(room_of(path)) + 1:] for path in (one['path'], name))
        if '/' not in new or not new.endswith('.md') or new.split('/')[0] in (*MADE, LOOSE):
            return False
        cut = lambda rel: dict(project=rel.split('/')[0], folder='/'.join(rel.split('/')[1:-1]), title=place(rel)[1].removesuffix(f"（资料 {one['id']}）"))
        was, now = cut(old), cut(new)
        change = {key: now[key] for key in now if now[key] != was[key]}
        if 'project' in change:
            change['project'] = self.project(change['project'])
        data = self.ask(one['path'], 'POST', f"/docs/{one['id']}/move", change)
        if data is None:
            return False
        doc = data.get('doc') or {}
        if 'rev' in doc and edition(self.want[f"doc:{one['id']}"]['ver']) == edition(one['ver']):   # 正文没变过才算跟上了
            one.update(ver=doc['rev'], name=doc['title'], project=doc['project'] or '', who=doc['writer'], at=doc['updated_at'])
        self.done['sent'].append(name)
        self.say(f'{name}：线上跟着改了名。')
        return True

    def project(self, folder):
        """文件夹的名字对应哪个项目：名字里换过字的，认回原来的写法。"""
        return next((one['project'] for one in self.items.values() if one['kind'] == 'doc' and one.get('project')
                     and one['path'][len(room_of(one['path'])) + 1:].split('/')[0] == folder), folder)

    def ask(self, key, *request):
        """用成员的身份说一句。被拒绝或者登录过期都不算完，本机的留着，下次再试。"""
        try:
            return self.member(*request)['data']
        except Exception as error:
            code = getattr(error, 'exit_code', None)
            if code not in (3, 4, 5):
                raise
            if code == 4:
                self.wait(key, f'{key} 没传上去：{error}')
            else:                           # 没登录或者断网了：这一轮都先不传
                self.mode = 'leave'
                self.wait('login', f'这台机器上改的先没传：{error}')
            return None

    # ---- 再照清单挪和删
    def leave(self):
        """网站不再给的：资料去掉，改过的留一份；附件原件挪回「暂存」，只有网站明说删，保管员才删。"""
        for key in [key for key in self.items if key not in self.want]:
            one = self.items[key]
            name = one['path']
            try:
                if name in self.here and one['kind'] != 'file' and room_of(name) != '全员' and self.mode != 'aside':
                    with suppress(UnicodeError):    # 这一会儿可能已经有人把它抄进别处了：句子留到查过为止
                        self.state.setdefault('left', {})[key] = [one['name'], room_of(name), sorted(lines(read(self.here[name])) | lines(one.get('guide') or ''))]
                if name in self.here and one['kind'] == 'file':
                    self.shelter(name)
                elif name in self.here and self.touched(key):
                    self.put_aside(name, '线上收起来了或者删了，')
                elif name in self.here:
                    path = self.here.pop(name)
                    path.unlink()
                    bare(path.parent, self.root)
                elif one['kind'] != 'file' and room_of(name) != '全员':
                    self.state.setdefault('lost', []).append([one['name'], room_of(name)])
            except FileNotFoundError:
                pass
            except OSError:
                self.stuck.append(name)
                continue
            if one['kind'] == 'doc':        # 整理到一半、理好以后留着的几步里也有它的话
                (self.root / '.整理' / f"{one['id']}.json").unlink(missing_ok=True)
            del self.items[key]
            self.done['removed'] += 1

    def shelter(self, name):
        goal = f'{WAITING}/{self.here[name].name}'
        if (self.root / goal).exists():
            aside(self.root, self.root / goal)
        self.rename(name, goal)
        del self.here[goal]

    def move(self):
        """换了位置的挪过去。位置被占着就先让占着的走；互相占着的，没改过的去掉重新取。"""
        owner, busy = {one['path']: key for key, one in self.items.items()}, set()

        def drop(key):
            """没改过的页去掉，等会儿重新取；改过的留一份，原件挪回「暂存」。"""
            touched, one = self.touched(key), self.items.pop(key)
            if one['kind'] == 'file':
                self.shelter(one['path'])
            elif touched:
                self.put_aside(one['path'], '和别的换了位置，')
            else:
                self.here.pop(one['path']).unlink()

        def go(key):
            one = self.items.get(key)
            if not one or key in self.held or one['path'] not in self.here or one['path'] == self.want[key]['path']:
                return
            name, goal = one['path'], self.want[key]['path']
            busy.add(key)
            try:
                other = owner.get(goal)
                if goal in self.here and other and other not in busy:
                    go(other)
                if goal in self.here:
                    if other in self.items and self.items[other]['path'] == goal:   # 它也在等别人让开，或者挪不动
                        drop(other)
                    else:
                        self.put_aside(goal, '线上有一份要放在这里，')
                if key not in self.items:
                    return
                self.rename(name, goal)
                one['path'], owner[goal] = goal, key
                self.done['moved'] += 1
                if one['kind'] != 'file' and key not in self.dirty:
                    one['stale'] = True     # 顺便把名字、项目这些重新取一遍
            except OSError as error:
                if room_of(name) == room_of(goal):
                    self.wait(name, f'{name} 挪不到 {goal}（{error.strerror or error}）。')
                else:
                    self.stuck.append(name)
            finally:
                busy.discard(key)
        for key in list(self.items):
            go(key)

    def files(self):
        """附件原件放到该在的位置，只改名。"""
        wanted = {key: want for key, want in self.want.items() if want['kind'] == 'file'}
        if not wanted:
            return
        found, ours = (originals(self.root, self.here, self.items, sure) for sure in (False, True))
        for key, want in wanted.items():
            places = [path for path in ours.get(want['id'], []) if path.exists()]
            whole = [path for path in found.get(want['id'], []) if path.exists() and path.stat().st_size == want['ver']]
            goal = self.root / want['path']
            try:
                if goal.exists() and (goal.stat().st_size == want['ver'] or not whole):
                    path = goal
                elif whole or places:
                    path = (whole or places)[0]
                    if goal.exists():
                        aside(self.root, goal)
                        self.here.pop(want['path'], None)
                    name = next((name for name, one in self.here.items() if one == path), None)
                    self.here.setdefault(name := name or path.relative_to(self.root).as_posix(), path)
                    self.rename(name, want['path'])
                    self.done['moved'] += 1
                else:
                    self.items.pop(key, None)
                    self.done.setdefault('lost', {})[want['id']] = want['ver']
                    self.wait(key, f"附件 {want['id']} 在这台机器上没找到原件（{Path(want['path']).name}）。硬盘没挂上就挂上；文件改过名的，改回以「{want['id']}-」开头就认得，也看看「{ASIDE}」里有没有。")
                    continue
                if not whole:
                    self.done.setdefault('lost', {})[want['id']] = want['ver']     # 网站那份还在就会再取一次，别让它当成这里有好的
                    self.wait(key, f"{want['path']} 和原来的大小不一样，原件可能被改过。没有动它。")
                parts = want['path'][len(want['room']) + 1:].split('/')
                self.items[key] = dict(kind='file', id=want['id'], ver=want['ver'], path=want['path'], stamp=stamp(self.root / want['path']),
                                       name=Path(want['path']).name.split('-', 1)[-1], project=self.project(parts[0]) if len(parts) > 1 else '', who='', at='')
            except OSError as error:
                self.wait(key, f"附件 {want['id']} 挪不到 {want['path']}（{error.strerror or error}），还在原来的地方。")
        for path in sorted((path for path in (self.root / OLD).rglob('*') if path.is_dir()), reverse=True) if (self.root / OLD).is_dir() else ():
            bare(path, self.root)
        bare(self.root / OLD, self.root)

    # ---- 传之前先看里面有没有只给部分人看的
    def leads(self):
        """主负责人都是谁；没问到就是 None。"""
        if self.crew is None:
            self.crew = self.ask('leads', 'GET', '/leads') or {}
        return {one['id'] for one in self.crew['leads']} if 'leads' in self.crew else None

    def wider(self, room, other):
        """放进 room 的，是不是有人原来看不到 other 里的。"""
        if other in ('全员', room):
            return False
        who = [self.leads() if one == '主负责人' else {int(n) for n in one[3:].split('-')} if re.fullmatch(r'点名/[\d-]+', one) else None for one in (room, other)]
        return None in who or not who[0] <= who[1]

    def screen(self):
        """要传的里面有只给部分人看的内容（改名又改了内容、另存、拆开、互换了名字），先不传，问清楚。
        比过的记在 asked 里：{名字: [时间大小和清单的记号, 为什么, 是哪几句, 哪个房间的]}。两边都没动就不用再比；拦下的那几句还在，就接着等。"""
        if self.mode != 'send' or not self.had:
            return
        asked, self.state['asked'] = self.state.get('asked') or {}, {}
        keys, moved = {one['path']: key for key, one in self.items.items()}, {tuple(one[0][0]): one for one in asked.values() if one[1]}
        for _, why, words, room in asked.values():
            remember(self.state.setdefault('held', {}), why, room, words)
        going, held, lost = {}, {}, self.state.get('lost') or []           # lost：线上收起来的同时，本机的文件也不见了的
        for name, path in self.here.items():
            key, room = keys.get(name), room_of(name)
            if not name.endswith('.md') or (self.items[key]['kind'] != 'doc' or key not in self.dirty if key else name[len(room) + 1:].split('/')[0] in MADE):
                continue
            with suppress(OSError, UnicodeError):
                mark, text = [stamp(path), self.state.get('mark')], read(path)
                said = asked.get(name) or moved.get(tuple(mark[0]))
                if wish(text) == {'全员': 'all', '主负责人': 'leads'}.get(room, '-'):
                    continue                # 写明了就是要给他们看
                if said and (self.wider(room, said[3]) and (not said[2] or lines(text) & set(said[2])) if said[1] else said[0] == mark):
                    self.state['asked'][name] = [mark, *said[1:]]
                elif not key and (gone := next((one for one in lost if self.wider(room, one[1])), None)):
                    self.state['asked'][name] = [mark, f'「{gone[0]}」线上收起来了，它不是谁都能看的，这篇说不定是它改的', [], gone[1]]
                    self.state['lost'] = []         # 这一批都问到了，以后新写的不再为它停
                else:
                    going[name] = (key, room, text)
                    self.state['asked'][name] = [mark, '', [], '']
                if self.state['asked'][name][1]:
                    held[name] = lines(text)
        places = {room for _, room, _ in going.values()}
        guard = [key for key, want in self.want.items() if (want['kind'] != 'file' or want['path'].lower().endswith(PROSE)) and any(self.wider(room, want['room']) for room in places)]
        whole = lambda key: key in self.items and key not in self.dirty and self.items[key]['path'] in self.here
        fresh = lambda key: whole(key) and self.items[key]['ver'] == self.want[key]['ver']      # 版本对不上的，导读可能刚换过
        there = self.online([*(key for key in guard if not fresh(key) and self.want[key]['kind'] != 'file'), *(key for key, *_ in going.values() if key)]) if guard else {}
        mine = {name: lines(text) - lines(there.get(key, '')) for name, (key, _, text) in going.items()}
        pairs = Pairs()
        waiting = [[None, why, one['words'], one['seen']] for why, one in self.state.get('held', {}).items()]      # 停着的可能互换了名字、删了又写在别处，记下的句子在哪篇里都算
        waiting += [[None, f'里面有「{name}」的内容，那篇刚收起来，不是这里的人都能看的', words, room] for name, room, words in self.state.get('left', {}).values()]
        for name, (_, here, _) in going.items():
            if one := next((one for one in waiting if self.wider(here, one[3]) and shared(mine[name], set(one[2]))), None):
                self.state['asked'][name][1:], held[name] = one[1:], mine[name]
        for other in guard:
            theirs, room = lines(there.get(other, '')), self.want[other]['room']
            with suppress(OSError, UnicodeError, KeyError):
                theirs |= lines(self.items[other].get('guide') or '')
                path = self.here[self.items[other]['path']]
                theirs |= lines(prose(path.read_bytes()) or '' if self.want[other]['kind'] == 'file' else read(path))     # 长文的原件还没整理完时，句子只在原件里有
            for name, (key, here, _) in going.items():
                if key != other and not self.state['asked'][name][1] and self.wider(here, room):
                    found = shared(mine[name], theirs) or (mine[name] if not whole(other) and alike(pairs.of(name, mine[name]), pairs.of((other,), theirs)) else set())
                    if found:
                        self.state['asked'][name][1:] = [f"里面有「{place(self.want[other]['path'])[1]}」的内容，那篇不是这里的人都能看的", sorted(found), room]
                        held[name] = mine[name]
        queue = list(held.items())
        for source, theirs in queue:            # 从停着的那几篇里抄出来、拆出来的，也停
            room = self.state['asked'][source][3]
            for name, (_, here, _) in going.items():
                if not self.state['asked'][name][1] and self.wider(here, room) and (found := shared(mine[name], theirs)):
                    self.state['asked'][name][1:] = [f'和停着的「{place(source)[1]}」有一样的内容', sorted(found), room]
                    queue.append((name, mine[name]))
        self.state.pop('left', None)

    def online(self, keys):
        """线上现在的正文，带着导读：{'doc:12': 正文}"""
        found, left = {}, list(dict.fromkeys(keys))
        while left:
            data = self.call('POST', '/vault/read', dict(want=[[self.want[key]['kind'], self.want[key]['id']] for key in left[:BATCH]]))['data']
            found.update({f"{page['kind']}:{page['id']}": f"{page['text']}\n{page.get('guide') or ''}" for page in data['items']})
            more = [f'{kind}:{number}' for kind, number in data.get('more') or []]
            if more and not data['items']:
                raise Trouble('网站没有把内容给全，过一会儿再来。')
            left = more + left[BATCH:]
        return found

    def held_back(self, name):
        """刚才看出来要问清楚的，说一声，先不传。"""
        why = (self.state.get('asked') or {}).get(name, (None, ''))[1]
        if why:
            sure = {'全员': '在开头写明 share: all', '主负责人': '在开头写明 share: leads'}.get(room_of(name), '在网页上写')
            self.wait(name, f'{name} 没传：{why}。真要给就{sure}，弄混了就把名字改回去。')
        return bool(why)

    # ---- 取正文，送本机改的
    def texts(self):
        need = []
        for key, want in self.want.items():
            one = self.items.get(key)
            if want['kind'] == 'file' or key in self.held:
                continue
            if one and one['path'] in self.here and one['path'] != want['path']:
                continue                    # 没挪成，说过了
            if one and want['path'] in self.here and (one['ver'] == want['ver'] or want['kind'] == 'doc' and one['ver'] is not None and edition(one['ver']) == edition(want['ver'])):
                if key not in self.dirty and not one.get('stale') and one['ver'] == want['ver']:
                    continue                # 只有导读变了的也重新取一遍，正文一样就不重写
                if key in self.dirty and want['kind'] == 'doc' and self.mode != 'aside' and self.here[want['path']].stat().st_size:
                    self.send(one, want['path'])
                    continue
            elif one and want['path'] in self.here and key in self.dirty and self.mode == 'leave' and one['ver'] is not None:
                continue
            need.append(key)
        while need:
            batch, need = need[:BATCH], need[BATCH:]
            data = self.call('POST', '/vault/read', dict(want=[[self.want[key]['kind'], self.want[key]['id']] for key in batch]))['data']
            for page in data['items']:
                self.receive(page)
            more = [f'{kind}:{number}' for kind, number in data.get('more') or []]
            if more and not data['items']:
                raise Trouble('网站没有把内容给全，过一会儿再来。')
            need = more + need

    def receive(self, page):
        key = f"{page['kind']}:{page['id']}"
        want, one = self.want.get(key), self.items.get(key)
        if not want:
            return
        name, text = want['path'], page['text']
        path = self.root / name
        try:
            if name in self.here or path.exists():
                path = self.here.setdefault(name, path)
                mine = one and key not in self.dirty and stamp(path) == one['stamp']
                try:
                    same = flat(read(path)) == flat(text)
                except UnicodeError:
                    same = False
                if not same and not mine:
                    self.put_aside(name, '线上的和本机的不一样，用了线上的，' if self.mode != 'aside' else '本机改的不会传回网站，恢复成线上的了，')
                    path = self.root / name
            else:
                same = False
            if not same:
                if not inside(self.root, path):
                    raise OSError('要放的位置不在库里')
                path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                write(path, text if text.endswith('\n') else text + '\n', 0o600)
                self.here[name] = path
                self.done['got'] += 1
            self.items[key] = dict(kind=page['kind'], id=page['id'], path=name, ver=page['ver'], stamp=stamp(path), **{fact: page.get(fact) or '' for fact in FACTS}, **{fact: page[fact] for fact in MORE if page.get(fact)})
            self.dirty.discard(key)
        except OSError as error:
            if error.errno == errno.ENOSPC:   # 后面的也写不进
                raise Trouble('磁盘满了，没有对完。清出地方会接着来。') from None
            self.wait(name, f'{name} 写不进去（{error.strerror or error}）。')

    def check(self, name):
        """要传的先在本机查一遍，返回 (正文, 记号, 不能传的原因)；正文是 None 就先不传。"""
        if self.rules is None:
            self.rules = self.ask('docs/rules', 'GET', '/docs/rules')
            if self.rules is None:
                return None, None, ''
        try:
            mark, text = stamp(self.here[name]), read(self.here[name])
            if stamp(self.here[name]) != mark:  # 正在改，等下一轮
                return None, None, ''
        except (OSError, UnicodeError):
            return '', None, '读不出来，要是 UTF-8 文本'
        return text, mark, trouble(text, self.rules)

    def send(self, one, name):
        if self.mode != 'send' or not self.resting(name) or self.held_back(name):
            return
        text, mark, why = self.check(name)
        if why:
            return self.wait(name, f'{name} 没传：{why}。')
        data = self.ask(name, 'POST', '/docs', dict(parcel(text), id=one['id'], rev=edition(one['ver']))) if text else None
        if data:
            one.update(ver=data['doc']['rev'], stamp=mark, who=data['doc']['writer'], at=data['doc']['updated_at'])
            self.dirty.discard(f"doc:{one['id']}")
            self.sent(name, '传回网站了')

    def sent(self, name, text):
        self.done['sent'].append(name)
        self.say(f'{name}：{text}。')
        self.save()

    def fresh(self):
        """本机新冒出来的。能传的传上去，不能传的留着说一声；没开 --write 就挪到一边。"""
        ours = {one['path'] for one in self.items.values()}
        for name in [name for name in self.here if name not in ours]:
            room = room_of(name)
            parts = name[len(room) + 1:].split('/')
            try:
                self.newcomer(name, room, parts)
            except OSError as error:
                self.wait(name, f'{name}：挪不动（{error.strerror or error}），还在原来的地方。看看文件夹的权限。')

    def newcomer(self, name, room, parts):
        if not name.endswith('.md'):
            if not (len(parts) > 1 and parts[-2] == '附件'):
                self.wait(name, f'{name}：库里只收 .md，没有传，也没有动它。')
        elif len(parts) > 1 and parts[-2] == '附件' and re.match(r'(?!\d{4}-\d{1,2}\b)\d+-', parts[-1]):   # 日期开头的是笔记，不算； 像是 .md 的附件原件，记录丢了认不出来；留在这里，网站再要时还找得到
            self.wait(name, f'{name}：像是附件的原件，没有当成笔记传，也没有动它。')
        elif self.mode == 'leave' or not self.resting(name):
            pass
        elif not self.had:
            self.put_aside(name, '第一次对，分不清是谁的，没有传。')
        elif self.mode == 'aside':
            self.put_aside(name, '本机写的不会传回网站（要传就给保管员加 --write），')
        elif self.double(name, room):
            self.here.pop(name).unlink()
        elif parts[0] in MADE:
            self.put_aside(name, '这个文件夹是从 Mission 生成的，不收改动，')
        elif len(parts) < 2 or parts[0] == LOOSE:
            self.wait(name, f'{name} 没传：放进一个项目的文件夹里才知道归哪。')
        elif not self.held_back(name):
            self.create(name, room, parts)

    def double(self, name, room):
        """上次其实传到了、只是回话丢了：同一个位置、一样的内容，已经在它该在的房间里。"""
        rel = name[len(room):]
        for one in self.items.values():
            if one['kind'] == 'doc' and one['path'] == room_of(one['path']) + rel and one['path'] in self.here:
                try:
                    if flat(read(self.here[one['path']])) == flat(read(self.here[name])):
                        return True
                except (OSError, UnicodeError):
                    pass
        return False

    def create(self, name, room, parts):
        crew = [int(one) for one in re.findall(r'\d+', room)] if re.fullmatch(r'点名/[\d-]+', room) else []
        if room.startswith('点名/'):   # 新写的至少主负责人看得到；这个房间里没有他们，就是某个私密任务的
            leads = self.leads()
            if leads is None or not leads <= set(crew):
                return self.wait(name, f'{name} 没传：这个房间不是所有主负责人都能进，新写的会多给他们看。换个地方放。')
            crew = [one for one in crew if one not in leads]
        text, mark, why = self.check(name)
        if why:
            return self.wait(name, f'{name} 没传：{why}。')
        data = text and self.ask(name, 'POST', '/docs', dict(parcel(text), project=self.project(parts[0]), folder='/'.join(parts[1:-1]), title=place(parts[-1])[1],
                                                    to='all' if room == '全员' else 'leads', people=crew))
        if data:
            doc = data['doc']
            self.items[f"doc:{doc['id']}"] = dict(kind='doc', id=doc['id'], path=name, ver=doc['rev'], stamp=mark, name=doc['title'], project=doc['project'] or '', who=doc['writer'], at=doc['updated_at'])
            self.sent(name, f"传上去了，资料 {doc['id']}，{doc.get('seen_by') or '主负责人'}看得到")

    # ---- 收尾
    def catalogs(self):
        """每个房间写一份目录；没东西的房间去掉。"""
        lists = {}
        for one in self.items.values():
            room = room_of(one['path'])
            if one['path'] in self.here:
                lists.setdefault(room, {})[one['path'][len(room) + 1:]] = {**{key: one.get(key, '') for key in ('kind', 'id', 'ver', *FACTS)}, **{key: one[key] for key in MORE if one.get(key)}}
        for room in rooms(self.root):
            place, path = self.root / room, self.root / room / CATALOG
            if lists.get(room):
                text = json.dumps(dict(items=dict(sorted(lists[room].items()))), ensure_ascii=False, separators=(',', ':'))
                try:
                    if path.read_text(encoding='utf-8') == text:
                        continue
                except (OSError, ValueError):
                    pass
                write(path, text, 0o600)
            else:
                path.unlink(missing_ok=True)
                shutil.rmtree(place / '.找', ignore_errors=True)   # 算出来的，删了能重建
                for folder in sorted((one for one in place.rglob('*') if one.is_dir() and not one.is_symlink()), reverse=True):
                    bare(folder, self.root)
                bare(place, self.root)
