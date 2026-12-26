"""整个库怎么放到机器上：有哪些文件、各放在哪个房间、谁能进哪个房间，和生成的那些页。

- 房间是「正好同一批人能看」的文件夹。机器按房间给提问的人开门，所以这里算的要和 library.select、private.hidden 一模一样：
  错一个人，整份文件就给错了人。改了谁能看的规则，两边一起改，tests/test_vault_site.py 会逐人对照。
- 资料照原文；任务、手帳、寄合是从库里生成的页，只读。只给自己看的手帳、收起来的、回收站里的都不放。
- 资料的版本就是第几版；写了导读、带着原件的，后面再接一段记号，它们变了机器也要重新取。
- 清单只有编号、位置和版本，不读正文；正文一份一份地取。附件不在清单里不等于可以删：要删的由 attach.keeper_next 的 gone 说。"""
import hashlib
import json
import re
import unicodedata
import zlib
from pathlib import Path

from . import daily_links, library, private, talk
from .db import connect
from .service import InvalidAction, plain_title

KINDS = ('doc', 'task', 'note', 'talk', 'file')
EVERYONE, LEADS, NAMED = '全员', '主负责人', '点名'
MADE = {'任务', '手帳', '寄合'}        # 放生成的页的文件夹，项目不能占
STATUS = {'open': '还没人做', 'active': '在做', 'review': '等验收', 'done': '做完了'}
ENOUGH = 400 * 1024                  # 一次最多给这么多正文
NAME_BYTES, ROOM_BYTES = 180, 200    # 文件名和房间名最长多少字节（磁盘最多 255）
SAID, SAID_SIZE, TALK_SIZE = 30, 2000, 100000
PAIRS = 20000


def tidy(refs, limit=None):
    """别人报来的 [[kind, id], …]：格式不对就拒绝，重复的去掉。"""
    if not isinstance(refs, list) or limit and len(refs) > limit:
        raise InvalidAction(f'要写成 [[种类, 编号], …]{f"，一次最多 {limit} 份" if limit else ""}。')
    for ref in refs:
        if not isinstance(ref, (list, tuple)) or len(ref) != 2 or ref[0] not in KINDS or type(ref[1]) is not int or not 0 < ref[1] < 2 ** 63:
            raise InvalidAction('种类只有 doc、task、note、talk、file，编号是数字。')
    return list(dict.fromkeys((kind, number) for kind, number in refs))


def _split(refs):
    """按种类分开，一批最多 500 个：(种类, 接在 IN 后面的编号)。"""
    for kind in KINDS:
        ids = sorted({number for one, number in refs if one == kind})
        for at in range(0, len(ids), 500):
            yield kind, ','.join(map(str, ids[at:at + 500]))


# ---------------- 谁能看 ----------------
def _crowds(db):
    """{私密任务（最上面那一层）: 看得到它的人}，和 private.hidden 一个意思。"""
    found = {}
    for row in db.execute('''SELECT r.id,x.user_id FROM (SELECT id task_id,owner_id user_id FROM tasks UNION SELECT task_id,user_id FROM task_viewers
            UNION SELECT task_id,user_id FROM task_members) x JOIN tasks t ON t.id=x.task_id JOIN tasks r ON r.id=COALESCE(t.parent_id,t.id) WHERE r.private=1'''):
        found.setdefault(row['id'], set()).add(row['user_id'])
    return found


def _room(people, leads):
    """这批人的房间；None 是全员。人太多、名字超长时换成短的。"""
    if people is None:
        return EVERYONE
    if people == leads:
        return LEADS
    name = '-'.join(map(str, sorted(people)))
    return f'{NAMED}/' + (name if len(name) <= ROOM_BYTES else f'{len(people)} 人 {hashlib.sha256(name.encode()).hexdigest()[:20]}')


def seen(db, viewer, refs):
    """这几份里 TA 看得到的。收起来的、回收站里的也算看得到，只有权限不够和已经没有的不算。"""
    see, found = lambda column: private.see(db, viewer, column), set()
    for kind, ids in _split(refs):
        rows = db.execute({
            'doc': lambda: f"SELECT d.id FROM {library.DOCS} WHERE d.id IN ({ids}) AND {library.clear(db, viewer)}",
            'task': lambda: f"SELECT t.id FROM tasks t WHERE t.id IN ({ids}) AND {see('t.id')}",
            'note': lambda: f"SELECT n.id FROM notes n WHERE n.id IN ({ids}) AND n.private=0 AND {see('n.task_id')}",
            'talk': lambda: f"SELECT t.id FROM topics t WHERE t.id IN ({ids}) AND {talk.opened(db, viewer)}",
            'file': lambda: f'''SELECT a.id FROM attachments a WHERE a.id IN ({ids}) AND (a.task_id IS NOT NULL AND {see('a.task_id')}
                OR a.task_id IS NULL AND EXISTS(SELECT 1 FROM {library.DOCS} WHERE d.id=a.doc_id AND {library.clear(db, viewer)}))'''}[kind](), dict(me=viewer) if kind == 'talk' else ())
        found |= {(kind, row[0]) for row in rows}
    return found


def gone(db, refs):
    """这几份里已经彻底没有的。"""
    table = dict(doc='docs', task='tasks', note='notes', talk='topics', file='attachments')
    return set(refs) - {(kind, row[0]) for kind, ids in _split(refs) for row in db.execute(f'SELECT id FROM {table[kind]} WHERE id IN ({ids})')}


# ---------------- 有哪些，不带正文 ----------------
def _part(text, room=NAME_BYTES):
    """能当文件名、文件夹名的：换掉不能用的字，不以点开头，太长就截短。"""
    text = ''.join('-' if char in '\\/:*?"<>|' else ' ' if unicodedata.category(char)[0] == 'C' else char for char in unicodedata.normalize('NFC', text))
    return ' '.join(text.split()).strip('. ').encode()[:room].decode(errors='ignore').strip('. ') or '未命名'


def _folders(project, folder=''):
    top = _part(project or library.LOOSE)
    parts = [top + '（项目）' if top in MADE else top, *(_part(part) for part in folder.split('/') if part)]
    return [part[:-3] + '_md' if part.lower().endswith('.md') else part for part in parts]   # 不然会和同名的笔记撞上


def _task_stem(row):
    return f"{row['id']} {_part(plain_title(row), 120)}"


def _note_stem(row):
    return f"{_part(row['who'], 60)} {row['created_at'][5:10]} {row['id']}"


def _talk_stem(row):
    return f"{row['id']} {_part(row['title'], 120)}"


def _ver(*fields):
    """会变的字段拼起来；变了才要重新取。"""
    return f'{zlib.crc32(repr(fields).encode()):08x}'


def _covered(db):
    """拆过、而且在架的几篇把它全包含了的原文，查的时候只看那几篇就够。有一篇收起来了、照抄的原文被人改掉了、原文又改了，
    或者带原件的那篇正文里有人另外写了话，都不算：原文照常查得到。"""
    return {row[0] for row in db.execute('''SELECT m.source_id FROM doc_sources m JOIN docs d ON d.id=m.doc_id JOIN docs b ON b.id=m.source_id JOIN doc_guides e ON e.doc_id=b.id AND e.rev=b.rev
        LEFT JOIN doc_revs v ON v.doc_id=d.id AND v.rev=m.rev AND d.made=0 AND d.shelved_at IS NULL WHERE m.rev>0
        AND NOT EXISTS(SELECT 1 FROM attachments a WHERE a.doc_id=b.id AND a.deleted_at IS NULL AND NOT EXISTS(SELECT 1 FROM doc_revs w WHERE w.doc_id=b.id
            AND w.rev=CASE WHEN a.task_id IS NULL THEN a.wrote ELSE 1 END AND (w.rev=b.rev OR w.body=b.body)))
        GROUP BY m.source_id HAVING SUM(d.shelved_at IS NULL)>0 AND MIN(d.made=1 OR COALESCE(INSTR(d.body,SUBSTR(v.body,INSTR(v.body,'## 原文')))>0,0))=1''')}


def _docs(db, only):
    split = _covered(db)
    for row in db.execute(f'''SELECT d.id,d.folder,d.title,d.rev,d.made,d.updated_at at,d.task_id,d.daily_item_id,{library.author('w.name')} who,COALESCE(r.project,d.project,'') project,
            t.title task_title,t.brief task_brief,t.kind task_kind,m.source_id source,{library.BASE} base,{library.CLOSED} closed,{library.FOLLOWS} by_project,{library.AUTHOR} user_id,
            (SELECT e.updated_at||'/'||e.rev FROM doc_guides e WHERE e.doc_id=d.id AND e.rev>0) guided,
            (SELECT a.id||'/'||a.filing||'/'||a.wrote FROM attachments a WHERE a.doc_id=d.id AND a.task_id IS NULL AND a.deleted_at IS NULL) enclosed,
            COALESCE(r.id,(SELECT COALESCE(k.parent_id,k.id) FROM tasks k WHERE k.id={library.FILED})) root
            FROM {library.DOCS} JOIN users w ON w.id=d.updated_by LEFT JOIN tasks t ON t.id=d.task_id LEFT JOIN tasks r ON r.id=COALESCE(t.parent_id,t.id)
            WHERE d.shelved_at IS NULL AND (d.task_id IS NULL OR (t.deleted_at IS NULL AND r.deleted_at IS NULL)) {only('d.id')} ORDER BY d.id'''):
        more = row['guided'], row['enclosed'], row['id'] in split   # 导读换了、原件刚抽出文字，也要重新取
        if row['daily_item_id'] is not None:
            more += ('daily-links-v1',)  # Refresh cached reading copies even if their revision has not changed.
        item = dict(row, raw=row['id'] in split, ver=f"{row['rev']}-{_ver(*more)}" if any(more) else row['rev'], name=row['title'])
        if row['task_id']:
            task = dict(id=row['task_id'], title=row['task_title'], brief=row['task_brief'], kind=row['task_kind'])
            item.update(name=f'{plain_title(task)} 上下文', folders=['任务'], stem=f'{_task_stem(task)} 上下文')
        else:
            item.update(folders=_folders(row['project'], row['folder']), stem=_part(row['title']))
        yield item


def _tasks(db, only):
    group = {}
    for what, sql in (('members', 'SELECT m.task_id,u.id,u.name FROM task_members m JOIN users u ON u.id=m.user_id WHERE 1 {} ORDER BY u.id'),
                      ('pieces', 'SELECT m.parent_id task_id,m.id,m.title,m.brief,m.kind,m.status FROM tasks m WHERE m.parent_id IS NOT NULL AND m.deleted_at IS NULL {} ORDER BY m.id'),
                      ('notes', 'SELECT m.task_id,m.id,m.created_at,m.updated_at,LENGTH(m.body),u.name who FROM notes m JOIN users u ON u.id=m.user_id WHERE m.task_id IS NOT NULL AND m.private=0 {} ORDER BY m.id'),
                      ('talks', 'SELECT m.task_id,m.id,m.title FROM topics m WHERE m.task_id IS NOT NULL AND m.only_for IS NULL {} ORDER BY m.id')):
        for row in db.execute(sql.format(only('m.parent_id' if what == 'pieces' else 'm.task_id'))):
            group.setdefault((what, row['task_id']), []).append(row)
    for row in db.execute(f'''SELECT t.id,t.title,t.brief,t.kind,t.status,t.deadline,t.created_at,t.parent_id,r.id root,r.title root_title,r.brief root_brief,r.kind root_kind,
            LENGTH(t.description) described,LENGTH(t.requirements) required,COALESCE(r.project,'') project,o.name who,
            (SELECT MAX(e.id) FROM events e WHERE e.task_id=t.id) event_id,(SELECT COUNT(*)||'/'||MAX(v.id) FROM deliveries v WHERE v.task_id=t.id) handed,
            (SELECT d.id FROM docs d WHERE d.task_id=t.id AND d.shelved_at IS NULL) context_id
            FROM tasks t JOIN tasks r ON r.id=COALESCE(t.parent_id,t.id) JOIN users o ON o.id=t.owner_id
            WHERE t.deleted_at IS NULL AND r.deleted_at IS NULL {only('t.id')} ORDER BY t.id'''):
        around = {what: group.get((what, row['id']), []) for what in ('members', 'pieces', 'notes', 'talks')}
        last = db.execute('SELECT created_at FROM events WHERE id=?', (row['event_id'],)).fetchone()
        yield dict(row, **around, ver=_ver(*row, *(tuple(one) for rows in around.values() for one in rows)), name=plain_title(row), at=last[0] if last else row['created_at'],
                   folders=['任务'], stem=_task_stem(row))


TASK = 'k.id task_id,k.title task_title,k.brief task_brief,k.kind task_kind'   # 手帳、寄合挂着的任务；在回收站里就当没有


def _notes(db, only):
    for row in db.execute(f'''SELECT n.id,n.kind,n.created_at,n.updated_at,n.solved_at,LENGTH(n.body),LENGTH(n.solution),SUBSTR(n.body,1,300) head,u.name who,COALESCE(r.project,'') project,
            COALESCE(t.parent_id,t.id) root,{TASK} FROM notes n JOIN users u ON u.id=n.user_id LEFT JOIN tasks t ON t.id=n.task_id LEFT JOIN tasks r ON r.id=COALESCE(t.parent_id,t.id)
            LEFT JOIN tasks k ON k.id=t.id AND t.deleted_at IS NULL AND r.deleted_at IS NULL WHERE n.private=0 {only('n.id')} ORDER BY n.id'''):
        yield dict(row, ver=_ver(*row), name=library.headline(row['head'], 40), at=row['created_at'], folders=['手帳', row['created_at'][:7]], stem=_note_stem(row))


def _talks(db, only):
    for row in db.execute(f'''SELECT t.id,t.title,t.only_for,t.created_at,u.name who,COALESCE(r.project,'') project,COALESCE(m.parent_id,m.id) root,{TASK},
            (SELECT COUNT(*)||'/'||MAX(p.id) FROM posts p WHERE p.topic_id=t.id) said,(SELECT MAX(p.created_at) FROM posts p WHERE p.topic_id=t.id) at
            FROM topics t JOIN users u ON u.id=t.user_id LEFT JOIN tasks m ON m.id=t.task_id LEFT JOIN tasks r ON r.id=COALESCE(m.parent_id,m.id)
            LEFT JOIN tasks k ON k.id=m.id AND m.deleted_at IS NULL AND r.deleted_at IS NULL WHERE 1 {only('t.id')} ORDER BY t.id'''):
        yield dict(row, ver=_ver(*row), name=row['title'], at=row['at'] or row['created_at'], folders=['寄合'], stem=_talk_stem(row))


def _files(db, only):
    """已经在机器上的附件，和整理出来的那篇放在一起；资料库的原件没有任务，谁能看跟着它的那篇。"""
    for row in db.execute(f'''SELECT a.id,a.name,a.size ver,a.created_at at,u.name who,r.id root,COALESCE(r.project,CASE WHEN a.task_id IS NULL THEN d.project END,'') project,d.project doc_project,d.folder,d.id doc_id,
            {library.BASE} base,a.task_id IS NULL AND {library.CLOSED} closed,{library.FOLLOWS} by_project,{library.AUTHOR} user_id FROM attachments a
            JOIN users u ON u.id=a.user_id LEFT JOIN tasks t ON t.id=a.task_id LEFT JOIN tasks r ON r.id=COALESCE(t.parent_id,t.id)
            LEFT JOIN docs d ON d.id=a.doc_id LEFT JOIN doc_sources m ON m.doc_id=d.id LEFT JOIN docs b ON b.id=m.source_id
            WHERE (t.id IS NOT NULL OR a.task_id IS NULL AND d.id IS NOT NULL AND d.shelved_at IS NULL) AND a.sent_at IS NOT NULL AND a.gone_at IS NULL AND a.deleted_at IS NULL AND t.deleted_at IS NULL AND r.deleted_at IS NULL {only('a.id')} ORDER BY a.id'''):
        tail = Path(row['name']).suffix
        tail = _part(tail[1:]) if 1 < len(tail) <= 16 else ''
        stem = Path(row['name']).stem if tail else row['name']
        yield dict(row, folders=[*_folders(row['doc_project'] if row['doc_id'] else row['project'], row['folder'] or ''), '附件'], stem=f"{row['id']}-{_part(stem, 150)}", tail=f'.{tail}' if tail else '')


ROWS = dict(doc=_docs, task=_tasks, note=_notes, talk=_talks, file=_files)
WORD = dict(doc='资料', task='任务', note='手帳', talk='寄合', file='附件')


def _live(db, refs=None):
    """库里现在有的，按种类一份份给：全部，或者只要这几份。"""
    if refs is None:
        for kind in KINDS:
            for row in ROWS[kind](db, lambda column: ''):
                yield kind, row
        return
    for kind, ids in _split(refs):
        for row in ROWS[kind](db, lambda column, ids=ids: f'AND {column} IN ({ids})'):
            yield kind, row


def entries(db):
    """整份清单：[[种类, 编号, 房间, 房间里的路径, 版本], …]。"""
    crowds, leads, named = _crowds(db), {row[0] for row in db.execute('SELECT user_id FROM leads')}, {}
    for row in db.execute('SELECT doc_id,user_id FROM doc_people'):
        named.setdefault(row['doc_id'], set()).add(row['user_id'])
    found, taken = [], set()
    for kind, row in _live(db):
        people = crowds.get(row['root'])          # None 是全员
        if kind in ('doc', 'file') and row['closed']:
            chosen = leads | named.get(row['base'], set()) | (set() if row['by_project'] else {row['user_id']})
            people = chosen if people is None else people & chosen
        if kind == 'talk' and row['only_for'] is not None:
            chosen = {int(part) for part in row['only_for'].split(',') if part}
            people = chosen if people is None else people & chosen
        if people is not None and not people:     # 没有人看得到
            continue
        room, tail = _room(people, leads), row.get('tail', '.md')
        for extra in ('', f"（{WORD[kind]} {row['id']}）", *(f"（{WORD[kind]} {row['id']}-{n}）" for n in range(2, 99))):   # 撞名的在后面加编号
            path = '/'.join([*row['folders'], row['stem'] + extra + tail])
            if (room, path.casefold()) not in taken:
                break
        taken.add((room, path.casefold()))
        found.append([kind, row['id'], room, path, row['ver']])
    return found


def rooms(db, viewer):
    """TA 能进的房间，只列里面有东西的；全员那间总在。"""
    inside, kept = {}, [EVERYONE]
    for kind, number, room, _, _ in entries(db):
        inside.setdefault(room, (kind, number))
    for room, ref in inside.items():   # 同一间里谁能看都一样，拿一份去问就行
        if room != EVERYONE and seen(db, viewer, [ref]):
            kept.append(room)
    return kept


def listing(db, known=''):
    """给机器的清单；和它手上的一样就不重发。"""
    site = db.execute("SELECT value FROM meta WHERE key='site_id'").fetchone()[0]
    rows = entries(db)
    mark = hashlib.sha256(json.dumps(rows).encode()).hexdigest()[:20]
    return dict(site=site, mark=mark, same=True) if known == mark else dict(site=site, mark=mark, entries=rows)


def about(db, refs):
    """{哪一份: {name, project}}，只有还在库里的。"""
    return {(kind, row['id']): dict(name=row['name'], project=row['project']) for kind, row in _live(db, refs)}


def names(db, refs):
    return {ref: item['name'] for ref, item in about(db, refs).items()}


# ---------------- 生成的页 ----------------
def _front(**values):
    """开头的属性；空的不写，带符号的加引号。"""
    def plain(value):
        value = ' '.join(str(value).split())
        return json.dumps(value, ensure_ascii=False) if re.search(r'[:#\[\]{},&*!|>\'"%@`]|^[-?]', value) else value
    lines = [f"{key}: {'[' + ', '.join(map(plain, value)) + ']' if isinstance(value, list) else plain(value)}" for key, value in values.items() if value]
    return '---\n' + '\n'.join(lines) + '\n---\n'


def _task_of(row):
    return f"[[{_task_stem(dict(id=row['task_id'], title=row['task_title'], brief=row['task_brief'], kind=row['task_kind']))}]]" if row['task_id'] else ''


def _task_page(db, row):
    body = db.execute('SELECT description,requirements FROM tasks WHERE id=?', (row['id'],)).fetchone()
    said = db.execute('''SELECT e.created_at at,u.name,e.body FROM events e JOIN users u ON u.id=e.user_id WHERE e.task_id=:id AND e.kind IN ('comment','submit','return','accept') AND e.body<>''
        UNION ALL SELECT v.created_at,u.name,v.body FROM deliveries v JOIN users u ON u.id=v.user_id WHERE v.task_id=:id AND v.body<>'' ORDER BY 1 DESC LIMIT :n''', dict(id=row['id'], n=SAID))
    lines = list(dict.fromkeys(f"- {one['at'][:10]} {one['name']}：" + _cut(one['body'].strip()).replace('\n', '\n  ') for one in said))   # 交的成果在动态里也有一份
    heads = {one['id']: library.headline(one['body'], 40) for one in db.execute('SELECT id,SUBSTR(body,1,300) body FROM notes WHERE task_id=? AND private=0', (row['id'],))}
    parent = dict(id=row['root'], title=row['root_title'], brief=row['root_brief'], kind=row['root_kind'])
    around = [*(f"- [[{_note_stem(one)}]] {heads.get(one['id'], '')}" for one in row['notes']), *(f"- [[{_talk_stem(one)}]]" for one in row['talks'])]
    parts = [f"# {row['title']}", row['brief'], f'大任务：[[{_task_stem(parent)}]]' if row['parent_id'] else '', f"上下文：[[{row['stem']} 上下文]]" if row['context_id'] else '',
             f"## 说明\n\n{body['description']}" if body['description'] else '', f"## 交付要求\n\n{body['requirements']}" if body['requirements'] else '',
             '## 分工\n\n' + '\n'.join(f"- [[{_task_stem(one)}]]（{STATUS.get(one['status'], one['status'])}）" for one in row['pieces']) if row['pieces'] else '',
             '## 最近进展\n\n' + '\n'.join(lines) if lines else '', '## 相关的手帳和寄合\n\n' + '\n'.join(around) if around else '']
    return _front(status=STATUS.get(row['status'], row['status']), owner=row['who'], members=[one['name'] for one in row['members']], due=row['deadline'][:10],
                  project=row['project'], updated=row['at'][:10]) + '\n\n'.join(part for part in parts if part) + '\n'


def _cut(text, limit=SAID_SIZE):
    return text if len(text) <= limit else text[:limit] + '…（后面的在网站上看）'


def _note_page(db, row):
    body, solution = db.execute('SELECT body,solution FROM notes WHERE id=?', (row['id'],)).fetchone()
    parts = [body, f'怎么解决的：{solution}' if solution else '', f'任务：{_task_of(row)}' if row['task_id'] else '']
    return _front(type='问题' if row['kind'] == 'problem' else '进展', status='' if row['kind'] != 'problem' else '解决了' if row['solved_at'] else '还没解决', author=row['who'],
                  project=row['project'], date=row['created_at'][:10], updated=row['updated_at'][:10]) + '\n\n'.join(part for part in parts if part) + '\n'


def _talk_page(db, row):
    posts, size, left = [], 0, int(row['said'].split('/')[0])
    for post in db.execute('SELECT u.name,p.body,p.created_at FROM posts p JOIN users u ON u.id=p.user_id WHERE p.topic_id=? ORDER BY p.id DESC', (row['id'],)):
        size += len(post['body'])
        if posts and size > TALK_SIZE:
            break
        posts.append(f"{post['name']}（{post['created_at'][:10]}）：{post['body']}")
        left -= 1
    parts = [f"# {row['title']}", f'任务：{_task_of(row)}' if row['task_id'] else '', f'（前面还有 {left} 条，在网站上看。）' if left else '', *reversed(posts)]
    return _front(author=row['who'], project=row['project'], date=row['created_at'][:10], updated=row['at'][:10]) + '\n\n'.join(part for part in parts if part) + '\n'


def pages(db, refs):
    """一份一份地给：{kind, id, ver, text, name, project, who, at}。不在库里的跳过；附件不在这里取。
    资料多带几项：rev 第几版；made 图书管理员整理的、还没有人动过，source 来自哪份原文；raw 已经拆成几篇、那几篇把它全包含了，guide 它的摘要和要点。"""
    for ref in dict.fromkeys(refs):
        for kind, row in _live(db, [ref]) if ref[0] != 'file' else ():
            text = (db.execute('SELECT body FROM docs WHERE id=?', (row['id'],)).fetchone()[0] if kind == 'doc'
                    else dict(task=_task_page, note=_note_page, talk=_talk_page)[kind](db, row))
            more = dict(rev=row['rev'], made=bool(row['made']), source=row['source'], raw=row['raw'], guide=_guide(db, row['id'])) if kind == 'doc' else {}
            if kind=='doc' and row['daily_item_id'] is not None:
                more['daily'] = True
                key = db.execute('SELECT source_key FROM daily_items WHERE id=?', (row['daily_item_id'],)).fetchone()
                text = daily_links.document(text, key[0] if key else None)
            yield dict({key: row[key] for key in ('id', 'ver', 'name', 'project', 'who', 'at')}, kind=kind, text=text, **more)


def _guide(db, doc_id):
    """导读写成一段文字，跟着正文一起搜。"""
    row = db.execute('SELECT summary,points FROM doc_guides WHERE doc_id=? AND rev>0', (doc_id,)).fetchone()
    return '\n'.join([row['summary'], *(f"- {point['text']}" for point in json.loads(row['points']))]).strip() if row else ''


def fill(wanted, load, text='text'):
    """按顺序装，够 ENOUGH 就停：(装下的, 剩下没看的)。load 给一份要的，没有就是 None。"""
    found, size = [], 0
    for index, one in enumerate(wanted):
        if size >= ENOUGH:
            return found, wanted[index:]
        item = load(one)
        if item:
            size += len(item[text].encode())
            found.append(item)
    return found, []


def read(db, refs):
    items, more = fill(refs, lambda ref: next(pages(db, [ref]), None))
    return dict(items=items, more=[list(ref) for ref in more])


def connect_alike(path, pairs, add=False):
    """机器算好的「内容相近」，整份换掉；一次装不下的，后面几批带 add。谁看得到在 library.alike 里再核对。"""
    if not isinstance(pairs, list) or len(pairs) > PAIRS or not all(isinstance(pair, list) and len(pair) == 5 for pair in pairs):
        raise InvalidAction('pairs 要写成 [[种类, 编号, 种类, 编号, 分数], …]。')
    rows = {}
    for kind_a, id_a, kind_b, id_b, score in pairs:
        one, two = sorted(tidy([[kind_a, id_a]]) + tidy([[kind_b, id_b]]))
        if isinstance(score, bool) or not isinstance(score, (int, float)):
            raise InvalidAction('分数要是数字。')
        if one != two:
            rows[one, two] = float(score)
    with connect(path, write=True) as db:
        if not add:
            db.execute('DELETE FROM alike')
        db.executemany('INSERT OR REPLACE INTO alike (kind_a,id_a,kind_b,id_b,score) VALUES (?,?,?,?,?)', [(*one, *two, score) for (one, two), score in rows.items()])
    return len(rows)
