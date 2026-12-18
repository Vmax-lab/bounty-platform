"""资料页：书架、文件夹树、单篇、表格、写和改、给谁看、主负责人名单，以及问图书管理员。
读写和谁能看都在 library.py、librarian.py，这里只管摆出来。目录一律取不带正文的那份，正文只取要显示的那几篇。"""
import re

from flask import Blueprint, abort, flash, g, jsonify, redirect, render_template, request, url_for

from . import attach, librarian, library, private, projects
from .db import connect
from .service import InvalidAction

CONTEXTS, LOOSE = library.CONTEXTS, library.LOOSE   # 树里的两个固定名字
SPINES, LATEST, SOME, ALL = 24, 4, 8, 100     # 书架上几本；每个项目先列几篇；文件夹里分组时每组几篇；一页最多几篇
WEB_BYTES = 100 * 1024                        # 网页表单装得下的正文
TONES = {'open': '没开始 还没开始 还没人做 待办 todo open draft 草稿', 'active': '在做 进行中 在谈 doing active wip 在写',
         'review': '等验收 待确认 等确认 review 待定', 'done': '定了 做完了 完成 已完成 done finished closed'}
TONES = {word: tone for tone, words in TONES.items() for word in words.split()}


def spot(row):
    """这一篇在树里的哪儿：(项目, 文件夹)。"""
    return row['shelf'] or LOOSE, CONTEXTS if row['task_id'] else row['folder']


def find(rows, at):
    """把网址里的 at 认成 (项目, 文件夹)。项目名里可能有斜杠，先认最长的。"""
    at = '/'.join(part.strip() for part in at.split('/') if part.strip())
    if not at:
        return None
    names = {spot(row)[0] for row in rows}
    name = max((name for name in names if at == name or at.startswith(name + '/')), key=len, default=at.split('/')[0])
    return name, at[len(name) + 1:]


def under(row, here):
    """在这个文件夹里，或者在它下面的文件夹里。"""
    if not here:
        return True
    project, folder = spot(row)
    return project == here[0] and (not here[1] or folder == here[1] or folder.startswith(here[1] + '/'))


def tree(rows, here=None):
    """文件夹树。只展开正在看的那一支，别的只有数目；里面的全是只给部分人看的，就带一把锁。"""
    top = {}
    for row in rows:
        project, folder = spot(row)
        level, path = top, ''
        for name in (project, *(part for part in folder.split('/') if part)):
            path = f'{path}/{name}' if path else name
            node = level.setdefault(name, dict(name=name, path=path, count=0, shut=0, kids={}))
            node['count'] += 1
            node['shut'] += row['shut'] or row['inside'] and level is top
            level = node['kids']
    now = '/'.join(part for part in here or () if part)

    def tidy(level):
        nodes = sorted(level.values(), key=lambda node: (node['name'] in (LOOSE, CONTEXTS), node['name']))
        for node in nodes:
            opened = now == node['path'] or now.startswith(node['path'] + '/')
            node.update(here=now == node['path'], open=opened, locked=node['shut'] == node['count'], more=bool(node['kids']), kids=tidy(node['kids']) if opened else [])
        return nodes
    return tidy(top)


def groups(rows, here):
    """按文件夹分开：直接放在这里的在最前，任务的上下文在最后。"""
    found = {}
    for row in rows:
        found.setdefault(spot(row)[1], []).append(row)
    inside = here[1]
    return [dict(name=folder[len(inside):].strip('/') if folder != inside else '', path=f'{here[0]}/{folder}' if folder else here[0], docs=docs)
            for folder, docs in sorted(found.items(), key=lambda item: (item[0] != inside, item[0] == CONTEXTS, item[0]))]


def clean(value):
    """属性里的字：去掉双链的方括号和引号。"""
    return re.sub(r'\[\[(?:[^\]|]*\|)?([^\]]*)\]\]', r'\1', str(value)).strip().strip('"\'')


def install(app):
    path = app.config['DATABASE']
    page = Blueprint('library', __name__, url_prefix='/library')

    @page.before_request
    def signed_in():
        if not g.get('user'):
            return redirect(url_for('auth', mode='login'))

    @page.context_processor
    def words():
        return dict(prop_name=lambda key: library.NAMES.get(key.lower(), key), prop_tone=lambda value: TONES.get(clean(value).lower(), ''), prop_text=clean)

    def heads(db, rows):
        """要列出来的这几篇，各取开头一句。"""
        ids = list({row['id'] for row in rows})
        return {row['id']: library.headline(row['body']) for row in
                db.execute(f"{library.select(db, g.user['id'], False)} AND d.id IN ({','.join('?' * len(ids))})", ids)} if ids else {}

    def newest(rows):
        return sorted(rows, key=lambda row: (row['updated_at'], row['id']), reverse=True)

    def known_to(db, rows):
        """每篇给谁看，写在目录上：shut 是不是只给部分人；跟着私密项目走的是 inside，锁挂在项目上，不逐篇挂。"""
        told = library._who(db, rows)
        for row in rows:
            row['seen'] = told[row['id']]['text']
            row['inside'] = told[row['id']]['follows']
            row['shut'] = row['seen'] != '全员' and not row['inside']
        return rows

    def here_url(**changes):
        """这一页，只换其中几样；where 可以有好几个。"""
        args = {**request.args.to_dict(flat=False), **changes}
        return url_for(request.endpoint, **(request.view_args or {}), **{key: value for key, value in args.items() if value not in (None, '', [])})

    # ---------------- 书架和文件夹 ----------------
    @page.get('')
    def board():
        args, me = request.args, g.user['id']
        query, shelved = args.get('q', '').strip()[:100], args.get('shelved') == '1'
        at = args['at'] if 'at' in args else args['project'].strip() or LOOSE if 'project' in args else ''
        with connect(path) as db:
            rows = known_to(db, newest(library.outline(db, me, shelved)))
            here = find(rows, at)
            inside = [row for row in rows if under(row, here)]
            project, folder = here or ('', '')
            at = '/'.join(part for part in (project, folder) if part)
            base = dict(tree=tree(rows, here), loc=here, at=at, query=query, shelved=shelved, online=librarian.online(db), here_url=here_url,
                        lead=library.is_lead(db, me), spines=SPINES, level=project and project != LOOSE and level_of(db, me, project))
            if query:
                hits = {row['id'] for row in library.listing(db, me, None, query, shelved=shelved)}
                inside = [row for row in inside if row['id'] in hits]
            grid, where, stand = None, [item for item in args.getlist('where') if ':' in item][:6], inside
            papers = [row for row in inside if not row['task_id']]   # 任务的上下文没有属性，不进表格
            if here and papers and not query and not shelved and args.get('view') == 'table':
                inside = papers
                grid = library.table(db, me, at, where, args.get('sort', ''))
                about = {row['id']: row for row in inside}
                for row in grid['rows']:
                    row.update(seen=about[row['id']]['seen'], shut=about[row['id']]['shut'])
                hits = {row['id'] for row in grid['rows']}
                stand = sorted(inside, key=lambda row: row['id'] not in hits)   # 筛中的先上架
            if here and not query:
                parts = groups(inside, here)
                cap = ALL if len(parts) == 1 else SOME
                if args.get('all') == '1':
                    cap = len(inside)
                shown = [] if grid else [row for part in parts for row in part['docs'][:cap]]
            else:
                sets = {}
                for row in inside:
                    sets.setdefault(spot(row)[0], []).append(row)
                cap = LATEST if not query and not shelved else ALL
                parts = [dict(name=name, path=name, docs=docs, kids=tree(docs, (name, ''))[0]['kids'])
                         for name, docs in sorted(sets.items(), key=lambda item: (item[0] == LOOSE, item[0]))]
                shown = [row for part in parts for row in part['docs'][:cap]]
            return render_template('library.html', **base, groups=parts, cap=cap, heads=heads(db, shown), inside=inside, stand=stand, papers=papers, grid=grid, most=ALL if args.get('all') != '1' else len(inside), where=where, used={item.split(':', 1)[0] for item in where}, sort=args.get('sort', ''),
                                   away=0 if shelved else len(library.outline(db, me, True)), asks=[] if here or query or shelved else librarian.recent(db, me, 4))

    # ---------------- 单篇 ----------------
    @page.get('/<int:doc_id>')
    def show(doc_id):
        me = g.user['id']
        with connect(path) as db:
            doc = library.get(db, doc_id, me, request.args.get('rev', type=int))
            if not doc:
                abort(404)
            rows = known_to(db, library.outline(db, me))
            here = spot(doc)
            back = library.backlinks(db, doc, me)
            known = {doc_id} | {row['id'] for row in [*back, *library.links(db, doc, me)]}   # 已经连着的不重复推荐
            alike = [item for item in library.alike(db, doc_id, me) if item['kind'] != 'doc' or item['id'] not in known]
            return render_template('library_doc.html', doc=doc, who=library.who(db, doc), can_share=library.can_share(db, me, doc), props=library.props(doc['body']),
                                   body=library.readable(db, doc, me), revs=library.history(db, doc_id), backlinks=back, alike=alike, files=attach.of_doc(db, doc_id, me),
                                   tree=tree(rows, here), loc=here, at='/'.join(part for part in here if part), lead=library.is_lead(db, me),
                                   beside=newest([row for row in rows if spot(row) == here]))

    # ---------------- 写和改 ----------------
    def everyone(db):
        return [dict(row) for row in db.execute('SELECT id,name FROM users ORDER BY name')]

    def chosen():
        """表单里选的「给谁看」：(只给主负责人, 另外点的人)；没有这一栏就都是 None，照原来的。"""
        if request.form.get('to') not in ('all', 'leads'):
            return None, None
        closed = request.form['to'] == 'leads'
        return closed, [int(uid) for uid in request.form.getlist('people') if uid.isdigit()] if closed else []

    def level_of(db, viewer, project):
        """这个项目私密的话，有哪些人看得到。"""
        here = projects.about(db, viewer, project)
        return here if here and here['private'] else None

    def spoken(closed, people):
        """「给谁看」写成一句，好比有没有改过。"""
        return ','.join(['leads', *map(str, sorted(people))]) if closed else 'all'

    def picker(db, doc=None, shut=False, beyond=False, project=''):
        """选人要用的：所有人、主负责人是谁、现在选的是什么。shut 是新写的先选成只给主负责人。"""
        now = library.who(db, doc) if doc else dict(closed=shut, people=[])
        if now.get('follows'):   # 跟着私密项目走的，就是「项目里的人」那一档
            now = dict(closed=False, people=[])
        older = len(library.history(db, doc['id'])) - 1 if doc and now['closed'] else 0   # 改成全员时，旧版也跟着公开
        closed, people = chosen() if request.method == 'POST' else (None, None)
        leads = [row['id'] for row in library.leads(db)]
        always = {*leads, doc['user_id'] if doc else g.user['id']}
        return dict(inside=level_of(db, g.user['id'], request.form.get('project') or (doc['shelf'] if doc else project)), people=everyone(db), always=always, was=request.form.get('was_who') or spoken(now['closed'], {row['id'] for row in now['people']} - always), writer=doc['user_id'] if doc else g.user['id'], leads=leads, older=older, beyond=beyond,
                    closed=now['closed'] if closed is None else closed, picked={row['id'] for row in now['people']} if people is None else set(people))

    def editor(status=200, closed=False, beyond=False, action=None, **values):
        doc, form = values['doc'], request.form
        values.update({key: form.get(key, values[key[4:]]) for key in ('was_project', 'was_folder')})   # 打开时是什么样，被拦下来也不换
        with connect(path) as db:
            rows = library.outline(db, g.user['id'])
            known = sorted({row['shelf'] for row in rows if row['shelf']} | {row[0] for row in db.execute(
                f"SELECT DISTINCT project FROM tasks t WHERE parent_id IS NULL AND project IS NOT NULL AND deleted_at IS NULL AND {private.see(db, g.user['id'])}")})
            choose = picker(db, doc, closed, beyond, values['project']) if not values['task'] and (not doc or library.can_share(db, g.user['id'], doc)) else None
            return render_template('library_edit.html', action=action, known=known, shut_projects=projects.shut(db, g.user['id']), folders=sorted({row['folder'] for row in rows if row['folder'] and not row['task_id']}), choose=choose,
                                   limit=library.BODY_LIMIT, web_bytes=WEB_BYTES, too_long=request.method == 'GET' and len(values['body'].encode()) > WEB_BYTES, **values), status

    def done(doc_id, task_id):
        flash('保存了。', 'success')
        return redirect(url_for('detail', task_id=task_id, view='context') + '#context' if task_id else url_for('library.show', doc_id=doc_id))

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
        values = dict(doc=None, rev='', task=task, title=source.get('title', ''), project=source.get('project', ''), folder=source.get('folder', ''), body=source.get('body', ''))
        if request.method == 'GET' and source.get('at'):   # 从哪个文件夹点的「写一篇」，就放进哪个
            with connect(path) as db:
                project, folder = find(library.outline(db, g.user['id']), source['at']) or ('', '')
            values.update(project='' if project == LOOSE else project, folder='' if folder == CONTEXTS else folder)
        if request.method == 'GET' and source.get('ask', '').isdigit():   # 把图书管理员的回答存下来，先让人改一遍
            with connect(path) as db:
                item = librarian.one(db, int(source['ask']), g.user['id'])
                beyond = bool(item and item['closed']) and librarian.beyond_leads(db, item['id'])
            if item and item['state'] == 'done':
                values.update(beyond=beyond, title=item['question'][:library.TITLE_LIMIT], project=item['project'], body=item['answer'], closed=item['closed'])
        if request.method == 'POST':
            if task and found:                              # 写的时候别人先写好了：当成改那一份，并好了再存
                with connect(path) as db:
                    doc = library.get(db, found[0], g.user['id'])
                flash('刚刚有人先写了一份。', 'error')
                return editor(409, **dict(values, doc=doc, rev=0), action=url_for('library.edit', doc_id=doc['id']))
            closed, people = chosen()
            try:
                doc_id = library.save(path, g.user['id'], values['body'], values['title'], values['project'], task_id, folder=values['folder'], closed=closed, people=people)
            except InvalidAction as error:
                flash(str(error), 'error')
                return editor(400, **values)
            return done(doc_id, task_id)
        return editor(**values)

    @page.route('/<int:doc_id>/edit', methods=['GET', 'POST'])
    def edit(doc_id):
        with connect(path) as db:
            doc = library.get(db, doc_id, g.user['id'])
            if not doc and request.method == 'POST' and request.form.get('body', '').strip():   # 写到一半看不到了：写的字还给 TA
                flash('这篇收起来了，或者不再给你看了。你写的还在下面，想留就存成新的一篇。', 'error')
                return editor(404, closed=True, doc=None, rev='', task=None, action=url_for('library.new'), **{key: request.form.get(key, '') for key in ('title', 'project', 'folder', 'body')})
            if not doc:
                abort(404)
            task = db.execute('SELECT * FROM tasks WHERE id=?', (doc['task_id'],)).fetchone() if doc['task_id'] else None
            linked = [row['name'] for row in library.backlinks(db, doc, g.user['id'])] if request.form.get('title', doc['title']).strip() != doc['title'] else []
        values = dict(doc=doc, task=task, title=doc['title'], project=doc['shelf'], folder=doc['folder'], body=doc['body'], rev=doc['rev'])
        if request.method == 'POST':
            form = request.form
            base = form.get('rev', type=int)   # 在哪一版上改的；被拦下来也不换，免得再点一次就盖掉别人的
            values.update(rev=base, title=form.get('title', ''), body=form.get('body', ''), project=form.get('project', doc['shelf']).strip(), folder=form.get('folder', doc['folder']).strip())
            for key, now_ in (('project', doc['shelf']), ('folder', doc['folder'])):   # 没改过的照现在的：开着页面的时候别人可能挪过、换过给谁看
                if values[key] == form.get('was_' + key):
                    values[key] = now_
            closed, people = chosen()
            if closed is not None and spoken(closed, people) == form.get('was_who'):
                closed = people = None
            try:
                library.save(path, g.user['id'], values['body'], values['title'] or None, doc_id=doc_id, rev=form.get('merged', base, type=int), closed=closed, people=people)
            except InvalidAction as error:
                flash(str(error), 'error')
                return editor(400, **values)
            if linked:
                flash(f"改了名字，{'、'.join(f'「{name}」' for name in linked[:5])}{f'等 {len(linked)} 篇' if len(linked) > 5 else ''}里写的还是旧名字，那里的链接要跟着改。", 'success')
            if not task and (values['project'], values['folder']) != (doc['shelf'], doc['folder']):
                try:
                    library.move(path, g.user['id'], doc_id, project=values['project'] if values['project'] != doc['shelf'] else None, folder=values['folder'])
                except InvalidAction as error:   # 内容已经存好了，只是没挪成
                    flash(f'内容保存了，但是没挪过去：{error}', 'error')
                    return redirect(url_for('library.edit', doc_id=doc_id))
            return done(doc_id, doc['task_id'])
        return editor(**values)

    @page.post('/<int:doc_id>/shelve')
    def put_away(doc_id):
        away = request.form.get('away') == '1'
        try:
            library.shelve(path, g.user['id'], doc_id, away)
        except InvalidAction as error:
            flash(str(error), 'error')
            return redirect(url_for('library.board'))
        flash('收起来了，在「收起来的」里能找回。' if away else '放回来了。', 'success')
        return redirect(url_for('library.board') if away else url_for('library.show', doc_id=doc_id))

    # ---------------- 给谁看 ----------------
    @page.route('/<int:doc_id>/share', methods=['GET', 'POST'])
    def share(doc_id):
        with connect(path) as db:
            doc = library.get(db, doc_id, g.user['id'])
            if not doc or not library.can_share(db, g.user['id'], doc):
                abort(404)
        closed, people = chosen() if request.method == 'POST' else (None, None)
        if closed is not None:
            try:
                library.share(path, g.user['id'], [doc_id], closed, people)
                flash('改好了。', 'success')
                with connect(path) as db:   # 主动把自己也去掉了，就回书架
                    still = library.get(db, doc_id, g.user['id'])
                return redirect(url_for('library.show', doc_id=doc_id) if still else url_for('library.board'))
            except InvalidAction as error:
                flash(str(error), 'error')
        with connect(path) as db:
            return render_template('library_share.html', doc=doc, choose=picker(db, doc))

    @page.route('/leads', methods=['GET', 'POST'])
    def leads():
        with connect(path) as db:
            if not library.is_lead(db, g.user['id']):
                abort(404)
        if request.method == 'POST':
            try:
                library.set_leads(path, g.user['id'], [int(uid) for uid in request.form.getlist('leads') if uid.isdigit()])
                flash('名单改好了。', 'success')
                return redirect(url_for('library.board'))
            except InvalidAction as error:
                flash(str(error), 'error')
        with connect(path) as db:
            return render_template('library_leads.html', people=everyone(db), leads={row['id'] for row in library.leads(db)})

    # ---------------- 问图书管理员 ----------------
    @page.post('/asks')
    def put_question():
        after = request.form.get('after', '')
        try:
            ask_id = librarian.ask(path, g.user['id'], request.form.get('question', ''), request.form.get('project', ''), after=int(after) if after.isdigit() else None)
        except InvalidAction as error:
            flash(str(error), 'error')
            return redirect(url_for('library.question', ask_id=after) if after.isdigit() else url_for('library.board'))
        return redirect(url_for('library.question', ask_id=ask_id) + (f'#q{ask_id}' if after.isdigit() else ''))

    @page.get('/asks/<int:ask_id>')
    def question(ask_id):
        with connect(path) as db:
            items = librarian.thread(db, ask_id, g.user['id'])
            if not items:
                abort(404)
            return render_template('library_ask.html', items=items, online=librarian.online(db))

    @page.get('/asks/<int:ask_id>/state')
    def state(ask_id):
        with connect(path) as db:
            item = librarian.one(db, ask_id, g.user['id'])
        return jsonify(state=item['state'] if item else 'failed', say=item['trail'][-1] if item and item['trail'] else '')

    app.register_blueprint(page)
