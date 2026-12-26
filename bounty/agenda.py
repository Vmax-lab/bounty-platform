"""任务的日历视图。按当地截止日归组，明细分页，日计数始终覆盖整个区间。"""
from calendar import monthrange
from datetime import date, datetime, time, timedelta, timezone

from . import archive, discover, private, teams
from .db import roster
from .service import InvalidAction, STATUSES, TEAM_TZ, now, zone

TRAIL = 120   # 每个人的进展往回看这么多天
HUES = ('#F39800', '#2866B1', '#00A27A', '#00AEE0', '#7A5FB5', '#1B1D2A', '#9C6B3F', '#A9AEBD')   # 红色只留给过期，黄色只留给今天
PILE = 60   # 过期的和做完的，各列最近这么多件，其余只给件数
# 随大任务归组；大任务结项时没人接的分工不再需要做
NEEDED = "r.deleted_at IS NULL AND NOT (t.parent_id IS NOT NULL AND r.status='done' AND t.status='open')"


def period(view, day):
    if view not in ('day', 'week', 'month'):
        raise InvalidAction('view 请选择 day、week 或 month。')
    try:
        anchor = date.fromisoformat(day)
        if day != anchor.isoformat():
            raise ValueError()
        start, length = anchor, 1
        if view == 'week':
            start, length = anchor - timedelta(days=anchor.weekday()), 7
        elif view == 'month':
            start, length = anchor.replace(day=1), monthrange(anchor.year, anchor.month)[1]
        end = start + timedelta(days=length)
        # UTC 偏移小于一天。跨午夜回拨时，一天可能对应两段不连续的 UTC 时间。
        # SQL 先取相邻两侧的候选，再按每个实际时刻在当地的日期筛选。
        bounds = [datetime.combine(d, time.min, timezone.utc).isoformat()
                  for d in (start - timedelta(days=1), end + timedelta(days=1))]
    except (ValueError, OverflowError):
        raise InvalidAction('date 请填写有效的日历日期，如 2027-01-20。')
    return start, end, bounds


def where(args, default_tz, at):
    """按谁的时间看，以及那里的今天。"""
    tz = default_tz
    if 'tz' in args:
        tz = zone(args['tz'])
        if tz is TEAM_TZ:
            raise InvalidAction('tz 请填写时区名，如 Asia/Shanghai。')
    return tz, datetime.fromisoformat(at).astimezone(tz).date().isoformat()


def only_mine(args, viewer, clauses, values):
    if args.get('mine') in ('1', 'true'):
        clauses.append("""(t.owner_id=? OR (t.status='review' AND r.owner_id=?) OR
            t.id IN (SELECT task_id FROM task_members WHERE user_id=?))""")
        values.extend([viewer] * 3)
    elif args.get('mine', '0') not in ('0', 'false'):
        raise InvalidAction('mine 请填写 1 或 0。')


def calendar(db, viewer, args, filters, *, default_tz, at, hue=None):
    clauses, values, limit, offset = filters
    tz, today = where(args, default_tz, at)
    view, day = args.get('view', 'week'), args.get('date', today)
    start, end, bounds = period(view, day)
    days = {}
    for n in range((end - start).days):
        key = (start + timedelta(days=n)).isoformat()
        days[key] = dict(date=key, total=0, overdue=0, **dict.fromkeys(STATUSES, 0))

    only_mine(args, viewer, clauses, values)
    db.execute('BEGIN')
    clauses.extend([NEEDED, private.see(db, viewer), 't.deadline>=?', 't.deadline<?'])
    rows = db.execute(f"""SELECT t.id,t.deadline,t.status,t.archived_by,r.status root_status,r.deadline root_deadline
        FROM tasks t JOIN tasks r ON r.id=COALESCE(t.parent_id,t.id)
        WHERE {' AND '.join(clauses)} ORDER BY t.deadline,t.id""", [*values, *bounds])
    total, page = 0, {}
    for row in rows:
        local = datetime.fromisoformat(row['deadline']).astimezone(tz)
        key = local.date().isoformat()
        if key not in days:
            continue
        bucket = days[key]
        bucket['total'] += 1
        bucket[row['status']] += 1
        late = archive.is_expired(row, at)
        bucket['overdue'] += int(late)
        if offset <= total < offset + limit:
            page[row['id']] = dict(date=key, local_deadline=local.isoformat(), overdue=late,
                                   archived_by=row['archived_by'], archived=row['archived_by'] is not None or
                                   (row['root_status'] != 'done' and row['root_deadline'] <= at))
        total += 1

    if page:
        people = teams.members_by_task(db, list(page))
        tags = discover.tags_by_task(db, list(page))
        colors = paints(db, viewer, hue) if hue else None
        for row in db.execute(f"""SELECT t.id,t.title,t.brief,t.kind,t.parent_id,t.status,t.deadline,t.place,
                t.importance,t.urgency,t.owner_id,u.name owner_name,r.project,r.private,
                CASE WHEN t.parent_id IS NOT NULL THEN r.title END big_title
            FROM tasks t JOIN tasks r ON r.id=COALESCE(t.parent_id,t.id) JOIN users u ON u.id=t.owner_id
            WHERE t.id IN ({','.join('?' * len(page))})""", list(page)):
            tid = row['id']
            page[tid].update(row, members=people[tid], tags=tags[tid], private=bool(row['private']))
            if colors:   # 颜色只给网页，命令行的结果不变
                page[tid]['hue'] = colors.get(row['project'], HUES[-1])
    return dict(view=view, date=day, today=today, tz=str(tz), start=start.isoformat(), end=end.isoformat(),
                days=list(days.values()), items=list(page.values()), total=total, limit=limit, offset=offset,
                next_offset=offset + len(page) if offset + len(page) < total else None)


def paints(db, viewer, hue):
    """这个人看得到的项目各用什么颜色：日历的每一页都一样，换筛选、翻月也不变。

    先用项目自己的颜色，撞了就换一种没用过的；事多的项目先挑。
    """
    found = {}
    for row in db.execute(f"""SELECT r.project FROM tasks t JOIN tasks r ON r.id=COALESCE(t.parent_id,t.id)
            WHERE t.deleted_at IS NULL AND r.deleted_at IS NULL AND {private.see(db, viewer)} GROUP BY r.project ORDER BY COUNT(*) DESC,MIN(r.id)"""):
        name = row['project']
        own, free = hue(name), [color for color in HUES if color not in found.values()]
        found[name] = own if own in free else free[0] if free else HUES[len(found) % len(HUES)]
    return found


def flow(db, viewer, args, filters, *, default_tz, at, hue):
    """月视图：从 date 那天往后，大任务和独立任务各一条，分工跟着大任务走。

    自己或任一分工符合筛选就列出整件大任务，match 标出分工自己符不符合。
    date 早于今天时回看那个月：当时开着的都列，做完的、过期的也在内。
    给了 who 就只看这个人在做的：大任务和分工各算一件。
    """
    clauses, values, limit, _ = filters
    tz, today = where(args, default_tz, at)
    day = args.get('date', today)
    first, after, _ = period('month', day)
    month_end = (after - timedelta(days=1)).isoformat()
    only_mine(args, viewer, clauses, values)
    who = args.get('who')
    if who and not (who.isascii() and who.isdigit() and len(who) < 10):
        raise InvalidAction('who 请填写成员编号。')

    def local(text):
        return datetime.fromisoformat(text).astimezone(tz)

    db.execute('BEGIN')
    if who and not db.execute('SELECT 1 FROM users WHERE id=?', (who,)).fetchone():
        raise InvalidAction('没有这位成员。')
    own = {row[0] for row in db.execute('SELECT task_id FROM task_members WHERE user_id=?', (who,))} if who else ()
    colors, roots, shares = paints(db, viewer, hue), [], {}
    for row in db.execute(f"""SELECT t.id,t.parent_id,t.title,t.brief,t.kind,t.status,t.importance,t.urgency,t.deadline,
                t.created_at,r.project,r.private,({' AND '.join(clauses)}) hit,
                CASE WHEN t.status='done' THEN
                    (SELECT MAX(e.created_at) FROM events e WHERE e.task_id=t.id AND e.kind='accept') END finished
            FROM tasks t JOIN tasks r ON r.id=COALESCE(t.parent_id,t.id)
            WHERE t.deleted_at IS NULL AND {NEEDED} AND {private.see(db, viewer)} ORDER BY t.deadline,t.id""", values):
        if row['id'] in own if who else row['parent_id'] is None:
            roots.append(row)
        if row['parent_id'] is not None:
            shares.setdefault(row['parent_id'], []).append(dict(
                id=row['id'], title=row['title'], brief=row['brief'], status=row['status'], date=local(row['deadline']).date().isoformat(),
                overdue=archive.is_expired(row, at), match=bool(row['hit'])))

    tasks, late, done = [], [], []
    for row in roots:
        mine = shares.get(row['id'], [])
        if not row['hit'] and (who or not any(share['match'] for share in mine)):
            continue
        start, end = local(row['created_at']).date().isoformat(), local(row['deadline']).date().isoformat()
        expired = archive.is_expired(row, at)
        brief = dict(id=row['id'], title=row['title'], brief=row['brief'], kind=row['kind'], status=row['status'], project=row['project'],
                     private=bool(row['private']), hue=colors[row['project']])
        if end >= day and (start <= month_end if day < today else row['status'] != 'done' and not expired):
            tasks.append(dict(brief, importance=row['importance'], urgency=row['urgency'], start=start, end=end,
                              local_deadline=local(row['deadline']).isoformat(), overdue=expired, shares=mine))
        if expired and day == today:
            late.append(dict(brief, end=end, overdue=True))
        if row['finished']:
            finished = local(row['finished']).date().isoformat()
            if first.isoformat() <= finished <= month_end:
                done.append((row['finished'], dict(brief, done=finished)))
    late.reverse()
    done = [item for _, item in sorted(done, key=lambda pair: pair[0], reverse=True)]
    page = dict(tasks=tasks[:limit], late=late[:PILE], done=done[:PILE])
    people = teams.members_by_task(db, list({task['id'] for listed in page.values() for task in listed}))
    for listed in page.values():
        for task in listed:
            task['members'] = [dict(id=person['id'], name=person['name']) for person in people[task['id']]]
    return dict(page, today=today, date=day, tz=str(tz), tasks_total=len(tasks), late_total=len(late), done_total=len(done))


def crew(db, viewer, args, filters, *, default_tz, at, hue):
    """看人：每个人手上开着的任务、这个月做完几件、最近每天推进了几次。待认领和只剩离队成员的未结任务单列。

    任务按筛选来，进展只跟着项目筛选。看不到的私密任务连件数和进展都不算。
    """
    clauses, values, *_ = filters
    tz, today = where(args, default_tz, at)
    only_mine(args, viewer, clauses, values)

    def local(text):
        return datetime.fromisoformat(text).astimezone(tz).date().isoformat()

    db.execute('BEGIN')
    seen, colors, tasks, done = private.see(db, viewer), paints(db, viewer, hue), {}, []
    for row in db.execute(f"""SELECT t.id,t.title,t.brief,t.kind,t.status,t.deadline,r.project,r.private,
                CASE WHEN t.status='done' THEN (SELECT MAX(e.created_at) FROM events e WHERE e.task_id=t.id AND e.kind='accept') END finished,
                (SELECT COUNT(*) FROM tasks c WHERE c.parent_id=t.id AND c.deleted_at IS NULL) shares
            FROM tasks t JOIN tasks r ON r.id=COALESCE(t.parent_id,t.id)
            WHERE {' AND '.join([*clauses, NEEDED, seen])} ORDER BY t.deadline,t.id""", values):
        if row['status'] != 'done':
            tasks[row['id']] = dict(id=row['id'], title=row['title'], brief=row['brief'], kind=row['kind'], status=row['status'], project=row['project'],
                                    private=bool(row['private']), hue=colors[row['project']], end=local(row['deadline']),
                                    overdue=archive.is_expired(row, at), shares=row['shares'])
        elif row['finished'] and local(row['finished'])[:7] == today[:7]:
            done.append(row['id'])

    everyone = {person['id']: dict(id=person['id'], name=person['name'], tasks=[], days=[], done=0) for person in roster(db)}
    held, former, finished = set(), set(), set(done)
    for row in db.execute('SELECT task_id,user_id FROM task_members ORDER BY task_id'):
        tid, uid = row['task_id'], row['user_id']
        if tid in tasks:
            if uid in everyone:
                held.add(tid)
                everyone[uid]['tasks'].append(tasks[tid])
            else:
                former.add(tid)
        elif tid in finished and uid in everyone:
            everyone[uid]['done'] += 1

    since = (date.fromisoformat(today) - timedelta(days=TRAIL)).isoformat()
    moves, project = {}, args.get('project')
    for row in db.execute(f"""SELECT p.user_id,d.created_at,r.project FROM deliveries d JOIN delivery_people p ON p.delivery_id=d.id
            JOIN tasks t ON t.id=d.task_id JOIN tasks r ON r.id=COALESCE(t.parent_id,t.id)
            WHERE d.created_at>=? AND {seen}{' AND r.project=?' if project else ''}""",
                          ((date.fromisoformat(since) - timedelta(days=1)).isoformat(), *([project] if project else []))):
        day = local(row['created_at'])
        if since <= day <= today and row['user_id'] in everyone:
            count = moves.setdefault(row['user_id'], {}).setdefault(day, {})
            count[row['project']] = count.get(row['project'], 0) + 1
    for uid, days in moves.items():
        for day, count in sorted(days.items()):
            most = max(count, key=lambda name: (count[name], name or ''))
            everyone[uid]['days'].append(dict(date=day, n=sum(count.values()), project=most, hue=colors.get(most, HUES[-1])))
    for person in everyone.values():
        person['tasks'].sort(key=lambda task: (task['end'], task['id']))
    order = sorted(everyone.values(), key=lambda person: (person['id'] != viewer, -len(person['tasks']), person['name'], person['id']))
    return dict(today=today, tz=str(tz), since=since, people=[person for person in order if person['tasks']],
                rest=[person for person in order if not person['tasks']],
                spare=[task for tid, task in tasks.items() if tid not in held and (task['status'] == 'open' or tid in former)])
