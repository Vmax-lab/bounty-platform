"""贡献账：推进了任务就记一笔（deliveries），当场得一块勋章碎片和五分之一的经验，不用等整个任务验收。

- 四种贡献：result 交成果，log 写进展（工作记录），split 拆分工，check 验收或退回。成果可以写上和谁一起做的，各得一块。
- 不限次数，也不用等人点头。同一条动态只记一次（event_id）。
- 碎片按勋章种类攒，不分任务：同一种攒齐 PIECES 块拼成一枚这种勋章（honors.stage 从 1 往上数；0 是整个任务完成那一枚）。
  经验已经跟着碎片给过了，拼成时不再多给。
- 升级时从旧记录补的碎片先放着，等本人打开成就页再拼，这样升级前后勋章数不变。
- 发布者和一起做大任务的人不用先点加入，直接交成果就算加入。
- 「全部做完」也算一份贡献，另外走原来的验收；只有发布者自己在做的任务直接完成。
- 大任务做得久、分工越拆越多：发布者可以「收一期」，这一期先完成、发勋章，没做完的分工转进下一期；整个做完了就直接收尾。
- 每块碎片记着拼进了哪一枚勋章，所以每枚勋章都查得到来源。
- 手帳里记的「进展」也算写进展，一个人做完的活不用先发任务。挂了任务的按任务算；没挂的按花了多久算，
  记在本人的一个空壳任务上（shelf），它一直在回收站外面看不见，只给贡献账和勋章用。"""
import re

from flask import Blueprint, abort, flash, g, redirect, render_template, request, session, url_for

from . import library, private
from .db import connect, roster
from .honors import MEDALS, PIECES, medal_key, piece_xp
from .service import LONG_TALK, WORK_LOG, InvalidAction, act, edit_task, finish, insert_task, join_to_hand, members_of, now, on_own, parse_deadline, pick_people, plain_title

CONTRIBUTIONS = {'result': '交成果', 'log': '写进展', 'split': '拆分工', 'check': '验收'}
PHASE = re.compile(r'\s*（第 (\d+) 期）$')


def _event(db, task_id, user_id, kind, body):
    db.execute('INSERT INTO events (task_id,user_id,kind,body,created_at) VALUES (?,?,?,?,?)',
               (task_id, user_id, kind, body, now()))


def headline(body, limit=80):
    """动态里的一行摘要：跳过开头的小标题，取第一句正文。"""
    lines = [line.strip() for line in body.splitlines() if line.strip()]
    line = next((line for line in lines if not line.startswith('#')), lines[0] if lines else '').lstrip('#>-* ').replace('**', '')
    return line if len(line) <= limit else line[:limit] + '…'


# 手上还没拼起来的碎片（别名 p、d、t 可以在后面接条件）；任务删了也还在
LOOSE = '''FROM delivery_people p JOIN deliveries d ON d.id=p.delivery_id JOIN tasks t ON t.id=d.task_id
    WHERE p.used=0 AND p.user_id=?'''


def pieces(db, user_id, key):
    """这种勋章攒了几块碎片、再交几次拼成一枚。"""
    have = db.execute(f"SELECT COUNT(*) {LOOSE} AND t.importance||'-'||t.urgency=?", (user_id, key)).fetchone()[0]
    have = min(have, PIECES - 1)   # 补记的旧贡献可能多出几块，打开成就页或下次推进时就拼
    return dict(have=have, left=PIECES - have, size=PIECES)


def all_pieces(db, user_id):
    """每种勋章手上的碎片，fresh 是还没看过它落进来的几块（别人带上你的、从命令行交的）。"""
    found = {row[0]: dict(have=min(row[1], PIECES - 1), fresh=min(row[2], row[1], PIECES - 1)) for row in db.execute(
        f"SELECT t.importance||'-'||t.urgency,COUNT(*),SUM(p.seen=0) {LOOSE} GROUP BY 1", (user_id,))}
    return {key: found.get(key, dict(have=0, fresh=0)) for key in MEDALS}


def unseen(db, user_id):
    return db.execute('SELECT COUNT(*) FROM delivery_people WHERE user_id=? AND seen=0', (user_id,)).fetchone()[0]


def fresh_xp(db, user_id):
    """还没看过的碎片带来多少经验，按勋章种类分。"""
    return {row['key']: row['n'] * piece_xp(row['key']) for row in db.execute('''SELECT t.importance||'-'||t.urgency key,COUNT(*) n
        FROM delivery_people p JOIN deliveries d ON d.id=p.delivery_id JOIN tasks t ON t.id=d.task_id WHERE p.seen=0 AND p.user_id=? GROUP BY 1''', (user_id,))}


def ready(db, user_id):
    """有没有攒齐了还没拼的碎片（升级时补的旧贡献）。"""
    return bool(db.execute(f"SELECT 1 {LOOSE} GROUP BY t.importance,t.urgency HAVING COUNT(*)>=? LIMIT 1", (user_id, PIECES)).fetchone())


def mark_seen(db, user_id):
    db.execute('UPDATE delivery_people SET seen=1 WHERE user_id=? AND seen=0', (user_id,))


def assemble(db, user_id, key=None):
    """把攒齐的碎片拼成勋章，先攒的先拼；返回拼成几枚。"""
    made = 0
    for key in [key] if key else MEDALS:
        loose = db.execute(f"""SELECT p.rowid,d.task_id,d.created_at {LOOSE} AND t.importance||'-'||t.urgency=?
            ORDER BY d.created_at,p.rowid""", (user_id, key)).fetchall()
        for start in range(0, len(loose) - PIECES + 1, PIECES):
            batch = loose[start:start + PIECES]
            task_id, at = batch[-1]['task_id'], batch[-1]['created_at']
            stage = db.execute('SELECT COALESCE(MAX(stage),0)+1 FROM honors WHERE task_id=? AND user_id=?', (task_id, user_id)).fetchone()[0]
            db.executemany('UPDATE delivery_people SET used=1,medal_task=?,medal_stage=? WHERE rowid=?',
                           [(task_id, stage, row['rowid']) for row in batch])
            db.execute('INSERT INTO honors (task_id,user_id,medal_key,awarded_at,stage) VALUES (?,?,?,?,?)', (task_id, user_id, key, at, stage))
            made += 1
    return made


def assemble_all(db):
    """每个人攒齐了还没拼的都拼好（看大家的工作量时用；本人下次来照样能收到）。"""
    for row in db.execute('''SELECT DISTINCT user_id FROM (SELECT p.user_id FROM delivery_people p JOIN deliveries d ON d.id=p.delivery_id
            JOIN tasks t ON t.id=d.task_id WHERE p.used=0 GROUP BY p.user_id,t.importance,t.urgency HAVING COUNT(*)>=?)''', (PIECES,)).fetchall():
        assemble(db, row['user_id'])


def trace(db):
    """升级前拼好的勋章没记是哪几块：当时每攒够 5 块就拼一枚，归到最后那块的任务，照这个顺序对回去。"""
    groups = {}
    for row in db.execute('''SELECT p.rowid,p.user_id,d.task_id,t.importance||'-'||t.urgency key FROM delivery_people p
            JOIN deliveries d ON d.id=p.delivery_id JOIN tasks t ON t.id=d.task_id WHERE p.used=1 ORDER BY p.rowid''').fetchall():
        groups.setdefault((row['user_id'], row['key']), []).append(row)
    stages = {}
    for (user_id, _), rows in groups.items():
        for start in range(0, len(rows) - PIECES + 1, PIECES):
            batch = rows[start:start + PIECES]
            place = (batch[-1]['task_id'], user_id)
            stages[place] = stages.get(place, 0) + 1
            db.executemany('UPDATE delivery_people SET medal_task=?,medal_stage=? WHERE rowid=?',
                           [(place[0], stages[place], row['rowid']) for row in batch])


def record(db, task, user_id, body='', people=(), final=False, via='web', kind='result', event_id=None, note_id=None, at=None):
    """在已经开始的写事务里记一份贡献，给写到的每个人发碎片；返回编号。"""
    key = medal_key(task)
    delivery = db.execute('INSERT INTO deliveries (task_id,user_id,body,final,via,created_at,kind,event_id,note_id) VALUES (?,?,?,?,?,?,?,?,?)',
                          (task['id'], user_id, body, int(final), via, at or now(), kind, event_id, note_id)).lastrowid
    for uid in dict.fromkeys([user_id, *people]):
        db.execute('INSERT INTO delivery_people (delivery_id,user_id,seen) VALUES (?,?,?)',
                   (delivery, uid, int(uid == user_id and via == 'web')))   # 自己在网页上交的，当场就看到碎片落下来
        assemble(db, uid, key)
    return delivery


def count_comment(path, task_id, user_id, event_id):
    """把自己说过的一条话记成进展（短的、以前在网页上写的不会自动算）。"""
    with connect(path, write=True) as db:
        row = db.execute("SELECT * FROM events WHERE id=? AND task_id=? AND user_id=? AND kind='comment'", (event_id, task_id, user_id)).fetchone()
        task = db.execute('SELECT * FROM tasks WHERE id=? AND deleted_at IS NULL', (task_id,)).fetchone()
        if not row or not task:
            raise InvalidAction('只能把自己写的记成进展。')
        if db.execute('SELECT 1 FROM deliveries WHERE event_id=? AND user_id=?', (event_id, user_id)).fetchone():
            raise InvalidAction('这一条已经算过了。')
        record(db, task, user_id, kind='log', event_id=event_id)


SHELF = '手帳'


def shelf(db, user_id, importance):
    """没挂任务的手帳记录落在哪：每人每种分量一个空壳，和彻底删除后剩下的空壳一样到处都不列出。"""
    found = db.execute('''SELECT * FROM tasks WHERE owner_id=? AND title=? AND category=? AND importance=? AND urgency='normal'
        AND purged=1 AND parent_id IS NULL''', (user_id, SHELF, SHELF, importance)).fetchone()
    if found:
        return found
    stamp = now()
    made = db.execute('''INSERT INTO tasks (title,description,category,importance,urgency,deadline,requirements,owner_id,status,created_at,
        deleted_at,deleted_by,purged) VALUES (?,'',?,?,'normal',?,'',?,'open',?,?,?,1)''',
                      (SHELF, SHELF, importance, stamp, user_id, stamp, stamp, user_id)).lastrowid
    return db.execute('SELECT * FROM tasks WHERE id=?', (made,)).fetchone()


def count_note(db, note, effort='light'):
    """一条手帳进展记成一份贡献；返回落在哪个任务上。"""
    task = db.execute('SELECT * FROM tasks WHERE id=?', (note['task_id'],)).fetchone() if note['task_id'] else None
    task = task or shelf(db, note['user_id'], effort)
    record(db, task, note['user_id'], via=note['via'], kind='log', note_id=note['id'], at=note['created_at'])
    return task['id']


def uncounted(db, user_id=None):
    """还没算进贡献账的手帳进展：升级前写的。"""
    return db.execute(f'''SELECT n.* FROM notes n WHERE n.kind='progress' {'AND n.user_id=?' if user_id else ''}
        AND NOT EXISTS (SELECT 1 FROM deliveries d WHERE d.note_id=n.id) ORDER BY n.id''', (user_id,) if user_id else ()).fetchall()


def catch_up(path, user_id=None):
    """把以前写的手帳进展补进贡献账。放在有人来看的时候补，不放在升级那一步：升级前后任务数要对得上。"""
    with connect(path) as db:
        waiting = bool(uncounted(db, user_id))
    if waiting:
        with connect(path, write=True) as db:
            for note in uncounted(db, user_id):
                count_note(db, note)


def backfill(db):
    """从旧记录里把以前的贡献补上：工作记录、拆过的分工、验收和退回、交过的成果。只发碎片，不动勋章。"""
    db.execute(f"""INSERT INTO deliveries (task_id,user_id,body,via,created_at,kind,event_id)
        SELECT e.task_id,e.user_id,'',CASE e.via WHEN 'cli' THEN 'cli' ELSE 'web' END,e.created_at,'log',e.id FROM events e WHERE {WORK_LOG} ORDER BY e.id""")
    db.execute("""INSERT INTO deliveries (task_id,user_id,body,created_at,kind)
        SELECT id,owner_id,'',created_at,'split' FROM tasks WHERE parent_id IS NOT NULL ORDER BY id""")
    db.execute("""INSERT INTO deliveries (task_id,user_id,body,created_at,kind,event_id)
        SELECT e.task_id,e.user_id,'',e.created_at,'check',e.id FROM events e WHERE e.kind='return' OR (e.kind='accept'
            AND NOT EXISTS (SELECT 1 FROM honors h WHERE h.task_id=e.task_id AND h.user_id=e.user_id AND h.stage=0)) ORDER BY e.id""")
    db.execute("""INSERT INTO delivery_people (delivery_id,user_id) SELECT d.id,d.user_id FROM deliveries d
        WHERE NOT EXISTS (SELECT 1 FROM delivery_people p WHERE p.delivery_id=d.id) ORDER BY d.created_at,d.id""")


def deliver(path, task_id, user_id, body, people=(), via='web'):
    """交一次阶段成果，任务继续做；返回成果编号。"""
    body = body.strip()
    if not body or len(body) > 10000:
        raise InvalidAction('写一句做出了什么、放在哪，不超过 10000 字。')
    with connect(path, write=True) as db:
        task = db.execute('SELECT * FROM tasks WHERE id=? AND deleted_at IS NULL', (task_id,)).fetchone()
        if not task:
            raise InvalidAction('任务不存在。')
        task, members = join_to_hand(db, task, user_id, members_of(db, task_id))
        if user_id not in members or task['status'] != 'active':
            raise InvalidAction('正在一起做的人才能交成果。')
        if any(uid not in members for uid in people):
            raise InvalidAction('只能写上一起做这个任务的人。')
        pick_people(db, people)
        delivery = record(db, task, user_id, body, people, via=via)
        _event(db, task_id, user_id, 'deliver', headline(body))
        return delivery


def receipt(db, task_id, user_id):
    """这个人刚交的那一次：碎片攒到第几块，是不是刚好拼成一枚（left 这时从头数）。"""
    last = db.execute('''SELECT p.used,t.importance,t.urgency FROM delivery_people p JOIN deliveries d ON d.id=p.delivery_id
        JOIN tasks t ON t.id=d.task_id WHERE d.task_id=? AND d.user_id=? AND p.user_id=? ORDER BY d.id DESC LIMIT 1''',
                      (task_id, user_id, user_id)).fetchone()
    key = medal_key(last)
    return dict(pieces(db, user_id, key), medal=bool(last['used']), key=key, name=MEDALS[key]['name'], xp=piece_xp(key))


def note_receipt(db, note_id, user_id):
    """刚记的那条手帳进展得了什么；问题和别人的记录没有。"""
    row = db.execute('SELECT task_id FROM deliveries WHERE note_id=? AND user_id=?', (note_id, user_id)).fetchone() if note_id else None
    return receipt(db, row['task_id'], user_id) if row else None


def is_checker(db, task, user_id):
    return task['owner_id'] == user_id or bool(task['parent_id'] and db.execute(
        'SELECT 1 FROM tasks WHERE id=? AND owner_id=? AND deleted_at IS NULL', (task['parent_id'], user_id)).fetchone())


def next_title(title):
    """「X」→「X（第 2 期）」→「X（第 3 期）」。"""
    found = PHASE.search(title)
    tail = f'（第 {int(found.group(1)) + 1 if found else 2} 期）'
    return title[:found.start() if found else None][:120 - len(tail)] + tail


def close(path, task_id, user_id, body='', credit=None):
    """大任务整个做完了：发布者一步收尾，发勋章，不用先交再自己验收。还有人在做的分工要先等他们交。"""
    body = (body or '').strip()
    if len(body) > 10000:
        raise InvalidAction('内容不能超过 10000 字。')
    with connect(path, write=True) as db:
        task = db.execute('SELECT * FROM tasks WHERE id=? AND deleted_at IS NULL', (task_id,)).fetchone()
        if not task or task['kind'] != 'team' or task['owner_id'] != user_id:
            raise InvalidAction('只有大任务的发布者能收尾；小任务做完用「全部做完」交上去。')
        if task['status'] != 'active':
            raise InvalidAction('正在做的大任务才能收尾。')
        left = db.execute("SELECT COUNT(*) FROM tasks WHERE parent_id=? AND deleted_at IS NULL AND status IN ('active','review')", (task_id,)).fetchone()[0]
        if left:
            raise InvalidAction(f'还有 {left} 份分工在做或等验收，先处理完；想现在就发勋章，可以收一期，没做完的转到下一期。')
        if not settled_work(db, task_id):
            raise InvalidAction('还没有做完的分工，也没有人交过成果，先做出一点再收。')
        finish(db, task, user_id, body, credit, alone=on_own(task, None, members_of(db, task_id)))


def settle(path, task_id, user_id, body, raw_deadline, credit=None, tz=None):
    """收一期：这一期的大任务完成、发勋章；开出下一期，没做完的分工和一起做的人都转过去。返回下一期的编号。"""
    body = (body or '').strip()
    if len(body) > 10000:
        raise InvalidAction('内容不能超过 10000 字。')
    with connect(path, write=True) as db:
        task = db.execute('SELECT * FROM tasks WHERE id=? AND deleted_at IS NULL', (task_id,)).fetchone()
        if not task or task['kind'] != 'team' or task['owner_id'] != user_id:
            raise InvalidAction('只有大任务的发布者能收一期。')
        if task['status'] != 'active':
            raise InvalidAction('正在做的大任务才能收一期。')
        if not settled_work(db, task_id):
            raise InvalidAction('这一期还没有做完的分工，也没有人交过成果，先做出一点再收。')
        members = members_of(db, task_id)
        try:
            deadline = parse_deadline(raw_deadline, tz)
        except InvalidAction:
            raise InvalidAction('给下一期选一个还没到的截止时间。')
        tags = [row['tag'] for row in db.execute('SELECT tag FROM task_tags WHERE task_id=? ORDER BY rowid', (task_id,))]
        follow = insert_task(db, user_id, next_title(task['title']), task['description'], task['requirements'],
                             tags or [task['category']], task['project'], task['importance'], task['urgency'], deadline,
                             'team', task['team_size'], brief=task['brief'], place=task['place'], private=task['private'] and not task['by_project'])
        if not task['by_project']:   # 跟着项目的，insert_task 已经填好了
            db.execute('INSERT OR IGNORE INTO task_viewers (task_id,user_id) SELECT ?,user_id FROM task_viewers WHERE task_id=?', (follow, task_id))
        db.executemany('INSERT INTO task_members (task_id,user_id,joined_at) VALUES (?,?,?)', [(follow, uid, now()) for uid in members])
        db.execute("UPDATE tasks SET status='active' WHERE id=?", (follow,))
        moved = db.execute("SELECT COUNT(*) FROM tasks WHERE parent_id=? AND status<>'done' AND deleted_at IS NULL", (task_id,)).fetchone()[0]
        # 截止跟着上一期走的、已经过期的分工，换成下一期的截止；单独定过时间的不动
        db.execute('''UPDATE tasks SET parent_id=?,deadline=CASE WHEN deadline=? OR deadline<=? THEN ? ELSE deadline END
            WHERE parent_id=? AND status<>'done' ''' , (follow, task['deadline'], now(), deadline, task_id))
        library.carry(db, task_id, follow)
        finish(db, task, user_id, body, credit, alone=on_own(task, None, members))
        _event(db, task_id, user_id, 'phase', f'这一期收了，{moved} 份没做完的分工转到下一期 #{follow}。')
        _event(db, follow, user_id, 'phase', f'接着上一期 #{task_id} 做，带过来 {moved} 份分工。')
        return follow


def settled_work(db, task_id):
    """这一期做出来的东西：做完的分工数 + 交过的成果次数（包括分工里的）。"""
    return db.execute('''SELECT (SELECT COUNT(*) FROM tasks WHERE parent_id=:id AND status='done' AND deleted_at IS NULL)
        + (SELECT COUNT(*) FROM deliveries WHERE kind IN ('result','log')
           AND task_id IN (SELECT id FROM tasks WHERE (id=:id OR parent_id=:id) AND deleted_at IS NULL))''', dict(id=task_id)).fetchone()[0]


# ---------------- 读 ----------------
def projects(db, viewer):
    """已有的项目名，发布和改任务时可以直接选。"""
    return [row[0] for row in db.execute(f'''SELECT DISTINCT project FROM tasks t
        WHERE parent_id IS NULL AND project IS NOT NULL AND deleted_at IS NULL AND {private.see(db, viewer)} ORDER BY project''')]


def listing(db, task_id):
    """这个任务交过的成果，新的在前，带上每次得到碎片的人（升级前交的没有）。"""
    rows = [dict(row, people=[]) for row in db.execute('''SELECT d.*,u.name FROM deliveries d
        JOIN users u ON u.id=d.user_id WHERE d.task_id=? AND d.kind='result' ORDER BY d.id DESC''', (task_id,))]
    found = {row['id']: row for row in rows}
    for person in db.execute('''SELECT p.delivery_id,p.user_id id,u.name FROM delivery_people p JOIN users u ON u.id=p.user_id
            JOIN deliveries d ON d.id=p.delivery_id WHERE d.task_id=? AND d.kind='result' ORDER BY p.rowid''', (task_id,)):
        found[person['delivery_id']]['people'].append(dict(id=person['id'], name=person['name']))
    return rows


def tally(db, user_id):
    """每种贡献做了几次。"""
    found = dict(db.execute('''SELECT d.kind,COUNT(*) FROM delivery_people p JOIN deliveries d ON d.id=p.delivery_id
        WHERE p.user_id=? GROUP BY 1''', (user_id,)).fetchall())
    return {kind: found.get(kind, 0) for kind in CONTRIBUTIONS}


def name_for(row, viewer, owner, secret):
    """(标题, 能不能点开)。看不到的私密任务不写名字，后来才改成私密的也一样；别人删掉的任务不写名字，本人的照写，只是点不开。"""
    if row['task_id'] in secret:
        return '私密任务', False
    if row['purged'] and row['title'] == row['category'] == SHELF:
        return SHELF, False
    if row['deleted_at'] and viewer != owner:
        return '已删除的任务', False
    return plain_title(dict(title=row['title'], brief=row['brief'], kind=row['task_kind'])), not row['deleted_at']


def ledger(db, user_id, viewer=None, limit=200, since='', until='9999'):
    """一个人的贡献账，新的在前；viewer 是谁在看（默认本人）。每一笔都带上落在任务页的哪一条（view、anchor）和拼进了哪一枚勋章。"""
    viewer, rows = viewer or user_id, []
    secret = private.hidden(db, viewer)
    for row in db.execute('''SELECT d.id,d.kind,d.created_at at,COALESCE(NULLIF(d.body,''),e.body,n.body,'') body,d.event_id,d.user_id author,e.via,LENGTH(e.body) size,
            d.note_id,n.private note_private,t.id task_id,t.title,t.brief,t.kind task_kind,t.status,t.deadline,t.deleted_at,t.purged,t.category,t.importance||'-'||t.urgency key,p.medal_task,p.medal_stage
            FROM delivery_people p JOIN deliveries d ON d.id=p.delivery_id
            JOIN tasks t ON t.id=d.task_id LEFT JOIN events e ON e.id=d.event_id AND e.task_id=d.task_id
            LEFT JOIN notes n ON n.id=d.note_id WHERE p.user_id=? AND d.created_at>=? AND d.created_at<? ORDER BY d.created_at DESC,d.id DESC LIMIT ?''', (user_id, since, until, limit)):
        title, opens = name_for(row, viewer, user_id, secret)
        # 手帳记录跟着它自己的可见范围走：只自己看的、挂在看不到的任务上的，不露内容也点不开
        note = row['note_id'] if row['note_id'] and (viewer == user_id or not row['note_private'] and row['task_id'] not in secret) else None
        mine = viewer == user_id and (row['task_id'] not in secret or row['author'] == viewer)   # 看不到的任务上，只剩自己写的那句
        shown = mine or (bool(note) if row['note_id'] else opens)
        talk = row['via'] == 'web' or not row['via'] and (row['size'] or 0) <= LONG_TALK   # 和任务页分栏的规矩一样
        view, anchor = {'result': ('results', f"d{row['id']}"), 'check': ('results', f"e{row['event_id']}"), 'split': ('', ''),
                        'log': ('talk' if talk else 'log', f"e{row['event_id']}")}[row['kind']]
        rows.append(dict(id=row['id'], kind=row['kind'], label=CONTRIBUTIONS[row['kind']], at=row['at'], key=row['key'], xp=piece_xp(row['key']),
                         line=headline(row['body'], 60) if shown and row['kind'] != 'split' and row['body'].strip() else '',
                         title=title, task_id=row['task_id'] if opens else None, note_id=note, group=row['task_id'],
                         status='' if title == SHELF else row['status'], deadline=row['deadline'], view=view, anchor=anchor, medal=(row['medal_task'], row['medal_stage']) if row['medal_stage'] else None))
    return rows


def board(db, task, events, user_id):
    """任务页的几栏：成果（连同验收和退回）、大家说的话、工作记录（AI 写的和长篇的，连同动态），都是新的在前。"""
    results = [dict(row, type='delivery') for row in listing(db, task['id'])]
    results += [dict(row, type='verdict') for row in events if row['kind'] in ('accept', 'return')]
    results.sort(key=lambda row: (row['created_at'], row['type'] == 'verdict', row['id']), reverse=True)
    comments, log = [], []
    counted = {row[0] for row in db.execute('SELECT event_id FROM deliveries WHERE task_id=? AND event_id IS NOT NULL', (task['id'],))}
    for row in reversed(events):
        if row['kind'] != 'comment':
            log.append(dict(row, body=headline(row['body'], 160)) if row['kind'] in ('submit', 'return', 'accept') else row)
        elif row['via'] == 'cli' or not row['via'] and len(row['body']) > LONG_TALK:
            log.append(row)
        else:
            comments.append(dict(row, counted=row['id'] in counted))
    return dict(results=results, handed=sum(row['type'] == 'delivery' for row in results), comments=comments, log=log,
                records=sum(row['kind'] == 'comment' for row in log),
                mine=pieces(db, user_id, medal_key(task)),
                ready=bool(settled_work(db, task['id'])) if task['kind'] == 'team' else False)


# ---------------- 页面 ----------------
def install(app):
    path = app.config['DATABASE']
    page = Blueprint('stages', __name__)
    app.jinja_env.globals.update(piece_count=PIECES, piece_xp=piece_xp, contributions=CONTRIBUTIONS)

    @page.before_request
    def signed_in():
        if not g.get('user'):
            return redirect(url_for('auth', mode='login'))

    @page.post('/tasks/<int:task_id>/deliver')
    def hand_in(task_id):
        """页面上的「交成果」：做出一段就交一段，或者全部做完交给发布者验收。"""
        body, people = request.form.get('body', ''), [int(uid) for uid in request.form.getlist('people') if uid.isdigit()]
        try:
            if request.form.get('whole'):
                state = act(path, task_id, g.user['id'], 'submit', body, people=people)
                action = 'finish' if state == 'done' else 'submit'
            else:
                deliver(path, task_id, g.user['id'], body, people)
                action = 'deliver'
        except InvalidAction as error:
            flash(str(error), 'error')
            return redirect(url_for('detail', task_id=task_id) + '#hand')
        with connect(path) as db:
            got = receipt(db, task_id, g.user['id'])
        session['task_feedback'] = dict(got, task_id=task_id, action=action)
        return redirect(url_for('detail', task_id=task_id, view='results') + '#receipt')

    @page.post('/tasks/<int:task_id>/comments/<int:event_id>/count')
    def count(task_id, event_id):
        try:
            count_comment(path, task_id, g.user['id'], event_id)
        except InvalidAction as error:
            flash(str(error), 'error')
            return redirect(url_for('detail', task_id=task_id, view='talk') + '#talk')
        with connect(path) as db:
            session['task_feedback'] = dict(receipt(db, task_id, g.user['id']), task_id=task_id, action='log')
        return redirect(url_for('detail', task_id=task_id, view='talk') + '#receipt')

    @app.template_global()
    def entry_url(row):
        """贡献账里的一笔在任务页上的位置；手帳记的就到手帳那一条。点不开的返回 None。"""
        if row.get('note_id'):
            return url_for('notes.go', note_id=row['note_id'])
        if not row['task_id']:
            return None
        return url_for('detail', task_id=row['task_id'], view=row['view'] or None, all=1 if row['view'] in ('talk', 'log') else None,
                       _anchor=row['anchor'] or None)

    @page.post('/tasks/<int:task_id>/phase')
    def phase(task_id):
        credit = [int(uid) for uid in request.form.getlist('credit') if uid.isdigit()] if request.form.get('credit_form') else None
        try:
            if request.form.get('close'):
                close(path, task_id, g.user['id'], request.form.get('body', ''), credit)
                flash('大任务收尾了，勋章已经发给一起做的人。', 'success')
                return redirect(url_for('detail', task_id=task_id))
            follow = settle(path, task_id, g.user['id'], request.form.get('body', ''), request.form.get('deadline', ''), credit, g.tz)
        except InvalidAction as error:
            flash(str(error), 'error')
            return redirect(url_for('detail', task_id=task_id) + '#phase')
        flash('这一期收了，勋章已经发出去；没做完的分工都在这里，接着做。', 'success')
        return redirect(url_for('detail', task_id=follow))

    @page.route('/tasks/<int:task_id>/edit', methods=['GET', 'POST'])
    def edit(task_id):
        with connect(path) as db:
            task = db.execute('SELECT * FROM tasks WHERE id=? AND deleted_at IS NULL', (task_id,)).fetchone()
            if not task:
                abort(404)
            if not is_checker(db, task, g.user['id']) or task['status'] == 'done':
                flash('已经完成的任务不能再改。' if task['status'] == 'done' else '只有发布者能改任务。', 'error')
                return redirect(url_for('detail', task_id=task_id))
            team_tags = db.execute('SELECT name,note FROM org_tags ORDER BY position,name').fetchall()
            picked = [row[0] for row in db.execute('SELECT tag FROM task_tags WHERE task_id=? ORDER BY rowid', (task_id,))]
            known = projects(db, g.user['id'])
            chosen = private.current_people(db, task_id) or []
            members = roster(db, exclude=task['owner_id'])
            from . import projects as level
            shut = level.shut(db, g.user['id'])
            along = level.reach(db, task['project'], task_id) if task['kind'] == 'team' and task['project'] and not task['private'] and level.runs(db, g.user['id'], task['project']) else None
        alone, along = bool(along) and not (along['tasks'] or along['docs']), along if along and (along['tasks'] or along['docs']) else None
        viewers, closed = [str(person['id']) for person in chosen], bool(task['private']) and not task['by_project']
        values = {key: task[key] or '' for key in ('title', 'brief', 'place', 'description', 'requirements', 'project')}
        if request.method == 'POST':
            values = {key: request.form.get(key, '') for key in values}
            picked, viewers = request.form.getlist('tags'), request.form.getlist('viewers')
            closed = request.form.get('private') == '1'
            # 分工没有这一栏，谁能看跟着大任务走
            whole = {'0': False, '1': True}.get((request.form.getlist('whole_project') or [''])[-1])   # 页面上没有这一栏就不说
            who = dict(private=closed, viewers=viewers if closed else [], whole_project=whole) if 'private' in request.form and not task['parent_id'] else {}
            same = values['project'].strip().lower() == (task['project'] or '').lower()
            if task['by_project'] and not closed and not same:
                who = {}   # 挪出私密项目，选着的是「项目里的人」，不是要公开
            sent = {key: values[key] for key in values if key != 'project' or not task['parent_id']}
            try:
                changed = edit_task(path, task_id, g.user['id'], dict(sent, tags=' '.join(picked + [request.form.get('new_tags', '')]), **who))
                with connect(path) as db:
                    now_is = db.execute('SELECT private,by_project FROM tasks WHERE id=?', (task_id,)).fetchone()
                if task['by_project'] and not same and now_is['private']:
                    flash(f"改好了，「{values['project'].strip()}」里的人看得到。" if now_is['by_project'] else '改好了。它还是只给原来那些人看；想让大家都看到，再改一次。', 'success')
                elif now_is['by_project'] and not task['by_project'] and same and not task['parent_id'] and closed:
                    with connect(path) as db:
                        inside = private.folk(db, task['project']) or set()
                        lost = [row['name'] for row in members if row['id'] in set(level.reach(db, task['project'])['writers']) - inside]
                    flash(f"改好了，整个「{task['project']}」项目都只给选中的人看了。" + (f"{'、'.join(lost)}写过里面的资料，没选上，现在看不到了。" if lost else ''), 'success')
                else:
                    flash('改好了。' if changed else '没有改动。', 'success')
                return redirect(url_for('detail', task_id=task_id))
            except InvalidAction as error:
                flash(str(error), 'error')
        return render_template('edit.html', task=task, values=values, picked=picked, team_tags=team_tags, projects=known,
                               shut_projects=shut, along=along, alone=alone, closed=closed, members=members, viewers=viewers, fixed=[person['id'] for person in chosen if person['fixed']],
                               extra=[tag for tag in picked if tag not in {row['name'] for row in team_tags}])

    app.register_blueprint(page)
