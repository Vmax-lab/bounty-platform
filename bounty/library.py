"""资料库：协作要用的资料，人和各自的 AI 都能查、能改。

- 写法不限：几篇、怎么分文件夹、怎么互相链接都随意，适应它是图书管理员（librarian.py）的事。任务上另有一段「上下文」
  （docs.task_id），接任务时一起读到。只放协作要用的，个人的资料留在各自本地。
- 谁都能改。改之前要先读到最新一版（rev 对得上才收），免得两个 AI 互相盖掉；旧版留最近 KEEP_REVS 份，改错了能找回。
- 不用的收起来，不删。任务彻底删除时，它的上下文跟着删。
- 传上来时拦下像密码、密钥和公网地址的内容，只说在第几行，不把原文再显示一遍。拦不全，写的人自己也要看。
- 也收 Obsidian 的文件夹（命令行同步）：folder 是它在项目里的文件夹，[[双链]] 和指向别的笔记的相对链接照样能点，
  每篇下面列出哪些资料提到了它。开头的属性只给 AI 看，页面不显示。"""
import ipaddress
import re
from urllib.parse import unquote

from flask import Blueprint, abort, flash, g, redirect, render_template, request, url_for

from . import nearby, private
from .db import connect
from .service import InvalidAction, now, plain_title

TITLE_LIMIT, FOLDER_LIMIT, BODY_LIMIT = 120, 200, 20000
KEEP_REVS = 30
BRIEF_LIST = 8          # 首页每个项目先列这么多篇
CONTEXT = '上下文'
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
ADDRESS = re.compile(r'(?<![\d.])\d{1,3}(?:\.\d{1,3}){3}(?![\d.])')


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


def check_secrets(text):
    """像密码、密钥、公网地址的不收。只报行号和种类，不回显原文。"""
    found = spot(text)
    if found:
        raise InvalidAction(f'第 {found[0]} 行像是{found[1]}，没有保存。改成写它放在哪、找谁要，再传一次。')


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


# ---------------- 读 ----------------
def select(db, viewer, full=True):
    """这个人看得到的资料；任务的上下文跟着任务走，回收站里的不算。从附件整理来的，任务改成私密后也只给看得到任务的人。
    项目名以任务现在的为准。只列目录时正文取开头一截。"""
    return f'''SELECT d.id,d.project,d.task_id,d.folder,d.title,{'d.body' if full else 'SUBSTR(d.body,1,1200) body'},LENGTH(d.body) size,d.rev,d.user_id,d.via,
            d.created_at,d.updated_at,d.updated_by,d.shelved_at,COALESCE(r.project,d.project,'') shelf,t.title task_title,t.brief task_brief,t.kind task_kind,
            w.name writer,o.name author FROM docs d
        LEFT JOIN tasks t ON t.id=d.task_id LEFT JOIN tasks r ON r.id=COALESCE(t.parent_id,t.id)
        JOIN users w ON w.id=d.updated_by JOIN users o ON o.id=d.user_id
        WHERE (d.task_id IS NULL OR (t.deleted_at IS NULL AND r.deleted_at IS NULL)) AND {private.see(db, viewer, 'd.task_id')}
            AND {private.see(db, viewer, '(SELECT f.task_id FROM attachments f WHERE f.doc_id=d.id)')}'''


def headline(body, limit=70):
    """列表里的一行：跳过开头的属性和小标题，取第一句正文。"""
    body = FRONT.sub('', body)
    lines = [line.strip() for line in body.splitlines() if line.strip()] if not body.startswith('---\n') else []
    line = next((line for line in lines if not line.startswith(('#', '|', '```'))), lines[0] if lines else '').lstrip('#>-* ').replace('**', '')
    line = LINKS.sub(lambda m: m['code'] or m['alias'] or m['target'] or m['label'] or '', line)
    return line if len(line) <= limit else line[:limit] + '…'


def _row(row):
    doc = dict(row)
    doc['name'] = f"{plain_title(dict(title=row['task_title'], brief=row['task_brief'], kind=row['task_kind']))}" if row['task_id'] else row['title']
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


def listing(db, viewer, project=None, query='', task_id=None, shelved=False, full=False):
    """最近改过的在前，任务的上下文排在最后。不要 full 时正文只有开头一截。"""
    where, values = [f"d.shelved_at IS {'NOT ' if shelved else ''}NULL"], []
    if project is not None:
        where.append("COALESCE(r.project,d.project,'')=?"); values.append(project)
    if task_id is not None:
        where.append('d.task_id=?'); values.append(task_id)
    if query:
        where.append('(d.title LIKE ? OR d.body LIKE ? OR t.title LIKE ?)'); values += [f'%{query}%'] * 3
    return [_row(row) for row in db.execute(f"{select(db, viewer, full)} AND {' AND '.join(where)} ORDER BY d.task_id IS NOT NULL,d.updated_at DESC,d.id DESC", values)]


def shelves(rows):
    found = {}
    for row in rows:
        found.setdefault(row['shelf'], []).append(row)
    return sorted(found.items(), key=lambda item: (not item[0], item[0]))


def folders(rows):
    """一个项目里按文件夹分好；不在文件夹里的在最前，任务的上下文在最后。"""
    found = {}
    for row in rows:
        found.setdefault((row['task_id'] is not None, row['folder']), []).append(row)
    return [(CONTEXT if on_task else folder, docs) for (on_task, folder), docs in sorted(found.items())]


def resolver(db, viewer):
    """把笔记里写的名字认成资料编号：同一个项目、同一个文件夹的优先；重名又分不清就不认。"""
    names = {}
    for row in db.execute(f"SELECT id,title,folder,shelf FROM ({select(db, viewer, False)}) WHERE task_id IS NULL AND shelved_at IS NULL"):
        names.setdefault(row['title'].lower(), []).append(row)

    def find(target, doc):
        parts = [part for part in unquote(target).strip().rstrip('\\').removesuffix('.md').split('/') if part not in ('', '.', '..')]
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
    found = [find(m['target'] if m['path'] is None else m['path'].split('#')[0], doc) for m in LINKS.finditer(doc['body']) if not m['code'] and not m['embed']]
    wanted = [doc_id for doc_id in dict.fromkeys(found) if doc_id and doc_id != doc['id']]
    rows = {row['id']: _row(row) for row in db.execute(f"{select(db, viewer, False)} AND d.id IN ({','.join('?' * len(wanted))})", wanted)} if wanted else {}
    return [rows[doc_id] for doc_id in wanted if doc_id in rows]


def backlinks(db, doc, viewer):
    """哪些资料提到了这一篇。"""
    if doc['task_id']:
        return []
    find = resolver(db, viewer)
    rows = db.execute(f"{select(db, viewer)} AND d.id<>? AND d.shelved_at IS NULL AND INSTR(LOWER(d.body),?)", (doc['id'], doc['title'].lower())).fetchall()
    return [_row(row) for row in rows if any(not m['code'] and not m['embed'] and find(m['target'] if m['path'] is None else m['path'].split('#')[0], row) == doc['id']
                                             for m in LINKS.finditer(row['body']))]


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
    """把现在这一版存进历史，只留最近 KEEP_REVS 份。"""
    db.execute('''INSERT OR REPLACE INTO doc_revs (doc_id,rev,title,body,user_id,via,created_at)
        SELECT id,rev,title,body,updated_by,via,updated_at FROM docs WHERE id=?''', (doc_id,))
    db.execute('DELETE FROM doc_revs WHERE doc_id=? AND rev<=(SELECT rev FROM docs WHERE id=?)-?', (doc_id, doc_id, KEEP_REVS))


def _folder(value):
    parts = [part.strip() for part in (value or '').replace('\\', '/').split('/')]
    parts = [part for part in parts if part not in ('', '.', '..')]
    if len('/'.join(parts)) > FOLDER_LIMIT:
        raise InvalidAction(f'文件夹不能超过 {FOLDER_LIMIT} 字。')
    return '/'.join(parts)


def save(path, user_id, body, title=None, project=None, task_id=None, doc_id=None, rev=None, via='web', folder=None):
    """新写一篇，或者改一篇（要说清是在第几版上改的）；返回编号。没有变化就不多出一版。"""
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
        check_secrets(title + '\n' + body if not on_task else body)
        if not old and not on_task:
            project = _text(project, '项目', 60)
        if not on_task:
            shelf, folder = old['shelf'] if old else project, old['folder'] if old else _folder(folder)
            twin = db.execute(f"SELECT id FROM ({select(db, user_id, False)}) WHERE task_id IS NULL AND shelf=? AND folder=? AND title=? AND id<>?",
                              (shelf, folder, title, old['id'] if old else 0)).fetchone()   # 看不到的不提
            if twin:
                raise InvalidAction(f'「{shelf}」里已经有一篇同名的（资料 {twin[0]}），改那一篇就行。')
        stamp = now()
        if not old:
            made = db.execute('''INSERT INTO docs (project,task_id,folder,title,body,user_id,via,created_at,updated_at,updated_by)
                VALUES (?,?,?,?,?,?,?,?,?,?)''', (None if on_task else project, on_task, '' if on_task else folder, title, body, user_id, via, stamp, stamp, user_id)).lastrowid
            _keep(db, made)
            return made
        if rev != old['rev']:
            raise InvalidAction(f'这篇现在是第 {old["rev"]} 版，' + (f'你是在第 {rev} 版上改的。' if rev else '没有说明是在哪一版上改的。')
                                + '先读最新的，把改动并进去再传，免得盖掉别人写的。')
        if (title, body) != (old['title'], old['body']):
            db.execute('UPDATE docs SET title=?,body=?,rev=rev+1,via=?,updated_at=?,updated_by=?,shelved_at=NULL WHERE id=?',
                       (title, body, via, stamp, user_id, old['id']))
            _keep(db, old['id'])
        return old['id']


def add(db, user_id, project, folder, title, body):
    """图书管理员整理好的存成一篇，算传文件的人写的；同名就在标题后加编号。"""
    folder, taken = _folder(folder), {row[0] for row in db.execute("SELECT title FROM docs WHERE task_id IS NULL AND COALESCE(project,'')=?", (project or '',))}
    title = next(name for name in (title, *(f'{title} ({n})' for n in range(2, len(taken) + 3))) if name not in taken)
    stamp = now()
    made = db.execute('''INSERT INTO docs (project,folder,title,body,user_id,via,created_at,updated_at,updated_by) VALUES (?,?,?,?,?,'cli',?,?,?)''',
                      (project or None, folder, title, _text(body, '正文', BODY_LIMIT), user_id, stamp, stamp, user_id)).lastrowid
    _keep(db, made)
    return made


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


# ---------------- 页面 ----------------
def install(app):
    from . import attach, librarian   # 它们要用这里的读写，放在装页面时再引入
    path = app.config['DATABASE']
    page = Blueprint('library', __name__, url_prefix='/library')

    @page.before_request
    def signed_in():
        if not g.get('user'):
            return redirect(url_for('auth', mode='login'))

    def projects(db):
        return [row[0] for row in db.execute(f'''SELECT DISTINCT project FROM tasks t WHERE project IS NOT NULL AND deleted_at IS NULL
            AND {private.see(db, g.user['id'])} UNION SELECT project FROM ({select(db, g.user['id'], False)}) WHERE project IS NOT NULL ORDER BY 1''')]

    @page.get('')
    def board():
        query, project = request.args.get('q', '').strip()[:100], request.args.get('project')
        shelved = request.args.get('shelved') == '1'
        with connect(path) as db:
            rows = listing(db, g.user['id'], project, query, shelved=shelved)
            return render_template('library.html', groups=shelves(rows), folders=folders, brief=BRIEF_LIST if project is None and not query and not shelved else 10 ** 6,
                                   query=query, project=project, shelved=shelved, away=len(listing(db, g.user['id'], shelved=True)),
                                   asks=librarian.recent(db, 5), online=librarian.online(db))

    @page.get('/<int:doc_id>')
    def show(doc_id):
        with connect(path) as db:
            doc = get(db, doc_id, g.user['id'], request.args.get('rev', type=int))
            if not doc:
                abort(404)
            back = backlinks(db, doc, g.user['id'])
            known = {doc_id} | {row['id'] for row in [*back, *links(db, doc, g.user['id'])]}   # 已经连着的不重复推荐
            alike = [item for item in nearby.alike(db, librarian.holdings(db), ('doc', doc_id)) if item['ref'][0] != 'doc' or item['ref'][1] not in known]
            return render_template('library_doc.html', doc=doc, body=readable(db, doc, g.user['id']), revs=history(db, doc_id), backlinks=back, alike=alike,
                                   files=attach.of_doc(db, doc_id, g.user['id']))

    def editor(status=200, **values):
        with connect(path) as db:
            return render_template('library_edit.html', known=projects(db), limit=BODY_LIMIT, **values), status

    @page.route('/new', methods=['GET', 'POST'])
    def new():
        source = request.form if request.method == 'POST' else request.args
        task_id = int(source['task']) if source.get('task', '').isdigit() else None
        task = None
        if task_id:
            with connect(path) as db:
                if not private.can_see(db, g.user['id'], task_id):
                    abort(404)
                task = db.execute('SELECT * FROM tasks WHERE id=? AND deleted_at IS NULL', (task_id,)).fetchone()
                found = db.execute('SELECT id FROM docs WHERE task_id=?', (task_id,)).fetchone()
            if not task:
                abort(404)
            if found and request.method == 'GET':
                return redirect(url_for('library.edit', doc_id=found[0]))
        values = dict(doc=None, task=task, title=source.get('title', ''), project=source.get('project', ''), body=source.get('body', ''))
        if request.method == 'GET' and source.get('ask', '').isdigit():   # 把图书管理员的回答存下来，先让人改一遍
            with connect(path) as db:
                item = librarian.one(db, int(source['ask']))
            if item and item['answer'] and not item['closed']:
                values.update(title=item['question'][:TITLE_LIMIT], project=item['project'], body=item['answer'])
        if request.method == 'POST':
            try:
                doc_id = save(path, g.user['id'], values['body'], values['title'], values['project'], task_id)
            except InvalidAction as error:
                flash(str(error), 'error')
                return editor(400, **values)
            return done(doc_id, task_id)
        return editor(**values)

    def done(doc_id, task_id):
        flash('保存了。', 'success')
        return redirect(url_for('detail', task_id=task_id, view='context') + '#context' if task_id else url_for('library.show', doc_id=doc_id))

    @page.route('/<int:doc_id>/edit', methods=['GET', 'POST'])
    def edit(doc_id):
        with connect(path) as db:
            doc = get(db, doc_id, g.user['id'])
            if not doc:
                abort(404)
            task = db.execute('SELECT * FROM tasks WHERE id=?', (doc['task_id'],)).fetchone() if doc['task_id'] else None
        values = dict(doc=doc, task=task, title=doc['title'], project=doc['shelf'], body=doc['body'])
        if request.method == 'POST':
            values.update(title=request.form.get('title', ''), body=request.form.get('body', ''))
            try:
                save(path, g.user['id'], values['body'], values['title'] or None, doc_id=doc_id, rev=request.form.get('rev', type=int))
            except InvalidAction as error:
                flash(str(error), 'error')
                return editor(400, **values)
            return done(doc_id, doc['task_id'])
        return editor(**values)

    @page.post('/<int:doc_id>/shelve')
    def put_away(doc_id):
        away = request.form.get('away') == '1'
        try:
            shelve(path, g.user['id'], doc_id, away)
        except InvalidAction as error:
            flash(str(error), 'error')
            return redirect(url_for('library.board'))
        flash('收起来了，在「收起来的」里能找回。' if away else '放回来了。', 'success')
        return redirect(url_for('library.board') if away else url_for('library.show', doc_id=doc_id))

    librarian.install(page, path)
    app.register_blueprint(page)
