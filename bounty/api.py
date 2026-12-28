"""Small bearer-only JSON adapter over existing task services; no separate workflow or permissions."""
import base64
import binascii
from datetime import datetime, timezone
import json
import secrets
import sqlite3
import zlib

from flask import Blueprint, abort, current_app, g, jsonify, request
from werkzeug.exceptions import HTTPException
from . import agenda, archive, attach, cli_auth, dingtalk, discover, extend, jobs, librarian, library, news, notes, private, progress, projects, recap_story, stages, tags, talk, teams, tidy, vault, work, wrapup
from .db import connect, roster
from .honors import IMPORTANCE
from .service import InvalidAction, PLACES, TEAM_TZ, act, clap, create_task, edit_task, now, STATUSES

api = Blueprint('mission_api', __name__, url_prefix='/api/v1')
SHORT_TITLE = 30   # 标题不超过这么多字，就当它本身是一句人话
MACHINE = {f'mission_api.{name}' for name in ('vault_list', 'vault_read', 'vault_alike', 'ask_next', 'ask_step', 'ask_release', 'ask_answer',
           'keeper_next', 'keeper_read', 'keeper_write', 'keeper_stored', 'keeper_gone', 'filing_next', 'filing_text', 'filing_done', 'filing_release',
           'tidy_next', 'tidy_page', 'tidy_done', 'tidy_release',
           'recap_next', 'recap_project', 'recap_done', 'recap_release',
           'job_next', 'job_done', 'job_release')}   # 只给图书管理员用，成员的凭据不行
DAILY = {'mission_api.daily_next', 'mission_api.daily_renew', 'mission_api.daily_done', 'mission_api.daily_release'}
ACTIONS = ('claim', 'join', 'leave', 'submit', 'accept', 'return', 'comment')


def database():
    return current_app.config['DATABASE']


def ok(data, status=200):
    return jsonify(ok=True, data=data), status


def failure(code, message, status):
    return jsonify(ok=False, error=dict(code=code, message=message)), status


@api.before_request
def authenticate():
    header = request.headers.get('Authorization', '')
    provider = current_app.extensions.get('mission_cli_auth')
    token = header[7:] if header.startswith('Bearer ') else ''
    writer = current_app.extensions.get('daily_writer')
    if writer and token.isascii() and secrets.compare_digest(token, writer):
        return None if request.endpoint in DAILY else failure('forbidden', '早报凭据只能领稿、续期、交稿和放回。', 403)
    if request.endpoint in DAILY:
        return failure('unauthorized', '早报未开启或写作凭据不对。', 401)
    if token.startswith(librarian.KEY) or request.endpoint in MACHINE:
        if len(token) > 2048 or not librarian.holds_key(database(), current_app.config['SECRET_KEY'], token):
            return failure('unauthorized', '图书管理员的钥匙不对，或者已经换过了。用 mission librarian-key 重新生成一把。', 401)
        return None if request.endpoint in MACHINE else failure('forbidden', '这把钥匙只能让图书管理员取库里的内容、取问题、交回答、存取附件、整理资料和做交来的活。', 403)
    # Cookie sessions alone never authorize API writes, so cross-site forms cannot act as the CLI.
    g.user = provider['authenticate'](token) if provider and 0 < len(token) <= 2048 else None
    if not g.user:
        return failure('unauthorized', '请运行 mission login 登录，或重新生成命令行访问凭据。', 401)
    for key in ('task_id', 'topic_id', 'delivery_id', 'file_id'):
        if request.view_args and key in request.view_args:
            integer(request.view_args[key], key)
    g.cli_token = token
    private.guard(database())


@api.errorhandler(InvalidAction)
def invalid(error):
    return failure('invalid_action', str(error), 400)


@api.errorhandler(attach.Missing)
def missing(error):
    return failure('http_error', str(error), 404)


@api.errorhandler(attach.Offset)
def offset(error):
    return jsonify(ok=False, error=dict(code='offset', message=str(error), got=error.got), data=dict(got=error.got)), 409


@api.errorhandler(HTTPException)
def http_error(error):
    return failure('http_error', error.description, error.code)


@api.errorhandler(sqlite3.OperationalError)
def database_error(error):
    current_app.logger.exception('API database operation failed')
    return failure('temporarily_unavailable', '操作暂时无法完成；写入可能已生效，请先查询任务再决定是否重试。', 503)


def payload():
    data = request.get_json()
    if not isinstance(data, dict):
        raise InvalidAction('请求正文需要是 JSON 对象。')
    try:
        json.dumps(data, ensure_ascii=False).encode()
    except UnicodeEncodeError:
        raise InvalidAction('里面有不完整的字符（比如半个表情），存不了。去掉再传。')
    return data


def text(data, name, default=''):
    value = data.get(name, default)
    if not isinstance(value, str):
        raise InvalidAction(f'{name} 需要是文字。')
    return value


def integer(value, name, minimum=1, maximum=2**63 - 1):
    try:
        if isinstance(value, bool) or isinstance(value, float):
            raise ValueError()
        number = int(value)
        if not minimum <= number <= maximum:
            raise ValueError()
        return number
    except (ValueError, TypeError, OverflowError):
        raise InvalidAction(f'{name} 需要是 {minimum}–{maximum} 之间的整数。')


def deadline(data, optional=False):
    raw = text(data, 'deadline')
    if optional and not raw:
        return ''
    try:
        moment = datetime.fromisoformat(raw.replace('Z', '+00:00'))
        if moment.tzinfo is None:
            raise ValueError()
        return moment.isoformat()
    except ValueError:
        raise InvalidAction('deadline 需要包含时区，例如 2027-01-20T18:00:00+08:00。')


def task(db, task_id, at=None):
    row = db.execute('''SELECT t.*,o.name owner_name,r.project root_project,
        r.status root_status,r.deadline root_deadline FROM tasks t JOIN users o ON o.id=t.owner_id
        JOIN tasks r ON r.id=COALESCE(t.parent_id,t.id)
        WHERE t.id=? AND t.deleted_at IS NULL''', (task_id,)).fetchone()
    if not row:
        abort(404, description='任务不存在，或者没有开放给你。')
    result = dict(row)
    result['project'] = result.pop('root_project')
    result['tags'] = discover.tags_by_task(db, [task_id])[task_id]
    result['members'] = teams.members_by_task(db, [task_id])[task_id]
    at = at or now()
    result['overdue'] = archive.is_expired(row, at)
    root_status, root_deadline = result.pop('root_status'), result.pop('root_deadline')
    result['archived'] = row['archived_by'] is not None or (root_status != 'done' and root_deadline <= at)
    result['private'] = bool(row['private'])
    if row['private']:
        result['viewers'] = [dict(id=person['id'], name=person['name']) for person in private.current_people(db, task_id)]
    return result


def detail(task_id):
    with connect(database()) as db:
        result = task(db, task_id)
        result['events'] = [dict(r) for r in db.execute('''SELECT e.*,u.name user_name FROM events e
            JOIN users u ON u.id=e.user_id WHERE task_id=? ORDER BY e.id DESC LIMIT 50''', (task_id,))][::-1]
        result['extensions'] = [dict(r) for r in db.execute('SELECT * FROM extensions WHERE task_id=? ORDER BY id', (task_id,))]
        result['deliveries'] = stages.listing(db, task_id)[:50]
        pieces = [dict(r) for r in db.execute('SELECT id,title,status FROM tasks WHERE parent_id=? AND deleted_at IS NULL ORDER BY id', (task_id,))]
        crews = teams.members_by_task(db, [piece['id'] for piece in pieces])
        result['pieces'] = [dict(piece, archived=result['overdue'], archived_by=None, members=crews[piece['id']])
                            for piece in pieces]
        context = library.for_task(db, result, g.user['id'])
        own, big = ((docs_json(db, [context[key]], True)[0] if context[key] else None) for key in ('own', 'big'))
        result['context'] = dict(task=own, big_task=big, project=context['project'], project_docs=docs_json(db, context['docs']))
        result['attachments'] = attach.for_task(db, result, g.user['id'])
    return result


@api.get('/me')
def me():
    with connect(database()) as db:
        return ok(dict(user=dict(g.user), progress=progress.person_progress(db, g.user['id'])))


@api.route('/me/dingtalk', methods=['GET', 'POST'])
def my_dingtalk():
    if not g.user:
        return failure('unauthorized', '请重新登录后再设置手机号。', 401)
    channel = current_app.extensions.get('dingtalk')
    available = bool(channel and any(kind != 'daily' for kind in channel.enabled))
    contacts = current_app.extensions.get('ding_contacts')
    writing = request.method == 'POST'
    if writing:
        data = request.get_json(silent=True)
        if not isinstance(data, dict) or 'mobile' not in data:
            return failure('invalid_action', '请填写手机号，或选择删除。', 400)
        mobile = data['mobile']
        if mobile is not None:
            if not isinstance(mobile, str) or not dingtalk.MOBILE.fullmatch(mobile.strip()):
                return failure('invalid_action', '请填写钉钉绑定的手机号，可带 +，共 6 到 15 位数字。', 400)
            if not available:
                return failure('not_enabled', '本站还没有开启钉钉群通知。', 409)
            mobile = mobile.strip()
    try:
        if not contacts:
            return ok(dict(available=False, masked=None))
        with connect(database()) as db:
            row = db.execute('SELECT identity_id FROM users WHERE id=?', (g.user['id'],)).fetchone()
        if not row or not row[0]:
            raise ValueError
        if writing:
            contacts.save(row[0], mobile)
        else:
            mobile = contacts.read(row[0])
    except (OSError, ValueError, sqlite3.Error):
        return failure('temporarily_unavailable', '手机号暂时无法读写，请稍后再试。', 503)
    return ok(dict(available=available, masked='•••• ' + mobile[-4:] if mobile else None))


@api.post('/logout')
def logout():
    current_app.extensions['mission_cli_auth']['revoke'](g.cli_token)
    return ok(dict(logged_out=True))


@api.get('/members')
def members():
    with connect(database()) as db:
        return ok(roster(db))


@api.get('/tags')
def tag_list():
    with connect(database()) as db:
        return ok(tags.listing(db, g.user['id']))


@api.get('/mine')
def mine():
    def summary(row):
        item = dict(row, archived=bool(row['archived']))
        del item['big_archived_by']
        return item

    with connect(database()) as db:
        return ok({key: [summary(r) for r in rows]
                   for key, rows in discover.my_tasks(db, g.user['id']).items()})


@api.get('/wrapup')
def wrap():
    """该收尾的事：为什么、用哪条命令。"""
    with connect(database()) as db:
        return ok(wrapup.listing(db, g.user['id']))


@api.get('/work')
def workload():
    """大家的工作量；给了 user_id 就列出这个人的每一笔和每枚勋章的来源。"""
    period, user_id = request.args.get('period', 'week'), request.args.get('user_id')
    start = work.since(period, timezone.utc)
    user_id = integer(user_id, 'user_id') if user_id else None
    work.settle_medals(database())
    keep = ('kind', 'label', 'at', 'title', 'task_id', 'note_id', 'line', 'xp')
    with connect(database()) as db:
        if user_id:
            data = work.one(db, user_id, g.user['id'], start)
            if not data:
                raise InvalidAction('没有这个成员。')
            return ok(dict(period=period, person=data['person'], tally=data['tally'], xp=data['xp'],
                           entries=[{key: row[key] for key in keep} for row in data['rows'][:200]], entries_total=len(data['rows']),
                           medals=[dict({key: medal[key] for key in ('name', 'at', 'whole', 'title', 'task_id', 'by', 'praise')},
                                        sources=[{key: row[key] for key in keep} for row in medal['parts']]) for medal in data['medals']]))
        data = work.everyone(db, g.user['id'], start)
    return ok(dict(period=period, people=[dict({key: p[key] for key in ('id', 'name', 'total', 'tally', 'xp', 'open', 'late')},
                                               medals={key: n for key, n in p['medals']}) for p in data['people']],
                   idle=[dict(id=p['id'], name=p['name'], open=p['open'], late=p['late']) for p in data['idle']]))



def project_json(db, name):
    here = projects.about(db, g.user['id'], name)
    if not here:
        abort(404, description='没有这个项目，或者没有开放给你。')
    return here


@api.get('/projects')
def project_list():
    with connect(database()) as db:
        return ok(dict(projects=projects.names(db, g.user['id'])))


@api.get('/project')
def project_show():
    """一个项目的全部：谁能看、还开着的任务、资料有哪些。brief=1 只要谁能看。"""
    with connect(database()) as db:
        here = project_json(db, request.args.get('name', ''))
        if request.args.get('brief') == '1':
            return ok(dict(project=here))
        rows = [dict(row) for row in db.execute(f'''SELECT t.id,t.title,t.brief,t.kind,t.status,t.deadline,o.name owner_name FROM tasks t JOIN users o ON o.id=t.owner_id
            WHERE t.parent_id IS NULL AND t.deleted_at IS NULL AND t.archived_by IS NULL AND t.status<>'done' AND t.project=? AND {private.see(db, g.user['id'])} ORDER BY t.kind<>'team',t.deadline''', (here['name'],))]
        crews = teams.members_by_task(db, [row['id'] for row in rows])
        return ok(dict(project=here, tasks=[dict(row, members=[person['name'] for person in crews[row['id']]]) for row in rows],
                       docs=docs_json(db, library.listing(db, g.user['id'], here['name']))))


@api.post('/project')
def project_level():
    """整个项目谁能看：private 和 viewers，和任务的写法一样；任务和资料一起变。"""
    data = payload(); who = who_sees(data); name = text(data, 'name')
    if not who:
        raise InvalidAction('写上谁能看：private 是 true 或 false，viewers 是另外选的人（整份名单）。')
    changed = projects.set_level(database(), g.user['id'], name, who['private'], who['viewers'] if 'viewers' in data else None,
                                 text(data, 'was') if data.get('was') is not None else None)
    with connect(database()) as db:
        return ok(dict(project=project_json(db, name), changed=changed))


@api.get('/activity')
def activity():
    """Latest visible IDs only. Looking for changes must not mark topics read."""
    project = request.args.get('project', '').strip()
    if not project or len(project) > 30:
        raise InvalidAction('请填写项目名，最多 30 个字。')
    limit = integer(request.args.get('limit', '100'), 'limit', maximum=100)
    offset = integer(request.args.get('offset', '0'), 'offset', minimum=0)
    viewer = g.user['id']
    with connect(database()) as db:
        # Read permissions and activity from the same snapshot. Pieces follow their root project.
        db.execute('BEGIN')
        rows = db.execute(f'''WITH scoped AS (
                SELECT t.id,t.kind,t.parent_id FROM tasks t
                JOIN tasks r ON r.id=COALESCE(t.parent_id,t.id)
                WHERE r.project=:project AND r.deleted_at IS NULL AND t.deleted_at IS NULL
                    AND {private.see(db, viewer)}
            )
            SELECT s.kind,s.id,s.parent_id,COALESCE(MAX(e.id),0) last_id
                FROM scoped s LEFT JOIN events e ON e.task_id=s.id GROUP BY s.id
            UNION ALL
            SELECT 'topic',t.id,t.task_id,(SELECT MAX(p.id) FROM posts p WHERE p.topic_id=t.id)
                FROM topics t WHERE {talk.opened(db, viewer)} AND
                    (t.task_id IN (SELECT id FROM scoped) OR
                     (t.task_id IS NULL AND instr(t.title,:project)>0))
            ORDER BY 1,2 LIMIT :size OFFSET :offset''',
            dict(project=project, me=viewer, size=limit+1, offset=offset)).fetchall()
    return ok(dict(items=[dict(row) for row in rows[:limit]],
                   next_offset=offset+limit if len(rows)>limit else None))


def task_filters(at, *, calendar=False, default_limit='50'):
    limit = integer(request.args.get('limit', default_limit), 'limit', maximum=100)
    offset = integer(request.args.get('offset', '0'), 'offset', minimum=0)
    clauses, values = ['t.deleted_at IS NULL'], []
    archived = request.args.get('archived', 'all' if calendar else '')
    if archived in ('1', 'true'):
        clauses.append("(t.archived_by IS NOT NULL OR (r.status<>'done' AND r.deadline<=?))"); values.append(at)
    elif archived in ('0', 'false', ''):
        if not archived and request.args.get('q', '').strip():
            clauses.append("(t.archived_by IS NOT NULL OR r.status='done' OR r.deadline>?)")
        else:
            clauses.append("(t.archived_by IS NULL AND (r.status='done' OR r.deadline>?))")
        values.append(at)
    elif archived != 'all':
        raise InvalidAction('archived 请选择 1、0 或 all。')
    for key, allowed in [('status', STATUSES), ('kind', ('solo', 'team')), ('place', PLACES), ('importance', IMPORTANCE)]:
        value = request.args.get(key)
        if value:
            if value not in allowed:
                raise InvalidAction(f'{key} 无效。')
            clauses.append(f't.{key}=?'); values.append(value)
    for key in ('owner_id', 'parent_id'):
        if request.args.get(key):
            clauses.append(f't.{key}=?'); values.append(integer(request.args[key], key))
    if not calendar and not any(request.args.get(key) for key in ('parent_id', 'owner_id', 'assignee_id')):
        clauses.append('t.parent_id IS NULL')   # 浏览时不列大任务拆出来的分工；按大任务或按人查时照常列
    if request.args.get('assignee_id'):   # 谁在做（加入了的）
        clauses.append('t.id IN (SELECT task_id FROM task_members WHERE user_id=?)')
        values.append(integer(request.args['assignee_id'], 'assignee_id'))
    if request.args.get('project'):
        clauses.append('r.project=?')
        values.append(request.args['project'])
    if request.args.get('tag'):
        clauses.append('t.id IN (SELECT task_id FROM task_tags WHERE tag=?)'); values.append(request.args['tag'])
    if request.args.get('q'):
        clauses.append('(t.title LIKE ? OR t.brief LIKE ? OR t.description LIKE ?)'); values.extend(['%' + request.args['q'] + '%'] * 3)
    return clauses, values, limit, offset


@api.get('/tasks/calendar')
def task_calendar():
    if request.blueprint == api.name:
        return dated(agenda.calendar, TEAM_TZ)
    return dated(agenda.calendar, g.tz, hue=project_hue)


def project_hue(project):
    return current_app.jinja_env.globals['tag_look'](project or '其他任务')['hue']


def task_flow():
    """网页日历的月视图，只给浏览器会话。"""
    return dated(agenda.flow, g.tz, default_limit='100', hue=project_hue)


def task_crew():
    """网页日历的「看人」，只给浏览器会话。"""
    return dated(agenda.crew, g.tz, hue=project_hue)


def dated(read, tz, default_limit='50', **more):
    # 网页使用本站会话和浏览器时区。/api/v1 仍只接受 CLI 凭据，不受浏览器 cookie 影响。
    if not g.user:
        return failure('unauthorized', '请先登录再看任务日历。', 401)
    try:
        with connect(database()) as db:
            at = agenda.now()
            return ok(read(db, g.user['id'], request.args, task_filters(at, calendar=True, default_limit=default_limit),
                           default_tz=tz, at=at, **more))
    except InvalidAction as error:
        return invalid(error)


@api.get('/tasks')
def task_list():
    at = now()
    clauses, values, limit, offset = task_filters(at)
    with connect(database()) as db:
        source = ' FROM tasks t JOIN tasks r ON r.id=COALESCE(t.parent_id,t.id) WHERE '
        source += ' AND '.join([*clauses, 'r.deleted_at IS NULL', private.see(db, g.user['id'])])
        total = db.execute('SELECT COUNT(*)' + source, values).fetchone()[0]
        ids = [r[0] for r in db.execute('SELECT t.id' + source + ' ORDER BY t.id DESC LIMIT ? OFFSET ?',
                                      [*values, limit, offset])]
        items = [task(db, task_id, at) for task_id in ids]
    return ok(dict(items=items, total=total, limit=limit, offset=offset,
                   next_offset=offset + len(items) if offset + len(items) < total else None))


@api.get('/tasks/<int:task_id>')
def task_detail(task_id):
    return ok(detail(task_id))


@api.get('/tasks/<int:task_id>/events')
def events(task_id):
    after = integer(request.args.get('after', '0'), 'after', minimum=0)
    limit = integer(request.args.get('limit', '50'), 'limit', maximum=100)
    with connect(database()) as db:
        task(db, task_id)
        items = [dict(r) for r in db.execute('''SELECT e.*,u.name user_name FROM events e
            JOIN users u ON u.id=e.user_id WHERE task_id=? AND e.id>? ORDER BY e.id LIMIT ?''', (task_id, after, limit + 1))]
    more = len(items) > limit; items = items[:limit]
    return ok(dict(items=items, next_after=items[-1]['id'] if more else None))


def tag_text(data):
    raw = data.get('tags', '')
    if isinstance(raw, list) and all(isinstance(tag, str) for tag in raw):
        raw = ' '.join(raw)
    if not isinstance(raw, str):
        raise InvalidAction('tags 需要是文字或文字数组。')
    return raw


def assignees(data):
    selected = data.get('members', [])
    if not isinstance(selected, list):
        raise InvalidAction('members 需要是成员编号数组。')
    ids = [integer(uid, 'members') for uid in selected]
    if data.get('assignee') is not None:
        ids.append(integer(data['assignee'], 'assignee'))
    return ids


@api.post('/tasks')
def publish():
    data = payload()
    fields = ('title', 'description', 'requirements', 'project', 'importance', 'urgency', 'kind', 'brief', 'place')
    values = {key: text(data, key) for key in fields if key in data}
    for key, value in dict(kind='solo', importance='standard', urgency='normal').items():
        values.setdefault(key, value)
    values.update(tags=tag_text(data), deadline=deadline(data))
    if data.get('team_size') is not None:
        values['team_size'] = str(integer(data['team_size'], 'team_size'))
    values['members'] = assignees(data)
    if 'join_self' in data and not isinstance(data['join_self'], bool):
        raise InvalidAction('join_self 需要是 true 或 false。')
    values['join_self'] = '1' if data.get('join_self') else ''
    values.update(who_sees(data))
    say_it_plainly(values['title'], values.get('brief'))
    files = attach.numbers(data.get('attachments', []))
    attach.ready(database(), g.user['id'], files, bool(values.get('private')))
    with connect(database()) as db:
        open_before = private.folk(db, values.get('project')) is None
    task_id = create_task(database(), g.user['id'], values, timezone.utc)
    return ok(dict(carrying(files, task_id), **whole(task_id, open_before)), 201)


def whole(task_id, open_before):
    """这一下把整个项目也定成私密了，就说出来：TA 写的可能只是一个任务。"""
    with connect(database()) as db:
        task = db.execute('SELECT project,by_project FROM tasks WHERE id=?', (task_id,)).fetchone()
    return dict(whole_project=task['project']) if open_before and task['by_project'] else {}


def carrying(files, task_id):
    """任务建好后挂上附件；挂不上也不拆任务，在返回里说一声。"""
    trouble = attach.bind_new(database(), g.user['id'], files, task_id)
    return dict(detail(task_id), **(dict(attachments_error=trouble) if trouble else {}))


def who_sees(data):
    """private 和 viewers：给了名单就是私密的；只改名单或只改公开与否都行。什么都没给，返回空。"""
    if 'private' in data and not isinstance(data['private'], bool):
        raise InvalidAction('private 需要是 true 或 false。')
    if 'private' not in data and 'viewers' not in data:
        return {}
    viewers = people(data, 'viewers')
    if viewers and data.get('private') is False:
        raise InvalidAction('公开的不用写 viewers；要限定谁能看，就把 private 设成 true。')
    return dict(private=data.get('private', True), viewers=viewers)


def say_it_plainly(title, brief):
    """AI 写的标题常常是给自己看的；太长时要再给一句人话，页面上先显示这一句。标题本身够短就不用。"""
    if len(title.strip()) > SHORT_TITLE and not (brief or '').strip():
        raise InvalidAction(f'标题缩到 {SHORT_TITLE} 字以内，或者用 brief 再写一句给人看的话：要做什么、做完是什么样，不带编号、代码名和路径。')


@api.post('/tasks/<int:task_id>/actions')
def action(task_id):
    data = payload(); name = text(data, 'action')
    if name not in ACTIONS:
        raise InvalidAction('action 无效。')
    act(database(), task_id, g.user['id'], name, text(data, 'body'), credited(data), people(data, 'people'), 'cli')
    return ok(with_next(rewarded(task_id) if name in ('submit', 'comment', 'return') else detail(task_id)))


def with_next(result):
    """写完这一笔之后，下一步做什么才能把任务关掉。"""
    with connect(database()) as db:
        return dict(result, next=wrapup.hint(db, result['id'], g.user['id']))


def credited(data):
    return people(data, 'credit') if data.get('credit') is not None else None


def rewarded(task_id):
    """任务详情，加上刚交的这一次得到哪种勋章的碎片、攒到第几块。"""
    with connect(database()) as db:
        reward = stages.receipt(db, task_id, g.user['id'])
    return dict(detail(task_id), reward=reward)


@api.post('/tasks/<int:task_id>/deliveries')
def deliver(task_id):
    data = payload()
    stages.deliver(database(), task_id, g.user['id'], text(data, 'body'), people(data, 'people'), 'cli')
    return ok(with_next(rewarded(task_id)), 201)


@api.post('/tasks/<int:task_id>/close')
def close(task_id):
    data = payload()
    stages.close(database(), task_id, g.user['id'], text(data, 'body'), credited(data))
    return ok(detail(task_id))


@api.post('/tasks/<int:task_id>/phase')
def phase(task_id):
    data = payload()
    follow = stages.settle(database(), task_id, g.user['id'], text(data, 'body'), deadline(data), credited(data), timezone.utc)
    return ok(detail(follow), 201)


@api.patch('/tasks/<int:task_id>')
def edit(task_id):
    data = payload()
    values = {key: text(data, key) for key in ('title', 'brief', 'place', 'description', 'requirements', 'project') if key in data}
    if 'tags' in data:
        values['tags'] = tag_text(data)
    values.update(who_sees(data))
    if 'viewers' not in data:
        values.pop('viewers', None)  # 省略名单时，已有私密任务不重新授权
    if data.get('whole_project') is not None:
        if not isinstance(data['whole_project'], bool):
            raise InvalidAction('whole_project 需要是 true 或 false。')
        values['whole_project'] = data['whole_project']
    with connect(database()) as db:
        task = db.execute('SELECT project,by_project,parent_id FROM tasks WHERE id=?', (task_id,)).fetchone()
        open_before = private.folk(db, values.get('project', task['project'])) is None
    if values.get('private') is False and task['by_project'] and not task['parent_id'] and 'project' not in values:
        raise InvalidAction(f"这个任务跟着「{task['project']}」走，项目是私密的。要公开就改整个项目（mission project {task['project']} --public），或者先把它挪出这个项目。")
    if not values:
        raise InvalidAction('写上要改的内容：title、brief、place、description、requirements、project、tags、private 或 viewers。')
    edit_task(database(), task_id, g.user['id'], values)
    return ok(dict(detail(task_id), **whole(task_id, open_before)))


@api.post('/tasks/<int:task_id>/extensions/<move>')
def extension(task_id, move):
    data = payload(); note = text(data, 'body')
    if move == 'ask':
        extend.ask(database(), task_id, g.user['id'], deadline(data), note, timezone.utc)
    elif move == 'push':
        extend.push(database(), task_id, g.user['id'], deadline(data), note, timezone.utc)
    elif move in ('approve', 'reject'):
        extend.decide(database(), task_id, g.user['id'], move == 'approve', note)
    else:
        abort(404, description='延期操作不存在。')
    return ok(detail(task_id))


@api.post('/tasks/<int:task_id>/pieces')
def split(task_id):
    data = payload()
    values = {key: text(data, key) for key in ('title', 'brief', 'place', 'note', 'tag', 'kind')}
    say_it_plainly(values['title'], values['brief'])
    values['deadline'] = deadline(data, optional=True)
    values['members'] = assignees(data)
    files = attach.numbers(data.get('attachments', []))
    attach.ready(database(), g.user['id'], files, big=task_id)
    piece_id = teams.split(database(), task_id, g.user['id'], values, timezone.utc)
    return ok(carrying(files, piece_id), 201)


@api.post('/tasks/<int:task_id>/archive', defaults={'archived': True})
@api.post('/tasks/<int:task_id>/unarchive', defaults={'archived': False})
def archive_task(task_id, archived):
    archive.set_archived(database(), task_id, g.user['id'], archived)
    return ok(detail(task_id))


@api.delete('/tasks/<int:task_id>')
def delete_task(task_id):
    title, _ = archive.soft_delete(database(), task_id, g.user['id'])
    return ok(dict(deleted=True, task_id=task_id, title=title, trash_days=archive.TRASH_DAYS))


@api.post('/tasks/<int:task_id>/restore')
def restore_task(task_id):
    archive.restore(database(), task_id, g.user['id'])
    return ok(detail(task_id))


@api.post('/tasks/<int:task_id>/clap')
def applaud(task_id):
    return ok(dict(claps=clap(database(), task_id, g.user['id'])))


def people(data, name='to'):
    ids = data.get(name, [])
    if not isinstance(ids, list):
        raise InvalidAction(f'{name} 需要是成员编号数组。')
    return [integer(uid, name) for uid in ids]


def thread(topic_id, after=0, limit=-1):
    with connect(database()) as db:
        item = talk.topic(db, topic_id, g.user['id'])
        if not item:
            abort(404, description='话题不存在。')
        rows = talk.posts(db, topic_id, after, limit + 1 if limit > 0 else -1)
    more = 0 < limit < len(rows); rows = rows[:limit] if limit > 0 else rows
    if rows and rows[-1]['id'] > item['last_read']:
        talk.mark_read(database(), g.user['id'], topic_id, rows[-1]['id'])
    return dict(topic=item, posts=rows, next_after=rows[-1]['id'] if more else None)


@api.get('/inbox')
def inbox():
    after = integer(request.args.get('after', '0'), 'after', minimum=0)
    limit = integer(request.args.get('limit', '50'), 'limit', maximum=100)
    with connect(database()) as db:
        # The cursor is read first and bounds the items, so a poller resuming from it never skips a post.
        upto = talk.cursor(db)
        return ok(dict(items=talk.inbox(db, g.user['id'], after, upto, limit), cursor=upto))


@api.get('/news')
def whats_new():
    """寄合新帖加上任务、到期和手帳的动静；/inbox 只有寄合，留给旧版命令行。"""
    limit = integer(request.args.get('limit', '50'), 'limit', maximum=100)
    with connect(database()) as db:
        db.execute('BEGIN')   # cursor 和内容出自同一刻，下次接着问不会漏
        return ok(news.since(db, g.user['id'], request.args.get('after', ''), limit))


@api.get('/talk')
def topics():
    limit = integer(request.args.get('limit', '30'), 'limit', maximum=100)
    offset = integer(request.args.get('offset', '0'), 'offset', minimum=0)
    task_id = integer(request.args['task_id'], 'task_id') if request.args.get('task_id') else None
    mine = request.args.get('mine', '') not in ('', '0', 'false')
    with connect(database()) as db:
        return ok(talk.listing(db, g.user['id'], request.args.get('q', '')[:100], task_id, mine, limit, offset))


@api.post('/talk')
def open_topic():
    data = payload()
    task_id = integer(data['task_id'], 'task_id') if data.get('task_id') is not None else None
    topic_id, _ = talk.start(database(), g.user['id'], text(data, 'title'), text(data, 'body'), task_id, people(data), 'cli')
    return ok(thread(topic_id), 201)


@api.get('/talk/<int:topic_id>')
def topic_detail(topic_id):
    limit = integer(request.args.get('limit', '50'), 'limit', maximum=100)
    after = integer(request.args.get('after', '0'), 'after', minimum=0)
    if request.args.get('unread', '') not in ('', '0', 'false'):
        with connect(database()) as db:
            item = talk.topic(db, topic_id, g.user['id'])
        after = max(after, item['last_read']) if item else after
    return ok(thread(topic_id, after, limit))


@api.post('/talk/<int:topic_id>/posts')
def answer(topic_id):
    data = payload()
    with connect(database()) as db:
        if not talk.topic(db, topic_id, g.user['id']):
            abort(404, description='话题不存在。')
    post_id, _ = talk.reply(database(), topic_id, g.user['id'], text(data, 'body'), people(data), 'cli')
    with connect(database()) as db:
        post = talk.posts(db, topic_id, post_id - 1, 1)[0]
    return ok(dict(topic_id=topic_id, post=post), 201)


# ---------------- 资料库 ----------------
def docs_json(db, docs, body=False):
    keep, said = ('id', 'title', 'folder', 'task_id', 'rev', 'size', 'writer', 'updated_at', 'body' if body else 'head'), library._who(db, docs)
    about = tidy.states(db, docs)
    return [dict({key: doc[key] for key in keep}, project=doc['shelf'], ai=doc['via'] == 'cli', closed=said[doc['id']]['closed'] and not said[doc['id']]['follows'], seen_by=said[doc['id']]['text'],
                 tidy=dict(state=about[doc['id']]['state'], text=about[doc['id']]['text']), **{key: about[doc['id']][key] for key in ('made', 'source', 'file', 'file_name')}) for doc in docs]


def audience(data):
    """给谁看：(closed, people)。没说就都是 None：新写的当全员，改旧的不动。只写了 people 就当只给主负责人和他们。"""
    to = data.get('to')
    if to not in (None, 'all', 'leads'):
        raise InvalidAction('to 只能是 all（全员）或 leads（主负责人）。')
    if to is None and data.get('people') is None:
        return None, None
    return to != 'all', people(data, 'people') if data.get('people') is not None else []


def body_text(data):
    """正文；长的可以压缩了再传（gzip 后 base64，写在 body_gz）。"""
    if data.get('body_gz') is None:
        return text(data, 'body')
    try:
        unpack, most = zlib.decompressobj(31), library.BODY_LIMIT * 4
        found = unpack.decompress(base64.b64decode(text(data, 'body_gz'), validate=True), most + 1)
        if len(found) > most:
            raise InvalidAction(f'正文不能超过 {library.BODY_LIMIT} 字，分成几篇再传。')
        if not unpack.eof or unpack.unused_data:   # 断了的，和后面还接着一段的
            raise ValueError
        return found.decode()
    except (ValueError, binascii.Error, zlib.error) as error:
        if isinstance(error, InvalidAction):
            raise
        raise InvalidAction('body_gz 解不开，要先 gzip 再 base64。')


@api.get('/docs')
def doc_list():
    task_id = integer(request.args['task_id'], 'task_id') if request.args.get('task_id') else None
    with connect(database()) as db:
        rows = library.listing(db, g.user['id'], request.args.get('project'), request.args.get('q', '')[:100], task_id,
                               request.args.get('shelved') == '1', at=request.args.get('at', ''))
        return ok(dict(docs=docs_json(db, rows)))


@api.get('/docs/rules')
def doc_rules():
    return ok(library.rules())


@api.get('/docs/table')
def doc_table():
    where = [item.replace('：', ':', 1) for item in request.args.getlist('where')]
    if any(':' not in item for item in where):
        raise InvalidAction('条件写成「属性:值」，例如 状态:在做。')
    with connect(database()) as db:
        return ok(library.table(db, g.user['id'], request.args.get('at', ''), where, request.args.get('sort', '')))


@api.post('/docs/read')
def doc_read():
    """一次读好几篇；看不到的不说，装不下的放在 more。"""
    data = payload(); ids = people(data, 'ids'); full = data.get('brief') is not True   # brief 只要在不在、在哪儿
    if len(ids) > 100:
        raise InvalidAction('一次最多读 100 篇。')
    with connect(database()) as db:
        def load(doc_id):
            doc = library.get(db, doc_id, g.user['id'])
            return doc and dict(docs_json(db, [doc], full)[0], shelved=bool(doc['shelved_at']), **(dict(guide=tidy.guide(db, doc_id)) if full else {}))
        docs, more = vault.fill(list(dict.fromkeys(ids)), load, 'body' if full else 'head')
        return ok(dict(docs=docs, more=more))


@api.get('/docs/<int:doc_id>')
def doc_show(doc_id):
    rev = integer(request.args['rev'], 'rev') if request.args.get('rev') else None
    with connect(database()) as db:
        doc = library.get(db, doc_id, g.user['id'], rev)
        if not doc:
            abort(404, description='这篇资料不存在，或者没有开放给你。')
        about = tidy.of(db, doc, g.user['id'])
        entry = dict(docs_json(db,[doc],True)[0], latest=doc['latest'], shelved=bool(doc['shelved_at']),
                     guide=about['guide'], pages=about['pages'])
        if doc['daily_item_id'] is not None and doc['latest']==doc['rev']:
            from . import daily_library
            entry['reading'] = daily_library.data(db,doc)
        return ok(dict(doc=entry,revs=library.history(db,doc_id)))


def doc_receipt(doc_id, status=200, **more):
    with connect(database()) as db:
        doc = library.get(db, doc_id, g.user['id'])   # 刚把自己也去掉了就看不到了
        return ok(dict(doc=docs_json(db, [doc])[0] if doc else dict(id=doc_id), saved=True, **more), status)


@api.post('/docs')
def doc_save():
    data = payload()
    number = lambda key: integer(data[key], key) if data.get(key) is not None else None
    closed, chosen = audience(data)
    if isinstance(data.get('rev'), str):   # 旧机器端把清单里的版本原样带回来，后面可能接着导读的记号
        data['rev'] = data['rev'].split('-')[0]
    if data.get('file') is not None:   # 带原件的：新建一篇，或者给那篇换一份
        return doc_receipt(attach.enclose(database(), g.user['id'], number('file'), data.get('title') and text(data, 'title'), data.get('project') and text(data, 'project'),
                                          text(data, 'folder') if data.get('folder') is not None else None, closed, chosen, number('id'), number('rev')), 201)
    return doc_receipt(library.save(database(), g.user['id'], body_text(data), data.get('title'), data.get('project'), number('task_id'),
                                    number('id'), number('rev'), 'cli', text(data, 'folder'), closed, chosen), 201)


@api.post('/docs/share')
def doc_share():
    data = payload()
    closed, chosen = audience(data)
    if closed is None:
        raise InvalidAction('写上给谁看：to 是 all 或 leads，也可以用 people 点名。')
    ids = people(data, 'ids')
    changed = library.share(database(), g.user['id'], ids, closed, chosen)
    with connect(database()) as db:
        docs = [doc for doc in (library.get(db, doc_id, g.user['id']) for doc_id in dict.fromkeys(ids)) if doc]
        return ok(dict(changed=len(changed), docs=[dict(doc, changed=doc['id'] in changed) for doc in docs_json(db, docs)]))


@api.post('/docs/tidy')
def doc_tidy():
    data = payload()
    if not isinstance(data.get('how'), str):
        raise InvalidAction('写上 how：ask（请图书管理员整理）、never（不用整理）或留空（自动）。')
    changed = tidy.choose(database(), g.user['id'], people(data, 'ids'), data['how'])
    with connect(database()) as db:
        return ok(dict(docs=docs_json(db, [doc for doc in (library.get(db, doc_id, g.user['id']) for doc_id in changed) if doc])))


@api.post('/docs/<int:doc_id>/move')
def doc_move(doc_id):
    data = payload()
    values = {key: text(data, key) for key in ('project', 'folder', 'title') if data.get(key) is not None}
    if not values:
        raise InvalidAction('写上要改的：project、folder 或 title。')
    linked = library.move(database(), g.user['id'], doc_id, **values)
    return doc_receipt(doc_id, linked=[dict(id=doc['id'], title=doc['name']) for doc in linked])


@api.post('/docs/<int:doc_id>/shelve')
def doc_shelve(doc_id):
    away, pages = payload().get('away', True), payload().get('pages', False)
    if not isinstance(away, bool) or not isinstance(pages, bool):
        raise InvalidAction('away 和 pages 只能是 true 或 false。')
    library.shelve(database(), g.user['id'], doc_id, away, pages)
    return ok(dict(id=doc_id, shelved=away))


@api.get('/leads')
def lead_list():
    with connect(database()) as db:
        ids = {row[0] for row in db.execute('SELECT user_id FROM leads')}
        return ok(dict(leads=[p for p in roster(db) if p['id'] in ids], lead=g.user['id'] in ids))


@api.post('/leads')
def lead_set():
    library.set_leads(database(), g.user['id'], people(payload(), 'ids'))
    return lead_list()


def ask_json(row):
    return {key: row[key] for key in ('id', 'thread_id', 'question', 'project', 'state', 'trail', 'answer', 'closed', 'sources', 'model', 'user_name', 'created_at', 'answered_at')}


@api.get('/asks')
def ask_list():
    with connect(database()) as db:
        rows = librarian.recent(db, g.user['id'], integer(request.args.get('limit', '20'), 'limit', maximum=100))
        return ok(dict(asks=[dict(ask_json(row), more=row['more']) for row in rows], online=librarian.online(db)))


def ask_reply(ask_id, status=200):
    with connect(database()) as db:
        row = librarian.one(db, ask_id, g.user['id'])
        if not row:
            abort(404, description='没有这个问题。')
        return ok(dict(ask=ask_json(row), online=librarian.online(db)), status)


@api.get('/asks/<int:ask_id>')
def ask_show(ask_id):
    return ask_reply(ask_id)


@api.post('/asks')
def ask_new():
    data = payload()
    after = integer(data['after'], 'after') if data.get('after') is not None else None
    return ask_reply(librarian.ask(database(), g.user['id'], text(data, 'question'), text(data, 'project'), 'cli', after), 201)


# ---------------- 交给图书管理员的活：只看得到自己交的 ----------------
def job_reply(job_id, status=200):
    with connect(database()) as db:
        item = jobs.one(db, job_id, g.user['id'])
        if not item:
            abort(404, description='没有这件活，或者结果已经过期清掉了。')
        return ok(dict(job=item, online=librarian.online(db), able=jobs.able(db)), status)


@api.get('/jobs')
def job_list():
    ids = [integer(one, 'ids') for one in request.args['ids'].split(',')[:jobs.WAITING]] if request.args.get('ids') else None
    with connect(database()) as db:
        rows = jobs.listing(db, g.user['id'], ids, integer(request.args.get('limit', str(jobs.WAITING if ids else 20)), 'limit', maximum=100))
        return ok(dict(jobs=rows, online=librarian.online(db), able=jobs.able(db)))


@api.get('/jobs/<int:job_id>')
def job_show(job_id):
    return job_reply(job_id)


@api.post('/jobs')
def job_new():
    data = payload()
    return job_reply(jobs.send(database(), g.user['id'], text(data, 'wish'), body_text(data), text(data, 'name'), data.get('schema'), data.get('think') is True), 201)


@api.delete('/jobs/<int:job_id>')
def job_drop(job_id):
    jobs.drop(database(), g.user['id'], job_id)
    return ok(dict(id=job_id, dropped=True))


@api.post('/librarian/key')
def librarian_key():
    with connect(database()) as db:
        if not library.is_lead(db, g.user['id']):
            raise InvalidAction('只有主负责人能换图书管理员的钥匙。' if library.leads(db) else '还没有主负责人，先在服务器上用 python manage.py leads 名字 定下来。')
    return ok(dict(key=librarian.new_key(database(), current_app.config['SECRET_KEY'])), 201)


# 下面几个给有模型的机器用，凭图书管理员的钥匙：取清单、取内容、交回相近的；取一个问题、记进度、放回去、交回答
@api.post('/vault/list')
def vault_list():
    with connect(database()) as db:
        db.execute('BEGIN')   # 名单、任务和资料出自同一刻
        return ok(vault.listing(db, payload().get('known')))


@api.post('/vault/read')
def vault_read():
    wanted = vault.tidy(payload().get('want'), 100)
    with connect(database()) as db:
        return ok(vault.read(db, wanted))


@api.post('/vault/alike')
def vault_alike():
    data = payload()
    return ok(dict(pairs=vault.connect_alike(database(), data.get('pairs'), data.get('add') is True)))


def _on_claim(job):
    """机器让出手里的那一步，只在确实领到问题时执行。"""
    if not isinstance(job, dict) or not (turn := text(job, 'turn')):
        raise InvalidAction('handoff 需要带上本次领取的 turn。')
    if job.get('kind') == 'filing':
        number = integer(job.get('id'), 'id')
        return lambda db: attach.pause_filing(db, number, turn)
    if job.get('kind') == 'recap':
        user_id = integer(job.get('user_id'), 'user_id')
        term, style = text(job, 'term'), text(job, 'style')
        if not term or style not in recap_story.STYLES:
            raise InvalidAction('请指定本次编纂的学期和风格。')
        return lambda db: recap_story.pause_story(db, user_id, term, style, turn)
    raise InvalidAction('只支持暂退附件或绘卷。')


@api.post('/asks/next')
def ask_next():
    data = payload()
    if not data.get('vault'):   # 旧机器端不认识房间：不给它，也不算试过一次
        raise InvalidAction(librarian.OLD)
    pause = _on_claim(data['handoff']) if 'handoff' in data else None
    item = librarian.next_ask(database(), pause, text(data, 'poll') if 'poll' in data else None)
    result = dict(next=item)
    if item and pause:
        result['handoff_checked'] = True
    return ok(result)


@api.post('/asks/<int:ask_id>/step')
def ask_step(ask_id):
    data = payload()
    if 'did' not in data:
        raise InvalidAction(librarian.OLD)
    return ok(librarian.step(database(), ask_id, data['did'], integer(data.get('turn'), 'turn')))


@api.post('/asks/<int:ask_id>/release')
def ask_release(ask_id):
    librarian.release(database(), ask_id, integer(payload().get('turn'), 'turn'))
    return ok(dict(id=ask_id, released=True))


@api.post('/asks/<int:ask_id>/answer')
def ask_answer(ask_id):
    data = payload()
    return ok(librarian.answer(database(), ask_id, text(data, 'answer'), text(data, 'model'), integer(data.get('turn'), 'turn')))


@api.post('/jobs/next')
def job_next():
    return ok(dict(next=jobs.next_job(database())))


@api.post('/jobs/<int:job_id>/done')
def job_done(job_id):
    data = payload()
    jobs.done(database(), job_id, text(data, 'result'), text(data, 'model'))
    return ok(dict(id=job_id, done=True))


@api.post('/jobs/<int:job_id>/release')
def job_release(job_id):
    return ok(dict(id=job_id, again=jobs.release(database(), job_id, text(payload(), 'why'))))


# ---------------- 附件 ----------------
def since():
    return integer(request.args.get('at', '0'), 'at', minimum=0)


@api.post('/attachments')
def file_begin():
    data = payload()
    return ok(attach.begun(attach.begin(database(), g.user['id'], data.get('name'), data.get('size'))), 201)


@api.post('/attachments/<int:file_id>/bytes')
def file_write(file_id):
    got = attach.put(database(), g.user['id'], file_id, since(), request.get_data())
    return ok(dict(got=got, done=attach.status(database(), g.user['id'], file_id)['here']))


@api.get('/attachments/<int:file_id>/bytes')
def file_read(file_id):
    return attach.download(*attach.piece(database(), g.user['id'], file_id, since()))


@api.get('/attachments/<int:file_id>')
def file_status(file_id):
    return ok(attach.status(database(), g.user['id'], file_id))


@api.post('/attachments/<int:file_id>/want')
def file_want(file_id):
    return ok(attach.want(database(), g.user['id'], file_id))


@api.delete('/attachments/<int:file_id>')
def file_drop(file_id):
    row = attach.drop(database(), g.user['id'], file_id)
    return ok(dict(id=file_id, deleted=True, restorable=row['task_id'] is not None, trash_days=archive.TRASH_DAYS))


@api.post('/attachments/<int:file_id>/restore')
def file_restore(file_id):
    attach.restore(database(), g.user['id'], file_id)
    return ok(attach.status(database(), g.user['id'], file_id))


@api.post('/tasks/<int:task_id>/attachments')
def file_bind(task_id):
    attach.bind(database(), g.user['id'], attach.numbers(payload().get('ids')), task_id)
    return ok(dict(attachments=detail(task_id)['attachments']), 201)


# 下面的也凭图书管理员的钥匙。keeper 存取文件，filing 整理
@api.post('/keeper/next')
def keeper_next():
    data = payload()
    return ok(attach.keeper_next(database(), integer(data.get('room'), 'room', minimum=0), set(people(data, 'without'))))


@api.get('/keeper/<int:file_id>/bytes')
def keeper_read(file_id):
    return attach.download(*attach.keeper_read(database(), file_id, since()))


@api.post('/keeper/<int:file_id>/bytes')
def keeper_write(file_id):
    got, done = attach.keeper_write(database(), file_id, since(), request.get_data())
    return ok(dict(got=got, done=done))


@api.post('/keeper/<int:file_id>/stored')
def keeper_stored(file_id):
    attach.keeper_stored(database(), file_id, integer(payload().get('size'), 'size', minimum=0))
    return ok(dict(id=file_id, stored=True))


@api.post('/keeper/<int:file_id>/gone')
def keeper_gone(file_id):
    attach.keeper_gone(database(), file_id)
    return ok(dict(id=file_id, gone=True))


def _background_turn(data):
    return text(data, 'turn') if 'turn' in data else None


@api.post('/filing/next')
def filing_next():
    data = payload() if request.get_data() else {}  # 旧机器可以不发正文
    return ok(dict(next=attach.filing_next(database(), interruptible=data.get('interruptible', False))))


@api.post('/filing/<int:file_id>/text')
def filing_text(file_id):
    data = payload()
    return ok(attach.filing_text(database(), file_id, data.get('text'), data.get('total'), turn=_background_turn(data)))


@api.post('/filing/<int:file_id>/done')
def filing_done(file_id):
    data = payload()
    return ok(attach.filing_done(database(), file_id, data.get('title'), text(data, 'folder'), text(data, 'summary'),
                                 data.get('points', []), turn=_background_turn(data)))


@api.post('/filing/<int:file_id>/release')
def filing_release(file_id):
    data = payload() if request.get_data() else {}
    result = attach.filing_release(database(), file_id, turn=_background_turn(data), transient=data.get('transient', False))
    return ok(dict(result, id=file_id))


# 闲着时的整理，也凭图书管理员的钥匙
@api.post('/tidy/next')
def tidy_next():
    return ok(dict(next=tidy.next_one(database())))


@api.post('/tidy/<int:doc_id>/page')
def tidy_page(doc_id):
    data = payload()
    return ok(tidy.page(database(), doc_id, integer(data.get('rev'), 'rev'), data.get('title'), text(data, 'folder'), body_text(data)))


@api.post('/tidy/<int:doc_id>/done')
def tidy_done(doc_id):
    data = payload()
    return ok(tidy.done(database(), doc_id, integer(data.get('rev'), 'rev'), text(data, 'summary'), data.get('points', []), data.get('titles', []), text(data, 'folder'), data.get('left_out', 0)))


@api.post('/tidy/<int:doc_id>/release')
def tidy_release(doc_id):
    data = payload()
    return ok(tidy.release(database(), doc_id, integer(data.get('rev'), 'rev'), text(data, 'why')))


# 早报凭据独立于成员和图书管理员，不能读项目资料。
@api.post('/daily/next')
def daily_next():
    from . import daily_work
    demand = payload().get('demand_only', False)
    if type(demand) is not bool:
        raise InvalidAction('请指定是否只领取成员点的稿件。')
    return ok(dict(next=daily_work.next_one(database(), demand_only=demand)))


@api.post('/daily/renew')
def daily_renew():
    from . import daily_work
    return ok(daily_work.renew(database(), payload()))


@api.post('/daily/done')
@api.post('/daily/release', endpoint='daily_release')
def daily_done():
    from . import daily_work
    return ok(daily_work.finish(database(), payload(), release=request.endpoint == 'mission_api.daily_release'))


# 学期绘卷编纂，也凭图书管理员的钥匙
@api.post('/recap/next')
def recap_next():
    return ok(dict(next=recap_story.next_one(database())))


@api.post('/recap/project')
def recap_project():
    data = payload()
    return ok(recap_story.save_project(database(), integer(data.get('user_id'), 'user_id'), text(data, 'term'),
                                       text(data, 'project'), text(data, 'source_hash'), data.get('story'),
                                       text(data, 'style') or recap_story.DEFAULT_STYLE, turn=_background_turn(data)))


@api.post('/recap/done')
def recap_done():
    data = payload()
    return ok(recap_story.finish(database(), integer(data.get('user_id'), 'user_id'), text(data, 'term'),
                                 text(data, 'style'), text(data, 'projects_hash'), data.get('story'), turn=_background_turn(data)))


@api.post('/recap/release')
def recap_release():
    data = payload()
    return ok(recap_story.release(database(), integer(data.get('user_id'), 'user_id'), text(data, 'term'),
                                  text(data, 'style') or recap_story.DEFAULT_STYLE, text(data, 'projects_hash'),
                                  text(data, 'why'), bool(data.get('transient')), turn=_background_turn(data)))


# ---------------- 手帳 ----------------
FOLD = 3   # 页面上补充超过三行就折起来


def note_json(note):
    lines = note['more'].splitlines() if note['more'] else []
    return dict(id=note['id'], user_id=note['user_id'], user_name=note['user_name'], kind=note['kind'], head=note['head'],
                more=note['more'], task_id=note['task_id'], task_title=note['task_title'], private=bool(note['private']),
                solved=note['solved'], solution=note['solution'], solved_by=note['solved_name'],
                spawned_task_id=note['spawned_task_id'], named=[p['name'] for p in note['named']], ai=note['ai'],
                created_at=note['created_at'], folded=len(lines) > FOLD)


def one_note(note_id):
    with connect(database()) as db:
        rows = db.execute(f"{notes.note_select(db, g.user['id'])} WHERE n.id=:id AND {notes.visible(db, g.user['id'])}",
                          dict(id=note_id, viewer=g.user['id'])).fetchall()
        if not rows:
            abort(404, description='记录不存在。')
        return note_json(notes._decorate(db, rows, g.user['id'])[0])


@api.get('/notes')
def note_list():
    owner = integer(request.args['user_id'], 'user_id') if request.args.get('user_id') else g.user['id']
    limit = integer(request.args.get('limit', '20'), 'limit', maximum=100)
    with connect(database()) as db:
        if not db.execute('SELECT 1 FROM users WHERE id=?', (owner,)).fetchone():
            abort(404, description='成员不存在。')
        data = notes.timeline(db, owner, g.user['id'], timezone.utc, request.args.get('before') or None, limit)
    items = [note_json(item['note']) for day in data['days'] for item in day['items'] if item['type'] == 'note']
    return ok(dict(items=items, before=data['older']))


@api.post('/notes')
def note_create():
    data = payload()
    task_id = integer(data['task_id'], 'task_id') if data.get('task_id') is not None else None
    note_id, _ = notes.write(database(), g.user['id'], text(data, 'body'), text(data, 'kind', 'progress'), task_id,
                             bool(data.get('private')), 'cli', effort=text(data, 'effort', 'light'))
    with connect(database()) as db:
        reward = stages.note_receipt(db, note_id, g.user['id'])
        project = None
        if task_id and not data.get('private') and data.get('kind', 'progress') == 'progress':
            root = private.root(db, task_id)
            if root and private.can_see(db, g.user['id'], task_id):
                project = root['project']
    return ok(dict(one_note(note_id), reward=reward, project=project), 201)


@api.post('/notes/<int:note_id>/solve')
def note_solve(note_id):
    notes.solve(database(), g.user['id'], note_id, text(payload(), 'how'))
    return ok(one_note(note_id))


@api.get('/team')
def team_view():
    with connect(database()) as db:
        data = notes.team(db, g.user['id'], timezone.utc, request.args.get('scope') == 'crew')
    return ok(dict(stuck=[note_json(note) for note in data['stuck']],
                   people=[dict(id=p['id'], name=p['name'], last_active=p['last_at'],
                                doing=[dict(task_id=t['id'], title=t['title'], now=t['now']) for t in p['doing']],
                                last=p['last']['head'] if p.get('last') else None) for p in data['people']],
                   quiet=[dict(id=p['id'], name=p['name'], doing=[t['title'] for t in p['doing']]) for p in data['quiet']]))


@api.get('/todos')
def todo_list():
    with connect(database()) as db:
        groups = notes.todos(db, g.user['id'], g.user['id'])
    return ok([dict(task_id=group['task_id'], title=group['title'],
                    items=[dict(id=t['id'], title=t['title'], state=t['state'], private=bool(t['private'])) for t in group['items']])
               for group in groups if group['items'] or group['task_id']])


@api.post('/todos')
def todo_create():
    data = payload()
    task_id = integer(data['task_id'], 'task_id') if data.get('task_id') is not None else None
    todo_id = notes.add_todo(database(), g.user['id'], text(data, 'title'), task_id, bool(data.get('private')), 'cli')
    return ok(dict(id=todo_id, title=text(data, 'title').strip(), state='todo', task_id=task_id), 201)


@api.post('/todos/<int:todo_id>')
def todo_update(todo_id):
    data = payload()
    todo = notes.set_todo(database(), g.user['id'], todo_id, data.get('state'),
                          None if 'private' not in data else bool(data['private']))
    return ok(dict(id=todo['id'], title=todo['title'], state=todo['state'], private=bool(todo['private'])))


def install(app):
    cli_auth.install(app)
    app.register_blueprint(api)
    app.add_url_rule('/me/dingtalk', view_func=my_dingtalk, methods=['GET', 'POST'])
    app.add_url_rule('/tasks/calendar', view_func=task_calendar, methods=['GET'])
    app.add_url_rule('/tasks/calendar/flow', view_func=task_flow, methods=['GET'])
    app.add_url_rule('/tasks/calendar/people', view_func=task_crew, methods=['GET'])
