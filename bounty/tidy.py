"""图书管理员闲着时的整理，网站这一边：挑哪份、收下理好的几篇和导读、放回去、给人看到哪一步了。

- 读原文、分篇、写摘要都在有模型的那台机器上（mission_tidy.py），凭图书管理员的钥匙交回来。原文一个字不动，交来的另存成几篇。
- 整理出来的那篇记在 doc_sources 里，谁能看跟着原文走（library.clear），自己存的 closed 一律是 1，只为了退回旧版时不会多给人看。
- 没交齐之前，新开的几篇先收着，导读一到才一起放出来，所以不会看到理了一半的。
- made=1 的才会再更新；有人改过正文、改过名、收起来过的，以后不碰。改过的那篇对应的原文又有了新内容，就另开一篇。
- 重新整理时交来的先存着（doc_sources.draft），也是导读到了才一起换上：断在半路，架上还是原来那一套。
- 资料库的原件（attach.enclose）先由整理附件那一步抽出文字，再轮到这里。"""
import json
import re
from itertools import islice

from . import library, vault
from .attach import LONG, TEXT_LIMIT
from .db import connect
from .librarian import ago, online
from .service import InvalidAction, now

TRIES = 3                        # 同一版最多试几次
QUIET, AGAIN = 30, 12 * 60       # 刚改过的等几分钟；整理过的隔几分钟才自动重来
FOLDERS, LATEST = 60, 12
SUMMARY, POINT, POINTS, NOTE = 1000, 500, 20, 200
STATES = dict(never='不用整理', waiting='排队中', done='整理好了', stale='原文又改了，会再整理一遍', failed='没整理成')
SORRY = '试了几次没理成，原文还在，可以再试一次'       # 具体原因记在 note 和机器的日志里，都是给维护的人看的
CHANGED = '原文又改了，或者不用整理了，从头看一遍。'
LOST = '(f.task_id IS NULL AND f.chars>0 AND f.wrote=0)'   # 和 _unwritten 一样
BOX = f"(d.folder='{library.INBOX}' OR d.folder LIKE '{library.INBOX}/%')"
SECRET = 'EXISTS(SELECT 1 FROM attachments s JOIN tasks x ON x.id=s.task_id JOIN tasks y ON y.id=COALESCE(x.parent_id,x.id) WHERE s.doc_id={} AND y.private=1)'   # 从私密任务的附件整理来的，附件删了也算


def boxed(folder):
    """在「待整理」里，或者在它下面。"""
    return folder.split('/')[0] == library.INBOX


# ---------------- 挑哪份 ----------------
def _queue(db):
    """要整理的，排在前面的先来；due 是现在就能做。只看 docs_long 这个索引，不读正文。"""
    rows = db.execute(f'''SELECT d.id,LENGTH(d.body) size,d.rev,d.updated_at,d.tidy,d.folder,d.project,e.rev done,e.tries,e.tried,e.updated_at done_at,
            f.id file_id,f.task_id,f.chars,f.filing,f.sent_at,f.gone_at,{LOST} lost,{SECRET.format('d.id')} secret,t.deleted_at IS NOT NULL OR r.deleted_at IS NOT NULL trashed
            FROM docs d INDEXED BY docs_long LEFT JOIN doc_guides e ON e.doc_id=d.id LEFT JOIN attachments f ON f.doc_id=d.id AND f.deleted_at IS NULL
            LEFT JOIN tasks t ON t.id=f.task_id LEFT JOIN tasks r ON r.id=COALESCE(t.parent_id,t.id)
            WHERE LENGTH(d.body)>0 AND d.task_id IS NULL AND d.shelved_at IS NULL AND d.tidy<>'never'
            AND (d.tidy='ask' OR {BOX} OR LENGTH(d.body)>:long OR f.chars>:long OR {LOST} OR e.rev>0)
            AND NOT EXISTS(SELECT 1 FROM doc_sources m WHERE m.doc_id=d.id)''', dict(long=LONG))
    found = []
    for row in rows:
        asked, tries = row['tidy'] == 'ask', row['tries'] if row['tried'] == row['rev'] else 0
        if row['secret'] or not asked and row['done'] == row['rev'] or not _readable(row):
            continue
        calm = row['updated_at'] <= ago(QUIET) and (not row['done'] or row['done_at'] <= ago(AGAIN))
        found.append(dict(row, tries=tries, due=tries < TRIES and (asked or calm), rank=0 if asked else 1 if boxed(row['folder']) else 2, size=max(row['size'], row['chars'] or 0)))
    return sorted(found, key=lambda row: (row['rank'], row['tries'], row['size'], row['id']))


def _unwritten(file):
    """资料库的原件抽出了文字，可是正文早就有人写上了别的，没有地方放。"""
    return file['task_id'] is None and file['chars'] > 0 and not file['wrote']


def _readable(row):
    """资料库的原件要等抽出过文字：没有文字的、还没抽的，都没法整理。"""
    return not row['file_id'] or row['task_id'] is not None or row['filing'] in ('done', 'failed') and row['sent_at'] and not row['gone_at']


def next_one(path):
    """该整理的一份；没有就是 None。只读，问几次都一样，直到做完、放回，或者有更急的。"""
    with connect(path) as db:
        row = next((row for row in _queue(db) if row['due']), None)
        if not row:
            return None
        doc = db.execute('SELECT d.title,d.user_id,d.closed,d.by_project,u.name FROM docs d JOIN users u ON u.id=d.user_id WHERE d.id=?', (row['id'],)).fetchone()
        old = db.execute('SELECT m.name FROM doc_sources m JOIN docs d ON d.id=m.doc_id WHERE m.source_id=? AND m.rev>0 AND (d.made=0 OR d.shelved_at IS NULL) ORDER BY m.doc_id', (row['id'],))
        guided = db.execute('SELECT updated_at FROM doc_guides WHERE doc_id=? AND rev>0', (row['id'],)).fetchone()
        there = row['file_id'] and row['sent_at'] and not row['gone_at'] and not row['trashed']
        # room 是网站上已经有多少字：原件比这长的，只讲一件事也要单独成篇，不然搜不到。guided 变了，就是上次的已经收下，有人要从头再来
        return dict(id=row['id'], rev=row['rev'], room=(0 if row['lost'] else TEXT_LIMIT) if there else None, guided=guided[0] if guided else '', name=doc['title'], project=row['project'] or '', folder=row['folder'], folders=_folders(db, dict(row, **doc)),
                    old=[one[0] for one in old], file=row['file_id'] if there else None, about=f"{doc['name']} 写的，项目：{row['project'] or library.LOOSE}", rules=library.rules(), today=now()[:10])


def _places(db, doc):
    """项目里在用的文件夹：(名字, 看得到这份原文的人是不是也都看得到)。只有它自己拆出来的几篇在用的，是 None。"""
    people = lambda row: (set() if row['by_project'] else {row['user_id']}) | {one[0] for one in db.execute('SELECT user_id FROM doc_people WHERE doc_id=?', (row['id'],))}
    heads, mine, places = {row['id'] for row in library.leads(db)}, None, {}
    for row in db.execute('''SELECT d.id,d.folder FROM docs d INDEXED BY docs_long WHERE LENGTH(d.body)>0 AND COALESCE(d.project,'')=? AND d.folder<>'' AND d.shelved_at IS NULL
            AND d.task_id IS NULL ORDER BY d.folder,d.id''', (doc['project'] or '',)):
        places.setdefault(row['folder'], []).append(row['id'])
    for folder, ids in places.items():
        if boxed(folder) or folder.split('/')[0] == library.RAW:
            continue
        shown = None
        for doc_id in ids:
            one = library.source(db, doc_id) or db.execute('SELECT id,closed,by_project,user_id FROM docs WHERE id=?', (doc_id,)).fetchone()
            if one['id'] == doc['id']:   # 它的几篇不作数：名字可能就是从藏着的那里抄来的
                continue
            shown = False
            if _secret(db, one['id']):
                continue
            mine = people(doc) | heads if mine is None and one['closed'] else mine
            if not one['closed'] or doc['closed'] and mine <= people(one) | heads:
                shown = True
                break
        yield folder, shown


def _folders(db, doc):
    """给模型挑的文件夹。只列看得到这份原文的人也都看得到的：名字会写到整理出来的那几篇上。"""
    return list(islice((folder for folder, shown in _places(db, doc) if shown is not False), FOLDERS))


def _open(db, doc, *folders):
    """这几个名字能不能给看得到这份原文的人看；不能的换成最外面。开工以后可能改过给谁看，收的时候再核一次。"""
    up = lambda folder: {folder[:at] for at in [*(found.start() for found in re.finditer('/', folder)), len(folder)]}      # 连上面几层
    shut, shown = set(), set()
    for folder, can in _places(db, doc) if any(folders) else ():
        (shut if can is False else shown if can else set()).update(up(folder))
    return ['' if up(folder) & (shut - shown) else folder for folder in folders]


def refold(db, doc_id):
    """改了给谁看以后：整理出来的几篇，文件夹的名字不该给新来的人看到的，挪到最外面。"""
    doc = db.execute('SELECT * FROM docs WHERE id=?', (doc_id,)).fetchone()
    pages = db.execute('SELECT d.id,d.folder FROM doc_sources m JOIN docs d ON d.id=m.doc_id WHERE m.source_id=?', (doc_id,)).fetchall()
    for page, folder in zip(pages, _open(db, doc, *(page['folder'] for page in pages))):
        if folder != page['folder']:
            db.execute('UPDATE docs SET folder=? WHERE id=?', (folder, page['id']))


def _secret(db, doc_id):
    """从私密任务的附件整理来的。"""
    return bool(db.execute(f"SELECT {SECRET.format('?')}", (doc_id,)).fetchone()[0])


# ---------------- 机器交回来 ----------------
def _taken(db, doc_id, rev):
    """这一份还是这一版，也还要整理。"""
    row = db.execute('SELECT * FROM docs WHERE id=?', (doc_id,)).fetchone()
    if (not row or row['rev'] != rev or row['task_id'] or row['shelved_at'] or row['tidy'] == 'never' or library.source(db, doc_id) or _secret(db, doc_id)):
        raise InvalidAction(CHANGED)
    return row


def _line(value, what, limit):
    if not isinstance(value, str):
        raise InvalidAction(f'{what} 需要是文字。')
    return ' '.join(value.split())[:limit].strip()


def _place(value):
    """放进哪个文件夹。「待整理」是等着整理的地方，不往里放。"""
    folder = library._folder(_line(value, 'folder', library.FOLDER_LIMIT))
    library.check_secrets(folder, '文件夹的名字')
    return '' if boxed(folder) else folder


def _title(value):
    title = _line(value, 'title', library.TITLE_LIMIT)
    if not title:
        raise InvalidAction('标题不能为空。')
    library.check_secrets(title, '标题')
    return title


def _raw(text):
    """一篇里照抄原文的那部分。"""
    return text.partition('## 原文\n')[2] or text


def page(path, doc_id, rev, title, folder, body):
    """收下整理出来的一篇，等 done 一起放出来：新开的先收着，已经有的先存成草稿。有人动过的，照抄的原文没变就不用存，变了也只是存着，done 再另开一篇。"""
    title, folder = _title(title), _place(folder)
    body = library._text(body, '正文', library.BODY_LIMIT)
    library.check_secrets(body)
    with connect(path, write=True) as db:
        source = _taken(db, doc_id, rev)
        old = db.execute('''SELECT d.id,d.made,d.body,v.body wrote FROM doc_sources m JOIN docs d ON d.id=m.doc_id LEFT JOIN doc_revs v ON v.doc_id=d.id AND v.rev=m.rev
            WHERE m.source_id=? AND m.name=? AND m.rev>0''', (doc_id, title)).fetchone()
        if old:
            same = old['body'] == body if old['made'] else _raw(old['wrote'] or '') == _raw(body)
            db.execute('UPDATE doc_sources SET draft=? WHERE doc_id=?', ('' if same else body, old['id']))
            return dict(doc_id=old['id'], kept=not old['made'])
        folder, = _open(db, source, folder)
        made = library._new(db, source['user_id'], source['project'], folder, library.unique(db, source['project'], title, doc_id), body, made=1, closed=1, shelved_at=now())
        db.execute('INSERT INTO doc_sources (doc_id,source_id,name) VALUES (?,?,?)', (made, doc_id, title))
        return dict(doc_id=made, kept=False)


def done(path, doc_id, rev, summary, points, titles, folder='', left_out=0):
    """收下导读，把这次的几篇放出来，上次有、这次没有的收起来。"""
    if not isinstance(points, list) or len(points) > POINTS or not all(isinstance(point, dict) for point in points):
        raise InvalidAction(f'points 要写成 [{{text, page}}, …]，最多 {POINTS} 条。')
    if not isinstance(titles, list):
        raise InvalidAction('titles 需要是标题数组。')
    if isinstance(left_out, bool) or not isinstance(left_out, int) or left_out < 0:
        raise InvalidAction('left_out 需要是段数。')
    summary, titles, folder = _line(summary, 'summary', SUMMARY), list(dict.fromkeys(map(_title, titles))), _place(folder)
    points = [dict(text=_line(point.get('text'), 'text', POINT), page=_line(point.get('page') or '', 'page', library.TITLE_LIMIT)) for point in points]
    library.check_secrets('\n'.join([summary, *(point['text'] for point in points)]), '导读')
    with connect(path, write=True) as db:
        source = _taken(db, doc_id, rev)
        rows = {row['name']: row for row in db.execute('SELECT m.name,m.draft,d.id,d.made,d.folder,d.shelved_at FROM doc_sources m JOIN docs d ON d.id=m.doc_id WHERE m.source_id=? AND m.rev>0', (doc_id,)).fetchall()}
        pages, stamp = {name: row['id'] for name, row in rows.items()}, now()
        if missing := [title for title in titles if title not in pages]:
            raise InvalidAction(f'还有 {len(missing)} 篇没交上来：{"、".join(missing[:3])}')
        for name, row in rows.items():
            if row['made'] and name in titles:
                if row['draft']:
                    library.rewrite(db, row['id'], row['draft'])
                db.execute('UPDATE docs SET shelved_at=NULL WHERE id=?', (row['id'],))
            elif row['made']:
                db.execute('UPDATE docs SET shelved_at=? WHERE id=? AND shelved_at IS NULL', (stamp, row['id']))
            elif name not in titles or row['draft'] and not row['shelved_at']:   # 人改过的留着，不再对着它更新；原文里又有了新的，另开一篇
                db.execute('UPDATE doc_sources SET rev=0 WHERE doc_id=?', (row['id'],))
                if name in titles:
                    pages[name] = library._new(db, source['user_id'], source['project'], *_open(db, source, row['folder']), library.unique(db, source['project'], name, doc_id), row['draft'], made=1, closed=1)
                    db.execute('INSERT INTO doc_sources (doc_id,source_id,name) VALUES (?,?,?)', (pages[name], doc_id, name))
        db.execute("UPDATE doc_sources SET draft='' WHERE source_id=?", (doc_id,))
        points = [dict(text=point['text'], page=point['page'] if point['page'] in titles else '') for point in points if point['text']]
        db.execute('''INSERT OR REPLACE INTO doc_guides (doc_id,rev,summary,points,left_out,tried,updated_at) VALUES (?,?,?,?,?,?,?)''',
                   (doc_id, rev, summary, json.dumps(points, ensure_ascii=False), left_out, rev, stamp))
        place = source['folder']
        if boxed(place):
            place = _free(db, source, library.RAW + place[len(library.INBOX):] if titles else _open(db, source, folder)[0])
        db.execute("UPDATE docs SET tidy='',folder=? WHERE id=?", (place, doc_id))
        return dict(id=doc_id, pages=[pages[title] for title in titles], folder=place)


def _free(db, doc, folder):
    """挪过去会和那里的同名，就放进下一层的「2」「3」。只和全员看得到的比。"""
    taken = {row[0] for row in db.execute(f"SELECT d.folder {library._source(db, None)} AND d.task_id IS NULL AND COALESCE(d.project,'')=? AND d.title=? AND d.id<>?",
                                          (doc['project'] or '', doc['title'], doc['id']))}
    return next(place for place in (folder, *(f'{folder}/{n}'.lstrip('/') for n in range(2, len(taken) + 3))) if place not in taken)


def release(path, doc_id, rev, why=''):
    """没整理成：记一次，写上原因。原文已经改了、不用整理了的，不算。"""
    why = _line(why, 'why', NOTE) or '模型没有交上来'
    if library.spot(why):
        why = '网站没有收'
    with connect(path, write=True) as db:
        try:
            _taken(db, doc_id, rev)
        except InvalidAction:
            return dict(id=doc_id, released=False)
        db.execute('INSERT OR IGNORE INTO doc_guides (doc_id) VALUES (?)', (doc_id,))
        db.execute('UPDATE doc_guides SET tries=CASE WHEN tried=:rev THEN tries+1 ELSE 1 END,tried=:rev,note=:why WHERE doc_id=:id', dict(id=doc_id, rev=rev, why=why))
        return dict(id=doc_id, released=True)


# ---------------- 给人看的 ----------------
def states(db, docs):
    """{编号: {state, text, made, source, file, file_name, chars}}，一次算好几篇；docs 是 library.get、listing、outline 给的。
    state 是 ''（不用管；还带着 text 的，是没有能读的文字，理不了）、never、waiting、done、stale（原文又改了）、failed；source 是原文的编号，file 是资料库里它自己那份原件的编号（任务附件整理来的不算），没有都是 None；
    chars 是正文摘自的那份原件一共多少字。"""
    docs, found = list(docs), {}
    for at in range(0, len(docs), 500):
        part = docs[at:at + 500]
        marks, ids = ','.join('?' * len(part)), [doc['id'] for doc in part]
        guides = {row['doc_id']: row for row in db.execute(f'SELECT doc_id,rev,note,tries,tried FROM doc_guides WHERE doc_id IN ({marks})', ids)}
        files = {row['doc_id']: row for row in db.execute(f'SELECT f.* FROM attachments f WHERE f.deleted_at IS NULL AND f.doc_id IN ({marks})', ids)}
        secret = {row[0] for row in db.execute(f"SELECT d.id FROM docs d WHERE d.id IN ({marks}) AND {SECRET.format('d.id')}", ids)}
        for doc in part:
            file = files.get(doc['id'])
            state, text = ('', '') if doc['id'] in secret else _state(doc, guides.get(doc['id']), file)
            found[doc['id']] = dict(state=state, text=text, made=bool(doc['made']), source=doc['source_id'], file=file['id'] if file and file['task_id'] is None else None,
                                    file_name=file['name'] if file and file['task_id'] is None else '', chars=file['chars'] if file and (file['task_id'] or file['wrote']) else 0)
    return found


def _state(doc, guide, file):
    say = lambda state, why='': (state, f'{STATES[state]}：{why}' if why else STATES[state])
    if doc['task_id'] or doc['source_id']:
        return '', ''
    if doc['tidy'] == 'never':
        return say('never')
    own = file and file['task_id'] is None
    if own and file['filing'] in ('', 'waiting'):
        return say('failed', '原件能下载') if file['tries'] >= TRIES and not file['taken_at'] else say('waiting')
    if own and file['filing'] == 'no_text':
        return '', file['note']
    if own and file['filing'] == 'held':
        return say('failed', file['note'])
    if own and file['gone_at']:
        return say('failed', '机器上没找到原件')
    if guide and guide['tried'] == doc['rev'] and guide['tries'] >= TRIES:
        return say('failed', SORRY)
    if guide and guide['rev'] == doc['rev'] and doc['tidy'] != 'ask':
        return say('done')
    if doc['tidy'] == 'ask':
        return say('waiting')
    if guide and guide['rev']:
        return say('stale')
    if boxed(doc['folder']) or doc['size'] > LONG or file and (file['chars'] > LONG or _unwritten(file)):
        return say('waiting')
    return say('failed', SORRY if file['chars'] else '原件能下载') if own and file['filing'] == 'failed' else say('done') if own else ('', '')


def guide(db, doc_id):
    """写好的导读 {summary, points: [{text, page}], rev, left_out}；还没写成过就是 None。"""
    row = db.execute('SELECT rev,summary,points,left_out FROM doc_guides WHERE doc_id=? AND rev>0', (doc_id,)).fetchone()
    return row and dict(summary=row['summary'], points=json.loads(row['points']), rev=row['rev'], left_out=row['left_out'])


def of(db, doc, viewer):
    """一篇的整理情况，doc 是 library.get 给的（TA 看得到的）：
    state、text 见 states；guide 是 {summary, points: [{text, page: 整理时的标题, doc_id: 那一篇的编号或 None}], rev, left_out} 或 None；
    pages 是从它整理出来的 [{id, name, folder, made}]；source 是它的原文的编号或 None；made 是 True 就还没有人动过；left_out 是没收进哪一篇的段数。"""
    told, found = states(db, [doc])[doc['id']], guide(db, doc['id'])
    pages = [dict(row) for row in db.execute('''SELECT d.id,d.title name,d.folder,d.made,m.name first FROM doc_sources m JOIN docs d ON d.id=m.doc_id
        WHERE m.source_id=? AND d.shelved_at IS NULL ORDER BY m.doc_id''', (doc['id'],))]   # 同一个标题有两篇的，后开的那篇是图书管理员现在写的
    at = {row.pop('first'): row['id'] for row in pages}
    if found:
        found['points'] = [dict(point, doc_id=at.get(point['page'])) for point in found['points']]
    return dict(told, guide=found, pages=pages, left_out=found['left_out'] if found else 0)


def waiting(db, viewer):
    """在排队的编号，只算 TA 看得到的。试够了次数的不算。"""
    ids = {row['id'] for row in _queue(db) if row['tries'] < TRIES} | {row[0] for row in db.execute('''SELECT d.id FROM attachments f JOIN docs d ON d.id=f.doc_id
        WHERE f.task_id IS NULL AND f.deleted_at IS NULL AND f.filing IN ('','waiting') AND f.tries<? AND d.shelved_at IS NULL AND d.tidy<>'never' ''', (TRIES,))}
    return {number for _, number in vault.seen(db, viewer, [('doc', doc_id) for doc_id in ids])}


def recent(db, viewer):
    """最近理了什么，只算 TA 看得到的：{done: [{id, name, pages: [{id, name, folder, made}], at}], waiting: 还有几份在排队, online}。"""
    rows = db.execute('SELECT doc_id FROM doc_guides WHERE rev>0 ORDER BY updated_at DESC,doc_id DESC').fetchall()
    ids = [row[0] for row in rows]
    can = vault.seen(db, viewer, [('doc', doc_id) for doc_id in ids])
    found = []
    for doc_id in ids:
        if len(found) == LATEST:
            break
        if ('doc', doc_id) in can:
            row = db.execute('SELECT d.title,d.shelved_at,e.updated_at FROM docs d JOIN doc_guides e ON e.doc_id=d.id WHERE d.id=?', (doc_id,)).fetchone()
            pages = [dict(one) for one in db.execute('SELECT d.id,d.title name,d.folder,d.made FROM doc_sources m JOIN docs d ON d.id=m.doc_id WHERE m.source_id=? AND d.shelved_at IS NULL ORDER BY m.doc_id', (doc_id,))]
            if not row['shelved_at']:
                found.append(dict(id=doc_id, name=row['title'], pages=pages, at=row['updated_at']))
    return dict(done=found, waiting=len(waiting(db, viewer)), online=online(db))


def choose(path, user_id, ids, how):
    """要整理（ask）、不用整理（never）、还是自动（''）。看得到的人都能点；点在整理出来的那篇上，算点它的原文。返回改了的编号。"""
    if how not in ('ask', 'never', ''):
        raise InvalidAction('how 只能是 ask（请图书管理员整理）、never（不用整理）或留空（自动）。')
    with connect(path, write=True) as db:
        changed, blank = [], False
        for doc_id in dict.fromkeys(ids):
            doc = library.get(db, doc_id, user_id)
            if not doc:
                raise InvalidAction('这篇资料不存在，或者没有开放给你。')
            library.editable(doc)
            doc_id = doc['source_id'] or doc_id
            if doc['task_id'] or _secret(db, doc_id):
                raise InvalidAction(f'「{doc["name"]}」跟着任务走，不整理。')
            if how == 'ask' and db.execute("SELECT 1 FROM attachments WHERE doc_id=? AND task_id IS NULL AND deleted_at IS NULL AND filing='no_text'", (doc_id,)).fetchone():
                blank = True
                continue
            db.execute('UPDATE docs SET tidy=? WHERE id=?', (how, doc_id))
            if how == 'ask':   # 有人点了就重新数
                db.execute("UPDATE doc_guides SET tries=0,note='' WHERE doc_id=?", (doc_id,))
                db.execute("UPDATE attachments SET filing='waiting',tries=0,taken_at=NULL WHERE doc_id=? AND task_id IS NULL AND deleted_at IS NULL AND filing IN ('failed','held')", (doc_id,))
            changed.append(doc_id)
        if blank and not changed:
            raise InvalidAction('里面没有能读的文字，没什么可整理的。')
        return list(dict.fromkeys(changed))
