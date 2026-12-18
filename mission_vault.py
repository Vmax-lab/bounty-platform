"""把 Obsidian（或任何放 Markdown 的文件夹）和 Mission 的资料对上。

- 写法、文件夹和双链都照原样，不要求格式。一个文件夹对一个项目，里面的子文件夹也带上。
- 先列出会动哪些，加 --yes 才真的动。两边都改过的不动，留给人决定；本地删掉的只提醒，不去收线上的。
- 上传前按网站给的规则在本机先查一遍密码、密钥和公网地址，有的就不传。笔记开头写 share: false 的不传。
- 记住哪篇对哪篇（在命令行配置旁边的 library.json），不往笔记里写东西。"""
import ipaddress
import json
import os
import re
import tempfile
import unicodedata
import urllib.parse
from pathlib import Path

PRIVATE = re.compile(r'\A---\n(?:.*\n)*?share[ \t]*:[ \t]*["\']?(?:false|no|否|不)', re.I)
UNSAFE = re.compile(r'[\\/:*?"<>|\x00-\x1f]')
SAYS = dict(new='上传新的', push='上传改动', fetch='拿回新的', pull='拿回改动', link='两边一样', clash='两边都改过', blocked='不能传', away='线上收起来了', gone='本地没有了')
MOVES = ('new', 'push', 'fetch', 'pull', 'link')


def load(path):
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
        return data if isinstance(data, dict) else {}
    except FileNotFoundError:
        return {}


def write(path, text):
    """先写到旁边再换上去，中途断了也不会留下半篇。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix='.mission-', dir=path.parent)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as handle:
            handle.write(text)
        os.chmod(temporary, path.stat().st_mode & 0o777 if path.exists() else 0o644)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def trouble(text, rules):
    """不能传的原因；能传就是空的。只说第几行像什么，不重复原文。"""
    if not text.strip():
        return '是空的'
    if len(text.strip()) > rules['limit']:
        return f"有 {len(text.strip())} 字，超过 {rules['limit']} 字，挑协作要用的另写一篇"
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


def local(folder, skip):
    """文件夹里要对上的笔记：{相对路径: 路径}，和特意不传的。"""
    found, kept = {}, set()
    for path in sorted(folder.rglob('*.md')):
        rel = path.relative_to(folder)
        if any(part.startswith('.') for part in rel.parts) or path.is_symlink() or not path.is_file():
            continue
        name = unicodedata.normalize('NFC', rel.as_posix())
        if any(part in skip for part in (*Path(name).parts, name, Path(name).stem)):
            kept.add(name)
            continue
        found[name] = path
    return found, kept


def place(name):
    path = Path(name)
    return ('' if path.parent == Path('.') else path.parent.as_posix()), path.stem


def home_of(doc):
    """线上的一篇放在本地哪里：名字里不能做文件名的字换掉，也不会写到文件夹外面。"""
    clean = lambda part: UNSAFE.sub('-', unicodedata.normalize('NFC', part)).strip(' .') or '未命名'
    return '/'.join([clean(part) for part in doc['folder'].split('/') if part not in ('', '.', '..')] + [clean(doc['title']) + '.md'])


def stamp(path):
    info = path.stat()
    return [info.st_mtime_ns, info.st_size]


def plan(call, folder, project, skip, files, mine=False):
    """两边比一遍，列出每篇该怎么办；不改任何东西。"""
    rules = call('GET', '/docs/rules')['data']
    online = [doc for doc in call('GET', '/docs?' + urllib.parse.urlencode(dict(project=project)))['data']['docs'] if not doc['task_id']]
    by_id, by_name = {doc['id']: doc for doc in online}, {(doc['folder'], doc['title']): doc for doc in online}
    found, kept = local(folder, skip)
    steps, matched = [], set()

    def add(kind, name, note='', **more):
        steps.append(dict(kind=kind, file=name, note=note, **more))

    for name, path in found.items():
        known = files.get(name)
        doc = by_id.get(known['id']) if known else by_name.get(place(name))
        if doc:
            matched.add(doc['id'])
        try:
            text = path.read_text(encoding='utf-8')
        except (OSError, UnicodeError):
            add('blocked', name, '读不出来，要是 UTF-8 文本')
            continue
        if PRIVATE.match(text):
            kept.add(name)
            continue
        changed = not known or stamp(path) != known['stamp']
        if known and not doc:
            add('away', name, f"资料 {known['id']}，放回来用 mission doc restore {known['id']}")
        elif not doc:
            why = trouble(text, rules)
            add('blocked' if why else 'new', name, why, text=text)
        elif known and known['rev'] == doc['rev'] and not changed:
            continue
        elif known and known['rev'] == doc['rev']:
            why = trouble(text, rules)
            add('blocked' if why else 'push', name, why, id=doc['id'], rev=doc['rev'], text=text)
        elif known and not changed:
            add('pull', name, f"{doc['writer']} 改到了第 {doc['rev']} 版", id=doc['id'])
        elif call('GET', f"/docs/{doc['id']}")['data']['doc']['body'] == text.strip():
            add('link', name, id=doc['id'], rev=doc['rev'])
        elif mine and not trouble(text, rules):
            add('push', name, f"用本地的换掉第 {doc['rev']} 版，旧版还能找回", id=doc['id'], rev=doc['rev'], text=text)
        else:
            add('clash', name, f"线上是第 {doc['rev']} 版：mission doc show {doc['id']}。并好后加 --mine 用本地的", id=doc['id'])
    for name, known in files.items():
        if name not in found and name not in kept and known['id'] in by_id:
            matched.add(known['id'])
            add('gone', name, f"线上还在，不要了就 mission doc shelve {known['id']}", id=known['id'])
    for doc in online:
        name = home_of(doc)
        if doc['id'] in matched or name in kept:
            continue
        if (folder / name).exists():
            add('blocked', name, f"本地已有同名的，没有拿回资料 {doc['id']}")
        else:
            add('fetch', name, f"{doc['writer']} 写的", id=doc['id'])
    return steps


def apply(call, folder, project, files, steps):
    """照单子做；被网站拒绝的改成「不能传」，其余照常。每做完一篇就记下来。"""
    for step in steps:
        name, path = step['file'], folder / step['file']
        if step['kind'] in ('new', 'push'):
            where, title = place(name)
            before = stamp(path)
            data = dict(body=step['text'], id=step['id'], rev=step['rev']) if 'id' in step else dict(body=step['text'], title=title, folder=where, project=project)
            try:
                doc = call('POST', '/docs', data)['data']['doc']
            except Exception as error:
                if getattr(error, 'exit_code', None) != 4:
                    raise
                step.update(kind='blocked', note=str(error))
                continue
            files[name] = dict(id=doc['id'], rev=doc['rev'], stamp=before)
            step['id'] = doc['id']
        elif step['kind'] in ('fetch', 'pull'):
            doc = call('GET', f"/docs/{step['id']}")['data']['doc']
            if step['kind'] == 'pull' and stamp(path) != files[name]['stamp'] or step['kind'] == 'fetch' and path.exists():
                step.update(kind='clash', note='刚才本地又改了，再运行一次')
                continue
            write(path, doc['body'] + '\n')
            files[name] = dict(id=doc['id'], rev=doc['rev'], stamp=stamp(path))
        elif step['kind'] == 'link':
            files[name] = dict(id=step['id'], rev=step['rev'], stamp=stamp(path))


def sync(call, server, store, folder=None, project=None, skip=None, yes=False, mine=False, forget=False):
    """返回每个文件夹的单子。不写文件夹就把记住的都对一遍。"""
    state = load(store)
    mapped = state.setdefault(server, {})
    if folder:
        root = Path(folder).expanduser().resolve()
        if forget:
            found = mapped.pop(str(root), None)
            if found:
                write(store, json.dumps(state, ensure_ascii=False, indent=1))
            return dict(sync=[], forgot=bool(found))
        if not root.is_dir():
            raise ValueError(f'没有这个文件夹：{root}')
        kept = mapped.get(str(root), {})
        mapped[str(root)] = dict(project=project or kept.get('project') or root.name, skip=skip if skip is not None else kept.get('skip', []), files=kept.get('files', {}))
        wanted = [str(root)]
    else:
        wanted = list(mapped)
    result = []
    for key in wanted:
        entry, root = mapped[key], Path(key)
        if not root.is_dir():
            result.append(dict(folder=key, project=entry['project'], steps=[], missing=True))
            continue
        steps = plan(call, root, entry['project'], entry['skip'], entry['files'], mine)
        if yes:
            try:
                apply(call, root, entry['project'], entry['files'], steps)
            finally:
                write(store, json.dumps(state, ensure_ascii=False, indent=1))
        result.append(dict(folder=key, project=entry['project'], steps=[{k: v for k, v in step.items() if k != 'text'} for step in steps]))
    return dict(sync=result, done=yes)
