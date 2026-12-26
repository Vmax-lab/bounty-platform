"""项目是根任务的项目名。分工随大任务走，不靠标题猜归属。

谁能看是整个项目的事：给项目发第一个大任务时定，之后在大任务或项目页上改，任务、分工、讨论和资料一起变（见 private.py）。"""

from . import library, private, teams
from .db import connect, roster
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
            r.project root_project,r.title big_title,r.owner_id lead,r.status root_status,u.name owner_name,r.archived_by,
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
    projects, locked, result = group(sorted(rows, key=lambda t: t['priority'])), set(shut(db, viewer)), []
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
            # 手动归档只影响展示。项目人数、进度和待验收数仍按上面的全部任务计算。
            if root and root['archived_by'] is not None:
                continue
            tasks = [t for t in tasks if t['archived_by'] is None]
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
    return db.execute(f'SELECT id,owner_id,kind,title,deleted_at FROM tasks WHERE parent_id IS NULL AND project=? COLLATE NOCASE AND {FOLLOWING} ORDER BY id', (name,)).fetchall()


def _docs(db, name):
    return db.execute('SELECT id,shelved_at FROM docs WHERE task_id IS NULL AND daily_item_id IS NULL AND project=? COLLATE NOCASE AND (closed=0 OR by_project=1)', (name,)).fetchall()


def _count(roots, docs):
    """说给人听的数目，回收站里的和收起来的不算。"""
    return dict(tasks=sum(not row['deleted_at'] for row in roots), docs=sum(not row['shelved_at'] for row in docs))


def _doers(db, name):
    """发布和在做这个项目的人，和最早给它发大任务的人：他们一直看得到。"""
    return {row[0] for row in db.execute('''SELECT t.owner_id FROM tasks t JOIN tasks r ON r.id=COALESCE(t.parent_id,t.id)
            WHERE r.project=:name COLLATE NOCASE AND (r.private=0 OR r.by_project=1)
        UNION SELECT m.user_id FROM task_members m JOIN tasks t ON t.id=m.task_id JOIN tasks r ON r.id=COALESCE(t.parent_id,t.id)
            WHERE r.project=:name COLLATE NOCASE AND (r.private=0 OR r.by_project=1)
        UNION SELECT owner_id FROM projects WHERE name=:name AND owner_id IS NOT NULL''', dict(name=name))}


def _heads(db):
    return {row[0] for row in db.execute('SELECT user_id FROM leads')}


def _others(db, user_id, name):
    """项目里有没有别人的任务或资料。"""
    return db.execute('''SELECT 1 FROM tasks WHERE parent_id IS NULL AND purged=0 AND owner_id<>:me AND project=:name COLLATE NOCASE
        UNION ALL SELECT 1 FROM docs WHERE daily_item_id IS NULL AND user_id<>:me AND project=:name COLLATE NOCASE LIMIT 1''', dict(me=user_id, name=name)).fetchone()


def _system(name):
    return (name or '').strip() == library.DAILY_SHELF


def claim(db, user_id, name):
    """给一个新项目发第一个大任务的人，以后能改它谁能看。记下来，不按任务编号猜：旧任务挪进来，编号可能更早。"""
    if _system(name):
        raise InvalidAction('论文解读是系统书架，请换一个项目名。')
    if not _others(db, user_id, name):
        db.execute('INSERT INTO projects (name,owner_id) VALUES (?,?) ON CONFLICT(name) DO UPDATE SET owner_id=excluded.owner_id WHERE private=0', (name, user_id))


def runs(db, user_id, name):
    """能不能改这个项目谁能看。"""
    if _system(name):
        return False
    row = db.execute('SELECT owner_id FROM projects WHERE name=?', (name,)).fetchone()
    return user_id in _heads(db) or (row['owner_id'] == user_id if row and row['owner_id'] else not _others(db, user_id, name))


def _called(db, name):
    """项目原来的写法，大小写照它。"""
    row = db.execute('''SELECT name FROM projects WHERE name=:name UNION ALL SELECT project FROM tasks WHERE parent_id IS NULL AND project=:name COLLATE NOCASE
        UNION ALL SELECT project FROM docs WHERE project=:name COLLATE NOCASE LIMIT 1''', dict(name=name)).fetchone()
    return row[0] if row else name


def _fill(db, name, chosen):
    """项目里的人：选中的、在做的和主负责人。照这份名单把任务和资料都填上。"""
    sure = set(chosen) | _doers(db, name)
    inside = sure | _heads(db)
    db.execute('DELETE FROM project_people WHERE project=?', (name,))
    db.executemany('INSERT INTO project_people (project,user_id,by_lead) VALUES (?,?,?)', [(name, uid, int(uid not in sure)) for uid in sorted(inside)])
    roots, docs = _roots(db, name), _docs(db, name)
    for root in roots:
        private.follow(db, root['id'], inside)
    for doc in docs:
        private.follow_doc(db, doc['id'], inside)
    _refold(db, docs)
    return roots, docs


def _refold(db, docs):
    """换了谁能看：图书管理员整理出来的几篇，文件夹的名字也再核一遍。"""
    from . import tidy
    for (doc_id,) in db.execute(f"SELECT DISTINCT source_id FROM doc_sources WHERE source_id IN ({','.join(str(row['id']) for row in docs) or 0})").fetchall():
        tidy.refold(db, doc_id)


def _chosen(db, name):
    return {row[0] for row in db.execute('SELECT user_id FROM project_people WHERE project=? AND by_lead=0', (name,))}


def level(db, user_id, name, shut, viewers=None, was=None):
    """定整个项目谁能看：任务、分工、讨论、资料一起变。viewers 是另外选的人，没说就照现在的；was 是打开页面时的样子，中间有人改过就停下。
    返回跟着变的有几个任务、几篇资料，新加了谁、去掉了谁，和写过里面的资料、现在看不到了的是谁。"""
    if _system(name):
        raise InvalidAction('论文解读是系统书架，始终对全员开放。')
    before = private.enter(db, user_id, name)[1]
    name = _called(db, name)
    if was is not None and was != _spell(before):
        raise InvalidAction('刚刚有人改过这个项目谁能看。看一下现在的，再改一次。')
    if not runs(db, user_id, name):
        raise InvalidAction(f"只有{'、'.join(private.keepers(db, name))}能改整个项目谁能看，找 TA 们改。")
    chosen = _chosen(db, name) if viewers is None else {person['id'] for person in pick_people(db, viewers)}
    if chosen and not shut and viewers:
        raise InvalidAction('公开的项目大家都看得到，不用再选人。')
    heads = _heads(db)
    inside = ({user_id} | chosen | heads | _doers(db, name)) if shut else None
    loose = shut and db.execute('''SELECT 1 FROM tasks WHERE parent_id IS NULL AND private=0 AND project=:name COLLATE NOCASE
        UNION ALL SELECT 1 FROM docs WHERE task_id IS NULL AND daily_item_id IS NULL AND closed=0 AND project=:name COLLATE NOCASE''', dict(name=name)).fetchone()   # 退回旧版那阵子新写的，还没收进来
    same = inside == before and not loose
    db.execute('INSERT INTO projects (name,private) VALUES (?,?) ON CONFLICT(name) DO UPDATE SET private=excluded.private', (name, int(shut)))
    if shut:
        for table in ('tasks', 'docs'):   # 大小写写得不一样的，也是这个项目
            db.execute(f'UPDATE {table} SET project=? WHERE project=? COLLATE NOCASE', (name, name))
        roots, docs = _fill(db, name, chosen | ({user_id} - heads))
        from . import attach
        if not same:
            attach.check_secret(db)
        names = '、'.join(row['name'] for row in db.execute(f"SELECT name FROM users WHERE id IN ({','.join(map(str, inside))}) ORDER BY name"))
        said = f'整个「{name}」项目只给这些人看：{names}。'
    else:
        roots = db.execute('SELECT id,kind,deleted_at FROM tasks WHERE parent_id IS NULL AND by_project=1 AND project=? COLLATE NOCASE', (name,)).fetchall()
        docs = db.execute('SELECT id,shelved_at FROM docs WHERE by_project=1 AND project=? COLLATE NOCASE', (name,)).fetchall()
        for root in roots:
            private.choose(db, root['id'], False)
            list_tags(db, user_id, [row[0] for row in db.execute(   # 公开以后，它用的标签也进团队的标签表
                'SELECT DISTINCT tag FROM task_tags WHERE task_id IN (SELECT id FROM tasks WHERE id=? OR parent_id=?)', (root['id'], root['id']))])
        db.execute('DELETE FROM doc_people WHERE doc_id IN (SELECT id FROM docs WHERE by_project=1 AND project=? COLLATE NOCASE)', (name,))
        db.execute('UPDATE docs SET closed=0,by_project=0 WHERE by_project=1 AND project=? COLLATE NOCASE', (name,))
        _refold(db, docs)
        db.execute('DELETE FROM project_people WHERE project=?', (name,))
        said = f'整个「{name}」项目改成所有人都能看。'
    called = lambda people: [row[0] for row in db.execute(f"SELECT name FROM users WHERE id IN ({','.join(map(str, people)) or 0}) ORDER BY name")]
    people = dict(added=called((inside or set()) - before) if before else [], removed=called(before - inside) if before and inside else [],
                  lost=called({row[0] for row in db.execute(f"SELECT user_id FROM docs WHERE id IN ({','.join(str(row['id']) for row in docs) or 0})")} - inside) if inside else [])
    if same:
        return dict(people, tasks=0, docs=0, same=True)
    for root in roots:
        if root['kind'] == 'team':
            db.execute('INSERT INTO events (task_id,user_id,kind,body,created_at) VALUES (?,?,?,?,?)', (root['id'], user_id, 'edit', said, now()))
    return dict(people, **_count(roots, docs), same=False)


def _spell(inside):
    """谁能看写成一句，好比有没有变过。"""
    return 'all' if inside is None else ','.join(map(str, sorted(inside)))


def set_level(path, user_id, name, shut, viewers=None, was=None):
    with connect(path, write=True) as db:
        name = (name or '').strip()
        if not name:
            raise InvalidAction('写上是哪个项目。')
        if not _about(db, user_id, name):   # 打错的名字不能顺手建一个出来
            raise InvalidAction(f'没有「{name}」这个项目，或者没有开放给你。')
        return level(db, user_id, name, shut, viewers, was)


def lead_with(db, user_id, task_id, viewers, whole=None):
    """一个大任务刚选成私密。whole 写明了整个项目要不要一起；没写的，项目里没有别的任务和别人的资料就一起。"""
    name = db.execute('SELECT project FROM tasks WHERE id=?', (task_id,)).fetchone()[0]
    if whole is None:
        whole = runs(db, user_id, name) and not _others(db, user_id, name) and not db.execute(
            'SELECT 1 FROM tasks WHERE parent_id IS NULL AND id<>? AND purged=0 AND project=? COLLATE NOCASE', (task_id, name)).fetchone()
    if whole and private.folk(db, name) is None:
        db.execute('UPDATE tasks SET private=0,by_project=0 WHERE id=? OR parent_id=?', (task_id, task_id))   # 和项目里别的一起填
        level(db, user_id, name, True, viewers)


def refresh(db):
    """主负责人换了：新来的看得到每个私密项目，卸任的、又没有另外选过也没在做的，就不在里面了。"""
    for row in db.execute('SELECT name FROM projects WHERE private=1').fetchall():
        chosen = _chosen(db, row['name'])
        if private.folk(db, row['name']) != chosen | _heads(db) | _doers(db, row['name']):
            _fill(db, row['name'], chosen)


def begin(db):
    """刚升级上来：每个已有的项目记下最早给它发大任务的人。"""
    db.execute('''INSERT OR IGNORE INTO projects (name,owner_id) SELECT project,owner_id FROM tasks
        WHERE kind='team' AND parent_id IS NULL AND purged=0 AND COALESCE(project,'')<>'' AND trim(project)<>? ORDER BY id''', (library.DAILY_SHELF,))


def mend(db):
    """每次启动对一遍，平常什么都不用动。旧版不认识「跟着项目」：退回去那阵子挪走的不再跟着原来的项目，换过的主负责人补进来。"""
    db.execute('''UPDATE tasks SET project=(SELECT r.project FROM tasks r WHERE r.id=tasks.parent_id)
        WHERE parent_id IS NOT NULL AND project IS NOT (SELECT r.project FROM tasks r WHERE r.id=tasks.parent_id)''')   # 分工的项目照大任务的
    for table in ('tasks', 'docs'):   # 项目已经不是私密的
        db.execute(f"UPDATE {table} SET by_project=0 WHERE by_project=1 AND COALESCE(project,'') COLLATE NOCASE NOT IN (SELECT name FROM projects WHERE private=1)")
    refresh(db)


def _about(db, viewer, name):
    from . import library
    if not name:
        return ''
    if viewer in (private.folk(db, name) or ()):
        return _called(db, name)
    here = db.execute(f'''SELECT project FROM tasks t WHERE parent_id IS NULL AND deleted_at IS NULL AND project=:name COLLATE NOCASE AND {private.see(db, viewer)}
        UNION ALL SELECT COALESCE(r.project,d.project,'') {library._source(db, viewer)} AND COALESCE(r.project,d.project,'')=:name COLLATE NOCASE LIMIT 1''', dict(name=name)).fetchone()
    return here[0] if here else ''


def about(db, viewer, name):
    """一个项目：谁能看、有谁、能不能改；看不到的是 None。member 是在不在里面：只被单独选进了其中一个任务的人不在，也不告诉 TA 里面有谁。"""
    name = _about(db, viewer, (name or '').strip())
    inside = private.folk(db, name)
    if not name:
        return None
    if inside is not None and viewer not in inside:
        return dict(name=name, private=True, member=False, people=[], can_change=False, keepers=[])
    fixed = _heads(db) | _doers(db, name)
    people = [dict(id=row['id'], name=row['name'], fixed=row['id'] in fixed) for row in roster(db)
              if inside is not None and row['id'] in inside]
    return dict(name=name, private=inside is not None, member=True, people=people, can_change=runs(db, viewer, name), keepers=private.keepers(db, name), was=_spell(inside))


def reach(db, name, besides=0):
    """改这个项目谁能看时页面要的：跟着变的有几个任务、几篇资料；谁一直在里面；谁写过里面的资料。"""
    docs = _docs(db, name)
    return dict(_count([row for row in _roots(db, name) if row['id'] != besides], docs), fixed=sorted(_heads(db) | _doers(db, name)),
                writers=sorted({row[0] for row in db.execute(f"SELECT user_id FROM docs WHERE id IN ({','.join(str(row['id']) for row in docs) or 0})")}))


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
        if row['shelf'] and not row['daily_item_id']:
            found.setdefault(row['shelf'], dict(tasks=0, docs=0))['docs'] += 1
    closed = set(shut(db, viewer))
    return [dict(name=name, private=name in closed, **found[name]) for name in sorted(found)]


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
