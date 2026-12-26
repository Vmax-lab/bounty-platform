"""大任务：好几个人一起做的任务（tasks.kind='team'）。想做的人「加入」，发布者自己也可以加入；一起做的任何一个人都能
提交成果，发布者验收时选这次给谁发勋章（默认一起做的每个人）。

做的过程中随时可以拆出「分工」：分工就是普通小任务（tasks.parent_id 指向大任务），谁想做谁加入、拿自己的勋章；
接下分工也就加入了大任务。分工不用一开始就拆好，想到再拆，不拆也行。"""
from markupsafe import Markup
from . import art
from .db import connect
from .honors import MEDALS
from .private import see
from .service import InvalidAction, assign_new, assignment, insert_task, members_of, now, parse_brief, parse_deadline, parse_place

SQL_NOW = "strftime('%Y-%m-%dT%H:%M:%S+00:00','now')"
# 「发现」里还能接手的任务（表别名 t）：未删除、未过截止时间、没人做的，或者在做且人还没满的（小任务不限人数，大任务可能限）。
JOINABLE = f'''(t.deleted_at IS NULL AND t.parent_id IS NULL AND t.deadline>{SQL_NOW}
    AND (t.status='open' OR (t.status='active' AND (t.team_size IS NULL
    OR (SELECT COUNT(*) FROM task_members m WHERE m.task_id=t.id) < t.team_size))))'''

# 大任务拆出来、还没人接的分工：大任务还在进行且未截止，分工自己的截止只用于标记逾期
OPEN_SHARE = f'''(t.deleted_at IS NULL AND t.parent_id IS NOT NULL AND t.status='open'
    AND t.parent_id IN (SELECT id FROM tasks WHERE deleted_at IS NULL AND deadline>{SQL_NOW} AND status IN ('open','active')))'''
# 发布者在讨论里说过「请勿认领」的（多半是重复发的），就不再往外推
CALLED_OFF = '''EXISTS(SELECT 1 FROM events x WHERE x.task_id=t.id AND x.user_id=t.owner_id AND x.kind='comment'
    AND x.body LIKE '%请勿认领%')'''
CAN_TAKE = f'(({JOINABLE} OR {OPEN_SHARE}) AND NOT {CALLED_OFF})'
NOT_IN = 'NOT EXISTS(SELECT 1 FROM task_members m WHERE m.task_id=t.id AND m.user_id=?)'   # 我还没加入的


def can_take(viewer):
    """用于列表的可接条件。大任务满员后只有原班成员可以接分工。"""
    if viewer is None:
        return CAN_TAKE
    return f"""({CAN_TAKE} AND (t.parent_id IS NULL OR EXISTS (
        SELECT 1 FROM tasks parent WHERE parent.id=t.parent_id AND (
            parent.team_size IS NULL OR parent.team_size>(SELECT COUNT(*) FROM task_members WHERE task_id=parent.id)
            OR EXISTS(SELECT 1 FROM task_members WHERE task_id=parent.id AND user_id={int(viewer)})
        ))))"""


# 大任务的底色：同一个大任务在首页、列表和自己的页面上都是这个颜色。第二项是压在上面的字色
FIELDS = (('#2866B1', '#fff'), ('#E54465', '#fff'), ('#00A27A', '#fff'), ('#1B1D2A', '#fff'), ('#F39800', '#1B1D2A'))
POSTER_FIELDS = (('#E54465', '#fff'), ('#2866B1', '#fff'), ('#F39800', '#1B1D2A'), ('#00A27A', '#fff'), ('#00AEE0', '#1B1D2A'))   # 海报上有墨色图形，不用墨底


def field(task):
    fields = FIELDS if task['kind'] == 'team' else POSTER_FIELDS
    return art.look(*fields[(task['id'] + task['id'] // 100) % len(fields)])


def split(path, task_id, user_id, row, tz=None):
    """Split a share off a team task: anyone in it (or its publisher) can, any time before it is handed in.
    Whoever splits it off publishes it, so they accept it; the team task's publisher can accept it too."""
    return split_many(path, task_id, user_id, [row.get('title') or ''], row, tz)[0]


def split_many(path, task_id, user_id, titles, row, tz=None):
    """Split off several shares at once, all with the same size, tag, place and deadline. All or nothing."""
    titles, note = [title.strip() for title in titles], (row.get('note') or '').strip()
    if not titles or any(not title or len(title) > 120 for title in titles):
        raise InvalidAction('分工要有标题，且不超过 120 字。')
    if len(note) > 10000:
        raise InvalidAction('分工的说明不能超过 10000 字。')
    brief, place = parse_brief(row.get('brief'), 'solo'), parse_place(row.get('place'))
    if row.get('kind') not in MEDALS:
        raise InvalidAction('给分工选一个分量。')
    importance, urgency = row['kind'].split('-')
    with connect(path, write=True) as db:
        task = db.execute('SELECT * FROM tasks WHERE id=? AND deleted_at IS NULL', (task_id,)).fetchone()
        if not task or task['kind'] != 'team':
            raise InvalidAction('只有大任务能拆分工。')
        if task['status'] not in ('open', 'active'):
            raise InvalidAction('交上去之后就不能再拆了。')
        if task['owner_id'] != user_id and not db.execute('SELECT 1 FROM task_members WHERE task_id=? AND user_id=?',
                                                           (task_id, user_id)).fetchone():
            raise InvalidAction('先加入这个大任务，才能拆分工。')
        tag = (row.get('tag') or '').strip()
        if not db.execute('SELECT 1 FROM org_tags WHERE name=?', (tag,)).fetchone():
            raise InvalidAction('给分工选一个团队标签。')
        if row.get('deadline'):
            deadline = parse_deadline(row['deadline'], tz)
        elif task['deadline'] > now():
            deadline = task['deadline']
        else:
            raise InvalidAction('大任务已经过了截止时间，给这份分工定一个新的截止时间。')
        people = assignment(db, user_id, row.get('members') or [])
        if people:
            # 分工发布者可能只是参与者，不能借分工拉新人进入私密大任务或超过人数上限。
            crew = set(members_of(db, task_id))
            if any(person['id'] not in crew for person in people):
                raise InvalidAction('只能指定已经加入这个大任务的成员。请先让对方加入。')
        pieces = []
        for title in titles:
            pieces.append(insert_task(db, user_id, title, note, '', [tag], task['project'], importance, urgency, deadline,
                                      parent_id=task_id, brief=brief, place=place, private=task['private']))
            assign_new(db, pieces[-1], user_id, people)
            db.execute('INSERT INTO events (task_id,user_id,kind,body,created_at) VALUES (?,?,?,?,?)',
                       (task_id, user_id, 'split', title, now()))
            from .stages import record
            record(db, db.execute('SELECT * FROM tasks WHERE id=?', (pieces[-1],)).fetchone(), user_id, kind='split')
        return pieces


# ---------------- 读 ----------------
def members_by_task(db, task_ids):
    """Who is in each team task, in the order they joined."""
    found = {task_id: [] for task_id in task_ids}
    if task_ids:
        for row in db.execute(f'''SELECT m.task_id,u.id,u.name,m.joined_at FROM task_members m JOIN users u ON u.id=m.user_id
                WHERE m.task_id IN ({','.join('?' * len(task_ids))}) ORDER BY m.joined_at,u.id''', list(task_ids)):
            found[row['task_id']].append(dict(id=row['id'], name=row['name'], joined_at=row['joined_at']))
    return found


def share_counts(db, task_ids, viewer=None):
    """(finished, all, still waiting for someone) shares split off each team task."""
    counts = {task_id: (0, 0, 0) for task_id in task_ids}
    if task_ids:
        for row in db.execute(f'''SELECT parent_id,SUM(status='done') done,COUNT(*) total,
                SUM({can_take(viewer)}) waiting FROM tasks t
                WHERE parent_id IN ({','.join('?' * len(task_ids))}) AND deleted_at IS NULL GROUP BY parent_id''', list(task_ids)):
            counts[row['parent_id']] = (row['done'], row['total'], row['waiting'])
    return counts


def shares(db, task_ids, viewer=None):
    """Every share of these team tasks, in the order a row of dots shows them: finished, waiting for acceptance,
    being done, waiting for someone."""
    found = {task_id: [] for task_id in task_ids}
    if task_ids:
        for row in db.execute(f'''SELECT t.*,u.name owner_name,
                t.status<>'done' AND t.deadline<={SQL_NOW} overdue, {can_take(viewer)} available,
                (SELECT MAX(created_at) FROM events e WHERE e.task_id=t.id AND e.kind='submit') handed_at
                FROM tasks t JOIN users u ON u.id=t.owner_id
                WHERE t.parent_id IN ({','.join('?' * len(task_ids))}) AND t.deleted_at IS NULL
                ORDER BY CASE t.status WHEN 'done' THEN 0 WHEN 'review' THEN 1 WHEN 'active' THEN 2 ELSE 3 END,t.deadline,t.id''',
                              list(task_ids)):
            found[row['parent_id']].append(row)
    return found


def listing(db, viewer_id, statuses=('open', 'active', 'review')):
    """Team tasks with who is in them and their shares. Ones you are in or published come first, then ones you
    can still join, then by deadline; finished ones newest first."""
    marks = ','.join('?' * len(statuses))
    extra, params = '', [viewer_id, *statuses]
    if statuses != ('done',):
        extra = ' AND t.deadline>?'
        params.append(now())
    rows = db.execute(f'''SELECT t.*,u.name owner_name,
            EXISTS(SELECT 1 FROM task_members m WHERE m.task_id=t.id AND m.user_id=?) joined,
            (SELECT MAX(e.created_at) FROM events e WHERE e.task_id=t.id AND e.kind='accept') done_at
        FROM tasks t JOIN users u ON u.id=t.owner_id
        WHERE t.deleted_at IS NULL AND t.archived_by IS NULL AND t.kind='team' AND t.status IN ({marks}) AND {see(db, viewer_id)}{extra}''',
                      params).fetchall()
    ids = [row['id'] for row in rows]
    members, counts, split_off = members_by_task(db, ids), share_counts(db, ids, viewer_id), shares(db, ids, viewer_id)
    items = []
    for row in rows:
        people = members[row['id']]
        left = None if row['team_size'] is None else max(row['team_size'] - len(people), 0)
        items.append(dict(row, members=people, mine=row['owner_id'] == viewer_id, left=left,
                          open_seat=row['status'] in ('open', 'active') and left != 0 and row['deadline'] > now(),
                          pieces_done=counts[row['id']][0], pieces=counts[row['id']][1], pieces_waiting=counts[row['id']][2],
                          shares=split_off[row['id']]))
    if statuses == ('done',):
        return sorted(items, key=lambda item: item['done_at'] or '', reverse=True)
    return sorted(items, key=lambda item: (not (item['joined'] or item['mine']), not item['open_seat'], item['deadline']))


def together(db, user_id):
    """Team tasks this person got a medal for, newest first, with everyone who did it."""
    rows = db.execute('''SELECT h.*,t.title,t.owner_id,u.name owner_name,
            (SELECT body FROM events e WHERE e.task_id=t.id AND e.kind='accept' ORDER BY e.id DESC LIMIT 1) praise
        FROM honors h JOIN tasks t ON t.id=h.task_id JOIN users u ON u.id=t.owner_id
        WHERE h.user_id=? AND h.stage=0 AND t.kind='team' AND t.deleted_at IS NULL ORDER BY h.awarded_at DESC,h.task_id DESC''', (user_id,)).fetchall()
    crew = {}
    for row in db.execute(f'''SELECT h.task_id,u.id,u.name FROM honors h JOIN users u ON u.id=h.user_id
            WHERE h.stage=0 AND h.task_id IN ({','.join('?' * len(rows))}) ORDER BY u.id''', [row['task_id'] for row in rows]) if rows else ():
        crew.setdefault(row['task_id'], []).append(dict(id=row['id'], name=row['name']))
    return [dict(row, crew=crew.get(row['task_id'], [])) for row in rows]


def wave_art(status, members, team_size=None, cls='', fit='xMaxYMid slice', inside=False, width=400, height=180):
    """The big-task drawing for a medal-coloured field (400×180, white and ink only): 青海波 scales piled up from
    the bottom, one scale per seat. The pile fills its bottom row first, then the row above (each row one shorter,
    sitting in the gaps), and the scales shrink as the pile grows. Joined people are white scales (the first one
    ink), open seats are outlines (one spare when the size is open), so the missing ones sit on top. Handed in:
    only the people's scales, with a small ink sun above; done: a large white sun behind the pile.
    Scales carry --i (piling order) for the drop-in animation. inside=True keeps the whole pile in the box;
    otherwise the right edge crops it. width/height set the box (the default is the card's colour field)."""
    settled = status in ('review', 'done')
    seats = max(members, 1) if settled else max(team_size or members + 1, members, 1)
    seats = min(seats, 21)
    rows = 1
    while rows * (rows + 1) // 2 < seats:
        rows += 1
    r = min(46.0, width * (0.46 if inside else 0.31) / rows, height * 0.75 / rows)
    right = width - r - 4 if inside else width - r * 0.35
    spots = [(right - r * k - 2 * r * i, height + 8 - r * k) for k in range(rows) for i in range(rows - k)][:seats]
    top_x, top_y = spots[-1]
    parts = []
    if status == 'done':
        sun = max(50.0, r * 1.7)
        parts.append(f'<circle class="fl" style="--fx:-6px;--fy:4px" cx="{top_x - r * 0.4:.1f}" cy="{top_y - r * 0.5:.1f}" r="{sun:.1f}" fill="#fff"/>')
    elif status == 'review':
        parts.append(f'<circle class="fl" style="--fy:-6px" cx="{top_x:.1f}" cy="{top_y - r * 1.55:.1f}" r="{r * 0.5:.1f}" fill="#1B1D2A"/>')
    line = max(2.0, r * 0.075)
    for order, (x, y) in sorted(enumerate(spots), key=lambda item: (item[1][1], item[0])):
        joined = order < members
        lead = order == 0 and members > 0
        fill = '#1B1D2A' if lead else '#fff' if joined else 'var(--hue)'
        ring = '#fff' if lead else 'var(--hue)' if joined else 'rgba(255,255,255,.5)'
        shape = [f'<circle cx="{x:.1f}" cy="{y:.1f}" r="{r:.1f}" fill="{fill}" stroke="var(--hue)" stroke-width="{line * 1.3:.1f}"/>']
        shape += [f'<circle cx="{x:.1f}" cy="{y:.1f}" r="{r * k:.1f}" fill="none" stroke="{ring}" stroke-width="{line:.1f}"/>' for k in (0.72, 0.46, 0.2)]
        if not joined:
            shape.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="{r - line:.1f}" fill="none" stroke="#fff" stroke-opacity=".7" '
                         f'stroke-width="{line:.1f}" stroke-dasharray="{line * 2:.1f} {line * 1.6:.1f}"/>')
        parts.append(f'<g class="wave" style="--i:{order}">{"".join(shape)}</g>')
    return Markup(f'<svg class="pick-art crew-art{" " + cls if cls else ""}" viewBox="0 0 {width} {height}" preserveAspectRatio="{fit}" '
                  f'aria-hidden="true">{"".join(parts)}</svg>')
