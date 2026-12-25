"""学期绘卷: one page per term that tells a person's term back to them. Terms follow the Chinese university calendar
(春季 Feb–Jul, 秋季 Aug–Jan) on the team clock, so the whole team shares the same boundaries."""
from collections import Counter
from datetime import datetime, timedelta, timezone

from . import private, stages
from .honors import MEDALS, award_xp
from .progress import earned_xp, level_info
from .service import TEAM_TZ, plain_title
from .titles import BY_KEY, DEFAULT_PRAISE

PALETTE = ('#2866B1', '#E54465', '#00A27A', '#F2B700', '#00AEE0', '#9C6B3F', '#5B5EA6')
SHELF_BUCKET = '日常手帳'
LOOSE_BUCKET = '未分项目'


def term_of(moment):
    local = moment.astimezone(TEAM_TZ)
    if 2 <= local.month <= 7:
        return f'{local.year}-spring'
    return f'{local.year if local.month >= 8 else local.year - 1}-autumn'


def bounds(term):
    """(start, end) of a term in UTC; None for a malformed key."""
    try:
        year, season = term.split('-')
        year = int(year)
    except ValueError:
        return None
    if season not in ('spring', 'autumn') or not 2000 <= year <= 2100:
        return None
    start = datetime(year, 2 if season == 'spring' else 8, 1, tzinfo=TEAM_TZ)
    end = datetime(year if season == 'spring' else year + 1, 8 if season == 'spring' else 2, 1, tzinfo=TEAM_TZ)
    return start.astimezone(timezone.utc), end.astimezone(timezone.utc)


def label(term):
    year, season = term.split('-')
    return f'{year} {"春季" if season == "spring" else "秋季"}学期'


def terms(db, user_id):
    """Every term from this person's first activity until now, newest first."""
    first = db.execute('''SELECT MIN(at) FROM (
        SELECT h.awarded_at at FROM honors h JOIN tasks t ON t.id=h.task_id WHERE h.user_id=?
        UNION ALL SELECT created_at FROM tasks WHERE owner_id=? AND deleted_at IS NULL
        UNION ALL SELECT m.joined_at FROM task_members m JOIN tasks t ON t.id=m.task_id WHERE m.user_id=? AND t.deleted_at IS NULL
        UNION ALL SELECT d.created_at FROM delivery_people p JOIN deliveries d ON d.id=p.delivery_id WHERE p.user_id=?)''',
        (user_id, user_id, user_id, user_id)).fetchone()[0]
    current = term_of(datetime.now(timezone.utc))
    if not first:
        return [current]
    found, moment = [], datetime.fromisoformat(first)
    while True:
        term = term_of(moment)
        if term not in found:
            found.append(term)
        if term == current:
            break
        moment = bounds(term)[1] + timedelta(days=1)
    return found[::-1]


def days_left(term):
    return (bounds(term)[1] - datetime.now(timezone.utc)).days


def _term_months(term):
    year, season = term.split('-')
    year = int(year)
    if season == 'spring':
        return [(f'{year}-{m:02d}', f'{m}月') for m in range(2, 8)]
    return [(f'{year}-{m:02d}', f'{m}月') for m in range(8, 13)] + [(f'{year + 1}-01', '1月')]


def _project_color(name, index):
    if name == SHELF_BUCKET:
        return '#9C6B3F'
    if name == LOOSE_BUCKET:
        return '#6E7387'
    return PALETTE[index % len(PALETTE)]


def _canonical_projects(db):
    return {row['name'].casefold(): (row['name'], bool(row['private']))
            for row in db.execute('SELECT name,private FROM projects')}


def _task_meta(db, task_ids, canonical):
    """为一批任务查出归属项目、是否私密、类型、状态和父任务标题。"""
    if not task_ids:
        return {}
    marks = ','.join('?' * len(task_ids))
    meta = {}
    for row in db.execute(f'''SELECT t.id,t.title,t.brief,t.kind,t.status,t.project,t.parent_id,t.deleted_at,t.purged,t.category,
            t.owner_id,u.name owner_name,p.project parent_project,p.title parent_title,
            COALESCE(r.private,t.private,0) is_private
        FROM tasks t JOIN users u ON u.id=t.owner_id
        LEFT JOIN tasks p ON p.id=t.parent_id
        LEFT JOIN tasks r ON r.id=COALESCE(t.parent_id,t.id)
        WHERE t.id IN ({marks})''', list(task_ids)):
        is_shelf = bool(row['purged'] and row['title'] == row['category'] == stages.SHELF)
        raw_proj = (row['project'] or row['parent_project'] or '').strip()
        if is_shelf:
            proj_name, proj_private = SHELF_BUCKET, False
        elif raw_proj:
            proj_name, proj_private = canonical.get(raw_proj.casefold(), (raw_proj, False))
        else:
            proj_name, proj_private = LOOSE_BUCKET, False
        meta[row['id']] = dict(
            id=row['id'],
            title=stages.SHELF if is_shelf else plain_title(dict(title=row['title'], brief=row['brief'], kind=row['kind'])),
            kind=row['kind'],
            status='' if is_shelf else row['status'],
            project=proj_name,
            parent_id=row['parent_id'],
            parent_title=row['parent_title'] or '',
            owner_id=row['owner_id'],
            owner_name=row['owner_name'],
            deleted=bool(row['deleted_at']),
            is_shelf=is_shelf,
            is_private=bool(row['is_private'] or proj_private),
        )
    return meta


def _task_partners(db, task_ids, user_id):
    """每个任务上一起做过的人（发布者、成员、同一次成果署名者），不含本人。"""
    if not task_ids:
        return {}
    marks = ','.join('?' * len(task_ids))
    found = {}
    queries = (
        f'SELECT t.id task_id,u.id uid,u.name FROM tasks t JOIN users u ON u.id=t.owner_id WHERE t.id IN ({marks})',
        f'SELECT m.task_id,u.id uid,u.name FROM task_members m JOIN users u ON u.id=m.user_id WHERE m.task_id IN ({marks})',
        f'''SELECT d.task_id,u.id uid,u.name FROM deliveries d JOIN delivery_people p ON p.delivery_id=d.id
            JOIN users u ON u.id=p.user_id WHERE d.task_id IN ({marks})''',
    )
    for sql in queries:
        for row in db.execute(sql, list(task_ids)):
            if row['uid'] != user_id:
                found.setdefault(row['task_id'], {})[row['uid']] = row['name']
    return found


def _build_panorama(db, user_id, term, span, awards, ledger_rows):
    """把本学期全部项目、贡献构成、月度节奏和同行者聚合成完整版图。"""
    canonical = _canonical_projects(db)
    secret = private.hidden(db, user_id)
    tally = dict.fromkeys(stages.CONTRIBUTIONS, 0)
    month_counts = Counter()
    active_days, active_weeks = set(), set()

    for row in ledger_rows:
        tally[row['kind']] += 1
        local = datetime.fromisoformat(row['at']).astimezone(TEAM_TZ)
        month_counts[f'{local.year}-{local.month:02d}'] += 1
        active_days.add(local.date().isoformat())
        active_weeks.add((local - timedelta(days=local.weekday())).date().isoformat())

    # 汇总所有在贡献账或完成勋章中出现过的任务
    task_ids = {row['group'] for row in ledger_rows} | {row['task_id'] for row in awards}
    meta = _task_meta(db, task_ids, canonical)
    partners_by_task = _task_partners(db, task_ids, user_id)

    # 哪些项目本身有未删除的活跃任务但尚未有 delivery（比如刚加入/发布的大任务）
    projects = {}
    def bucket(name, is_private=False):
        item = projects.setdefault(name, dict(
            name=name, count=0, xp=0, tally=dict.fromkeys(stages.CONTRIBUTIONS, 0),
            done_tasks=set(), active_tasks=set(), is_private=bool(is_private),
            partners=Counter(), tasks={}, latest_at='',
        ))
        if is_private:
            item['is_private'] = True
        return item

    for row in ledger_rows:
        tid = row['group']
        info = meta.get(tid)
        if not info:
            continue
        visible = tid not in secret
        proj_name = '内部项目' if not visible else info['project']
        is_priv = (not visible) or info['is_private']
        if info['is_shelf'] and row['note_id']:
            n_priv = db.execute('SELECT private FROM notes WHERE id=?', (row['note_id'],)).fetchone()
            if n_priv and n_priv['private']:
                is_priv = True
        b = bucket(proj_name, is_priv)
        b['count'] += 1
        b['tally'][row['kind']] += 1
        b['xp'] += row['xp']
        if row['at'] > b['latest_at']:
            b['latest_at'] = row['at']
        if info['status'] == 'done':
            b['done_tasks'].add(tid)
        elif info['status'] in ('open', 'active', 'review') and not info['deleted']:
            b['active_tasks'].add(tid)
        if visible:
            t_rec = b['tasks'].setdefault(tid, dict(
                id=tid if row['task_id'] else None,
                raw_id=tid,
                title=row['title'],
                status=info['status'],
                kind=info['kind'],
                is_private=info['is_private'],
                count=0,
                tally=dict.fromkeys(stages.CONTRIBUTIONS, 0),
                done=info['status'] == 'done',
                latest_at=row['at'],
                sample_lines=[],
            ))
            t_rec['count'] += 1
            t_rec['tally'][row['kind']] += 1
            if row['at'] > t_rec['latest_at']:
                t_rec['latest_at'] = row['at']
            if row['line'] and len(t_rec['sample_lines']) < 4 and row['line'] not in t_rec['sample_lines']:
                t_rec['sample_lines'].append(row['line'])
            for uid, pname in partners_by_task.get(tid, {}).items():
                b['partners'][(uid, pname)] += 1

    # 把 stage=0 完成任务的勋章也计入项目完成数与经验（有的旧任务可能没有 delivery 记录）
    for row in awards:
        tid = row['task_id']
        info = meta.get(tid)
        if not info:
            continue
        visible = tid not in secret
        proj_name = '内部项目' if not visible else info['project']
        b = bucket(proj_name, (not visible) or info['is_private'])
        b['xp'] += award_xp(row)
        b['done_tasks'].add(tid)
        if row['awarded_at'] > b['latest_at']:
            b['latest_at'] = row['awarded_at']
        if visible and tid not in b['tasks']:
            b['tasks'][tid] = dict(
                id=tid if not info['deleted'] else None,
                raw_id=tid,
                title=info['title'],
                status='done',
                kind=info['kind'],
                is_private=info['is_private'],
                count=1,
                tally=dict.fromkeys(stages.CONTRIBUTIONS, 0),
                done=True,
                latest_at=row['awarded_at'],
                sample_lines=[],
            )
        if visible:
            for uid, pname in partners_by_task.get(tid, {}).items():
                b['partners'][(uid, pname)] += 1
        local = datetime.fromisoformat(row['awarded_at']).astimezone(TEAM_TZ)
        if not ledger_rows:
            month_counts[f'{local.year}-{local.month:02d}'] += 1
        active_days.add(local.date().isoformat())
        active_weeks.add((local - timedelta(days=local.weekday())).date().isoformat())

    ordered = sorted(projects.values(), key=lambda p: (-p['count'], -len(p['done_tasks']), -p['xp'], p['name']))
    total_weight = sum(max(p['count'], len(p['done_tasks'])) for p in ordered) or 1

    project_list = []
    partner_index = {}
    for idx, p in enumerate(ordered):
        weight = max(p['count'], len(p['done_tasks']))
        share_pct = max(1, round(weight * 100 / total_weight))
        color = _project_color(p['name'], idx)
        tasks_sorted = sorted(p['tasks'].values(), key=lambda t: (-t['count'], t['latest_at']), reverse=False)
        tasks_sorted.sort(key=lambda t: (-t['count'], -(1 if t['done'] else 0), t['title']))
        top_partners = [name for (_, name), _ in p['partners'].most_common(6)]
        for (uid, pname), cnt in p['partners'].items():
            rec = partner_index.setdefault(uid, dict(id=uid, name=pname, count=0, projects=[]))
            rec['count'] += cnt
            if p['name'] not in rec['projects'] and not p['is_private']:
                rec['projects'].append(p['name'])
            elif p['is_private'] and '内部专项' not in rec['projects']:
                rec['projects'].append('内部专项')
        project_list.append(dict(
            name=p['name'],
            color=color,
            count=p['count'],
            xp=p['xp'],
            tally=p['tally'],
            share_pct=share_pct,
            done_count=len(p['done_tasks']),
            active_count=len(p['active_tasks'] - p['done_tasks']),
            task_count=len(p['tasks']),
            is_private=p['is_private'],
            partners=top_partners,
            tasks=tasks_sorted,
            latest_at=p['latest_at'],
        ))

    # 调整百分比总和接近 100（仅供进度条宽度比例，每个项目至少占 1%）
    months = [dict(ym=ym, label=mlabel, count=month_counts.get(ym, 0)) for ym, mlabel in _term_months(term)]
    max_month = max((m['count'] for m in months), default=0)
    for m in months:
        m['pct'] = round(m['count'] * 100 / max_month) if max_month else 0
    peak_month = max((m for m in months if m['count'] > 0), key=lambda m: (m['count'], m['ym']), default=None)
    partners = sorted(partner_index.values(), key=lambda x: (-x['count'], x['name']))[:12]

    return dict(
        tally=tally,
        total_actions=len(ledger_rows),
        projects=project_list,
        months=months,
        peak_month=peak_month,
        active_days=len(active_days),
        active_weeks=len(active_weeks),
        partners=partners,
    )


def build(db, user_id, term):
    start, end = bounds(term)
    span = (start.isoformat(), end.isoformat())
    secret = private.hidden(db, user_id)
    awards = db.execute('''SELECT h.*,t.title,t.project,t.importance,t.urgency,t.kind,t.owner_id,u.name owner,
            COALESCE(r.private,t.private,0) is_private,
            (SELECT body FROM events e WHERE e.task_id=h.task_id AND e.kind='accept' ORDER BY e.id DESC LIMIT 1) praise,
            (SELECT COUNT(*) FROM claps c WHERE c.task_id=h.task_id) claps
        FROM honors h JOIN tasks t ON t.id=h.task_id JOIN users u ON u.id=t.owner_id
        LEFT JOIN tasks r ON r.id=COALESCE(t.parent_id,t.id)
        WHERE h.user_id=? AND h.awarded_at>=? AND h.awarded_at<? ORDER BY h.awarded_at''', (user_id, *span)).fetchall()
    medals = Counter(row['medal_key'] for row in awards)
    helped = list(dict.fromkeys(row['owner'] for row in awards if row['owner_id'] != user_id))
    gained = earned_xp(db, user_id, *span).get(user_id, 0)
    # 有些勋章是阶段成果的碎片拼成的；下面数任务、夸奖和鼓掌只看做完的
    got, awards = len(awards), [row for row in awards if not row['stage']]
    before = earned_xp(db, user_id, until=span[0]).get(user_id, 0)
    ledger_rows = stages.ledger(db, user_id, viewer=user_id, limit=100000, since=span[0], until=span[1])
    steps = len(ledger_rows)
    tags = Counter()
    for row in db.execute('''SELECT DISTINCT x.tag,h.task_id FROM honors h JOIN tasks t ON t.id=h.task_id JOIN task_tags x ON x.task_id=h.task_id
            WHERE h.user_id=? AND h.awarded_at>=? AND h.awarded_at<?''', (user_id, *span)):
        tags[row['tag']] += 1
    praises = [dict(text=row['praise'], by=row['owner'], title=row['title'], task_id=row['task_id'],
                    is_private=bool(row['is_private'] or row['task_id'] in secret))
               for row in awards if row['praise'] and row['praise'] != DEFAULT_PRAISE and row['task_id'] not in secret][::-1]
    biggest = max(awards, key=lambda row: (award_xp(row), row['awarded_at']), default=None)
    # 最拼的一周：按团队时区的周一算（优先看贡献账，其次看完成任务）
    weeks = Counter()
    for row in ledger_rows:
        local = datetime.fromisoformat(row['at']).astimezone(TEAM_TZ)
        weeks[(local - timedelta(days=local.weekday())).date()] += 1
    if not weeks:
        for row in awards:
            local = datetime.fromisoformat(row['awarded_at']).astimezone(TEAM_TZ)
            weeks[(local - timedelta(days=local.weekday())).date()] += 1
    best_week = max(weeks.items(), key=lambda item: (item[1], item[0]), default=None)
    published = db.execute('''SELECT COUNT(*) FROM tasks t WHERE t.owner_id=? AND t.deleted_at IS NULL AND t.status='done' AND EXISTS
        (SELECT 1 FROM events e WHERE e.task_id=t.id AND e.kind='accept' AND e.created_at>=? AND e.created_at<?)''',
                           (user_id, *span)).fetchone()[0]
    unlocked = [BY_KEY[row['key']] for row in db.execute(
        'SELECT key FROM titles_seen WHERE user_id=? AND seen_at>=? AND seen_at<? ORDER BY seen_at', (user_id, *span))
        if row['key'] in BY_KEY]
    team = db.execute('''SELECT (SELECT COUNT(*) FROM events e JOIN tasks t ON t.id=e.task_id
            WHERE e.kind='accept' AND t.deleted_at IS NULL AND e.created_at>=? AND e.created_at<?) done,
        (SELECT COUNT(DISTINCT h.user_id) FROM honors h JOIN tasks t ON t.id=h.task_id
            WHERE t.deleted_at IS NULL AND h.awarded_at>=? AND h.awarded_at<?) people''', span + span).fetchone()
    lines = sum(db.execute(f'SELECT COUNT(*) FROM {table} WHERE user_id=? AND solved_at>=? AND solved_at<?', (user_id, *span)).fetchone()[0]
                for table in ('lines_solved', 'daily_lines'))
    lines += db.execute('SELECT COALESCE(SUM(solved),0) FROM lines_tally WHERE user_id=? AND term=?', (user_id, term)).fetchone()[0]
    stamp = db.execute("""SELECT MAX(score) FROM game_runs WHERE user_id=? AND game='stamp' AND finished_at>=? AND finished_at<?""",
                       (user_id, *span)).fetchone()[0]
    panorama = _build_panorama(db, user_id, term, span, awards, ledger_rows)
    return dict(
        term=term, label=label(term), done=len(awards), got=got, steps=steps, gained=gained,
        level_from=level_info(before), level_to=level_info(before + gained),
        medals=[(key, medals[key]) for key in MEDALS if medals[key]], kinds=len(medals),
        helped=helped, tags=tags.most_common(3), praises=praises[:3], claps=sum(row['claps'] for row in awards),
        biggest=dict(title=biggest['title'], key=biggest['medal_key'], owner=biggest['owner'], xp=award_xp(biggest)) if biggest else None,
        best_week=dict(monday=best_week[0], count=best_week[1]) if best_week and best_week[1] > 1 else None,
        published=published, titles=unlocked, bigs=[dict(title=row['title'], lead=row['owner_id'] == user_id) for row in awards if row['kind'] == 'team'],
        team=dict(team), lines=lines, stamp=stamp or 0,
        first=dict(title=awards[0]['title'], on=awards[0]['awarded_at']) if awards else None,
        **panorama,
    )
