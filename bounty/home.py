"""首页只回答三件事：什么事等我、哪里缺人手、大家在推进什么。"""
from collections import Counter
from datetime import datetime, timedelta, timezone

from . import discover, teams, wrapup
from .service import now

NEEDS = 6     # 默认只突出最匹配的六件，筛选后列出全部匹配项
WHERE = {'onsite': '要到现场', 'desk': '在电脑前', 'light': '半天内'}


def _when(value):
    moment = datetime.fromisoformat(value)
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def turn(db, user_id, tz, rows=None):
    """手上的事，最该先看的在前：今天要的，等我回应的，正在做的，最后是已经过期的。"""
    if rows is None:  # 手动归档后首页隐藏整组。「我的任务」传入自己的列表，仍可办理每份分工。
        rows = [t for t in wrapup.hand(discover.my_tasks(db, user_id), user_id)
                if t['archived_by'] is None and t['big_archived_by'] is None]
    split = teams.share_counts(db, [row['id'] for row in rows if row['kind'] == 'team'])
    close = wrapup.reasons(db, user_id, rows)   # 做完了还没关的，说清楚为什么
    today = datetime.now(tz).date()
    items = []
    for row in rows:
        checks = user_id in (row['owner_id'], row['big_owner'])
        if row['status'] == 'active' and not (row['member'] or row['asks_extend'] or row['id'] in close):
            continue   # 自己发布、没加入的大任务，还没到收的时候
        if row['status'] == 'review':
            verb, rank = 'check', 1
        elif row['asks_extend'] and checks and not (row['parent_id'] and row['member']):
            verb, rank = 'reply', 1
        elif row['state_kind'] == 'return' and row['member']:
            verb, rank = 'redo', 1
        elif row['kind'] == 'team' and split[row['id']][1]:
            if row['id'] not in close:
                continue   # 拆了分工的大任务，要做的事在分工里；它自己在「大家在推进」
            verb, rank = close[row['id']]['kind'], 1   # 分工做完了或大半做完了，等发布者收
        elif row['deadline'] <= now():
            verb, rank = 'late', 3
        elif _when(row['deadline']).astimezone(tz).date() == today:
            verb, rank = 'today', 0
        elif row['id'] in close:
            verb, rank = close[row['id']]['kind'], 2
        else:
            verb, rank = 'doing', 2
        items.append((rank, row['deadline'], row['id'], dict(row, verb=verb, why=close.get(row['id'], {}).get('why', ''))))
    return [item[3] for item in sorted(items, key=lambda item: item[:3])]


def needs(db, user_id, where='', chosen=()):
    """还没人做的小任务和分工，最适合这个人的在前。选了方向，这些方向里能接的先摆出来，有人在做、还能一起做的也算。
    另外给出每种筛法、每个方向各有几件。"""
    can = [pick['task'] for pick in discover.recommend(db, user_id, limit=None) if pick['task']['kind'] != 'team']
    tags = discover.tags_by_task(db, [task['id'] for task in can])
    wanted = {task['id'] for task in can if set(tags[task['id']]) & set(chosen)}
    found = [task for task in can if task['id'] in wanted] + [task for task in can if task['id'] not in wanted and task['status'] == 'open']

    def fits(task, key):
        return task['importance'] == 'light' if key == 'light' else task['place'] == key
    counts = {key: sum(fits(task, key) for task in found) for key in WHERE}
    shown = [task for task in found if fits(task, where)] if where in WHERE else found
    return dict(tasks=shown if where else shown[:NEEDS], total=len(found), shown=len(shown), counts=counts,
                tags=Counter(tag for task in can for tag in tags[task['id']]))


def moving(db, user_id):
    """正在推进的大任务，每个带上它的分工（画成一片海）和一句现在的情况。"""
    return [dict(item, state=state_line(item)) for item in teams.listing(db, user_id)]


def state_line(item):
    """一个大任务现在怎么样：先说等验收的，再说缺人的，都没有就说有几份在做。"""
    count = {status: sum(share['status'] == status for share in item['shares']) for status in ('review', 'open', 'active', 'done')}
    count['open'] = item['pieces_waiting']
    words = []
    if item['status'] == 'review':
        return '全部交上来了，等验收'
    if count['review']:
        first = min(share['handed_at'] or share['created_at'] for share in item['shares'] if share['status'] == 'review')
        days = (datetime.now(timezone.utc) - _when(first)).days
        words.append(f'{count["review"]} 份等验收' + (f'，最早的交了 {days} 天' if days else ''))
    if count['open']:
        words.append(f'{count["open"]} 份缺人')
    if count['active'] and len(words) < 2:
        words.append(f'{count["active"]} 份在做')
    if not words:
        words.append('分工都做完了' if count['done'] and count['done'] == len(item['shares']) else f'{len(item["members"])} 人在做' if item['members'] else '等第一个人加入')
    return ' · '.join(words)
