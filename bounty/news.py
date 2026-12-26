"""动静：别人做的、和我有关的事，给命令行的 inbox 和 watch 用，本机的 hook 靠它触发。

网页提醒（alerts.py）只算要你动手的；这里还包括知道一声就好的：做完了、快到期、过期了、有人加入。
谁会收到看两种身份：check 是验收的人（发布者，分工还有大任务的发布者），doer 是一起做的人；
大任务里的分工做完，一起做大任务的人也会收到。自己做的事不通知自己。

cursor 由四段组成：帖子、任务动态、手帳点名的编号，加上问到的时刻（到期没有记录可查，只能按时间算）。
"""
import re
from datetime import datetime, timedelta, timezone

from . import notes, talk
from .private import see
from .service import InvalidAction, plain_title

RECENT = timedelta(days=3)   # 不带 cursor 时往回看多久；没读的点名不受这个限制
SOON = timedelta(hours=24)   # 截止前多久提醒一次
CURSOR = re.compile(r'\d{1,18}(-\d{1,18}-\d{1,18}-\d{1,11})?')
LATEST = "(SELECT MAX(id) FROM events WHERE task_id=t.id AND kind IN ('claim','submit','return','accept'))"

# 动态 → 谁收到、怎么说、要不要动手。要动手的那几种，事情已经处理过就不再说
KINDS = {
    'submit': ('check', '交上来了，等你验收', True),
    'extend_ask': ('check', '想延期，等你点头', True),
    'deliver': ('check', '交了一份成果', False),
    'split': ('check', '拆出了一份分工', False),
    'claim': ('check doer', '接下了', False),
    'join': ('check doer', '加入了', False),
    'leave': ('check doer', '退出了', False),
    'comment': ('check doer', '留言了', False),
    'return': ('doer', '退回来了，要你改一下', True),
    'assign': ('doer', '指定你来做', True),
    'extend': ('doer', '把截止时间往后延了', False),
    'extend_no': ('doer', '没同意延期', False),
    'edit': ('doer', '改了任务内容', False),
    'accept': ('check doer crew', '验收通过，做完了', False),
    'phase': ('doer', '收了一期，没做完的转到下一期', False),
    'delete': ('check doer', '把任务移进了回收站', False),
    'archive': ('check doer', '归档了任务', False),
    'unarchive': ('check doer', '取消了任务归档', False),
    'restore': ('check doer', '从回收站恢复了任务', False),
}
EXCERPT = ('comment', 'return', 'deliver', 'split', 'extend_ask', 'extend_no', 'edit', 'phase')   # 附上原话的几种


def _iso(moment):
    return moment.astimezone(timezone.utc).isoformat(timespec='seconds')


def _line(text, limit=200):
    text = ' '.join(str(text or '').split())
    return text if len(text) <= limit else text[:limit] + '…'


def latest(db):
    """现在的位置。"""
    one = lambda sql: db.execute(sql).fetchone()[0]
    return (talk.cursor(db), one('SELECT COALESCE(MAX(id),0) FROM events'),
            one('SELECT COALESCE(MAX(rowid),0) FROM note_mentions'), int(datetime.now(timezone.utc).timestamp()))


def start(db, raw, upto):
    """从哪里接着看。没给就是最近几天；只有一个数字的是旧版寄合的 cursor，任务和手帳从现在算起。"""
    if not raw:
        since = datetime.fromtimestamp(upto[3], timezone.utc) - RECENT
        before = db.execute('SELECT COALESCE(MAX(id),0) FROM events WHERE created_at<=?', (_iso(since),)).fetchone()[0]
        return 0, before, 0, int(since.timestamp())
    if not CURSOR.fullmatch(raw):
        raise InvalidAction('after 要填上次返回的 cursor，原样带上。')
    parts = [int(part) for part in raw.split('-')]
    return tuple(parts) if len(parts) == 4 else (parts[0], *upto[1:])


# 我和任务 t 的关系。加入之前的事不算
ROLES = '''(t.owner_id=:me OR COALESCE(r.owner_id=:me,0)) is_check,
    EXISTS (SELECT 1 FROM task_members m WHERE m.task_id=t.id AND m.user_id=:me AND m.joined_at<={at}) is_doer,
    EXISTS (SELECT 1 FROM task_members m WHERE m.task_id=r.id AND m.user_id=:me AND m.joined_at<={at}) is_crew'''


def _events(db, me, after, upto):
    name = db.execute('SELECT name FROM users WHERE id=?', (me,)).fetchone()[0]
    rows = db.execute(f'''SELECT e.id,e.kind,e.body,e.created_at at,e.user_id who_id,
            CASE WHEN e.via='admin' THEN '管理员'||u.name ELSE u.name END who,
            t.id task_id,t.title,t.brief,t.kind task_kind,t.parent_id,t.deadline,{ROLES.format(at='e.created_at')},
            INSTR(e.body,'@'||:name)>0 named
        FROM events e JOIN tasks t ON t.id=e.task_id JOIN users u ON u.id=e.user_id LEFT JOIN tasks r ON r.id=t.parent_id
        WHERE e.id>:after AND e.id<=:upto AND e.user_id<>:me AND {see(db, me)} AND (is_check OR is_doer OR is_crew OR named)
          AND (t.deleted_at IS NULL OR e.kind='delete')
          -- 时间只记到秒。同一秒先指定、后主动加入，按事件顺序排除后来的人。
          AND (e.kind<>'assign' OR NOT EXISTS (SELECT 1 FROM events j WHERE j.task_id=t.id
                AND j.user_id=:me AND j.id>e.id AND j.kind IN ('claim','join')))
          AND (e.kind<>'submit' OR (t.status='review' AND e.id={LATEST}))
          AND (e.kind<>'return' OR (t.status='active' AND e.id={LATEST}))
          AND (e.kind<>'extend_ask' OR EXISTS (SELECT 1 FROM extensions x
                WHERE x.task_id=t.id AND x.user_id=e.user_id AND x.status='pending' AND x.created_at<=e.created_at))
          AND (e.kind<>'phase' OR t.status='done')
          AND (e.kind<>'accept' OR NOT EXISTS (SELECT 1 FROM events p WHERE p.task_id=t.id AND p.kind='phase' AND p.id>e.id))
        ORDER BY e.id DESC''', dict(me=me, name=name, after=after, upto=upto))
    for row in rows:
        if row['kind'] not in KINDS:
            continue
        who, words, todo = KINDS[row['kind']]
        mine = {role for role in ('check', 'doer', 'crew') if row['is_' + role]}
        kind = row['kind']
        if kind == 'comment' and row['named'] and me in talk._named(db, row['body'], [], row['who_id'], row['task_id']):
            kind, words, todo = 'mention', '在任务里 @ 了你', True
        elif not mine & set(who.split()):
            continue
        note = _notice(row, kind, words, todo, row['body'] if row['kind'] in EXCERPT else '')
        if kind == 'accept' and 'doer' not in mine:   # 不是自己做的：说是谁做完的，不说是谁验收的
            names = db.execute('SELECT u.name FROM task_members m JOIN users u ON u.id=m.user_id WHERE m.task_id=? ORDER BY m.joined_at,u.id',
                               (row['task_id'],)).fetchall()
            note['text'] = f'{"、".join(name[0] for name in names) or row["who"]} 做完了：{note["title"]}'
        yield note


def _deadlines(db, me, after, upto):
    """截止时间落在上次和这次之间的，说一次过期；提前一天的，说一次快到期。"""
    moment = lambda seconds, ahead=timedelta(): _iso(datetime.fromtimestamp(seconds, timezone.utc) + ahead)
    rows = db.execute(f'''SELECT t.deadline at,NULL who_id,NULL who,t.id task_id,t.title,t.brief,t.kind task_kind,t.parent_id,
            t.deadline,t.status,t.deadline<=:upto late,{ROLES.format(at=':upto')}
        FROM tasks t LEFT JOIN tasks r ON r.id=t.parent_id
        WHERE t.deleted_at IS NULL AND t.status<>'done' AND COALESCE(r.status,'')<>'done' AND {see(db, me)} AND (is_check OR is_doer)
          AND ((t.deadline>:after AND t.deadline<=:upto) OR (t.deadline>:upto AND t.deadline>:soon_after AND t.deadline<=:soon_upto))''',
                      dict(me=me, after=moment(after), upto=moment(upto), soon_after=moment(after, SOON), soon_upto=moment(upto, SOON))).fetchall()
    # 分工多半和大任务同一刻截止：在做分工的只说分工，管大任务的只说大任务
    shares = {(row['parent_id'], row['deadline']) for row in rows if row['is_doer'] and row['status'] == 'active'}
    roots = {(row['task_id'], row['deadline']) for row in rows if row['is_check']}
    for row in rows:
        doing = row['is_doer'] and row['status'] == 'active' and (row['task_id'], row['deadline']) not in shares
        if not row['late']:
            if doing:
                yield _notice(dict(row, at=_iso(datetime.fromisoformat(row['deadline']) - SOON)), 'due', '不到一天就截止了', True)
        elif doing:
            yield _notice(row, 'expired', '过期了，还没交', True)
        elif row['is_check'] and (row['parent_id'], row['deadline']) not in roots:
            words = {'open': '过期了，没人接', 'active': '过期了，还没交上来', 'review': '过期了，还等着你验收'}[row['status']]
            yield _notice(row, 'expired', words, row['status'] == 'review')


def _notice(row, kind, words, todo, excerpt=''):
    title = plain_title(dict(title=row['title'], brief=row['brief'], kind=row['task_kind']))
    return dict(kind=kind, todo=todo, text=f'{row["who"]} {words}：{title}' if row['who'] else f'{words}：{title}',
                excerpt=_line(excerpt), who=row['who'], who_id=row['who_id'], task_id=row['task_id'], title=title,
                deadline=row['deadline'], note_id=None, at=row['at'])


def _noted(db, me, after, upto):
    """手帳里 @ 我、我还没看过的。"""
    for row in db.execute(f'''SELECT n.id,n.body,n.user_id,u.name who,n.task_id,n.updated_at at FROM note_mentions m
            JOIN notes n ON n.id=m.note_id JOIN users u ON u.id=n.user_id
            WHERE m.user_id=:viewer AND m.rowid>:after AND m.rowid<=:upto AND m.seen_at IS NULL AND {notes.visible(db, me)}''',
                          dict(viewer=me, after=after, upto=upto)):
        head = _line(row['body'].strip().splitlines()[0], 90)
        yield dict(kind='mention', todo=True, text=f'{row["who"]} 在手帳里 @ 了你：{head}', excerpt=_line(row['body']), who=row['who'],
                   who_id=row['user_id'], task_id=row['task_id'], title=head, deadline=None, note_id=row['id'], at=row['at'])


def _answered(db, me, after, upto):
    """我问图书管理员的，答好了。"""
    moment = lambda seconds: _iso(datetime.fromtimestamp(seconds, timezone.utc))
    for row in db.execute('SELECT * FROM asks WHERE user_id=? AND answered_at>=? AND answered_at<?', (me, moment(after), moment(upto))):
        title = _line(row['question'], 60)
        yield dict(kind='answer', todo=False, text=f'图书管理员答了：{title}', excerpt=_line(row['answer']), who=None, who_id=None,
                   task_id=None, title=title, deadline=None, note_id=None, ask_id=row['id'], at=row['answered_at'])


def since(db, me, raw='', limit=50):
    """寄合的新帖（items，和 talk.inbox 一样）、其他动静（notices，新的在前）和下次接着用的 cursor。"""
    upto = latest(db)
    after = start(db, raw, upto)
    found = [*_events(db, me, after[1], upto[1]), *_noted(db, me, after[2], upto[2]), *_deadlines(db, me, after[3], upto[3]), *_answered(db, me, after[3], upto[3])]
    found.sort(key=lambda item: item['at'], reverse=True)
    return dict(items=talk.inbox(db, me, after[0], upto[0], limit), notices=found[:limit], cursor='-'.join(map(str, upto)))
