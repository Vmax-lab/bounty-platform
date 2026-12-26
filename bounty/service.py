import os
import re
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from . import private as privacy
from .db import connect, roster
from .dingtalk_tasks import capture, reviewers
from .honors import COLD_DAYS, IMPORTANCE, URGENCY, cold_bonus, medal_key

# Suggested starter tags only: teams add their own tags and projects freely, nothing is limited to this list.
CATEGORIES = ('实验', '数据', '论文', '代码', '讲解', '杂务')
MAX_TAGS = 5
MAX_INTERESTS = 8
# 每个人看到的时间按自己浏览器的时区来（见 zone）。团队时区只在两处用到：浏览器没报时区时的兜底，
# 以及全队共用的「本周」从哪天零点算起（每周收集包）。默认北京时间，可用 BOUNTY_TZ_OFFSET 改。
TEAM_TZ = timezone(timedelta(hours=float(os.environ.get('BOUNTY_TZ_OFFSET', '8'))))
STATUSES = {'open': '待认领', 'active': '进行中', 'review': '待验收', 'done': '已完成'}
# 在哪做：要到现场动手，还是在电脑前就能做；不写就不显示
PLACES = {'onsite': '要到现场', 'desk': '在电脑前'}
LONG_TALK = 200   # 以前的讨论没记是谁写的：超过这么多字的当工作记录，和大家说的话分开放
# 一条动态是不是工作记录（AI 写的，或以前的长篇），SQL 里表名固定用 e
WORK_LOG = f"(e.kind='comment' AND (e.via='cli' OR (e.via='' AND LENGTH(e.body)>{LONG_TALK})))"
BRIEF = {'solo': 40, 'team': 80}   # 给人看的那一句话最多多少字：小任务说要做什么，大任务说这件事是干嘛的
KINDS = {'claim': '认领任务', 'submit': '提交成果', 'accept': '验收通过', 'return': '退回修改', 'comment': '讨论', 'settle': '历史结算记录',
         'join': '加入', 'leave': '退出', 'split': '拆出分工', 'extend_ask': '申请延期', 'extend': '延期',
         'extend_no': '没同意延期', 'assign': '指定', 'shame_pin': '钉上耻辱柱', 'shame_unpin': '拔出耻辱柱',
         'archive': '归档任务', 'unarchive': '取消归档',
         'delete': '移入回收站', 'restore': '恢复任务', 'deliver': '阶段成果', 'phase': '收一期', 'edit': '改了任务'}
# 谁在做都记在 task_members：小任务谁看到了想做就加入，不限人数；大任务也是加入，可以限人数（在这个范围里），
# 还能拆出分工。一起做的任何一个人都能交，发布者验收时选给谁发勋章
MAX_TEAM = 20


class InvalidAction(ValueError):
    pass


def waited_days(task, at=None):
    """How long an open task has gone unclaimed."""
    created = datetime.fromisoformat(task['created_at'])
    created = created if created.tzinfo else created.replace(tzinfo=timezone.utc)
    return ((at or datetime.now(timezone.utc)) - created).days


def is_cold(task):
    """Still open after COLD_DAYS days, or claimed only after that long: worth 20% more experience."""
    return bool(task['cold']) or (task['status'] == 'open' and waited_days(task) >= COLD_DAYS)


def now():
    return datetime.now(timezone.utc).isoformat(timespec='seconds')


def required(data, key, label, limit=10000):
    value = data.get(key, '').strip()
    if not value or len(value) > limit:
        raise InvalidAction(f'{label}不能为空，且不能超过 {limit} 字。')
    return value


def zone(name):
    """A viewer's IANA time zone (as reported by their browser), or the team zone when it is missing or unknown."""
    if name and len(name) <= 64 and re.fullmatch(r'[A-Za-z0-9_+\-]+(/[A-Za-z0-9_+\-]+)*', name):
        try:
            return ZoneInfo(name)
        except (KeyError, ValueError, OSError):   # 没有时区数据库（Windows 未装 tzdata）时也退回团队时区
            pass
    return TEAM_TZ


def parse_tags(raw, limit=MAX_TAGS, noun='标签'):
    """Split free-form tags on commas, enumeration marks or spaces; keep order, drop duplicates."""
    tags = []
    for part in re.split(r'[,，、;；\s]+', raw or ''):
        tag = part.strip().lstrip('#')
        if tag and tag not in tags:
            if len(tag) > 16:
                raise InvalidAction(f'每个{noun}不能超过 16 个字。')
            tags.append(tag)
    if len(tags) > limit:
        raise InvalidAction(f'最多 {limit} 个{noun}。')
    return tags


def short_title(title):
    """标题去掉开头的【标签】和结尾的括号备注（「第 N 期」留着），页面上读起来短一点。"""
    text = re.sub(r'^(\s*【[^】]*】)+\s*', '', title)
    return re.sub(r'\s*（(?!第 \d+ 期)[^（）]*）\s*$', '', text) or text or title


def crumb(title):
    """大任务的名字当出处写在小字里时，只留冒号前面的那一截。"""
    title = short_title(title)
    head = re.split(r'[：:]', title, maxsplit=1)[0].strip()
    return short_title(head) if len(head) > 3 else title


def plain_title(task):
    """页面上说的那一句：小任务写了给人看的一句话就用它，没写就用标题。"""
    return task['brief'] if task['brief'] and task['kind'] != 'team' else short_title(task['title'])


def parse_brief(raw, kind):
    text = ' '.join((raw or '').split())
    if len(text) > BRIEF[kind]:
        raise InvalidAction(f'一句话不超过 {BRIEF[kind]} 字，细节写进说明。')
    return text


def parse_place(raw):
    if (raw or '') not in ('', *PLACES):
        raise InvalidAction('在哪做请选「要到现场」或「在电脑前」。')
    return raw or ''


def parse_deadline(raw, tz=None):
    """A future moment as a UTC string; a value typed without an offset is wall-clock time in tz (the team zone by default)."""
    try:
        deadline = datetime.fromisoformat(raw or '')
        if deadline.tzinfo is None:
            deadline = deadline.replace(tzinfo=tz or TEAM_TZ)
        deadline = deadline.astimezone(timezone.utc).isoformat(timespec='seconds')
        if deadline <= now():
            raise ValueError()
    except (ValueError, OverflowError):
        raise InvalidAction('请选择一个还没到的截止时间。')
    return deadline


def insert_task(db, user_id, title, description, requirements, tags, project, importance, urgency, deadline,
                kind='solo', team_size=None, parent_id=None, brief='', place='', private=0):
    if parent_id:   # 分工跟着大任务；大任务自己另外选过人的，不跟项目
        inside = privacy.folk(db, project) if db.execute('SELECT by_project FROM tasks WHERE id=?', (parent_id,)).fetchone()[0] else None
    else:
        project, inside = privacy.enter(db, user_id, project)
        inside = None if private else inside   # 自己另外选了人的，比项目更窄，照选的来
    private = private or inside is not None
    cursor = db.execute('''INSERT INTO tasks
        (title,description,category,project,importance,urgency,deadline,requirements,owner_id,created_at,kind,team_size,parent_id,brief,place,private)
        VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)''',
        (title, description, tags[0], project or None, importance, urgency, deadline, requirements, user_id, now(),
         kind, team_size, parent_id, brief, place, int(private)))
    tag_task(db, cursor.lastrowid, user_id, tags, listed=not private)
    if inside is not None:
        if parent_id:
            db.execute('UPDATE tasks SET by_project=1 WHERE id=?', (cursor.lastrowid,))
        else:
            privacy.follow(db, cursor.lastrowid, inside)
    return cursor.lastrowid


def tag_task(db, task_id, user_id, tags, listed=True):
    db.executemany('INSERT INTO task_tags (task_id,tag) VALUES (?,?)', [(task_id, tag) for tag in tags])
    if listed:   # 私密任务的新标签不进团队的标签表，那张表谁都能看
        list_tags(db, user_id, tags)


def list_tags(db, user_id, tags):
    """发布者写了表里没有的标签：加进团队的标签表末尾，之后团队成员可以写说明、合并或删掉。"""
    for tag in tags:
        db.execute('''INSERT OR IGNORE INTO org_tags (name,position,created_by,created_at)
            SELECT ?,COALESCE(MAX(position),0)+1,?,? FROM org_tags''', (tag, user_id, now()))


def pick_people(db, picked):
    """一串成员编号 → 这些人，去掉重复的。"""
    if not picked:
        return []
    current = {row['id']: row for row in roster(db)}
    people = {}
    for raw in picked:
        try:
            uid = int(raw)
        except (TypeError, ValueError):
            raise InvalidAction('选的人不存在。')
        person = current.get(uid)
        if not person:
            raise InvalidAction('选的人不存在。')
        people[uid] = person
    return list(people.values())


def create_task(path, user_id, data, tz=None):
    """tz: the publisher's zone; a deadline typed without an offset means their own wall-clock time."""
    title = required(data, 'title', '标题', 120)
    description = (data.get('description') or '').strip()
    if len(description) > 10000:
        raise InvalidAction('任务说明不能超过 10000 字。')
    requirements = required(data, 'requirements', '交付要求')
    # Older forms and scripts send a single "category"; it simply becomes the first tag.
    tags = parse_tags(data.get('tags') or data.get('category', ''))
    project = (data.get('project') or '').strip()
    importance = data.get('importance')
    urgency = data.get('urgency')
    if not tags:
        raise InvalidAction('至少写一个标签，方便同学找到这个任务。')
    if len(project) > 30:
        raise InvalidAction('项目名不能超过 30 个字。')
    if importance not in IMPORTANCE or urgency not in URGENCY:
        raise InvalidAction('请选择有效的任务分量和紧急程度。')
    deadline = parse_deadline(data.get('deadline'), tz)
    kind = data.get('kind') or 'solo'
    if kind not in ('solo', 'team'):
        raise InvalidAction('请选择小任务或大任务。')
    brief, place = parse_brief(data.get('brief'), kind), parse_place(data.get('place'))
    private = bool(data.get('private'))
    team_size = None
    raw = str(data.get('team_size') or '').strip()
    if kind == 'team' and raw:   # 小任务不限人数，传了也不用
        if not raw.isdigit() or not 2 <= int(raw) <= MAX_TEAM:
            raise InvalidAction(f'大任务想要的人数在 2 到 {MAX_TEAM} 之间，或者不限。')
        team_size = int(raw)
    with connect(path, write=True) as db:
        # 指定谁来做：members 可以多选；小任务也接受旧脚本只传一个 assignee
        picked = list(data.get('members') or [])
        if kind == 'solo' and data.get('assignee'):
            picked.append(data['assignee'])
        people = assignment(db, user_id, picked)
        if team_size and len(people) + bool(data.get('join_self')) > team_size:
            raise InvalidAction('指定的人比想要的人数还多。')
        task_id = insert_task(db, user_id, title, description, requirements, tags, project, importance, urgency, deadline,
                              kind, team_size, brief=brief, place=place, private=private)
        if data.get('join_self'):   # 发布者自己也一起做
            _join(db, db.execute('SELECT * FROM tasks WHERE id=?', (task_id,)).fetchone(), user_id)
            db.execute('INSERT INTO events (task_id,user_id,kind,body,created_at) VALUES (?,?,?,?,?)',
                       (task_id, user_id, 'join', '我也一起做。', now()))
        event = assign_new(db, task_id, user_id, people, publishing=True)
        viewers = [person['id'] for person in pick_people(db, data.get('viewers') or [])]
        if private:
            inside = privacy.folk(db, project)
            if inside is not None:
                privacy.outsiders(db, inside, [*viewers, *(person['id'] for person in people)], project)
            privacy.choose(db, task_id, True, viewers)
        if kind == 'team' and project:
            from . import projects
            projects.claim(db, user_id, project)
            if private and inside is None:   # 给新项目发的第一个大任务：它定了谁能看，项目就跟着
                projects.lead_with(db, user_id, task_id, viewers)
        if kind == 'team' or people or not data.get('join_self'):
            capture(db, 'published', task_id, user_id, event or 0, [p['id'] for p in people])
        return task_id


def assignment(db, user_id, picked):
    people = pick_people(db, picked)
    if any(person['id'] == user_id for person in people):
        raise InvalidAction('不能指定自己，想一起做请加入任务。')
    return people


def assign_new(db, task_id, user_id, people, *, publishing=False):
    """发布或拆分时指定做的人，加入任务并沿用指定提醒。"""
    if not people:
        return
    task = db.execute('SELECT * FROM tasks WHERE id=?', (task_id,)).fetchone()
    for person in people:
        _join(db, task, person['id'])
    if task['kind'] == 'solo' and len(people) == 1:
        body = f'指定 {people[0]["name"]} 来做。'
    else:
        body = '指定 ' + '、'.join(person['name'] for person in people) + ' 一起做。'
    event = db.execute('INSERT INTO events (task_id,user_id,kind,body,created_at) VALUES (?,?,?,?,?)',
                       (task_id, user_id, 'assign', body, now())).lastrowid
    if not publishing:  # 发布时指定的人随新任务一起通知
        capture(db, 'assigned', task_id, user_id, event, [p['id'] for p in people])
    return event


def members_of(db, task_id):
    return [row[0] for row in db.execute('SELECT user_id FROM task_members WHERE task_id=? ORDER BY joined_at,user_id', (task_id,))]


def _join(db, task, user_id):
    """Add someone to a task; the first person in starts it (and fixes whether it counts as a cold task)."""
    if task['by_project']:
        root = db.execute('SELECT project FROM tasks WHERE id=?', (task['parent_id'] or task['id'],)).fetchone()[0]
        privacy.outsiders(db, privacy.folk(db, root) or set(), [user_id], root)
    db.execute('INSERT OR IGNORE INTO task_members (task_id,user_id,joined_at) VALUES (?,?,?)', (task['id'], user_id, now()))
    if task['status'] == 'open':
        db.execute("UPDATE tasks SET status='active', cold=? WHERE id=?", (int(waited_days(task) >= COLD_DAYS), task['id']))


def parent_allows_join(parent, user_id, crew):
    """An existing member needs no extra seat to take a share."""
    if not parent or parent['deleted_at'] or parent['status'] not in ('open', 'active'):
        return False
    return user_id in crew or (parent['deadline'] > now() and
                               (not parent['team_size'] or len(crew) < parent['team_size']))


def _join_parent(db, parent, user_id):
    crew = members_of(db, parent['id']) if parent else []
    if not parent_allows_join(parent, user_id, crew):
        raise InvalidAction('大任务已满、已截止或已交验，不能再通过分工加入。')
    if user_id not in crew:
        _join(db, parent, user_id)
        # 父任务的事件顺序也要能区分发布时被指定和同一秒里后来加入。
        db.execute("INSERT INTO events (task_id,user_id,kind,body,created_at) VALUES (?,?,'join',?,?)",
                   (parent['id'], user_id, '接下分工，加入了大任务。', now()))


def can_step_in(db, task, user_id, members):
    """不用先点加入就能直接交成果：发布者，所属大任务的发布者和一起做大任务的人。人满了、大任务已经完成的照旧不行。"""
    if user_id in members or task['status'] not in ('open', 'active') or task['team_size'] and len(members) >= task['team_size']:
        return False
    if not task['parent_id']:
        return user_id == task['owner_id']
    root = db.execute('SELECT * FROM tasks WHERE id=?', (task['parent_id'],)).fetchone()
    crew = members_of(db, task['parent_id'])
    return parent_allows_join(root, user_id, crew) and (user_id in (task['owner_id'], root['owner_id']) or user_id in crew)


def join_to_hand(db, task, user_id, members):
    """直接动手做了的人（can_step_in）交成果时自动算加入。返回最新的任务和一起做的人。"""
    if not can_step_in(db, task, user_id, members):
        return task, members
    if task['parent_id']:
        _join_parent(db, db.execute('SELECT * FROM tasks WHERE id=?', (task['parent_id'],)).fetchone(), user_id)
    _join(db, task, user_id)
    db.execute('INSERT INTO events (task_id,user_id,kind,body,created_at) VALUES (?,?,?,?,?)',
               (task['id'], user_id, 'join', '加入了，一起做。' if members else '接下了，开始做。', now()))
    return db.execute('SELECT * FROM tasks WHERE id=?', (task['id'],)).fetchone(), members_of(db, task['id'])


def on_own(task, parent, members):
    """只有发布者自己在做、也没有别人能验收：交上来直接算完成。"""
    return members == [task['owner_id']] and not (parent and parent['owner_id'] != task['owner_id'])


def finish(db, task, user_id, body='', credit=None, alone=False):
    """任务完成：给选中的人（默认一起做的每个人）发勋章，关掉没回复的延期申请。
    自己做的不能自己验收；alone 是例外：只有发布者自己在做，没有别人能验收。"""
    members = members_of(db, task['id'])
    if credit is not None:
        pick_people(db, credit)
    people = members if credit is None else [uid for uid in members if uid in set(credit)]
    if not people:
        raise InvalidAction('至少给一个一起做的人发勋章。')
    if set(people) == {user_id} and not alone:
        raise InvalidAction('还有别人一起做，至少也要发给其中一个人。' if len(members) > 1 else '自己做的不能自己验收，等另一位能验收的人来。')
    key = medal_key(task)
    bonus = cold_bonus(key) if task['cold'] else 0
    db.executemany('INSERT INTO honors (task_id,user_id,medal_key,awarded_at,bonus) VALUES (?,?,?,?,?)',
                   [(task['id'], uid, key, now(), bonus) for uid in people])
    db.execute("UPDATE extensions SET status='closed' WHERE task_id=? AND status='pending'", (task['id'],))
    db.execute("UPDATE tasks SET status='done' WHERE id=?", (task['id'],))
    event = db.execute('INSERT INTO events (task_id,user_id,kind,body,created_at) VALUES (?,?,?,?,?)',
                       (task['id'], user_id, 'accept', body or '成果验收通过。', now())).lastrowid
    if user_id not in people:   # 验收也是推进；自己也拿了这枚勋章的不重复给
        from .stages import record
        record(db, task, user_id, kind='check', event_id=event)
    return 'done'


def act(path, task_id, user_id, action, body='', credit=None, people=(), via='web', progress=False):
    """One step of a task: people join (or leave) → anyone in it submits → the publisher accepts, choosing who gets
    the medal (credit: user ids, default everyone in it), or returns it. A small task has no seat limit and claiming
    it is joining it; a big task may cap its seats. A share split off a big task is checked by whoever split it or by
    the big task's publisher, and joining it also joins the big task. Submitting also counts as one delivery
    (people: who did it with you, see stages.py); a task only its own publisher works on is done right away.
    Handing in and accepting return the status the task ends up in."""
    body = body.strip()
    if len(body) > 10000:
        raise InvalidAction('内容不能超过 10000 字。')
    with connect(path, write=True) as db:
        task = db.execute('SELECT * FROM tasks WHERE id=? AND deleted_at IS NULL', (task_id,)).fetchone()
        if not task:
            raise InvalidAction('任务不存在。')
        owner = task['owner_id'] == user_id
        status = task['status']
        team = task['kind'] == 'team'
        members = members_of(db, task_id)
        # 从大任务里拆出来的分工：大任务的发布者也能验收
        parent = db.execute('SELECT * FROM tasks WHERE id=? AND deleted_at IS NULL', (task['parent_id'],)).fetchone() if task['parent_id'] else None
        lead = bool(parent) and parent['owner_id'] == user_id
        if action == 'claim':   # 旧的「认领」：小任务就是加入
            if team:
                raise InvalidAction('大任务是好几个人一起做的，点「加入」。')
            action = 'join'
        if action == 'join':
            if user_id in members:
                raise InvalidAction('你已经在里面了。')
            if parent and parent['status'] == 'done':
                raise InvalidAction('大任务已经完成，这份分工不用再做了。')
            # 分工过了自己的截止，只要大任务还在做就还能接
            running = parent and parent['status'] in ('open', 'active') and parent['deadline'] > now()
            if status not in ('open', 'active') or (task['deadline'] <= now() and not running):
                raise InvalidAction('已经交上去或截止了，不再加人。')
            if task['team_size'] and len(members) >= task['team_size']:
                raise InvalidAction('人已经够了。')
            # 第一个人加入那一刻就定下是不是冷门，之后再怎么退回都不变
            if task['parent_id']:
                _join_parent(db, parent, user_id)
            _join(db, task, user_id)
            body = '加入了，一起做。' if members else '接下了，开始做。'
        elif action == 'leave':
            if user_id not in members or status != 'active':
                raise InvalidAction('只有一起做的人能退出；交上去之后就不能退了。')
            db.execute('DELETE FROM task_members WHERE task_id=? AND user_id=?', (task_id, user_id))
            if len(members) == 1:   # 最后一个人也走了：回到没人做的状态
                db.execute("UPDATE tasks SET status='open' WHERE id=?", (task_id,))
            body = '退出了。'
        elif action == 'submit':
            if body:
                task, members = join_to_hand(db, task, user_id, members)
                status = task['status']
            if user_id not in members or status != 'active' or not body:
                raise InvalidAction('只有一起做的人能提交，成果说明不能为空。')
            if db.execute("SELECT 1 FROM tasks WHERE parent_id=? AND deleted_at IS NULL AND status IN ('active','review')", (task_id,)).fetchone():
                raise InvalidAction('还有拆出去的分工在做，等它们交上来再提交；做得久的大任务，发布者可以先收一期。')
            if any(uid not in members for uid in people):
                raise InvalidAction('只能写上一起做这个任务的人。')
            pick_people(db, people)
            from .stages import record
            record(db, task, user_id, body, people, final=True, via=via)
            event = db.execute('INSERT INTO events (task_id,user_id,kind,body,created_at) VALUES (?,?,?,?,?)',
                               (task_id, user_id, 'submit', body, now())).lastrowid
            if on_own(task, parent, members):
                return finish(db, task, user_id, alone=True)
            db.execute("UPDATE tasks SET status='review' WHERE id=?", (task_id,))
            db.execute("UPDATE extensions SET status='closed' WHERE task_id=? AND status='pending'", (task_id,))
            checkers = reviewers(task['owner_id'], (parent or task)['owner_id'], user_id)
            capture(db, 'review', task_id, user_id, event, checkers)
            return 'review'
        elif action in ('accept', 'return'):
            if not (owner or lead) or status != 'review':
                raise InvalidAction('仅发布者（或大任务的发布者）可验收待验收的任务。')
            if action == 'return' and not body:
                raise InvalidAction('请填写退回原因。')
            if action == 'accept':
                if db.execute("SELECT 1 FROM tasks WHERE parent_id=? AND deleted_at IS NULL AND status IN ('active','review')", (task_id,)).fetchone():
                    raise InvalidAction('还有分工在做或等验收，请先处理这些分工。')
                return finish(db, task, user_id, body, credit)
            db.execute("UPDATE tasks SET status='active' WHERE id=?", (task_id,))
        elif action == 'comment':
            if not body:
                raise InvalidAction('讨论内容不能为空。')
        else:
            raise InvalidAction('未知操作。')
        event = db.execute('INSERT INTO events (task_id,user_id,kind,body,created_at,via) VALUES (?,?,?,?,?,?)',
                           (task_id, user_id, action, body, now(), via if action == 'comment' else '')).lastrowid
        if action == 'return':
            capture(db, 'returned', task_id, user_id, event, [uid for uid in members if uid != user_id])
        if action == 'return' or (action == 'comment' and (progress or via == 'cli')):   # 退回也是验收；命令行写的归在工作记录，就是进展
            from .stages import record
            record(db, task, user_id, kind='check' if action == 'return' else 'log', event_id=event, via=via)


EDITABLE = {'title': '标题', 'brief': '一句话', 'place': '在哪做', 'description': '说明', 'requirements': '交付要求', 'project': '项目', 'tags': '标签', 'private': '谁能看到'}


def edit_task(path, task_id, user_id, data):
    """发布者（分工也可以是大任务的发布者）改任务的文字、项目和标签；分量和紧急程度关系到奖励，不能改。
    只改 data 里给了的几项，原来的文字留在动态里。返回改了哪几项。"""
    with connect(path, write=True) as db:
        task = db.execute('SELECT * FROM tasks WHERE id=? AND deleted_at IS NULL', (task_id,)).fetchone()
        if not task:
            raise InvalidAction('任务不存在。')
        lead = task['parent_id'] and db.execute('SELECT 1 FROM tasks WHERE id=? AND owner_id=?', (task['parent_id'], user_id)).fetchone()
        if task['owner_id'] != user_id and not lead:
            raise InvalidAction('只有发布者能改任务。')
        if task['status'] == 'done':
            raise InvalidAction('已经完成的任务不能再改。')
        changed, before = {}, []
        for field, limit in (('title', 120), ('description', 10000), ('requirements', 10000), ('project', 30)):
            if data.get(field) is None:
                continue
            value = data[field].replace('\r\n', '\n').strip()
            # 说明本来就可以不写；拆出来的分工，要求也可以不写
            if field == 'title' or field == 'requirements' and not task['parent_id']:
                required({field: value}, field, EDITABLE[field], limit)
            if len(value) > limit:
                raise InvalidAction(f'{EDITABLE[field]}不能超过 {limit} 字。')
            if value != (task[field] or '').replace('\r\n', '\n').strip():   # 网页发布时换行存的是 \r\n，别当成改过
                changed[field] = value or (None if field == 'project' else '')
                if task[field]:
                    before.append(f'原来的{EDITABLE[field]}：{task[field]}')
        for field, value in (('brief', data.get('brief')), ('place', data.get('place'))):
            if value is not None:
                value = parse_brief(value, task['kind']) if field == 'brief' else parse_place(value)
                if value != task[field]:
                    changed[field] = value
                    if task[field]:
                        before.append(f'原来的{EDITABLE[field]}：{PLACES.get(task[field], task[field])}')
        if data.get('tags') is not None:
            tags = parse_tags(data['tags'])
            if not tags:
                raise InvalidAction('至少写一个标签，方便同学找到这个任务。')
            old = [row[0] for row in db.execute('SELECT tag FROM task_tags WHERE task_id=? ORDER BY rowid', (task_id,))]
            if set(tags) != set(old):
                changed['tags'] = tags
                before.append('原来的标签：' + '、'.join(old))
                db.execute('DELETE FROM task_tags WHERE task_id=?', (task_id,))
                tag_task(db, task_id, user_id, tags, listed=not task['private'] and not data.get('private') and privacy.folk(db, changed.get('project', task['project'])) is None)
                db.execute('UPDATE tasks SET category=? WHERE id=?', (tags[0], task_id))
        fields = [field for field in changed if field != 'tags']
        if 'project' in changed:
            if task['parent_id']:
                raise InvalidAction('分工跟着大任务的项目走，去大任务里改。')
            if data.get('private') and data.get('whole_project'):
                raise InvalidAction('换项目和「整个项目一起」分两次改：先保存其中一样。')
            changed['project'] = change_project(db, task, user_id, changed['project'], data.get('private') is False) or None
            task = db.execute('SELECT * FROM tasks WHERE id=?', (task_id,)).fetchone()   # 谁能看可能跟着变了
        keep_viewers = task['private'] and data.get('private') and 'viewers' not in data and not task['parent_id']
        if data.get('private') is not None and not keep_viewers:
            was = choose_viewers(db, task, user_id, bool(data['private']), data.get('viewers') or [], data.get('whole_project'))
            if was:
                changed['private'] = data['private']
                before.append(was)
        if fields:
            db.execute(f"UPDATE tasks SET {','.join(field + '=?' for field in fields)} WHERE id=?",
                       [*(changed[field] for field in fields), task_id])
        if changed:
            db.execute('INSERT INTO events (task_id,user_id,kind,body,created_at) VALUES (?,?,?,?,?)',
                       (task_id, user_id, 'edit', '\n\n'.join(['改了' + '、'.join(EDITABLE[field] for field in changed) + '。', *before]), now()))
        return list(changed)


def change_project(db, task, user_id, name, opening=False):
    """换项目：换进私密项目就跟着它；从私密项目里换出来的，还是只给原来那些人看（opening 是写明了要公开）。返回项目名。"""
    name, inside = privacy.enter(db, user_id, name)
    if inside is not None:
        alone = task['private'] and not task['by_project']   # 自己另外选过人的照旧，选的也要是里面的人
        privacy.outsiders(db, inside, crew(db, task['id']) | {person['id'] for person in (privacy.people(db, task['id']) if alone else [])}, name)
        if not alone:
            privacy.follow(db, task['id'], inside)
        if not task['private']:
            from . import attach
            attach.check_secret(db)
    elif task['by_project']:
        db.execute('UPDATE tasks SET by_project=0 WHERE id=? OR parent_id=?', (task['id'], task['id']))
    db.execute('UPDATE tasks SET project=? WHERE id=? OR parent_id=?', (name or None, task['id'], task['id']))
    if task['kind'] == 'team' and name:
        from . import projects
        projects.claim(db, user_id, name)
        if inside is None and task['by_project'] and not opening:   # 换到一个新项目：新项目还是跟着它，只给原来那些人看
            projects.lead_with(db, user_id, task['id'], [person['id'] for person in privacy.people(db, task['id'])])
    return name


def crew(db, task_id):
    """发布和在做这件事的人，连同分工的。"""
    return {row[0] for row in db.execute('''SELECT owner_id FROM tasks WHERE id=:id OR parent_id=:id
        UNION SELECT m.user_id FROM task_members m JOIN tasks t ON t.id=m.task_id WHERE t.id=:id OR t.parent_id=:id''', dict(id=task_id))}


def choose_viewers(db, task, user_id, private, viewers, whole=None):
    """改谁能看到这个任务；返回原来谁能看到，没有变化时返回空。whole 是整个项目要不要一起变；没说的，项目里只有这一个大任务就一起。"""
    if task['parent_id']:
        raise InvalidAction('谁能看到分工，跟着所属的大任务走，去大任务里改。')
    old, inside = privacy.people(db, task['id']), privacy.folk(db, task['project'])
    chosen = [person['id'] for person in pick_people(db, viewers)]
    if inside is not None and (not private or task['by_project'] and {*chosen, *(person['id'] for person in old if person['fixed'])} >= inside):
        privacy.outsiders(db, inside, crew(db, task['id']) | {user_id}, task['project'])   # 外面的人不能这样带进来
        privacy.follow(db, task['id'], inside)   # 私密项目里的「所有人」就是项目里的人
    else:
        privacy.outsiders(db, inside, chosen, task['project']) if inside is not None else None
        privacy.choose(db, task['id'], private, chosen)
    if private and not old and task['kind'] == 'team' and task['project']:
        from . import projects
        projects.lead_with(db, user_id, task['id'], viewers, whole)
    new = privacy.people(db, task['id'])
    if new and not old:
        from . import attach
        attach.check_secret(db)
    if [person['id'] for person in old or ()] == [person['id'] for person in new or ()] and bool(old) == bool(new):
        return ''
    if not new:   # 公开以后，它用的标签也进团队的标签表
        list_tags(db, user_id, [row[0] for row in db.execute(
            'SELECT DISTINCT tag FROM task_tags WHERE task_id IN (SELECT id FROM tasks WHERE id=? OR parent_id=?)', (task['id'], task['id']))])
    return '原来能看到的人：' + ('、'.join(person['name'] for person in old) if old else '所有人')


def clap(path, task_id, user_id):
    """Teammates applaud a finished task once each; the people who did it cannot applaud themselves."""
    with connect(path, write=True) as db:
        task = db.execute('SELECT status FROM tasks WHERE id=? AND deleted_at IS NULL', (task_id,)).fetchone()
        if not task or task['status'] != 'done':
            raise InvalidAction('只能为已完成的任务鼓掌。')
        if user_id in members_of(db, task_id) or db.execute('SELECT 1 FROM honors WHERE task_id=? AND user_id=?',
                                                             (task_id, user_id)).fetchone():
            raise InvalidAction('不能给自己鼓掌。')
        db.execute('INSERT OR IGNORE INTO claps (task_id,user_id,created_at) VALUES (?,?,?)', (task_id, user_id, now()))
        return db.execute('SELECT COUNT(*) FROM claps WHERE task_id=?', (task_id,)).fetchone()[0]


def set_interests(path, user_id, raw):
    """What someone wants to work on, picked from the team's tag list (nobody has to guess what to type)."""
    tags = parse_tags(raw, MAX_INTERESTS, '方向')
    with connect(path, write=True) as db:
        known = {row[0] for row in db.execute('SELECT name FROM org_tags')}
        if any(tag not in known for tag in tags):
            raise InvalidAction('只能从团队的标签表里选方向。')
        db.execute('DELETE FROM interests WHERE user_id=?', (user_id,))
        db.executemany('INSERT INTO interests (user_id,tag) VALUES (?,?)', [(user_id, tag) for tag in tags])
    return tags


def dismiss(path, task_id, user_id):
    """"Not for me": hides the task from this person's picks and lowers similar tags a little."""
    with connect(path, write=True) as db:
        if not db.execute('SELECT 1 FROM tasks WHERE id=? AND deleted_at IS NULL', (task_id,)).fetchone():
            raise InvalidAction('任务不存在。')
        db.execute('INSERT OR IGNORE INTO dismissals (user_id,task_id,created_at) VALUES (?,?,?)', (user_id, task_id, now()))
