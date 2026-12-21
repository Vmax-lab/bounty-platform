"""任务的日历视图。按当地截止日归组，明细分页，日计数始终覆盖整个区间。"""
from calendar import monthrange
from datetime import date, datetime, time, timedelta, timezone

from . import archive, discover, private, teams
from .service import InvalidAction, STATUSES, TEAM_TZ, now, zone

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


def calendar(db, viewer, args, filters, *, default_tz, at):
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
    rows = db.execute(f"""SELECT t.id,t.deadline,t.status,r.status root_status,r.deadline root_deadline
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
                                   archived=row['root_status'] != 'done' and row['root_deadline'] <= at)
        total += 1

    if page:
        people = teams.members_by_task(db, list(page))
        tags = discover.tags_by_task(db, list(page))
        for row in db.execute(f"""SELECT t.id,t.title,t.brief,t.kind,t.parent_id,t.status,t.deadline,t.place,
                t.importance,t.urgency,t.owner_id,u.name owner_name,r.project,r.private,
                CASE WHEN t.parent_id IS NOT NULL THEN r.title END big_title
            FROM tasks t JOIN tasks r ON r.id=COALESCE(t.parent_id,t.id) JOIN users u ON u.id=t.owner_id
            WHERE t.id IN ({','.join('?' * len(page))})""", list(page)):
            tid = row['id']
            page[tid].update(row, members=people[tid], tags=tags[tid], private=bool(row['private']))
    return dict(view=view, date=day, today=today, tz=str(tz), start=start.isoformat(), end=end.isoformat(),
                days=list(days.values()), items=list(page.values()), total=total, limit=limit, offset=offset,
                next_offset=offset + len(page) if offset + len(page) < total else None)


def flow(db, viewer, args, filters, *, default_tz, at, hue):
    """月视图：从 date 那天往后，大任务和独立任务各一条，分工跟着大任务走。

    自己或任一分工符合筛选就列出整件大任务，match 标出分工自己符不符合。
    date 早于今天时回看那个月：当时开着的都列，做完的、过期的也在内。
    """
    clauses, values, limit, _ = filters
    tz, today = where(args, default_tz, at)
    day = args.get('date', today)
    first, after, _ = period('month', day)
    month_end = (after - timedelta(days=1)).isoformat()
    only_mine(args, viewer, clauses, values)

    def local(text):
        return datetime.fromisoformat(text).astimezone(tz)

    db.execute('BEGIN')
    roots, shares = [], {}
    for row in db.execute(f"""SELECT t.id,t.parent_id,t.title,t.brief,t.kind,t.status,t.importance,t.urgency,t.deadline,
                t.created_at,r.project,r.private,({' AND '.join(clauses)}) hit,
                CASE WHEN t.parent_id IS NULL AND t.status='done' THEN
                    (SELECT MAX(e.created_at) FROM events e WHERE e.task_id=t.id AND e.kind='accept') END finished
            FROM tasks t JOIN tasks r ON r.id=COALESCE(t.parent_id,t.id)
            WHERE t.deleted_at IS NULL AND {NEEDED} AND {private.see(db, viewer)} ORDER BY t.deadline,t.id""", values):
        if row['parent_id'] is None:
            roots.append(row)
        else:
            shares.setdefault(row['parent_id'], []).append(dict(
                id=row['id'], title=row['title'], brief=row['brief'], status=row['status'], date=local(row['deadline']).date().isoformat(),
                overdue=archive.is_expired(row, at), match=bool(row['hit'])))

    tasks, late, done = [], [], []
    for row in roots:
        mine = shares.get(row['id'], [])
        if not row['hit'] and not any(share['match'] for share in mine):
            continue
        start, end = local(row['created_at']).date().isoformat(), local(row['deadline']).date().isoformat()
        expired = archive.is_expired(row, at)
        brief = dict(id=row['id'], title=row['title'], brief=row['brief'], kind=row['kind'], status=row['status'], project=row['project'],
                     private=bool(row['private']), hue=hue(row['project']))
        if end >= day and (start <= month_end if day < today else row['status'] != 'done' and not expired):
            tasks.append(dict(brief, importance=row['importance'], urgency=row['urgency'], start=start, end=end,
                              local_deadline=local(row['deadline']).isoformat(), overdue=expired, shares=mine))
        if expired and day == today:
            late.append(dict(brief, end=end))
        if row['finished']:
            finished = local(row['finished']).date().isoformat()
            if first.isoformat() <= finished <= month_end:
                done.append((row['finished'], dict(brief, done=finished)))
    late.reverse()
    done = [item for _, item in sorted(done, key=lambda pair: pair[0], reverse=True)]
    page = tasks[:limit]
    people = teams.members_by_task(db, [task['id'] for task in page])
    for task in page:
        task['members'] = [dict(id=person['id'], name=person['name']) for person in people[task['id']]]
    return dict(today=today, date=day, tz=str(tz), tasks=page, tasks_total=len(tasks), late=late[:PILE], late_total=len(late),
                done=done[:PILE], done_total=len(done))
