"""任务的日历视图。按当地截止日归组，明细分页，日计数始终覆盖整个区间。"""
from calendar import monthrange
from datetime import date, datetime, time, timedelta, timezone

from . import archive, discover, private, teams
from .service import InvalidAction, STATUSES, TEAM_TZ, now, zone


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


def calendar(db, viewer, args, filters, *, default_tz, at):
    clauses, values, limit, offset = filters
    tz = default_tz
    if 'tz' in args:
        tz = zone(args['tz'])
        if tz is TEAM_TZ:
            raise InvalidAction('tz 请填写时区名，如 Asia/Shanghai。')
    today = datetime.fromisoformat(at).astimezone(tz).date().isoformat()
    view, day = args.get('view', 'week'), args.get('date', today)
    start, end, bounds = period(view, day)
    days = {}
    for n in range((end - start).days):
        key = (start + timedelta(days=n)).isoformat()
        days[key] = dict(date=key, total=0, overdue=0, **dict.fromkeys(STATUSES, 0))

    if args.get('mine') in ('1', 'true'):
        clauses.append("""(t.owner_id=? OR (t.status='review' AND r.owner_id=?) OR
            t.id IN (SELECT task_id FROM task_members WHERE user_id=?))""")
        values.extend([viewer] * 3)
    elif args.get('mine', '0') not in ('0', 'false'):
        raise InvalidAction('mine 请填写 1 或 0。')
    # 与项目页相同，随大任务归组，结项时未被接下的分工不再需要做。
    db.execute('BEGIN')
    clauses.extend(['r.deleted_at IS NULL', "NOT (t.parent_id IS NOT NULL AND r.status='done' AND t.status='open')",
                    private.see(db, viewer), 't.deadline>=?', 't.deadline<?'])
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
