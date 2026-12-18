"""该收尾的事：做完了却没关的任务。首页、「我的」、命令行的 wrap 和每次写完后的下一步提示都从这里来。

先说轮到自己的（等我验收、等我批延期、退回来要改），再说可以关掉的：大任务的分工都做完了、大半做完了可以先收一期、
过期了、写过进展但好几天没动静、接了很久一笔都没记。只提醒，不替人关。"""
from datetime import datetime, timedelta, timezone

from . import discover
from .service import plain_title

QUIET_DAYS = 3    # 写过进展，这么多天没有新的：多半做完了忘了交
SILENT_DAYS = 7   # 接了这么多天一笔都没记

# 种类 → 首页和「我的」上的字、按钮、按钮落在任务页哪里
ACTS = {
    'check': ('验收', '去验收', 'accept'),
    'reply': ('回复', '去回复', 'extend'),
    'redo': ('要改', '去改', 'hand'),
    'finish': ('收尾', '收尾发勋章', 'phase'),
    'phase': ('收尾', '收一期', 'phase'),
    'late': ('过期', '去处理', 'hand'),
    'quiet': ('收尾', '做完就交', 'hand'),
    'silent': ('补记', '记一笔', 'talk'),
}
MINE = ('check', 'reply', 'redo')   # 轮到自己动手的；其余是该关掉的
SUBMIT = ('全部做完了', 'mission task submit {id} --body-file <成果说明>')
# 种类 → 命令行怎么做：什么情况、哪条命令
COMMANDS = {
    'check': (('合格', 'mission task accept {id} --body "<夸一句>"'), ('要改', 'mission task return {id} --body "<哪里要改>"')),
    'reply': (('同意', 'mission task extend approve {id}'), ('不同意', 'mission task extend reject {id} --body "<原因>"')),
    'redo': (('改好了', SUBMIT[1]),),
    'finish': (('整个做完了', 'mission task close {id} --body "<夸一句>"'),),
    'phase': (('先把这一期的勋章发出去，没做完的转到下一期', 'mission task phase {id} --deadline <下一期截止>'),
              ('剩下的不用做了，也没有人在做', 'mission task close {id} --body "<夸一句>"')),
    'late': (SUBMIT, ('还要时间', 'mission task extend {extend} {id} --deadline <新截止>')),
    'quiet': (SUBMIT, ('还在做', 'mission task comment {id} --body "<做到哪了>"')),
    'silent': (SUBMIT, ('还在做', 'mission task comment {id} --body "<做到哪了>"'), ('不做了', 'mission task leave {id}')),
}


def _days(value):
    moment = datetime.fromisoformat(value)
    return (datetime.now(timezone.utc) - (moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc))).days


def hand(groups, user_id):
    """手上的事，加上自己发布、自己没加入的大任务：分工做完了也得发布者来收。groups 来自 discover.my_tasks。"""
    return groups['yours'] + [row for row in groups['waiting'] if row['kind'] == 'team' and row['status'] == 'active' and row['owner_id'] == user_id]


def big_state(db, task_id):
    """大任务的分工到哪了：('finish'、'phase' 或空, 一句话)。"""
    done, running, rest = db.execute('''SELECT COALESCE(SUM(status='done'),0),COALESCE(SUM(status IN ('active','review')),0),COALESCE(SUM(status='open'),0)
        FROM tasks WHERE parent_id=? AND deleted_at IS NULL''', (task_id,)).fetchone()
    left = running + rest
    if done and not left:
        return 'finish', f'{done} 份分工都做完了'
    if done and (not running or done >= 2 * left):
        return 'phase', f'{done} 份做完了，剩下 {left} 份' + ('' if running else '没人在做')
    return '', ''


def reasons(db, user_id, rows):
    """这些事里该收尾的：{任务编号: dict(kind, why)}。rows 来自 hand()。"""
    marks = ','.join(str(row['id']) for row in rows)
    last = dict(db.execute(f"SELECT task_id,MAX(created_at) FROM deliveries WHERE kind IN ('result','log') AND task_id IN ({marks}) GROUP BY 1").fetchall())
    joined = dict(db.execute(f'SELECT task_id,joined_at FROM task_members WHERE user_id=? AND task_id IN ({marks})', (user_id,)).fetchall())
    split = {row[0] for row in db.execute(f'SELECT DISTINCT parent_id FROM tasks WHERE deleted_at IS NULL AND parent_id IN ({marks})')}
    moment, found = datetime.now(timezone.utc).isoformat(timespec='seconds'), {}
    for row in rows:
        checks = user_id in (row['owner_id'], row['big_owner'])
        kind, why = '', ''
        if row['status'] == 'review':
            days = _days(row['last_at'] or row['created_at'])
            kind, why = 'check', f"{row['last_name'] or '对方'} 交上来了" + (f' {days} 天' if days else '') + '，等你验收'
        elif row['asks_extend'] and checks and not (row['parent_id'] and row['member']):
            kind, why = 'reply', '想延期，等你点头'
        elif row['state_kind'] == 'return' and row['member']:
            kind, why = 'redo', '退回来了，改好再交'
        elif row['id'] in split:
            if row['owner_id'] == user_id:
                kind, why = big_state(db, row['id'])
        elif not row['member']:
            continue
        elif row['deadline'] <= moment:
            days = _days(row['deadline'])
            kind, why = 'late', f'过期 {days} 天了，还没交' if days else '过期了，还没交'
        elif row['id'] in last:
            days = _days(last[row['id']])
            if days >= QUIET_DAYS:
                kind, why = 'quiet', f'{days} 天没有新进展，做完了就交'
        elif _days(joined.get(row['id'], moment)) >= SILENT_DAYS:
            kind, why = 'silent', f"接了 {_days(joined[row['id']])} 天，还没有记录"
        if kind:
            found[row['id']] = dict(kind=kind, why=why)
    return found


def commands(kind, row, user_id):
    extend = 'push' if row['owner_id'] == user_id else 'ask'
    return [dict(when=when, run=run.format(id=row['id'], extend=extend)) for when, run in COMMANDS[kind]]


def listing(db, user_id):
    """命令行的 mission wrap：该收尾的每一件，为什么、用哪条命令。"""
    groups = discover.my_tasks(db, user_id, late=True)
    rows = hand(groups, user_id)
    found, order = reasons(db, user_id, rows), list(ACTS)
    items = [dict(task_id=row['id'], title=plain_title(row), kind=found[row['id']]['kind'], why=found[row['id']]['why'],
                  commands=commands(found[row['id']]['kind'], row, user_id), deadline=row['deadline'], private=bool(row['private']))
             for row in rows if row['id'] in found]
    items.sort(key=lambda item: (order.index(item['kind']), item['deadline'], item['task_id']))
    return dict(wrap=items, open=len(groups['yours']))


def hint(db, task_id, user_id):
    """刚写完一笔，下一步该做什么才能把任务关掉；没有就是 None。"""
    task = db.execute('''SELECT t.*,o.name owner_name,b.owner_id big_owner,b.title big_title,b.status big_status,u.name big_owner_name,
            EXISTS(SELECT 1 FROM task_members m WHERE m.task_id=t.id AND m.user_id=?) member
        FROM tasks t JOIN users o ON o.id=t.owner_id LEFT JOIN tasks b ON b.id=t.parent_id AND b.deleted_at IS NULL LEFT JOIN users u ON u.id=b.owner_id
        WHERE t.id=?''', (user_id, task_id)).fetchone()
    if not task:
        return None
    if task['status'] == 'active' and task['member']:
        kind, why = big_state(db, task_id) if task['kind'] == 'team' else ('', '')
        if kind and task['owner_id'] == user_id:
            return dict(text=f'{why}，可以' + ('收尾了。' if kind == 'finish' else '先收一期，把勋章发出去。'), commands=commands(kind, task, user_id))
        if not db.execute("SELECT 1 FROM tasks WHERE parent_id=? AND deleted_at IS NULL AND status IN ('active','review')", (task_id,)).fetchone():
            return dict(text='这件事要是全部做完了，就交上去，不交任务不会关。', commands=commands('quiet', task, user_id)[:1])
    elif task['status'] == 'review':
        if user_id in (task['owner_id'], task['big_owner']):
            return dict(text='交上来了，等你验收。', commands=commands('check', task, user_id))
        return dict(text=f"已经交上去了，等 {task['owner_name']} 验收，不用再做别的。", commands=[])
    elif task['status'] == 'done' and task['parent_id'] and task['big_status'] == 'active':
        kind, why = big_state(db, task['parent_id'])
        if kind and task['big_owner'] == user_id:
            return dict(text=f"大任务「{task['big_title']}」{why}，可以" + ('收尾了。' if kind == 'finish' else '先收一期。'),
                        commands=commands(kind, dict(id=task['parent_id'], owner_id=user_id), user_id))
        if kind == 'finish':
            return dict(text=f"大任务「{task['big_title']}」的分工都做完了，等 {task['big_owner_name']} 收尾。", commands=[])
    return None
