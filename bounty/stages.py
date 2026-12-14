"""做出一段就交一段：任务里随时可以交「阶段成果」，每次得一块勋章碎片，不用等整个任务验收。

- 一次成果可以写上和谁一起做的，写到的人各得一块。交一次得一块，不限次数，也不用等人点头。
- 碎片按勋章种类攒，不分任务：同一种攒齐 PIECES 块，就拼成一枚这种勋章，经验和做完任务得到的一样。
  拼成的勋章记在凑齐那一次的任务上（honors.stage 从 1 往上数；0 是整个任务完成那一枚）。
- 「全部做完」也得一块碎片，另外走原来的验收；只有发布者自己在做的任务直接完成。
- 大任务做得久、分工越拆越多：发布者可以「收一期」，这一期先完成、发勋章，没做完的分工转进下一期。"""
import re

from flask import Blueprint, abort, flash, g, redirect, render_template, request, session, url_for

from . import private
from .db import connect
from .honors import MEDALS, medal_key
from .service import LONG_TALK, InvalidAction, act, edit_task, finish, insert_task, members_of, now, on_own, parse_deadline

PIECES = 5       # 几块碎片拼成一枚勋章
PHASE = re.compile(r'\s*（第 (\d+) 期）$')


def _event(db, task_id, user_id, kind, body):
    db.execute('INSERT INTO events (task_id,user_id,kind,body,created_at) VALUES (?,?,?,?,?)',
               (task_id, user_id, kind, body, now()))


def headline(body, limit=80):
    """动态里的一行摘要：跳过开头的小标题，取第一句正文。"""
    lines = [line.strip() for line in body.splitlines() if line.strip()]
    line = next((line for line in lines if not line.startswith('#')), lines[0] if lines else '').lstrip('#>-* ').replace('**', '')
    return line if len(line) <= limit else line[:limit] + '…'


# 手上还没拼起来的碎片（别名 p、d、t 可以在后面接条件）；任务在回收站里时先不算
LOOSE = '''FROM delivery_people p JOIN deliveries d ON d.id=p.delivery_id JOIN tasks t ON t.id=d.task_id
    WHERE p.used=0 AND t.deleted_at IS NULL AND p.user_id=?'''


def pieces(db, user_id, key):
    """这种勋章攒了几块碎片、再交几次拼成一枚。"""
    have = db.execute(f"SELECT COUNT(*) {LOOSE} AND t.importance||'-'||t.urgency=?", (user_id, key)).fetchone()[0]
    have = min(have, PIECES - 1)   # 从回收站恢复的任务可能让手上多出几块，下次交的时候就拼
    return dict(have=have, left=PIECES - have, size=PIECES)


def all_pieces(db, user_id):
    """每种勋章手上的碎片，fresh 是还没看过它落进来的几块（别人带上你的、从命令行交的）。"""
    found = {row[0]: dict(have=min(row[1], PIECES - 1), fresh=min(row[2], row[1], PIECES - 1)) for row in db.execute(
        f"SELECT t.importance||'-'||t.urgency,COUNT(*),SUM(p.seen=0) {LOOSE} GROUP BY 1", (user_id,))}
    return {key: found.get(key, dict(have=0, fresh=0)) for key in MEDALS}


def unseen(db, user_id):
    return db.execute(f'SELECT COUNT(*) {LOOSE} AND p.seen=0', (user_id,)).fetchone()[0]


def mark_seen(db, user_id):
    db.execute('UPDATE delivery_people SET seen=1 WHERE user_id=? AND seen=0', (user_id,))


def record(db, task, user_id, body, people=(), final=False, via='web'):
    """在已经开始的写事务里记一次成果，给写到的每个人发奖励；返回成果编号。"""
    key, stamp = medal_key(task), now()
    delivery = db.execute('INSERT INTO deliveries (task_id,user_id,body,final,via,created_at) VALUES (?,?,?,?,?,?)',
                          (task['id'], user_id, body, int(final), via, stamp)).lastrowid
    for uid in dict.fromkeys([user_id, *people]):
        db.execute('INSERT INTO delivery_people (delivery_id,user_id,seen) VALUES (?,?,?)',
                   (delivery, uid, int(uid == user_id and via == 'web')))   # 自己在网页上交的，当场就看到碎片落下来
        loose = db.execute(f"SELECT p.rowid {LOOSE} AND t.importance||'-'||t.urgency=? ORDER BY p.rowid", (uid, key)).fetchall()
        if len(loose) >= PIECES:
            db.executemany('UPDATE delivery_people SET used=1 WHERE rowid=?', [(row[0],) for row in loose[-PIECES:]])
            stage = db.execute('SELECT COALESCE(MAX(stage),0)+1 FROM honors WHERE task_id=? AND user_id=?', (task['id'], uid)).fetchone()[0]
            db.execute('INSERT INTO honors (task_id,user_id,medal_key,awarded_at,stage) VALUES (?,?,?,?,?)',
                       (task['id'], uid, key, stamp, stage))
    return delivery


def deliver(path, task_id, user_id, body, people=(), via='web'):
    """交一次阶段成果，任务继续做；返回成果编号。"""
    body = body.strip()
    if not body or len(body) > 10000:
        raise InvalidAction('写一句做出了什么、放在哪，不超过 10000 字。')
    with connect(path, write=True) as db:
        task = db.execute('SELECT * FROM tasks WHERE id=? AND deleted_at IS NULL', (task_id,)).fetchone()
        if not task:
            raise InvalidAction('任务不存在。')
        members = members_of(db, task_id)
        if user_id not in members or task['status'] != 'active':
            raise InvalidAction('正在一起做的人才能交成果。')
        if any(uid not in members for uid in people):
            raise InvalidAction('只能写上一起做这个任务的人。')
        delivery = record(db, task, user_id, body, people, via=via)
        _event(db, task_id, user_id, 'deliver', headline(body))
        return delivery


def receipt(db, task_id, user_id):
    """这个人刚交的那一次：碎片攒到第几块，是不是刚好拼成一枚（left 这时从头数）。"""
    last = db.execute('''SELECT p.used,t.importance,t.urgency FROM delivery_people p JOIN deliveries d ON d.id=p.delivery_id
        JOIN tasks t ON t.id=d.task_id WHERE d.task_id=? AND d.user_id=? AND p.user_id=? ORDER BY d.id DESC LIMIT 1''',
                      (task_id, user_id, user_id)).fetchone()
    key = medal_key(last)
    return dict(pieces(db, user_id, key), medal=bool(last['used']), key=key, name=MEDALS[key]['name'])


def is_checker(db, task, user_id):
    return task['owner_id'] == user_id or bool(task['parent_id'] and db.execute(
        'SELECT 1 FROM tasks WHERE id=? AND owner_id=? AND deleted_at IS NULL', (task['parent_id'], user_id)).fetchone())


def next_title(title):
    """「X」→「X（第 2 期）」→「X（第 3 期）」。"""
    found = PHASE.search(title)
    tail = f'（第 {int(found.group(1)) + 1 if found else 2} 期）'
    return title[:found.start() if found else None][:120 - len(tail)] + tail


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
                             'team', task['team_size'], brief=task['brief'], place=task['place'], private=task['private'])
        db.execute('INSERT INTO task_viewers (task_id,user_id) SELECT ?,user_id FROM task_viewers WHERE task_id=?', (follow, task_id))
        db.executemany('INSERT INTO task_members (task_id,user_id,joined_at) VALUES (?,?,?)', [(follow, uid, now()) for uid in members])
        db.execute("UPDATE tasks SET status='active' WHERE id=?", (follow,))
        moved = db.execute("SELECT COUNT(*) FROM tasks WHERE parent_id=? AND status<>'done' AND deleted_at IS NULL", (task_id,)).fetchone()[0]
        # 截止跟着上一期走的、已经过期的分工，换成下一期的截止；单独定过时间的不动
        db.execute('''UPDATE tasks SET parent_id=?,deadline=CASE WHEN deadline=? OR deadline<=? THEN ? ELSE deadline END
            WHERE parent_id=? AND status<>'done' ''' , (follow, task['deadline'], now(), deadline, task_id))
        finish(db, task, user_id, body, credit, alone=on_own(task, None, members))
        _event(db, task_id, user_id, 'phase', f'这一期收了，{moved} 份没做完的分工转到下一期 #{follow}。')
        _event(db, follow, user_id, 'phase', f'接着上一期 #{task_id} 做，带过来 {moved} 份分工。')
        return follow


def settled_work(db, task_id):
    """这一期做出来的东西：做完的分工数 + 交过的成果次数（包括分工里的）。"""
    return db.execute('''SELECT (SELECT COUNT(*) FROM tasks WHERE parent_id=:id AND status='done' AND deleted_at IS NULL)
        + (SELECT COUNT(*) FROM deliveries d JOIN tasks t ON t.id=d.task_id
           WHERE (t.id=:id OR t.parent_id=:id) AND t.deleted_at IS NULL)''', dict(id=task_id)).fetchone()[0]


# ---------------- 读 ----------------
def projects(db, viewer):
    """已有的项目名，发布和改任务时可以直接选。"""
    return [row[0] for row in db.execute(f'''SELECT DISTINCT project FROM tasks t
        WHERE project IS NOT NULL AND deleted_at IS NULL AND {private.see(db, viewer)} ORDER BY project''')]


def listing(db, task_id):
    """这个任务交过的成果，新的在前，带上每次得到碎片的人（升级前交的没有）。"""
    rows = [dict(row, people=[]) for row in db.execute('''SELECT d.*,u.name FROM deliveries d
        JOIN users u ON u.id=d.user_id WHERE d.task_id=? ORDER BY d.id DESC''', (task_id,))]
    found = {row['id']: row for row in rows}
    for person in db.execute('''SELECT p.delivery_id,p.user_id id,u.name FROM delivery_people p JOIN users u ON u.id=p.user_id
            JOIN deliveries d ON d.id=p.delivery_id WHERE d.task_id=? ORDER BY p.rowid''', (task_id,)):
        found[person['delivery_id']]['people'].append(dict(id=person['id'], name=person['name']))
    return rows


def board(db, task, events, user_id):
    """任务页的几栏：成果（连同验收和退回）、大家说的话、工作记录（AI 写的和长篇的，连同动态），都是新的在前。"""
    results = [dict(row, type='delivery') for row in listing(db, task['id'])]
    results += [dict(row, type='verdict') for row in events if row['kind'] in ('accept', 'return')]
    results.sort(key=lambda row: (row['created_at'], row['type'] == 'verdict', row['id']), reverse=True)
    comments, log = [], []
    for row in reversed(events):
        if row['kind'] != 'comment':
            log.append(dict(row, body=headline(row['body'], 160)) if row['kind'] in ('submit', 'return', 'accept') else row)
        elif row['via'] == 'cli' or not row['via'] and len(row['body']) > LONG_TALK:
            log.append(row)
        else:
            comments.append(row)
    return dict(results=results, handed=sum(row['type'] == 'delivery' for row in results), comments=comments, log=log,
                records=sum(row['kind'] == 'comment' for row in log),
                mine=pieces(db, user_id, medal_key(task)),
                ready=bool(settled_work(db, task['id'])) if task['kind'] == 'team' else False)


# ---------------- 页面 ----------------
def install(app):
    path = app.config['DATABASE']
    page = Blueprint('stages', __name__)
    app.jinja_env.globals.update(piece_count=PIECES)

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

    @page.post('/tasks/<int:task_id>/phase')
    def phase(task_id):
        credit = [int(uid) for uid in request.form.getlist('credit') if uid.isdigit()] if request.form.get('credit_form') else None
        try:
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
            chosen = private.people(db, task_id) or []
            members = db.execute('SELECT id,name FROM users WHERE id<>? ORDER BY name', (task['owner_id'],)).fetchall()
        viewers, closed = [str(person['id']) for person in chosen], bool(task['private'])
        values = {key: task[key] or '' for key in ('title', 'brief', 'place', 'description', 'requirements', 'project')}
        if request.method == 'POST':
            values = {key: request.form.get(key, '') for key in values}
            picked, viewers = request.form.getlist('tags'), request.form.getlist('viewers')
            closed = request.form.get('private') == '1'
            # 分工没有这一栏，谁能看跟着大任务走
            who = dict(private=closed, viewers=viewers if closed else []) if 'private' in request.form and not task['parent_id'] else {}
            try:
                changed = edit_task(path, task_id, g.user['id'],
                                    dict(values, tags=' '.join(picked + [request.form.get('new_tags', '')]), **who))
                flash('改好了。' if changed else '没有改动。', 'success')
                return redirect(url_for('detail', task_id=task_id))
            except InvalidAction as error:
                flash(str(error), 'error')
        return render_template('edit.html', task=task, values=values, picked=picked, team_tags=team_tags, projects=known,
                               closed=closed, members=members, viewers=viewers, fixed=[person['id'] for person in chosen if person['fixed']],
                               extra=[tag for tag in picked if tag not in {row['name'] for row in team_tags}])

    app.register_blueprint(page)
