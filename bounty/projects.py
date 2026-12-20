"""项目是根任务的项目名。分工随大任务走，不靠标题猜归属。"""

from . import private, teams
from .service import now


def by_project(rows):
    """项目未填时也保留原本的顺序。"""
    buckets = {}
    for t in rows:
        buckets.setdefault(t['project'] or '', []).append(t)
    return buckets.items()


def group(rows):
    """保留查询的先后顺序。即使搜索只命中一份分工，也保留它的大任务标题。"""
    by_name = {}
    for row in rows:
        name = row['root_project'] if row['parent_id'] else row['project']
        project = by_name.setdefault(name or '', {})
        parent = row['id'] if row['kind'] == 'team' else row['parent_id']
        branch = project.setdefault(parent, dict(id=parent, root=None, tasks=[], title='独立任务'))
        if row['kind'] == 'team':
            branch.update(root=row, title=row['title'])
        else:
            if parent:
                branch['title'] = row['big_title']
            branch['tasks'].append(row)
    return [dict(name=name, branches=list(branches.values())) for name, branches in by_name.items()]


def _matches(t, mode):
    if mode == 'archive':
        return t['archived']
    if t['archived']:
        return False
    if mode == 'mine':
        return t['mine'] or t['check']
    if mode == 'open':
        return t['status'] == 'open' and t['join']
    if mode in ('review', 'done'):
        return t['status'] == mode
    return True


def _state(branch):
    root = branch['root']
    if root:
        if root['archived']:
            return '已归档'
        if root['status'] == 'done':
            return '已完成'
        if root['status'] == 'review':
            return '等你验收' if root['check'] else '等验收'
        if not branch['total']:
            return root['owner_name'] + ' 发布'
    parts = []
    if branch['review']:
        parts.append(f"{branch['review']} 份等验收")
    if branch['open']:
        parts.append(f"{branch['open']} 份缺人")
    return ' · '.join(parts) or ('全部做完了' if branch['done'] == branch['total'] else '进行中')


def board(db, viewer, name=None, *, picks=(), filtered=False, mode='all'):
    """首页按项目读正在推进的任务。项目页另含已完成、归档，筛选不改变总进度。"""
    params = dict(me=viewer, ts=now(), name=name)
    scope = "COALESCE(r.project,'')=:name" if name is not None else "(r.status='done' OR r.deadline>:ts)"
    rows = [dict(row) for row in db.execute(f'''SELECT t.id,t.title,t.brief,t.kind,t.parent_id,t.status,t.private,
            t.project,t.place,t.owner_id,t.deadline,t.importance,t.urgency,t.created_at,t.cold,
            r.project root_project,r.title big_title,r.owner_id lead,r.status root_status,u.name owner_name,
            (r.status<>'done' AND r.deadline<=:ts) archived,
            EXISTS(SELECT 1 FROM task_members m WHERE m.task_id=t.id AND m.user_id=:me) member,
            CASE WHEN t.status IN ('open','active') THEN {teams.can_take(viewer)} ELSE 0 END available
        FROM tasks t JOIN tasks r ON r.id=COALESCE(t.parent_id,t.id) JOIN users u ON u.id=t.owner_id
        WHERE t.deleted_at IS NULL AND r.deleted_at IS NULL AND {scope} AND {private.see(db, viewer)}
        ORDER BY t.deadline,t.id''', params)]
    people = teams.members_by_task(db, [t['id'] for t in rows])
    rank = {task['id']: i for i, task in enumerate(picks)}
    for t in rows:
        t['crew'] = people[t['id']]
        t['mine'] = t['member'] or t['owner_id'] == viewer
        t['check'] = t['status'] == 'review' and viewer in (t['owner_id'], t['lead'])
        t['retired'] = bool(t['parent_id']) and t['root_status'] == 'done' and t['status'] == 'open'
        t['late'] = t['deadline'] <= params['ts'] and t['status'] != 'done' and not t['retired']
        t['overdue'] = t['late']
        t['join'] = t['available'] and not t['member'] and not t['archived']
        t['pick'] = t['id'] in rank and t['join']
        t['priority'] = (t['archived'], t['root_status'] == 'done', rank.get(t['id'], len(rank)),
                         not t['check'], t['status'] == 'done', not t['mine'], t['deadline'], t['id'])
    projects = group(sorted(rows, key=lambda t: t['priority']))
    result = []
    for project in projects:
        branches = project['branches']
        roots = [b['root'] for b in branches if b['root']]
        all_tasks = roots + [t for b in branches for t in b['tasks']]
        current = [t for t in all_tasks if not t['archived'] and not t['retired']]
        # 已拆的大任务本身不重复计进度。整组结项时未接的分工不再算缺口。
        split = {t['parent_id'] for t in current if t['parent_id']}
        units = [t for t in current if t['id'] not in split]
        done = sum(t['status'] == 'done' for t in units)
        crew = {m['id']: m for t in current for m in t['crew']}
        project.update(teams=sum(t['kind'] == 'team' for t in current), pieces=sum(bool(t['parent_id']) for t in current),
                       singles=sum(not t['parent_id'] and t['kind'] == 'solo' for t in current),
                       units=units, members=list(crew.values()), done=done,
                       percent=(100 * done // len(units)) if units else 0,
                       waiting=sum(t['status'] == 'review' for t in current),
                       late=sum(bool(t['late']) for t in current), archived=sum(t['archived'] for t in all_tasks),
                       available=sum(t['status'] == 'open' and t['available'] for t in units))
        shown = []
        for branch in branches:
            root, tasks = branch['root'], branch['tasks']
            active = [t for t in tasks if not t['retired']]
            if name is None and root and root['status'] == 'done':
                continue
            branch.update(total=len(active), done=sum(t['status'] == 'done' for t in active),
                          open=sum(t['status'] == 'open' and t['available'] for t in active),
                          review=sum(t['status'] == 'review' for t in active))
            branch['state'] = _state(branch)
            if root:
                branch['include_root'] = not filtered and _matches(root, mode)
            matches = [t for t in tasks if t['pick']] if filtered else [t for t in tasks if _matches(t, mode)]
            if name is None and not filtered:
                matches = [t for t in matches if t['root_status'] != 'done']
            branch['tasks'] = matches
            if not branch['tasks'] and not branch.get('include_root'):
                continue
            branch['expanded'] = bool(root and root['check']) or any(
                t['check'] or (t['member'] and t['status'] in ('active', 'review')) for t in matches)
            branch['remaining'], branch['finished'] = [], []
            for task in matches:
                fold = mode != 'done' and (task['status'] == 'done' or task['retired'])
                branch['finished' if fold else 'remaining'].append(task)
            shown.append(branch)
        if shown or name is not None:
            project['branches'] = shown
            result.append(project)
    return result


def siblings(db, parent, viewer, current):
    return db.execute(f'''SELECT t.id,t.title,t.brief,t.kind,t.status FROM tasks t
        WHERE t.parent_id=? AND t.id<>? AND t.deleted_at IS NULL AND {private.see(db, viewer)}
        ORDER BY t.status='done',t.deadline,t.id''', (parent, current)).fetchall()


def search_page(tasks, page, size):
    """按大任务排列搜索结果，保留首次命中的顺序。"""
    roots = {}
    for task in tasks:
        roots.setdefault(task['parent_id'] or task['id'], []).append(task)
    # 先把同一大任务的结果排在一起，再按原有条数分页。跨页仍带项目和大任务标题。
    ordered = [t for family in roots.values() for t in family]
    pages = max(1, (len(ordered) + size - 1) // size)
    page = min(max(1, page), pages)
    return group(ordered[(page - 1) * size:page * size]), page, pages


def personal(groups, hand, mode, closing=()):
    verbs = {t['id']: t for t in hand}
    rows = [dict(t, bucket=key, verb=verbs.get(t['id'], {}).get('verb'), why=verbs.get(t['id'], {}).get('why', '')) for key, tasks in groups.items() for t in tasks]
    if mode == 'today':
        rows = [t for t in rows if t['verb'] == 'today']
    elif mode == 'check':
        rows = [t for t in rows if t['verb'] == 'check']
    elif mode == 'wrap':
        rows = [t for t in rows if t['id'] in closing]
    elif mode in groups:
        rows = [t for t in rows if t['bucket'] == mode]
    result = group(rows)
    for project in result:
        for b in project['branches']:
            b['expanded'] = bool(b['root'] and b['root']['bucket'] == 'yours') or any(
                t['bucket'] == 'yours' for t in b['tasks'])
    return result
