"""资料库：协作要用的资料，人和各自的 AI 都能查、能改。

- 写法不限：几篇、怎么分文件夹、怎么互相链接都随意，适应它是图书管理员（librarian.py）的事。任务上另有一段「上下文」
  （docs.task_id），接任务时一起读到。只放协作要用的，个人的资料留在各自本地。
- 看得到的人都能改。改之前要先读到最新一版（rev 对得上才收），免得两个 AI 互相盖掉；旧版留 KEEP_REVS 份，改错了能找回。
- 默认全员能看。closed 的只给主负责人（leads）、写它的人和点了名的人（doc_people）；写它的人和主负责人能改给谁看。
  任务的上下文、从附件整理来的跟着任务走，主负责人也不例外。谁能看只在 select() 这一处判断，整份放到机器上时按 vault.py 分房间。
- 不用的收起来，不删。任务彻底删除时，它的上下文跟着删。
- 传上来时拦下像密码、密钥和公网地址的内容，只说在第几行，不把原文再显示一遍。拦不全，写的人自己也要看。
- 也收 Obsidian 的文件夹（命令行同步）：folder 是它在项目里的文件夹，[[双链]] 和指向别的笔记的相对链接照样能点，
  每篇下面列出哪些资料提到了它（链到的名字存在 doc_links 里，不用每次翻全部正文）。开头的属性能排成表格。"""
import ipaddress
import re
from collections import Counter
from datetime import datetime
from urllib.parse import unquote

from . import private
from .db import connect, roster
from .service import InvalidAction, now, plain_title

TITLE_LIMIT, FOLDER_LIMIT, BODY_LIMIT = 120, 200, 60000
KEEP_REVS, SITTING = 30, 600   # 旧版留几份；同一个人隔多少秒以内接着存的，算一口气写的
ALIKE = 3               # 内容相近的最多列几份
FRONT_SIZE = 4000       # 开头的属性最多看这么多字
COLUMNS, CHOICES = 6, 50   # 表格最多几列、一列最多给几个可选的值
CONTEXT, LOOSE = '上下文', '未归项目'
CONTEXTS = '任务的上下文'     # 任务的上下文都列在项目下的这个文件夹里
NAMES = {'status': '状态', 'owner': '负责', 'members': '一起做的', 'date': '日期', 'due': '截止', 'tags': '标签', 'tag': '标签', 'project': '项目',
         'updated': '更新', 'created': '写于', 'author': '作者', 'type': '类型', 'share': '给谁看', 'aliases': '别名', 'source': '来源'}   # 常见的属性怎么说
FRONT = re.compile(r'\A---\n(.*?\n)?---[ \t]*(?:\n|\Z)', re.S)
# 代码块和行内代码原样跳过；其余认 [[名字#小节|别名]]、![[图]] 和 [文字](别的笔记.md)
LINKS = re.compile(r'(?P<code>```.*?(?:```|\Z)|`[^`\n]*`)'
                   r'|(?P<embed>!)?\[\[(?P<target>[^\]\n|#]*)(?:#[^\]\n|]*)?(?:\|(?P<alias>[^\]\n]*))?\]\]'
                   r'|\[(?P<label>[^\]\n]+)\]\((?P<path>(?!https?://|/library/)[^)\n]+)\)', re.S)

SECRETS = [
    ('私钥', re.compile(r'-----BEGIN [A-Z ]*PRIVATE KEY-----')),
    ('访问密钥', re.compile(r'(?<![A-Za-z0-9])(?:sk-[A-Za-z0-9_-]{20,}|gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{30,}'
                       r'|xox[abprs]-[A-Za-z0-9-]{10,}|AKIA[0-9A-Z]{16}|eyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.)')),
    ('密码或密钥', re.compile(r'(?:密码|口令|密钥|passw(?:or)?d|secret|token|api[ _-]?key)["\'`*]*[ \t]*(?:[:：=]|是)[ \t]*["\'`*]*'
                        r'(?![<$*{\[(])(?=[!-~]*\d)(?=[!-~]*[A-Za-z!@#$%^&*])[!-~]{6,}', re.I)),
]
# 四段的版本号（opencv 4.11.0.86）不是地址
ADDRESS = re.compile(r'(?i)(?<![\d.v])(?<![=<>~]=)(?<!版本)(?<!版本 )(?<!version )(?<!opencv )(?<!opencv-)\d{1,3}(?:\.\d{1,3}){3}(?![\d.])')


def spot(text):
    """第一处像密码、密钥、公网地址的：(第几行, 种类)；没有就是 None。局域网地址（机械臂、相机这类）不算。"""
    for number, line in enumerate(text.splitlines(), 1):
        kind = next((name for name, pattern in SECRETS if pattern.search(line)), None)
        if not kind:
            for found in ADDRESS.findall(line):
                try:
                    if ipaddress.ip_address(found).is_global:
                        kind = '公网地址'
                except ValueError:
                    pass
        if kind:
            return number, kind
    return None


def check_secrets(text, where=''):
    """像密码、密钥、公网地址的不收。只报行号和种类，不回显原文。where 是标题这类只有一行的，直接说是哪儿。"""
    found = spot(text)
    if found:
        raise InvalidAction(f'{where or f"第 {found[0]} 行"}像是{found[1]}，没有保存。改成写它放在哪、找谁要，再传一次。')


def _text(value, label, limit):
    if not isinstance(value, str):
        raise InvalidAction(f'{label}需要是文字。')
    value = value.strip()
    if not value or len(value) > limit:
        raise InvalidAction(f'{label}不能为空，且不能超过 {limit} 字。' + ('太长就挑协作要用的写，或者分成几篇。' if limit == BODY_LIMIT else ''))
    return value


def rules():
    """给命令行的：上传前在本机先查一遍，免得把不该传的发出来。和 check_secrets 是同一份。"""
    return dict(limit=BODY_LIMIT, secrets=[[name, ('(?i)' if pattern.flags & re.I else '') + pattern.pattern] for name, pattern in SECRETS], address=ADDRESS.pattern)


# ---------------- 谁能看 ----------------
def leads(db):
    """主负责人的名单。"""
    return [dict(row) for row in db.execute('SELECT u.id,u.name FROM leads l JOIN users u ON u.id=l.user_id ORDER BY u.name,u.id')]


def is_lead(db, viewer):
    return bool(db.execute('SELECT 1 FROM leads WHERE user_id=?', (viewer,)).fetchone())


def set_leads(path, user_id, ids):
    """整份换掉名单。名单里的人才能改；user_id 是 None 时是在服务器上用 manage.py 定的。"""
    ids = sorted(set(ids))
    with connect(path, write=True) as db:
        if user_id is not None and not is_lead(db, user_id):
            raise InvalidAction('只有主负责人能改这份名单。' if leads(db) else '还没有主负责人，先在服务器上用 python manage.py leads 名字 定下来。')
        if not ids:
            raise InvalidAction('主负责人至少留一个。')
        _known(db, ids)
        db.execute('DELETE FROM leads')
        db.executemany('INSERT INTO leads (user_id) VALUES (?)', [(uid,) for uid in ids])
        from . import projects
        projects.refresh(db)


def _known(db, ids):
    if not ids:
        return
    known = {row['id'] for row in roster(db)}
    for uid in ids:
        if uid not in known:
            raise InvalidAction(f'没有编号为 {uid} 的成员。')


def opened(db, viewer):
    """接在 WHERE 里：别名 d 的资料没有限定给谁看，或者包括这个人。viewer 是 None 时只剩全员能看的。"""
    if viewer is None:
        return 'd.closed=0'
    if is_lead(db, viewer):
        return '1'
    return f'(d.closed=0 OR (d.user_id={int(viewer)} AND d.by_project=0) OR EXISTS(SELECT 1 FROM doc_people p WHERE p.doc_id=d.id AND p.user_id={int(viewer)}))'


def _who(db, docs):
    """{编号: {closed, people, text, follows}}，一次算好几篇。follows 是跟着私密项目走的。"""
    docs = list(docs)
    shut = [doc['id'] for doc in docs if doc['closed']]
    named, heads, home = {}, {row['id'] for row in leads(db)} if shut else set(), {}
    for at in range(0, len(shut), 500):
        part = shut[at:at + 500]
        for row in db.execute(f"SELECT p.doc_id,u.id,u.name FROM doc_people p JOIN users u ON u.id=p.user_id WHERE p.doc_id IN ({','.join('?' * len(part))}) ORDER BY u.name,u.id", part):
            named.setdefault(row['doc_id'], []).append(dict(id=row['id'], name=row['name']))
        home.update((row[0], row[1]) for row in db.execute(f"SELECT id,project FROM docs WHERE by_project=1 AND id IN ({','.join('?' * len(part))})", part))
    secret = private.hidden(db, None)
    tasks = {row[0]: row[1] for row in db.execute('SELECT t.id,r.project FROM tasks t JOIN tasks r ON r.id=COALESCE(t.parent_id,t.id) WHERE r.by_project=1')} if secret else {}
    home.update((doc['id'], tasks[doc['task_id']]) for doc in docs if doc['task_id'] in tasks)
    filed = {row[0] for row in db.execute(f"SELECT f.doc_id FROM attachments f WHERE f.doc_id IS NOT NULL AND NOT {private.see(db, None, 'f.task_id')}")} if secret else set()
    found = {}
    for doc in docs:
        people = named.get(doc['id'], [])
        extra = '、'.join(person['name'] for person in people if person['id'] not in heads)
        found[doc['id']] = dict(closed=bool(doc['closed']), people=people, follows=doc['id'] in home, text=f"「{home[doc['id']]}」里的人" if doc['id'] in home
                                else '看得到这个任务的人' if doc['task_id'] in secret or doc['id'] in filed else '全员' if not doc['closed'] else '主负责人' + (f'和 {extra}' if extra else ''))
    return found


def who(db, doc):
    """这一篇谁能看：closed 是不是只给主负责人，people 另外点了谁，text 是给人看的一句。"""
    return _who(db, [doc])[doc['id']]


def _on_task(db, doc):
    return doc['task_id'] is not None or bool(db.execute('SELECT 1 FROM attachments WHERE doc_id=? AND task_id IS NOT NULL', (doc['id'],)).fetchone())


def can_share(db, viewer, doc):
    """能不能改给谁看：写它的人和主负责人；跟着任务走的在任务上改。"""
    return (doc['user_id'] == viewer or is_lead(db, viewer)) and not _on_task(db, doc)


def _share(db, user_id, doc, closed, people):
    """改这一篇给谁看；和现在一样就不动，返回有没有改。"""
    closed, people = bool(closed), sorted(set(people or ()) - {doc['user_id']})
    if people and not closed:
        raise InvalidAction('全员都看得到，不用再点人。')
    _known(db, people)
    old, inside = who(db, doc), private.folk(db, doc['shelf'])
    follows = inside is not None and not closed   # 私密项目里的「全员」就是项目里的人
    if old['follows'] if follows else not old['follows'] and (closed, people) == (old['closed'], sorted(person['id'] for person in old['people'])):
        return False
    if _on_task(db, doc):
        raise InvalidAction('这篇跟着任务走，谁能看在任务上改。')
    if not can_share(db, user_id, doc):
        raise InvalidAction('只有写它的人和主负责人能改给谁看。')
    if follows:
        private.follow_doc(db, doc['id'], inside)
        return True
    if inside is not None:
        private.outsiders(db, inside, people, doc['shelf'])
    if old['follows']:
        _author_back(db, doc)
    db.execute('UPDATE docs SET closed=?,by_project=0 WHERE id=?', (int(closed), doc['id']))
    db.execute('DELETE FROM doc_people WHERE doc_id=?', (doc['id'],))
    db.executemany('INSERT INTO doc_people (doc_id,user_id) VALUES (?,?)', [(doc['id'], uid) for uid in people])
    return True


# ---------------- 读 ----------------
def _source(db, viewer):
    """谁能看只在这里判断：这个人看得到的资料。任务的上下文跟着任务走，回收站里的不算；从附件整理来的，任务改成私密后也只给看得到任务的人。"""
    return f'''FROM docs d LEFT JOIN tasks t ON t.id=d.task_id LEFT JOIN tasks r ON r.id=COALESCE(t.parent_id,t.id)
        JOIN users w ON w.id=d.updated_by JOIN users o ON o.id=d.user_id
        WHERE (d.task_id IS NULL OR (t.deleted_at IS NULL AND r.deleted_at IS NULL)) AND {opened(db, viewer)} AND {private.see(db, viewer, 'd.task_id')}
            AND {private.see(db, viewer, '(SELECT f.task_id FROM attachments f WHERE f.doc_id=d.id)')}'''


def select(db, viewer, full=True):
    """这个人看得到的资料。项目名以任务现在的为准。只列目录时正文取开头一截。"""
    return f'''SELECT d.id,d.project,d.task_id,d.folder,d.title,{'d.body' if full else 'SUBSTR(d.body,1,1200) body'},LENGTH(d.body) size,d.rev,d.user_id,d.via,
            d.created_at,d.updated_at,d.updated_by,d.shelved_at,d.closed,COALESCE(r.project,d.project,'') shelf,t.title task_title,t.brief task_brief,t.kind task_kind,
            w.name writer,o.name author {_source(db, viewer)}'''


def outline(db, viewer, shelved=False):
    """目录：每篇一行，不带正文。最近改过的在前。"""
    return [dict({key: row[key] for key in ('id', 'title', 'folder', 'shelf', 'task_id', 'closed', 'size', 'updated_at', 'writer')}, name=_name(row)) for row in db.execute(
        f'''SELECT d.id,d.title,d.folder,COALESCE(r.project,d.project,'') shelf,d.task_id,d.closed,LENGTH(d.body) size,d.updated_at,w.name writer,
            t.title task_title,t.brief task_brief,t.kind task_kind {_source(db, viewer)} AND d.shelved_at IS {'NOT ' if shelved else ''}NULL
            ORDER BY d.task_id IS NOT NULL,d.updated_at DESC,d.id DESC''')]


def projects(db, viewer):
    """TA 看得到的项目名：有一篇资料或者一个任务看得到就算。"""
    return {row[0] for row in db.execute(f"SELECT COALESCE(r.project,d.project,'') {_source(db, viewer)} UNION SELECT project FROM tasks t WHERE parent_id IS NULL AND project IS NOT NULL AND {private.see(db, viewer)}")}


def headline(body, limit=70):
    """列表里的一行：跳过开头的属性和小标题，取第一句正文。"""
    body = FRONT.sub('', body)
    lines = [line.strip() for line in body.splitlines() if line.strip()] if not body.startswith('---\n') else []
    line = next((line for line in lines if not line.startswith(('#', '|', '```'))), lines[0] if lines else '').lstrip('#>-* ').replace('**', '')
    line = LINKS.sub(lambda m: m['code'] or m['alias'] or m['target'] or m['label'] or '', line)
    return line if len(line) <= limit else line[:limit] + '…'


def _name(row):
    return plain_title(dict(title=row['task_title'], brief=row['task_brief'], kind=row['task_kind'])) if row['task_id'] else row['title']


def _row(row):
    doc = dict(row)
    doc['name'] = _name(row)
    doc['head'] = headline(row['body'])
    return doc


def get(db, doc_id, viewer, rev=None):
    row = db.execute(select(db, viewer) + ' AND d.id=?', (doc_id,)).fetchone()
    if not row:
        return None
    doc = _row(row)
    doc['latest'] = doc['rev']
    if rev is not None and rev != doc['rev']:
        old = db.execute('''SELECT v.*,u.name writer FROM doc_revs v JOIN users u ON u.id=v.user_id WHERE v.doc_id=? AND v.rev=?''', (doc_id, rev)).fetchone()
        if not old:
            return None
        doc.update(title=old['title'], body=old['body'], size=len(old['body']), rev=old['rev'], writer=old['writer'], via=old['via'], updated_at=old['created_at'])
    return doc


def _at(db, viewer, at):
    """「项目/文件夹」拆成 (项目, 文件夹)。项目名里可能有斜杠，先认最长的；不写就是 None。"""
    at = '/'.join(part.strip() for part in (at or '').split('/') if part.strip())
    if not at:
        return None
    names = {row[0] or LOOSE for row in db.execute(f"SELECT DISTINCT COALESCE(r.project,d.project,'') {_source(db, viewer)}")}
    name = max((name for name in names if at == name or at.startswith(name + '/')), key=len, default=at.split('/')[0])
    return '' if name == LOOSE else name, at[len(name) + 1:]


def _inside(db, viewer, at):
    """在这个文件夹里和它下面的：(条件, 值)。"""
    here = _at(db, viewer, at)
    if not here:
        return [], []
    where, values = ["COALESCE(r.project,d.project,'')=?"], [here[0]]
    if here[1] == CONTEXTS:
        where.append('d.task_id IS NOT NULL')
    elif here[1]:
        where.append('d.task_id IS NULL AND (d.folder=? OR SUBSTR(d.folder,1,?)=?)')
        values += [here[1], len(here[1]) + 1, here[1] + '/']
    return where, values


def listing(db, viewer, project=None, query='', task_id=None, shelved=False, full=False, at=''):
    """最近改过的在前，任务的上下文排在最后。不要 full 时正文只有开头一截。"""
    where, values = _inside(db, viewer, at)
    where.append(f"d.shelved_at IS {'NOT ' if shelved else ''}NULL")
    if project is not None:
        where.append("COALESCE(r.project,d.project,'')=?"); values.append(project)
    if task_id is not None:
        where.append('d.task_id=?'); values.append(task_id)
    if query:
        where.append('(d.title LIKE ? OR d.body LIKE ? OR t.title LIKE ?)'); values += [f'%{query}%'] * 3
    return [_row(row) for row in db.execute(f"{select(db, viewer, full)} AND {' AND '.join(where)} ORDER BY d.task_id IS NOT NULL,d.updated_at DESC,d.id DESC", values)]


def props(body):
    """开头的属性：{键: 文字或[文字]}。只认「键: 值」、[一, 二] 和下面缩进的「- 一」；别的当没有。"""
    front = FRONT.match(body.replace('\r\n', '\n'))
    found, key = {}, None
    plain = lambda text: text[1:-1] if len(text) > 1 and text[0] == text[-1] and text[0] in '"\'' else text
    for line in (front[1] or '').splitlines() if front else ():
        item = re.match(r'[ \t]*-[ \t]+(.+)$', line)
        pair = re.match(r'([^\s:#\-\[{][^:]*):(?:[ \t]+(.*))?$', line)
        if item:
            if key and isinstance(found.setdefault(key, []), list):
                found[key].append(plain(item[1].strip()))
        elif pair:
            key, value = pair[1].strip(), (pair[2] or '').strip()
            if value.startswith('[') and value.endswith(']') and not value.startswith('[['):
                found[key] = [part for part in (plain(part.strip()) for part in re.findall(r'\s*"[^"]*"|\s*\'[^\']*\'|(?:\[\[.*?\]\]|[^,])+', value[1:-1])) if part]
            elif value and value not in ('|', '>', '|-', '>-', '{}'):
                found[key] = plain(value)
            else:
                found.pop(key, None)
        elif line.strip():
            key = None
    return {key: value for key, value in found.items() if value not in ('', [])}


def _natural(value):
    """排序用：里面的数按大小，不按字。"""
    return [(0, int(part), '') if part.isdecimal() else (1, 0, part) for part in re.split(r'(\d+)', value.lower()) if part]


def table(db, viewer, at='', where=(), sort=''):
    """一个文件夹排成表：列是用得最多的几个属性。where 是「键:值」，几条都要对上；sort 是键，前面加 - 就倒过来。键也可以写中文的叫法。
    列名和可选的值都只按 TA 看得到的算。只看开头那一截，不读全部正文。"""
    inside, values = _inside(db, viewer, at)
    rows = []
    for row in db.execute(f'''SELECT d.id,d.title,d.folder,d.closed,d.updated_at,w.name writer,CASE WHEN d.body LIKE '---%' THEN SUBSTR(d.body,1,{FRONT_SIZE}) ELSE '' END front
            {_source(db, viewer)} AND {' AND '.join([*inside, 'd.shelved_at IS NULL', 'd.task_id IS NULL'])} ORDER BY d.updated_at DESC,d.id DESC''', values):
        rows.append(dict(id=row['id'], name=row['title'], folder=row['folder'], closed=bool(row['closed']), updated_at=row['updated_at'], writer=row['writer'], props=props(row['front'])))
    has = lambda row, key: row['props'].get(key, []) if isinstance(row['props'].get(key, []), list) else [row['props'][key]]
    columns = [key for key, _ in Counter(key for row in rows for key in row['props']).most_common(COLUMNS)]
    choices = {key: [value for value, _ in Counter(value for row in rows for value in has(row, key)).most_common(CHOICES)] for key in columns}
    every = {key for row in rows for key in row['props']}
    real = lambda key: key if key in every else next((one for one in sorted(every) if NAMES.get(one.lower()) == key), key)
    for item in where:
        key, _, value = item.partition(':') if isinstance(item, str) else (item[0], ':', item[1])
        rows = [row for row in rows if value.strip() in has(row, real(key.strip()))]
    if sort:
        key = real(sort.lstrip('-'))
        worth = {row['id']: '、'.join(has(row, key)) or (str(row[key] or '') if key in ('name', 'folder', 'writer', 'updated_at') else '') for row in rows}
        rows.sort(key=lambda row: _natural(worth[row['id']]), reverse=sort.startswith('-'))
        rows.sort(key=lambda row: not worth[row['id']])   # 没写的总在最后
    return dict(columns=columns, rows=rows, choices=choices, names={key: NAMES.get(key.lower(), key) for key in columns})


def _pointed(found):
    """一处链接写的是哪个名字；代码和贴图不算。"""
    return None if found['code'] or found['embed'] else found['target'] if found['path'] is None else found['path'].split('#')[0]


def _steps(target):
    return [part for part in unquote(target).strip().rstrip('\\').removesuffix('.md').split('/') if part not in ('', '.', '..')]


def _link(db, doc_id, body):
    """记下正文里链到的名字。"""
    names = {steps[-1].lower() for steps in (_steps(target) for target in map(_pointed, LINKS.finditer(body)) if target) if steps}
    db.execute('DELETE FROM doc_links WHERE doc_id=?', (doc_id,))
    db.executemany('INSERT INTO doc_links (doc_id,name) VALUES (?,?)', [(doc_id, name) for name in names])


def relink(db):
    """启动时补上：第一次升级补全部，以后只补上次启动之后改过的（中间可能退回过不记这个的旧版）。"""
    last = db.execute("SELECT value FROM meta WHERE key='linked_at'").fetchone()
    for (doc_id,) in db.execute('SELECT id FROM docs WHERE updated_at>=? ORDER BY id', (last[0] if last else '',)).fetchall():
        _link(db, doc_id, db.execute('SELECT body FROM docs WHERE id=?', (doc_id,)).fetchone()[0])
    db.execute("INSERT INTO meta (key,value) VALUES ('linked_at',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (now(),))


def resolver(db, viewer):
    """把笔记里写的名字认成资料编号：同一个项目、同一个文件夹的优先；重名又分不清就不认。"""
    names = {}
    for row in db.execute(f"SELECT id,title,folder,shelf FROM ({select(db, viewer, False)}) WHERE task_id IS NULL AND shelved_at IS NULL"):
        names.setdefault(row['title'].lower(), []).append(row)

    def find(target, doc):
        parts = _steps(target)
        if not parts:
            return None
        found = names.get(parts[-1].lower()) or []
        above = '/'.join(parts[:-1])
        score = lambda row: ((bool(above) and (row['shelf'] + '/' + row['folder']).strip('/').endswith(above)) * 4
                             + (row['shelf'] == doc['shelf']) * 2 + (row['folder'] == doc['folder']))
        found = sorted(found, key=score, reverse=True)
        return found[0]['id'] if found and (len(found) == 1 or score(found[0]) > score(found[1])) else None
    return find


def readable(db, doc, viewer):
    """页面上看的正文：去掉开头的属性，双链换成能点的链接；找不到的只留名字。"""
    find = resolver(db, viewer)

    def swap(found):
        if found['code']:
            return found['code']
        if found['embed']:
            return f"（图：{found['target'].strip()}，在写的人电脑上）"
        wiki = found['path'] is None
        words = ((found['alias'] or found['target'].split('/')[-1]) if wiki else found['label']).strip().replace('[', '').replace(']', '') or '这一节'
        doc_id = find(found['target'] if wiki else found['path'].split('#')[0], doc)
        return f'[{words}](/library/{doc_id})' if doc_id else words if wiki or '`' in words else f"{words} `{found['path']}`"
    return LINKS.sub(swap, FRONT.sub('', doc['body']))


def links(db, doc, viewer):
    """这一篇链到了哪些资料（按出现的顺序）。"""
    find = resolver(db, viewer)
    found = [find(target, doc) for target in map(_pointed, LINKS.finditer(doc['body'])) if target]
    wanted = [doc_id for doc_id in dict.fromkeys(found) if doc_id and doc_id != doc['id']]
    rows = {row['id']: _row(row) for row in db.execute(f"{select(db, viewer, False)} AND d.id IN ({','.join('?' * len(wanted))})", wanted)} if wanted else {}
    return [rows[doc_id] for doc_id in wanted if doc_id in rows]


def backlinks(db, doc, viewer):
    """哪些资料提到了这一篇。按记下的名字找；有同名的分不清时，才去读那几篇的正文。"""
    if doc['task_id']:
        return []
    name, found = doc['title'].lower(), []
    find = resolver(db, viewer)
    alone = find(doc['title'], dict(shelf=None, folder=None)) == doc['id']
    for row in db.execute(f"{select(db, viewer, False)} AND d.id<>? AND d.shelved_at IS NULL AND d.id IN (SELECT doc_id FROM doc_links WHERE name=?)", (doc['id'], name)).fetchall():
        if alone or any(find(target, row) == doc['id'] for target in map(_pointed, LINKS.finditer(
                db.execute('SELECT body FROM docs WHERE id=?', (row['id'],)).fetchone()[0])) if target):
            found.append(_row(row))
    return found


def alike(db, doc_id, viewer):
    """和这一篇内容相近的，最像的在前：机器算好交回来的，这里只给 TA 看得到的。"""
    from . import vault
    refs = [(row['kind'], row['id']) for row in db.execute('''SELECT kind_b kind,id_b id,score FROM alike WHERE kind_a='doc' AND id_a=:id
        UNION SELECT kind_a,id_a,score FROM alike WHERE kind_b='doc' AND id_b=:id ORDER BY score DESC''', dict(id=doc_id))]
    seen = vault.seen(db, viewer, refs)
    about = vault.about(db, seen)
    return [dict(kind=ref[0], id=ref[1], **about[ref]) for ref in dict.fromkeys(refs) if ref in about][:ALIKE]


def history(db, doc_id):
    return [dict(row) for row in db.execute('''SELECT v.rev,v.title,LENGTH(v.body) size,v.via,v.created_at,u.name writer FROM doc_revs v
        JOIN users u ON u.id=v.user_id WHERE v.doc_id=? ORDER BY v.rev DESC''', (doc_id,))]


def for_task(db, task, viewer):
    """接这个任务要先读的：它自己的上下文、所属大任务的上下文、这个项目有哪些资料。"""
    parent = task['parent_id']
    own = {row['task_id']: row for task_id in (task['id'], parent) if task_id for row in listing(db, viewer, task_id=task_id, full=True)}
    top = private.root(db, task['id'])
    docs = [row for row in listing(db, viewer, project=top['project']) if not row['task_id']] if top and top['project'] else []
    return dict(own=own.get(task['id']), big=own.get(parent) if parent else None, docs=docs, project=top['project'] if top else None)


# ---------------- 写 ----------------
def _keep(db, doc_id):
    """把现在这一版存进历史，留 KEEP_REVS 份。多了先去掉同一个人一口气写的中间几版（开着编辑器自动传，一分钟就一版），再去掉最早的。"""
    db.execute('''INSERT OR REPLACE INTO doc_revs (doc_id,rev,title,body,user_id,via,created_at)
        SELECT id,rev,title,body,updated_by,via,updated_at FROM docs WHERE id=?''', (doc_id,))
    revs = db.execute('SELECT rev,user_id,created_at FROM doc_revs WHERE doc_id=? ORDER BY rev', (doc_id,)).fetchall()
    while len(revs) > KEEP_REVS:
        at = next((n for n, (old, new) in enumerate(zip(revs, revs[1:])) if old['user_id'] == new['user_id']
                   and (datetime.fromisoformat(new['created_at']) - datetime.fromisoformat(old['created_at'])).total_seconds() < SITTING), 0)
        db.execute('DELETE FROM doc_revs WHERE doc_id=? AND rev=?', (doc_id, revs.pop(at)['rev']))


def _folder(value):
    parts = [part.strip() for part in (value or '').replace('\\', '/').split('/')]
    parts = [part for part in parts if part not in ('', '.', '..')]
    if len('/'.join(parts)) > FOLDER_LIMIT:
        raise InvalidAction(f'文件夹不能超过 {FOLDER_LIMIT} 字。')
    return '/'.join(parts)


def _twin(db, user_id, shelf, folder, title, own=0):
    """同一个文件夹里不能有两篇同名的；看不到的不提。"""
    twin = db.execute(f"SELECT d.id {_source(db, user_id)} AND d.task_id IS NULL AND COALESCE(d.project,'')=? AND d.folder=? AND d.title=? AND d.id<>?",
                      (shelf, folder, title, own)).fetchone()
    if twin:
        raise InvalidAction(f'「{shelf or LOOSE}」里已经有一篇同名的（资料 {twin[0]}），改那一篇就行。')


def save(path, user_id, body, title=None, project=None, task_id=None, doc_id=None, rev=None, via='web', folder=None, closed=None, people=None):
    """新写一篇，或者改一篇（要说清是在第几版上改的）；返回编号。没有变化就不多出一版。
    closed 和 people 是给谁看：新写的不说就是全员，改旧的不说就不动。"""
    body = _text(body, '正文', BODY_LIMIT)
    with connect(path, write=True) as db:
        old = None
        if doc_id is not None:
            old = get(db, doc_id, user_id)
            if not old:
                raise InvalidAction('这篇资料不存在，或者没有开放给你。')
        elif task_id is not None:
            if not (private.can_see(db, user_id, task_id) and db.execute('SELECT 1 FROM tasks WHERE id=? AND deleted_at IS NULL', (task_id,)).fetchone()):
                raise InvalidAction('任务不存在，或者没有开放给你。')
            found = db.execute('SELECT id FROM docs WHERE task_id=?', (task_id,)).fetchone()
            old = get(db, found[0], user_id) if found else None
        on_task = old['task_id'] if old else task_id
        title = CONTEXT if on_task else _text(title if title is not None else old['title'] if old else '', '标题', TITLE_LIMIT)
        check_secrets(title, '标题')
        check_secrets(body)
        if not old and not on_task:
            project, inside = private.enter(db, user_id, _text(project, '项目', 60))
        if not on_task:
            folder = old['folder'] if old else _folder(folder)
            _twin(db, user_id, old['shelf'] if old else project, folder, title, old['id'] if old else 0)
        stamp = now()
        if not old:
            made = db.execute('''INSERT INTO docs (project,task_id,folder,title,body,user_id,via,created_at,updated_at,updated_by)
                VALUES (?,?,?,?,?,?,?,?,?,?)''', (None if on_task else project, on_task, '' if on_task else folder, title, body, user_id, via, stamp, stamp, user_id)).lastrowid
            _keep(db, made)
            _link(db, made, body)
            if not on_task and inside is not None:
                private.follow_doc(db, made, inside)
            if closed is not None:
                _share(db, user_id, dict(id=made, task_id=on_task, user_id=user_id, closed=db.execute('SELECT closed FROM docs WHERE id=?', (made,)).fetchone()[0], shelf=project), closed, people)
            return made
        if rev != old['rev']:
            raise InvalidAction(f'这篇现在是第 {old["rev"]} 版，' + (f'你是在第 {rev} 版上改的。' if rev else '没有说明是在哪一版上改的。')
                                + '先读最新的，把改动并进去再传，免得盖掉别人写的。')
        if (title, body) != (old['title'], old['body']):
            db.execute('UPDATE docs SET title=?,body=?,rev=rev+1,via=?,updated_at=?,updated_by=?,shelved_at=NULL WHERE id=?',
                       (title, body, via, stamp, user_id, old['id']))
            _keep(db, old['id'])
            _link(db, old['id'], body)
        if closed is not None:
            _share(db, user_id, old, closed, people)
        return old['id']


def add(db, user_id, project, folder, title, body):
    """图书管理员整理好的存成一篇，算传文件的人写的；同名就在标题后加编号。"""
    folder, taken = _folder(folder), {row[0] for row in db.execute(   # 只和全员看得到的比：编号也会说出「有一篇同名的」
        f"SELECT d.title {_source(db, None)} AND d.task_id IS NULL AND COALESCE(d.project,'')=?", (project or '',))}
    title = next(name for name in (title, *(f'{title} ({n})' for n in range(2, len(taken) + 3))) if name not in taken)
    stamp = now()
    made = db.execute('''INSERT INTO docs (project,folder,title,body,user_id,via,created_at,updated_at,updated_by) VALUES (?,?,?,?,?,'cli',?,?,?)''',
                      (project or None, folder, title, _text(body, '正文', BODY_LIMIT), user_id, stamp, stamp, user_id)).lastrowid
    _keep(db, made)
    _link(db, made, body)
    inside = private.folk(db, project)
    if inside is not None:
        private.follow_doc(db, made, inside)
    return made


def share(path, user_id, ids, closed, people=()):
    """改几篇给谁看，有一篇不行就都不动，说清是哪一篇；返回改了的编号。私密项目里的「全员」是项目里的人。"""
    with connect(path, write=True) as db:
        changed, ids = [], list(dict.fromkeys(ids))
        for doc_id in ids:
            row = db.execute(f'{select(db, user_id, False)} AND d.id=?', (doc_id,)).fetchone()
            if not row:
                raise InvalidAction('这篇资料不存在，或者没有开放给你。')
            try:
                if _share(db, user_id, row, closed, people):
                    changed.append(doc_id)
            except InvalidAction as error:
                raise InvalidAction(f'「{_name(row)}」（资料 {doc_id}）：{error}这一批都没有动。') if len(ids) > 1 else error
        return changed


def move(path, user_id, doc_id, project=None, folder=None, title=None):
    """换项目、换文件夹、改名；没写的照旧。正文不动，改了名才算新的一版。返回哪几篇里还写着旧名字（TA 看得到的）。"""
    with connect(path, write=True) as db:
        row = db.execute(f'{select(db, user_id, False)} AND d.id=?', (doc_id,)).fetchone()
        if not row:
            raise InvalidAction('这篇资料不存在，或者没有开放给你。')
        if row['task_id']:
            raise InvalidAction('任务的上下文跟着任务走，不能单独挪。')
        project = row['shelf'] if project is None else _text(project, '项目', 60)
        folder = row['folder'] if folder is None else _folder(folder)
        title = row['title'] if title is None else _text(title, '标题', TITLE_LIMIT)
        check_secrets('\n'.join((title, project, folder)), '要改的名字')
        if project != row['shelf']:   # 只差大小写的是同一个项目；库里怎么算就怎么算
            project = private.enter(db, user_id, project)[0] if db.execute('SELECT ?=? COLLATE NOCASE', (project, row['shelf'])).fetchone()[0] else _cross(db, user_id, row, project)
        _twin(db, user_id, project, folder, title, doc_id)
        linked = backlinks(db, row, user_id) if title != row['title'] else []
        db.execute('UPDATE docs SET project=?,folder=? WHERE id=?', (project or None, folder, doc_id))
        if title != row['title']:
            db.execute('UPDATE docs SET title=?,rev=rev+1,updated_at=?,updated_by=? WHERE id=?', (title, now(), user_id, doc_id))
            _keep(db, doc_id)
        return linked


def _cross(db, user_id, row, project):
    """换项目：挪进私密项目就跟着它；从私密项目里挪出来的，还是只给原来那些人看。返回项目名。"""
    project, inside = private.enter(db, user_id, project)
    follows = db.execute('SELECT by_project FROM docs WHERE id=?', (row['id'],)).fetchone()[0]
    if inside is not None:
        if not can_share(db, user_id, row):
            raise InvalidAction('挪进私密项目会改变谁能看，只有写它的人和主负责人能挪。')
        if follows or not row['closed']:
            private.follow_doc(db, row['id'], inside)
        else:
            private.outsiders(db, inside, [person['id'] for person in who(db, row)['people']], project)
    elif follows:
        _author_back(db, row)
        db.execute('UPDATE docs SET by_project=0 WHERE id=?', (row['id'],))
        db.execute('DELETE FROM doc_people WHERE doc_id=? AND user_id=?', (row['id'], row['user_id']))
    return project


def _author_back(db, doc):
    """不再跟着私密项目走的，写它的人一直看得到。TA 已经不在项目里的，先停下来问。"""
    inside = private.folk(db, doc['shelf'])
    if inside is not None and doc['user_id'] not in inside:
        name = db.execute('SELECT name FROM users WHERE id=?', (doc['user_id'],)).fetchone()[0]
        raise InvalidAction(f"这篇是{name}写的，TA 已经不在「{doc['shelf']}」里了，这样改 TA 又看得到。先在项目页把 TA 加回来，或者另存成新的一篇。")


def shelve(path, user_id, doc_id, away=True):
    with connect(path, write=True) as db:
        if not get(db, doc_id, user_id):
            raise InvalidAction('这篇资料不存在，或者没有开放给你。')
        db.execute('UPDATE docs SET shelved_at=? WHERE id=?', (now() if away else None, doc_id))


def carry(db, task_id, follow):
    """收一期：上下文抄一份到下一期，接着用。"""
    made = db.execute('''INSERT INTO docs (project,task_id,title,body,user_id,via,created_at,updated_at,updated_by)
        SELECT project,?,title,body,user_id,via,created_at,updated_at,updated_by FROM docs WHERE task_id=? AND shelved_at IS NULL''', (follow, task_id))
    if made.rowcount:
        _keep(db, made.lastrowid)
        _link(db, made.lastrowid, db.execute('SELECT body FROM docs WHERE id=?', (made.lastrowid,)).fetchone()[0])
