"""项目是根任务的项目名。分工随大任务走，不靠标题猜归属。

谁能看是整个项目的事：给项目发第一个大任务时定，之后在大任务或项目页上改，任务、分工、讨论和资料一起变（见 private.py）。"""

from . import private, teams
from .db import connect
from .service import InvalidAction, list_tags, now, pick_people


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
    rows = [dict(row) for row in db.execute(f'''SELECT t.id,t.title,t.brief,t.kind,t.parent_id,t.status,t.private AND NOT t.by_project private,
            t.project,t.place,t.owner_id,t.deadline,t.importance,t.urgency,t.created_at,t.cold,
            r.project root_project,r.title big_title,r.owner_id lead,r.status root_status,u.name owner_name,
            (r.status<>'done' AND r.deadline<=:ts) archived,
            EXISTS(SELECT 1 FROM task_members m WHERE m.task_id=t.id AND m.user_id=:me) member,
            CASE WHEN t.status IN ('open','active') THEN {teams.CAN_TAKE} ELSE 0 END available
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
        t['join'] = t['available'] and not t['member'] and not t['archived']
        t['pick'] = t['id'] in rank and t['join']
        t['priority'] = (t['archived'], t['root_status'] == 'done', rank.get(t['id'], len(rank)),
                         not t['check'], t['status'] == 'done', not t['mine'], t['deadline'], t['id'])
    projects, locked, result = group(sorted(rows, key=lambda t: t['priority'])), {row[0] for row in db.execute('SELECT name FROM projects WHERE private=1')}, []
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
        project.update(private=project['name'] in locked, teams=sum(t['kind'] == 'team' for t in current), pieces=sum(bool(t['parent_id']) for t in current),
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


# ---------------- 整个项目谁能看 ----------------
FOLLOWING = '(private=0 OR by_project=1)'      # 自己另外选过人的任务，不跟项目


def _roots(db, name):
    return db.execute(f'SELECT id,owner_id,kind,title FROM tasks WHERE parent_id IS NULL AND project=? COLLATE NOCASE AND {FOLLOWING} ORDER BY id', (name,)).fetchall()


def _doers(db, name):
    """发布和在做这个项目的人：他们一直看得到。"""
    return {row[0] for row in db.execute(f'''SELECT t.owner_id FROM tasks t JOIN tasks r ON r.id=COALESCE(t.parent_id,t.id)
            WHERE r.project=:name COLLATE NOCASE AND (r.private=0 OR r.by_project=1)
        UNION SELECT m.user_id FROM task_members m JOIN tasks t ON t.id=m.task_id JOIN tasks r ON r.id=COALESCE(t.parent_id,t.id)
            WHERE r.project=:name COLLATE NOCASE AND (r.private=0 OR r.by_project=1)''', dict(name=name))}


def _heads(db):
    return {row[0] for row in db.execute('SELECT user_id FROM leads')}


def runs(db, user_id, name):
    """能不能定这个项目谁能看：主负责人，和最早给它发大任务的人；还什么都没有的，谁先用谁定。"""
    if user_id in _heads(db):
        return True
    roots = db.execute("SELECT owner_id FROM tasks WHERE parent_id IS NULL AND project=? COLLATE NOCASE ORDER BY kind<>'team',id", (name,)).fetchall()
    return roots[0][0] == user_id if roots else not db.execute('SELECT 1 FROM docs WHERE project=? COLLATE NOCASE', (name,)).fetchone()


def _fill(db, name, inside):
    """照这份名单，把项目里的任务和资料都填上。"""
    db.execute('DELETE FROM project_people WHERE project=?', (name,))
    db.executemany('INSERT INTO project_people (project,user_id) VALUES (?,?)', [(name, uid) for uid in sorted(inside)])
    roots = _roots(db, name)
    for root in roots:
        private.follow(db, root['id'], inside)
    docs = [row[0] for row in db.execute('SELECT id FROM docs WHERE task_id IS NULL AND project=? COLLATE NOCASE AND (closed=0 OR by_project=1)', (name,))]
    for doc_id in docs:
        private.follow_doc(db, doc_id, inside)
    return roots, len(docs)


def level(db, user_id, name, shut, viewers=()):
    """定整个项目谁能看：任务、分工、讨论、资料一起变。返回变了几个任务、几篇资料；和现在一样就都是 0。"""
    name, before = private.enter(db, user_id, name)
    if not runs(db, user_id, name):
        raise InvalidAction('只有主负责人和最早给这个项目发大任务的人，能改整个项目谁能看。')
    chosen = {person['id'] for person in pick_people(db, viewers)}
    if chosen and not shut:
        raise InvalidAction('公开的项目大家都看得到，不用再选人。')
    inside = {user_id} | chosen | _heads(db) | _doers(db, name) if shut else None
    loose = shut and db.execute('''SELECT 1 FROM tasks WHERE parent_id IS NULL AND private=0 AND project=:name COLLATE NOCASE
        UNION ALL SELECT 1 FROM docs WHERE task_id IS NULL AND closed=0 AND project=:name COLLATE NOCASE''', dict(name=name)).fetchone()   # 退回旧版那阵子新写的，还没收进来
    if inside == before and not loose:
        return dict(tasks=0, docs=0)
    db.execute('INSERT INTO projects (name,private) VALUES (?,?) ON CONFLICT(name) DO UPDATE SET private=excluded.private', (name, int(shut)))
    if shut:
        for table in ('tasks', 'docs'):   # 大小写写得不一样的，也是这个项目
            db.execute(f'UPDATE {table} SET project=? WHERE project=? COLLATE NOCASE', (name, name))
        roots, docs = _fill(db, name, inside)
        from . import attach
        attach.check_secret(db)
        names = '、'.join(row['name'] for row in db.execute(f"SELECT name FROM users WHERE id IN ({','.join(map(str, inside))}) ORDER BY name"))
        said = f'整个「{name}」项目只给这些人看：{names}。'
    else:
        roots = db.execute('SELECT id,kind FROM tasks WHERE parent_id IS NULL AND by_project=1 AND project=? COLLATE NOCASE', (name,)).fetchall()
        for root in roots:
            private.choose(db, root['id'], False)
            list_tags(db, user_id, [row[0] for row in db.execute(   # 公开以后，它用的标签也进团队的标签表
                'SELECT DISTINCT tag FROM task_tags WHERE task_id IN (SELECT id FROM tasks WHERE id=? OR parent_id=?)', (root['id'], root['id']))])
        db.execute('DELETE FROM doc_people WHERE doc_id IN (SELECT id FROM docs WHERE by_project=1 AND project=? COLLATE NOCASE)', (name,))
        docs = db.execute('UPDATE docs SET closed=0,by_project=0 WHERE by_project=1 AND project=? COLLATE NOCASE', (name,)).rowcount
        db.execute('DELETE FROM project_people WHERE project=?', (name,))
        said = f'整个「{name}」项目改成所有人都能看。'
    for root in roots:
        if root['kind'] == 'team':
            db.execute('INSERT INTO events (task_id,user_id,kind,body,created_at) VALUES (?,?,?,?,?)', (root['id'], user_id, 'edit', said, now()))
    return dict(tasks=len(roots), docs=docs)


def set_level(path, user_id, name, shut, viewers=()):
    with connect(path, write=True) as db:
        name = (name or '').strip()
        if not name or len(name) > 30:
            raise InvalidAction('写上是哪个项目。')
        if not shut and not _about(db, user_id, name):
            raise InvalidAction('没有这个项目，或者没有开放给你。')
        return level(db, user_id, name, shut, viewers)


def lead_with(db, user_id, task_id, viewers, whole=False):
    """一个大任务刚选成私密：项目里没有别的任务和别人的资料，或者写明了整个项目，项目就跟着它。"""
    name = db.execute('SELECT project FROM tasks WHERE id=?', (task_id,)).fetchone()[0]
    alone = not db.execute('''SELECT 1 FROM tasks WHERE parent_id IS NULL AND id<>:id AND purged=0 AND project=:name COLLATE NOCASE
        UNION SELECT 1 FROM docs WHERE user_id<>:me AND project=:name COLLATE NOCASE''', dict(id=task_id, name=name, me=user_id)).fetchone()
    if private.folk(db, name) is None and (whole or alone and runs(db, user_id, name)):
        db.execute('UPDATE tasks SET private=0,by_project=0 WHERE id=? OR parent_id=?', (task_id, task_id))   # 和项目里别的一起填
        level(db, user_id, name, True, viewers)


def refresh(db):
    """主负责人换了：新来的也要看得到每个私密项目。"""
    for row in db.execute('SELECT name FROM projects WHERE private=1').fetchall():
        inside = private.folk(db, row['name'])
        if _heads(db) - inside:
            _fill(db, row['name'], inside | _heads(db))


def _about(db, viewer, name):
    from . import library
    if not name:
        return ''
    here = db.execute(f'''SELECT project FROM tasks t WHERE parent_id IS NULL AND deleted_at IS NULL AND project=:name COLLATE NOCASE AND {private.see(db, viewer)}
        UNION ALL SELECT COALESCE(r.project,d.project,'') {library._source(db, viewer)} AND COALESCE(r.project,d.project,'')=:name COLLATE NOCASE LIMIT 1''', dict(name=name)).fetchone()
    return here[0] if here else db.execute('SELECT name FROM projects WHERE name=?', (name,)).fetchone()[0] if viewer in (private.folk(db, name) or ()) else ''


def about(db, viewer, name):
    """一个项目：谁能看、有谁、能不能改；看不到就是 None。"""
    name = _about(db, viewer, (name or '').strip())
    if not name:
        return None
    inside = private.folk(db, name)
    fixed = _heads(db) | _doers(db, name)
    people = [dict(id=row['id'], name=row['name'], fixed=row['id'] in fixed) for row in db.execute('SELECT id,name FROM users ORDER BY name')
              if inside is not None and row['id'] in inside]
    return dict(name=name, private=inside is not None, people=people, can_change=runs(db, viewer, name))


def reach(db, name, besides=0):
    """改这个项目谁能看，会跟着变的：几个任务、几篇资料。"""
    return dict(tasks=sum(row['id'] != besides for row in _roots(db, name)), fixed=sorted(_heads(db) | _doers(db, name)), docs=db.execute(
        'SELECT COUNT(*) FROM docs WHERE task_id IS NULL AND project=? COLLATE NOCASE AND (closed=0 OR by_project=1)', (name,)).fetchone()[0])


def bare(here):
    """只有资料、还没有任务的项目，页面照样打得开。"""
    return dict(here, branches=[], units=[], members=[], teams=0, pieces=0, singles=0, done=0, percent=0, waiting=0, late=0, archived=0, available=0)


def shut(db, viewer):
    """TA 在里面的私密项目。"""
    return [row[0] for row in db.execute('SELECT p.name FROM projects p JOIN project_people m ON m.project=p.name WHERE p.private=1 AND m.user_id=? ORDER BY p.name', (viewer,))]


def names(db, viewer):
    """TA 看得到的项目和里面有多少东西。"""
    from . import library
    found = {}
    for row in db.execute(f'''SELECT project,SUM(status<>'done') FROM tasks t WHERE parent_id IS NULL AND deleted_at IS NULL AND {private.see(db, viewer)} GROUP BY project'''):
        if row[0]:
            found[row[0]] = dict(tasks=row[1], docs=0)
    for row in library.outline(db, viewer):
        if row['shelf']:
            found.setdefault(row['shelf'], dict(tasks=0, docs=0))['docs'] += 1
    shut = {row[0].casefold() for row in db.execute('SELECT name FROM projects WHERE private=1')}
    return [dict(name=name, private=name.casefold() in shut, **found[name]) for name in sorted(found)]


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
