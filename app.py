import os
import secrets
import sqlite3
import threading
import time
import zlib
from datetime import datetime, timedelta, timezone
from functools import wraps
from pathlib import Path
from urllib.parse import unquote
from flask import Flask, abort, flash, g, redirect, render_template, request, session, url_for, jsonify
from werkzeug.exceptions import NotFound
from werkzeug.security import check_password_hash, generate_password_hash
from bounty import alerts, archive, art, attach, blocks, cleanup, discover, extend, games, home, library, library_pages, notes, private, progress, projects, recap, recap_story, richtext, shame, stages, tags, talk, teams, titles, unlocks, work, wrapup
from bounty.db import connect, initialize, roster
from bounty.honors import COLD_DAYS, EFFORT, IMPORTANCE, URGENCY, MEDALS, award_xp, cold_bonus, medal_key, piece_xp, task_xp
from bounty.service import (CATEGORIES, STATUSES, KINDS, MAX_INTERESTS, MAX_TEAM, PLACES, TEAM_TZ, InvalidAction, act, can_step_in, clap,
                            create_task, crumb, dismiss, is_cold, now, on_own, plain_title, required, set_interests, short_title,
                            parent_allows_join, waited_days, zone)

PAGE_SIZE = 12
FILTERS = ('q', 'tag', 'category', 'project', 'status', 'effort', 'place', 'medal', 'unlock', 'scope', 'cal')   # 带了这些就是在找任务
CALENDAR = {'day': '日', 'week': '周', 'month': '月'}


def due_label(deadline):
    """Countdown text for cards: (text, is_urgent_looking). Counts hours, not calendar days, so it reads the same
    for teammates in every time zone."""
    moment = datetime.fromisoformat(deadline)
    left = (moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)) - datetime.now(timezone.utc)
    if left.total_seconds() < 0:
        return '已截止', True
    if left.days == 0:
        hours = int(left.total_seconds() // 3600)
        return (f'剩 {hours} 小时' if hours else '不到 1 小时'), True
    return f'剩 {left.days} 天', left.days < 2
PRAISE = ('靠谱，一次就过', '超出预期', '救了急', '写得很清楚')
# 方向卡的颜色和图形：按标签文字算出来，同一个方向在谁的屏幕上都长一个样。第二项是压在这个颜色上的字色。
TONES = (('#E54465', '#fff'), ('#F39800', '#1B1D2A'), ('#F2B700', '#1B1D2A'),
         ('#00A27A', '#fff'), ('#00AEE0', '#1B1D2A'), ('#2866B1', '#fff'))


def offer_xp(task):
    """Experience the person who finishes this task gets, including the cold-task bonus."""
    key = medal_key(task)
    return task_xp(key) + (cold_bonus(key) if is_cold(task) else 0)


def cold_days(task):
    """How many days an open task has waited, when that makes it a cold task; otherwise 0."""
    return waited_days(task) if task['status'] == 'open' and is_cold(task) else 0


def tag_look(tag):
    code = zlib.crc32(tag.encode('utf-8'))
    hue, on = TONES[code % len(TONES)]
    return dict(hue=hue, on=on, variant=code // len(TONES) % 6)


def create_app(config=None):
    settings = dict(config or {})
    default_data = Path(__file__).resolve().parent / 'instance'
    data_dir = Path(settings.get('DATA_DIR') or os.environ.get('BOUNTY_DATA_DIR') or
                    (Path(settings['DATABASE']).parent if settings.get('DATABASE') else default_data)).resolve()
    data_dir.mkdir(parents=True, exist_ok=True)
    app = Flask(__name__, instance_path=str(data_dir), instance_relative_config=True)
    app.config.update(DATABASE=str(data_dir / 'bounty.sqlite3'), DATA_DIR=str(data_dir),
                      MAX_CONTENT_LENGTH=128 * 1024, SESSION_COOKIE_HTTPONLY=True,
                      SESSION_COOKIE_SAMESITE='Lax', SHOW_DEMO_LOGIN=True, INVITE_CODE='')
    app.config.update(settings)
    Path(app.config['DATABASE']).parent.mkdir(parents=True, exist_ok=True)
    if not app.config.get('SECRET_KEY'):
        secret_path = Path(app.instance_path) / 'secret.key'
        try:
            with secret_path.open('x') as handle:
                os.chmod(secret_path, 0o600)
                handle.write(secrets.token_hex(32))
        except FileExistsError:
            pass
        app.config['SECRET_KEY'] = secret_path.read_text()
    initialize(app.config['DATABASE'])
    if not (app.config.get('TEAM_ACCOUNTS_DATABASE') or os.environ.get('TEAM_ACCOUNTS_DATABASE')):
        with connect(app.config['DATABASE']) as db:
            if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='app_settings'").fetchone() and db.execute("SELECT 1 FROM app_settings WHERE key='shared_accounts'").fetchone():
                raise RuntimeError('此数据目录使用团队统一账号，请配置 TEAM_ACCOUNTS_DATABASE。')

    @app.get('/healthz')
    def health():
        with connect(app.config['DATABASE']) as db:
            db.execute('SELECT 1 FROM users LIMIT 1').fetchone()
        if app.extensions.get('team_accounts'):
            with app.extensions['team_accounts'].connection() as accounts:
                accounts.execute('SELECT 1 FROM accounts LIMIT 1').fetchone()
                check = getattr(app.extensions['team_accounts'], 'check_fresh', None)
                if check:
                    check(accounts)
        return jsonify(status='ok')

    @app.after_request
    def response_headers(response):
        if request.path.startswith('/api/v1/') and response.status_code >= 400 and not response.is_json:
            response.set_data(app.json.dumps(dict(ok=False, error=dict(
                code='server_error' if response.status_code >= 500 else 'http_error',
                message='服务器暂时无法完成请求；写入可能已生效，请先查询任务。' if response.status_code >= 500 else '请求无法处理，请检查参数。'))))
            response.mimetype = 'application/json'
        response.headers.setdefault('X-Content-Type-Options', 'nosniff')
        response.headers.setdefault('X-Frame-Options', 'SAMEORIGIN')
        response.headers.setdefault('Referrer-Policy', 'same-origin')
        if request.endpoint != 'static':
            response.headers['Cache-Control'] = 'no-store'
        return response

    def database(write=False):
        return connect(app.config['DATABASE'], write=write)

    sweep_lock = threading.Lock()
    retry_day, failures, retry_at = None, 0, 0

    @app.before_request
    def housekeeping():
        # 由后续请求触发重试，其他线程不等待清理。每个进程每个团队日最多试三次。
        nonlocal retry_day, failures, retry_at
        day = games.today()
        if app.config.get('SWEPT_ON') == day or not sweep_lock.acquire(blocking=False):
            return
        try:
            if day != retry_day:
                retry_day, failures, retry_at = day, 0, 0
            if failures >= 3 or time.monotonic() < retry_at or app.config.get('SWEPT_ON') == day:
                return
            try:
                cleanup.run(app.config['DATABASE'])
            except (sqlite3.Error, OSError):
                failures += 1
                retry_at = time.monotonic() + 60 * failures
                app.logger.exception('cleanup failed')
            else:
                app.config['SWEPT_ON'] = day
        finally:
            sweep_lock.release()

    @app.before_request
    def load_user():
        g.user = None
        # 浏览器把自己的时区写在 tz cookie 里（见 base.html），页面上的时间都按看的人当地时间显示
        g.tz_name = unquote(request.cookies.get('tz', ''))
        g.tz = zone(g.tz_name)
        if g.tz is TEAM_TZ:
            g.tz_name = ''
        if session.get('user_id'):
            with database() as db:
                g.user = db.execute('SELECT id,name FROM users WHERE id=?', (session['user_id'],)).fetchone()
        if 'csrf' not in session:
            session['csrf'] = secrets.token_hex(24)
        # 表单放在 csrf 字段里；积木存档这类 JSON 请求放在 X-CSRF-Token 头里
        token = request.form.get('csrf') or request.headers.get('X-CSRF-Token', '')
        # The JSON API accepts explicit bearer credentials only, never cookie authentication.
        if request.method == 'POST' and request.blueprint != 'mission_api' and not secrets.compare_digest(session['csrf'].encode('utf-8'), token.encode('utf-8')):
            abort(400, description='表单已过期，请刷新后重试。')

    def login_required(view):
        @wraps(view)
        def wrapped(*args, **kwargs):
            if g.user is None:
                return redirect(url_for('auth', mode='login'))
            return view(*args, **kwargs)
        return wrapped

    # Globals (not a context processor) so imported macros such as the medal can read them too.
    app.jinja_env.globals.update(acts=wrapup.ACTS, categories=CATEGORIES, statuses=STATUSES, kinds=KINDS, importance_labels=IMPORTANCE,
                                 urgency_labels=URGENCY, effort_labels=EFFORT, medals=MEDALS, medal_key=medal_key,
                                 task_xp=progress.task_xp, praise_options=PRAISE, due_label=due_label, tag_look=tag_look,
                                 max_interests=MAX_INTERESTS, local_now=lambda: datetime.now(g.tz), offer_xp=offer_xp,
                                 cold_days=cold_days, is_cold=is_cold, title_names=titles.BY_KEY,
                                 block_data=blocks.page_data(), wave_art=teams.wave_art,
                                 places=PLACES, plain_title=plain_title, big_field=teams.field, by_project=projects.by_project, sea=art.sea, poster=art.poster)

    def page_url(**changes):
        """Same page, same filters, with a few changed; empty values drop out of the URL."""
        args = {**request.args.to_dict(), **changes}
        return url_for(request.endpoint, **{k: v for k, v in args.items() if v not in ('', None)})

    app.jinja_env.globals['page_url'] = page_url

    @app.context_processor
    def context():
        extra = dict(current_time=now(), mailbox=0, me=None, play_new=0, my_title=None)
        if g.get('user'):
            with database() as db:
                # 信箱里装三种东西：还没拆的勋章，刚解锁、还没庆祝过的称号，和还没看过的勋章碎片
                extra['mailbox'] = db.execute('''SELECT COUNT(*) FROM honors h JOIN tasks t ON t.id=h.task_id
                    WHERE h.user_id=? AND h.seen_at IS NULL''',
                                              (g.user['id'],)).fetchone()[0] + len(titles.unseen(db, g.user['id'])) + stages.unseen(db, g.user['id'])
                extra['play_new'] = unlocks.new_count(db, g.user['id'])
                extra['my_title'] = titles.chosen_title(db, g.user['id'])
                extra['me'] = progress.person_progress(db, g.user['id'])
        return extra

    def local(value):
        moment = datetime.fromisoformat(value)
        return (moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)).astimezone(g.get('tz') or TEAM_TZ)

    @app.template_filter('date')
    def date(value):
        return f'{local(value):%m/%d %H:%M}' if value else ''

    app.jinja_env.filters.update(short=short_title, crumb=crumb)

    @app.template_filter('md')
    def month_day(value):
        moment = local(value) if value else None
        return f'{moment.month}/{moment.day}' if moment else ''

    @app.template_filter('clock')
    def clock(value):
        return f'{local(value):%H:%M}'

    def back():
        # Only follow a referrer from this same site, so a crafted Referer cannot bounce people elsewhere.
        target = request.referrer or ''
        return redirect(target if target.startswith(request.host_url) else url_for('index'))

    @app.route('/auth/<mode>', methods=['GET', 'POST'])
    def auth(mode):
        if mode not in ('login', 'register'):
            abort(404)
        if request.method == 'POST':
            try:
                if mode == 'register' and app.config['INVITE_CODE'] and not secrets.compare_digest(
                        request.form.get('invite', '').encode(), app.config['INVITE_CODE'].encode()):
                    raise InvalidAction('邀请码不正确，请向团队负责人获取。')
                name = required(request.form, 'name', '用户名', 40)
                password = request.form.get('password', '')
                if not 8 <= len(password) <= 128:
                    raise InvalidAction('密码长度须为 8–128 个字符。')
                with database(write=True) as db:
                    if mode == 'register':
                        try:
                            user_id = db.execute('INSERT INTO users (name,password) VALUES (?,?)', (name, generate_password_hash(password))).lastrowid
                        except sqlite3.IntegrityError:
                            raise InvalidAction('用户名已被使用。')
                    else:
                        user = db.execute('SELECT * FROM users WHERE name=?', (name,)).fetchone()
                        if not user or not check_password_hash(user['password'], password):
                            raise InvalidAction('用户名或密码不正确。')
                        user_id = user['id']
                session.clear()
                session['user_id'] = user_id
                return redirect(url_for('index'))
            except InvalidAction as error:
                flash(str(error), 'error')
        return render_template('auth.html', mode=mode)

    @app.post('/logout')
    def logout():
        session.clear()
        return redirect(url_for('index'))

    @app.get('/')
    @login_required
    def index():
        """发现：什么事等我、哪里缺人手、大家在推进什么。带着筛选条件来的，是在找任务。"""
        if any(name in request.args for name in FILTERS):
            return find_tasks()
        where = request.args.get('need', '')
        if where not in home.WHERE and where != 'all':
            where = ''
        uid = g.user['id']
        with database() as db:
            chosen = [row['tag'] for row in db.execute('SELECT tag FROM interests WHERE user_id=? ORDER BY rowid', (uid,))]
            bits = {key: state for key, state in stages.all_pieces(db, uid).items() if state['have']}
            seen = private.see(db, uid)
            hand, needs = home.turn(db, uid, g.tz), home.needs(db, uid, where, chosen)
            # 离拼成最近的那一枚；还没有碎片时，说手上第一件事能攒的那种
            key = max(bits, key=lambda key: bits[key]['have'], default=medal_key(hand[0]) if hand else None)
            return render_template(
                'index.html', hand=hand, needs=needs,
                overview=projects.board(db, uid, picks=needs['tasks'], filtered=bool(where)),
                where=where, where_labels=home.WHERE, chosen=chosen, feed=discover.team_feed(db, uid, 10),
                directions=sorted((dict(item, count=needs['tags'][item['tag']]) for item in discover.directions(db, chosen, uid)),
                                  key=lambda item: not (item['chosen'] or item['count'])),   # 有活的方向排前面
                bit=dict(stages.pieces(db, uid, key), key=key) if key else None, notes=clap_notes(db),
                open_total=db.execute(f'SELECT COUNT(*) FROM tasks t WHERE {teams.can_take(uid)} AND {teams.NOT_IN} AND {seen}', (uid,)).fetchone()[0],
                done_total=db.execute(f"SELECT COUNT(*) FROM tasks t WHERE status='done' AND deleted_at IS NULL AND {seen}").fetchone()[0],
                archived_count=archive.archived_count(db, uid))

    @app.get('/project')
    @login_required
    def project():
        mode = request.args.get('view', 'all')
        if mode not in ('all', 'mine', 'open', 'review', 'done', 'archive'):
            abort(400, description='请选择项目里的任务范围。')
        with database() as db:
            name = request.args.get('name', '')
            level = projects.about(db, g.user['id'], name)
            found = projects.board(db, g.user['id'], name, mode=mode) or (projects.board(db, g.user['id'], level['name'], mode=mode) if level else [])
            if not found and not level:
                abort(404, description='找不到这个项目，请回到发现。')
            more = dict(people=roster(db), reach=projects.reach(db, level['name'])) if level and level['can_change'] else {}
            if more:   # 还公开着的，先把写过资料的人选上：没在名单里的，连自己写的也看不到
                more['picked'] = [str(one['id']) for one in level['people']] if level['private'] else list(map(str, more['reach']['writers']))
        return render_template('project.html', project=found[0] if found else projects.bare(level), mode=mode, level=level, **more)

    @app.post('/project')
    @login_required
    def project_level():
        name, closed = request.form.get('name', ''), request.form.get('private') == '1'
        try:
            changed = projects.set_level(app.config['DATABASE'], g.user['id'], name, closed, request.form.getlist('viewers') if closed else [], request.form.get('was'))
            moved = '、'.join(f'{changed[key]} {unit}' for key, unit in (('tasks', '个任务'), ('docs', '篇资料')) if changed[key])
            flash('没有改动。' if changed['same'] else '改好了' + (f'，{moved}跟着变了' if moved else '') + '。'
                  + (f"{'、'.join(changed['lost'])}写过里面的资料，没在名单里，现在看不到了。" if changed['lost'] else ''), 'success')
        except InvalidAction as error:
            flash(str(error), 'error')
        return redirect(url_for('project', name=name) + '#who')

    def find_tasks():
        """找任务：搜索、按标签、项目、时间、在哪做筛。"""
        scope = request.args.get('scope', 'all')
        tag = request.args.get('tag') or request.args.get('category', '')
        project, query, effort, place, medal = (request.args.get(k, '') for k in ('project', 'q', 'effort', 'place', 'medal'))
        cal = request.args.get('cal', '')   # 同一批筛选，换成按截止日看；明细由页面自己向 /tasks/calendar 要
        cal = cal if cal in CALENDAR else 'month' if cal else ''
        status = request.args.get('status', 'all' if cal else 'open')
        unlock = request.args.get('unlock') == '1'
        page = int(request.args['page']) if request.args.get('page', '').isdecimal() else 1
        ts = now()
        available = teams.can_take(g.user['id'])
        clauses, params = ['t.deleted_at IS NULL', '(t.parent_id IS NULL OR (b.id IS NOT NULL AND b.deleted_at IS NULL))'], []
        if not query.strip():
            clauses.extend(['t.archived_by IS NULL', 'b.archived_by IS NULL'])
        if scope == 'published':
            clauses.append('t.owner_id=?'); params.append(g.user['id'])
        elif scope == 'claimed':   # 我接的：自己加入了在做的
            clauses.append('t.id IN (SELECT task_id FROM task_members WHERE user_id=?)'); params.append(g.user['id'])
        if tag:
            clauses.append('t.id IN (SELECT task_id FROM task_tags WHERE tag=?)'); params.append(tag)
        if project:
            clauses.append('CASE WHEN t.parent_id IS NULL THEN t.project ELSE b.project END=?'); params.append(project)
        if status == 'open':   # 能接手的：未过期、没人做的小任务和分工，和还缺人的大任务；自己已经在做的不算
            clauses.append(available)
            if scope != 'claimed':
                clauses.append(teams.NOT_IN); params.append(g.user['id'])
        elif status in ('active', 'review'):
            clauses.extend(['t.status=?', 't.deadline>?']); params.extend([status, ts])
        elif status == 'done':
            clauses.append("t.status='done'")
        else:   # 全部任务也不混入已过期归档任务
            clauses.append(f"(t.status='done' OR t.deadline>? OR t.archived_by IS NOT NULL OR {teams.OPEN_SHARE})"); params.append(ts)
        if effort in IMPORTANCE:
            clauses.append('t.importance=?'); params.append(effort)
        if place in PLACES:
            clauses.append('t.place=?'); params.append(place)
        if medal in MEDALS:
            importance, urgency = medal.split('-')
            clauses.extend(['t.importance=?', 't.urgency=?', 't.owner_id<>?', f'(t.deadline>? OR {teams.OPEN_SHARE})'])
            params.extend([importance, urgency, g.user['id'], ts])
        if query:
            clauses.append('(t.title LIKE ? OR t.brief LIKE ? OR t.description LIKE ?)'); params.extend([f'%{query}%'] * 3)
        with database() as db:
            seen = private.see(db, g.user['id'])
            clauses.append(seen)
            tasks = [] if cal else db.execute('SELECT t.*,u.name owner_name,b.title big_title,b.project root_project,'
                               '(SELECT COUNT(*) FROM task_members m WHERE m.task_id=t.id) people,'
                               f'NOT {teams.NOT_IN} member, {available} available, b.status root_status, '
                               f"t.status<>'done' AND t.deadline<={teams.SQL_NOW} overdue "
                               'FROM tasks t JOIN users u ON u.id=t.owner_id LEFT JOIN tasks b ON b.id=t.parent_id '
                               'WHERE ' + ' AND '.join(clauses) +
                               " ORDER BY t.status='done', t.urgency='urgent' DESC, t.deadline, t.id DESC", [g.user['id'], *params]).fetchall()
            if unlock:
                earned = discover.earned_keys(db, g.user['id'])
                tasks = [task for task in tasks if medal_key(task) not in earned]
            counts = {row['status']: row['n'] for row in db.execute(
                f"SELECT status,COUNT(*) n FROM tasks t WHERE {seen} AND deleted_at IS NULL AND (status='done' OR deadline>?) GROUP BY status",
                (ts,))}
            counts['open'] = db.execute(f'SELECT COUNT(*) FROM tasks t WHERE {available} AND {teams.NOT_IN} AND {seen}', (g.user['id'],)).fetchone()[0]
            # 筛选条从现有任务里长出来：新标签、新项目一出现就能点
            top_tags = [row['tag'] for row in db.execute(f'''SELECT tag,COUNT(*) n FROM task_tags JOIN tasks t ON t.id=task_id
                WHERE {available} AND {seen} GROUP BY tag ORDER BY n DESC,tag LIMIT 10''')]
            project_names = [row['project'] for row in db.execute(f'''SELECT project,MAX(created_at) latest FROM tasks t
                WHERE {seen} AND parent_id IS NULL AND project IS NOT NULL AND deleted_at IS NULL GROUP BY project ORDER BY latest DESC''')]
            archived_count = archive.archived_count(db, g.user['id'])
            results, page, pages = projects.search_page(tasks, page, PAGE_SIZE)
        mine = request.args.get('mine') == '1'
        asked = dict(project=project, tag=tag, q=query, status=status if status in STATUSES else '',
                     place=place if place in PLACES else '', importance=effort if effort in IMPORTANCE else '', mine='1' if mine else '',
                     owner_id=g.user['id'] if scope == 'published' else '', assignee_id=g.user['id'] if scope == 'claimed' else '')
        return render_template('find.html', results=results, page=page, pages=pages, cal=cal, calendars=CALENDAR, mine=mine,
                               cal_date=request.args.get('date', ''), cal_query={key: value for key, value in asked.items() if value},
                               status=status, tag=tag, project=project, query=query, effort=effort, place=place,
                               medal_filter=medal if medal in MEDALS else '', unlock=unlock, counts=counts, top_tags=top_tags,
                               projects=project_names, archived_count=archived_count)

    def clap_notes(db):
        """鼓掌的回声：自上次来过之后，队友又为你完成的任务鼓了掌，就在首页留一张纸条（看过就收起来）。"""
        seen = db.execute('SELECT notes_seen_at FROM users WHERE id=?', (g.user['id'],)).fetchone()[0] or ''
        recent = (datetime.now(timezone.utc) - timedelta(days=14)).isoformat()
        notes = db.execute('''SELECT t.id,t.title,COUNT(*) n,GROUP_CONCAT(u.name,'、') names,
                (SELECT COUNT(*) FROM claps a WHERE a.task_id=t.id) total
            FROM claps c JOIN tasks t ON t.id=c.task_id JOIN users u ON u.id=c.user_id
            WHERE t.deleted_at IS NULL AND t.archived_by IS NULL AND t.id IN (SELECT task_id FROM honors WHERE user_id=?) AND c.created_at>? AND c.created_at>?
            GROUP BY t.id ORDER BY MAX(c.created_at) DESC''', (g.user['id'], seen, recent)).fetchall()
        if notes:
            with database(write=True) as writer:
                writer.execute('UPDATE users SET notes_seen_at=? WHERE id=?', (now(), g.user['id']))
        return notes

    @app.post('/me/interests')
    @login_required
    def interests():
        wants_json = request.accept_mimetypes.best == 'application/json'
        try:
            tags = set_interests(app.config['DATABASE'], g.user['id'], ' '.join(request.form.getlist('tags')))
        except InvalidAction as error:
            if wants_json:
                return jsonify(error=str(error)), 400
            flash(str(error), 'error')
            return back()
        if wants_json:
            return jsonify(interests=tags)
        return redirect(url_for('index') + '#need')

    @app.get('/mine')
    @login_required
    def mine():
        with database() as db:
            groups = discover.my_tasks(db, g.user['id'], late=True)
            hand = home.turn(db, g.user['id'], g.tz, wrapup.hand(groups, g.user['id']))   # 和首页是同一份，同一个顺序
            my_archived = archive.archived_count(db, g.user['id'], mine=True)
            my_trash = archive.trash_count(db, g.user['id'])
        mode = request.args.get('view', 'all')
        # 过期的单独任务平时收在归档里，只在「该收尾了」里列出来
        past = {task['id'] for task in hand if task['status'] == 'active' and not task['parent_id'] and archive.is_expired(task)}
        closing = past | {task['id'] for task in hand if task['why'] and task['verb'] not in wrapup.MINE}
        ids = {task['id'] for task in hand}
        if mode != 'wrap':
            hand = [task for task in hand if task['id'] not in past]
        groups.update(crews=[task for task in groups['yours'] if task['id'] not in ids], yours=hand,
                      waiting=[task for task in groups['waiting'] if task['id'] not in ids])
        return render_template('mine.html', groups=groups, my_archived=my_archived, my_trash=my_trash, closing=len(closing),
                               mode=mode, overview=projects.personal(groups, hand, mode, closing))

    @app.route('/tasks/new', methods=['GET', 'POST'])
    @login_required
    def new_task():
        if request.method == 'POST':
            # 标签：从团队标签表里勾的，加上自己新写的（新写的会加进标签表）
            payload = request.form.to_dict()
            payload['tags'] = ' '.join(request.form.getlist('tags') + [request.form.get('new_tags', '')])
            payload['members'] = request.form.getlist('members')
            payload['viewers'] = request.form.getlist('viewers')
            payload.pop('assignee', None)   # 表单只有多选的 members
            try:
                files = attach.numbers(request.form.getlist('attachments'))
                attach.ready(app.config['DATABASE'], g.user['id'], files, bool(payload.get('private')))
                task_id = create_task(app.config['DATABASE'], g.user['id'], payload, g.tz)
                if payload.get('from_note', '').isdigit():   # 从手帳里的「问题」发出来的：问题记住这个任务
                    notes.link_spawn(app.config['DATABASE'], g.user['id'], int(payload['from_note']), task_id)
                if payload.get('kind') == 'team':
                    message = '大任务已发布，指定的人已经加进来了。' if payload['members'] else '大任务已发布，等大家来加入。'
                elif len(payload['members']) == 1:
                    with database() as db:
                        name = db.execute('SELECT name FROM users WHERE id=?', (payload['members'][0],)).fetchone()[0]
                    message = f'任务已发布，交给 {name} 了；别人也还能加入。'
                elif payload['members']:
                    message = '任务已发布，指定的人已经加进来了。'
                else:
                    message = '任务已发布。'
                with database() as db:
                    row = db.execute('SELECT project,by_project FROM tasks WHERE id=?', (task_id,)).fetchone()
                if row['by_project']:
                    message = f"发好了，「{row['project']}」里的人看得到。"
                elif payload.get('private'):
                    message = '私密任务已发布，只有你选的人看得到。' if payload['viewers'] or payload['members'] else '私密任务已发布，现在只有你自己看得到。'
                flash(message, 'success')
                trouble = attach.bind_new(app.config['DATABASE'], g.user['id'], files, task_id)
                if trouble:
                    flash(f'附件没挂上：{trouble}', 'error')
                return redirect(url_for('detail', task_id=task_id))
            except InvalidAction as error:
                flash(str(error), 'error')
        with database() as db:
            attached = attach.unbound(db, g.user['id'], request.form.getlist('attachments'))
            team_tags = tags.listing(db, g.user['id'])
            known, shut_projects = stages.projects(db, g.user['id']), projects.shut(db, g.user['id'])
            people = roster(db, exclude=g.user['id'])
            closed, viewers = request.form.get('private') == '1', request.form.getlist('viewers')
            if request.method == 'GET' and request.args.get('from_note', '').isdigit():
                # 私密任务上遇到的问题发成新任务：默认还是给那几个人看
                note = db.execute('''SELECT n.task_id,r.by_project,r.project FROM notes n JOIN tasks t ON t.id=n.task_id JOIN tasks r ON r.id=COALESCE(t.parent_id,t.id)
                    WHERE n.id=? AND n.user_id=?''', (int(request.args['from_note']), g.user['id'])).fetchone()
                if note and note['by_project'] and not request.args.get('project'):   # 跟着项目走的，放进同一个项目就只有里面的人看得到
                    return redirect(url_for('new_task', **{**request.args.to_dict(), 'project': note['project']}))
                chosen = private.current_people(db, note['task_id']) if note and not note['by_project'] else None
                if chosen:
                    closed, viewers = True, [str(person['id']) for person in chosen]
        kind = request.form.get('kind') or ('team' if request.args.get('kind') == 'team' else 'solo')
        return render_template('new.html', team_tags=team_tags, projects=known, shut_projects=shut_projects, picked=request.form.getlist('tags'),
                               kind=kind, max_team=MAX_TEAM, people=people, picked_members=request.form.getlist('members'), closed=closed, viewers=viewers,
                               attached=attached)

    # ---------------- 团队共同维护标签 ----------------
    @app.get('/tags')
    @login_required
    def team_tags():
        with database() as db:
            listing = tags.listing(db, g.user['id'])
            loose = [row['tag'] for row in db.execute(f'''SELECT DISTINCT x.tag FROM task_tags x JOIN tasks t ON t.id=x.task_id
                WHERE {private.see(db, g.user['id'])} AND t.deleted_at IS NULL AND t.status<>'done' AND x.tag NOT IN (SELECT name FROM org_tags) ORDER BY x.tag''')]
        return render_template('team_tags.html', listing=listing, loose=loose, note_limit=tags.NOTE_LIMIT)

    def tag_action(action, message):
        try:
            result = action()
            flash(message(result) if callable(message) else message, 'success')
        except InvalidAction as error:
            flash(str(error), 'error')
        return redirect(url_for('team_tags') + (request.form.get('anchor') or ''))

    @app.post('/tags')
    @login_required
    def add_tag():
        return tag_action(lambda: tags.add(app.config['DATABASE'], g.user['id'], request.form.get('name', ''), request.form.get('note', '')),
                            lambda name: f'加上了「{name}」。')

    @app.post('/tags/update')
    @login_required
    def update_tag():
        def done(result):
            name, merged = result
            return f'已经并进「{name}」。' if merged else f'「{name}」改好了。'
        return tag_action(lambda: tags.update(app.config['DATABASE'], g.user['id'], request.form.get('name', ''),
                                                request.form.get('note', ''), request.form.get('rename', '')), done)

    @app.post('/tags/move')
    @login_required
    def move_tag():
        return tag_action(lambda: tags.move(app.config['DATABASE'], g.user['id'], request.form.get('name', ''),
                                              1 if request.form.get('step') == 'down' else -1), '顺序调好了。')

    @app.post('/tags/delete')
    @login_required
    def delete_tag():
        name = request.form.get('name', '')
        return tag_action(lambda: tags.remove(app.config['DATABASE'], g.user['id'], name), f'「{name}」从表里拿掉了。')

    @app.get('/honors')
    @login_required
    def honors():
        stages.catch_up(app.config['DATABASE'], g.user['id'])
        with database() as db:
            ready = stages.ready(db, g.user['id'])
        if ready:   # 补记的旧贡献攒齐了，先拼好再看柜子
            with database(write=True) as db:
                stages.assemble(db, g.user['id'])
        with database() as db:
            account = stages.ledger(db, g.user['id'], limit=100000)
            chest = dict(tally=stages.tally(db, g.user['id']), rows=account[:200], all=account)
            awards = db.execute('''SELECT h.*,t.title,t.deleted_at,u.name owner_name,
                    (SELECT body FROM events e WHERE h.stage=0 AND e.task_id=h.task_id AND e.kind='accept' ORDER BY e.id DESC LIMIT 1) praise,
                    (SELECT COUNT(*) FROM claps c WHERE h.stage=0 AND c.task_id=h.task_id) claps
                FROM honors h JOIN tasks t ON t.id=h.task_id JOIN users u ON u.id=t.owner_id
                WHERE h.user_id=? ORDER BY h.awarded_at DESC,h.task_id DESC,h.stage DESC''', (g.user['id'],)).fetchall()
            featured = [row['medal_key'] for row in db.execute(
                'SELECT medal_key FROM featured_honors WHERE user_id=? ORDER BY slot', (g.user['id'],))]
            stats = discover.person_stats(db, g.user['id'])
            levels = progress.everyone_levels(db)
            team = []
            for user in roster(db):
                shown = [row['medal_key'] for row in db.execute(
                    'SELECT medal_key FROM featured_honors WHERE user_id=? ORDER BY slot', (user['id'],))]
                kinds = [row['medal_key'] for row in db.execute(
                    'SELECT h.medal_key,COUNT(*) n FROM honors h JOIN tasks t ON t.id=h.task_id '
                    'WHERE h.user_id=? GROUP BY h.medal_key ORDER BY n DESC', (user['id'],))]
                team.append(dict(id=user['id'], name=user['name'], featured=shown or kinds[:3],
                                 level=levels.get(user['id'], progress.level_info(0)),
                                 title=titles.chosen_title(db, user['id']), complete=len(kinds) == len(MEDALS),
                                 build=None))
            team.sort(key=lambda person: (-person['level']['xp'], person['id']))
            shown_builds = blocks.shown_by_user(db)
            for person in team:
                person['build'] = shown_builds.get(person['id'])
            bundles = progress.team_bundles(db)
            week = discover.week_summary(db, g.tz)
            feed = [item for item in discover.team_feed(db, g.user['id'], limit=12) if item['kind'] == 'done'][:6]
            interests = [row['tag'] for row in db.execute('SELECT tag FROM interests WHERE user_id=? ORDER BY rowid', (g.user['id'],))]
            title_board = titles.board(db, g.user['id'])
            bits = stages.all_pieces(db, g.user['id'])
            together = teams.together(db, g.user['id'])
            first_task = db.execute('''SELECT h.task_id,h.stage FROM honors h JOIN tasks t ON t.id=h.task_id
                WHERE h.user_id=? ORDER BY h.awarded_at,h.task_id,h.stage LIMIT 1''',
                                    (g.user['id'],)).fetchone()
            # 还没拿到的勋章，告诉他现在有几个任务能拿到
            can_get = {key: 0 for key in MEDALS}
            for task in discover.open_tasks(db, g.user['id']):
                can_get[medal_key(task)] += 1
        stages_url = app.jinja_env.globals['entry_url']
        parts = {}   # 碎片拼成的勋章：是哪几笔
        for row in chest['all']:
            if row['medal']:
                parts.setdefault(row['medal'], []).append(row)
        by_key = {key: [award for award in awards if award['medal_key'] == key] for key in MEDALS}
        # 没挑过名牌勋章的人，先用拿得最多的三种撑起名牌
        plate_medals = featured or sorted((key for key in MEDALS if by_key[key]), key=lambda key: -len(by_key[key]))[:3]
        case = {}
        for key, info in MEDALS.items():
            got = by_key[key]
            importance, urgency = key.split('-')
            praised = next((award for award in got if award['praise'] and award['praise'] != '成果验收通过。'), None)
            face = praised or (got[0] if got else None)
            case[key] = dict(
                name=info['name'], hue=info['hue'], count=len(got), xp=sum(map(award_xp, got)),
                each=progress.task_xp(key), kind=f'{EFFORT[importance]} · {IMPORTANCE[importance]} · {URGENCY[urgency]}',
                first=month_day(got[-1]['awarded_at']) if got else '', can_get=can_get[key], plate=key in featured,
                find=url_for('index', medal=key),
                # 勋章背面：刻最近一句夸奖，没有夸奖就刻任务名
                back=dict(quote=face['praise'] if praised else face['title'], by=face['owner_name'],
                          on=month_day(face['awarded_at']), praised=bool(praised)) if face else None,
                history=[dict(title=award['title'], by=award['owner_name'], parts=[dict(label=row['label'], title=row['title'], line=row['line'], on=month_day(row['at']),
                                       url=stages_url(row)) for row in (parts.get((award['task_id'], award['stage']), []) if n < 40 else [])], on=month_day(award['awarded_at']), claps=award['claps'],
                              debut=bool(first_task) and (award['task_id'], award['stage']) == tuple(first_task), bonus=award['bonus'], stage=award['stage'],
                              praise=award['praise'] if award['praise'] and award['praise'] != '成果验收通过。' else '',
                              task=None if award['deleted_at'] else url_for('detail', task_id=award['task_id'])) for n, award in enumerate(got)])
        return render_template('honors.html', awards=awards, by_key=by_key, featured=featured, plate_medals=plate_medals,
                               stats=stats, chest=chest, parts=parts, team=team, bundles=bundles, week=week, feed=feed, rows=progress.ROWS, case=case, bits=bits, interests=interests,
                               title_board=title_board, term=recap.term_of(datetime.now(timezone.utc)), together=together,
                               my_build=shown_builds.get(g.user['id']))

    @app.post('/honors/title')
    @login_required
    def choose_title():
        wants_json = request.accept_mimetypes.best == 'application/json'
        try:
            with database(write=True) as db:
                titles.choose(db, g.user['id'], request.form.get('title', ''))
        except InvalidAction as error:
            if wants_json:
                return jsonify(error=str(error)), 400
            flash(str(error), 'error')
            return redirect(url_for('honors') + '#titles')
        if wants_json:
            return jsonify(ok=True)
        flash('名牌上的称号换好了。', 'success')
        return redirect(url_for('honors') + '#titles')

    @app.post('/honors/featured')
    @login_required
    def feature_honors():
        keys = list(dict.fromkeys(request.form.getlist('medals')))
        try:
            if len(keys) > 3 or any(key not in MEDALS for key in keys):
                raise InvalidAction('最多展示三种已获得的勋章。')
            with database(write=True) as db:
                earned = {row['medal_key'] for row in db.execute(
                    'SELECT h.medal_key FROM honors h JOIN tasks t ON t.id=h.task_id WHERE h.user_id=?',
                    (g.user['id'],))}
                if any(key not in earned for key in keys):
                    raise InvalidAction('只能展示自己已获得的勋章。')
                db.execute('DELETE FROM featured_honors WHERE user_id=?', (g.user['id'],))
                db.executemany('INSERT INTO featured_honors (user_id,slot,medal_key) VALUES (?,?,?)',
                               [(g.user['id'], i + 1, key) for i, key in enumerate(keys)])
            flash('名牌已保存。', 'success')
        except InvalidAction as error:
            flash(str(error), 'error')
        return redirect(url_for('honors'))

    @app.post('/honors/reveal')
    @login_required
    def reveal_honors():
        # Read and mark in one transaction: refreshing or opening two tabs cannot replay a batch.
        with database(write=True) as db:
            landed = stages.fresh_xp(db, g.user['id'])
            rows = db.execute("""SELECT h.task_id,h.medal_key,h.bonus,h.stage,t.title,t.importance,t.cold,t.kind,u.name owner,
                    (SELECT body FROM events e WHERE h.stage=0 AND e.task_id=h.task_id AND e.kind='accept' ORDER BY e.id DESC LIMIT 1) praise
                FROM honors h JOIN tasks t ON t.id=h.task_id JOIN users u ON u.id=t.owner_id
                WHERE h.user_id=? AND h.seen_at IS NULL ORDER BY h.awarded_at,h.task_id,h.stage""", (g.user['id'],)).fetchall()
            awards, pile = [dict(row, n=1) for row in rows if not row['stage']][:12], {}
            for row in rows:   # 碎片拼成的同种合成一份，一次补上很多枚时不用一枚枚看
                if row['stage']:
                    pile.setdefault(row['medal_key'], dict(row, n=0))['n'] += 1
            awards = list(pile.values()) + awards
            seen = [row for row in rows if row['stage'] or any(row['task_id'] == award['task_id'] and not award['stage'] for award in awards)]
            db.executemany('UPDATE honors SET seen_at=? WHERE task_id=? AND user_id=? AND stage=?',
                           [(now(), row['task_id'], g.user['id'], row['stage']) for row in seen])
            stages.mark_seen(db, g.user['id'])
            after = progress.person_progress(db, g.user['id'])
            titles_before = db.execute('SELECT COUNT(*) FROM titles_seen WHERE user_id=?', (g.user['id'],)).fetchone()[0]
            fresh_titles = titles.take_unseen(db, g.user['id'])
            teams_after = unlocks.team_count(db, g.user['id'])
            # 颁奖时说出和谁一起做的
            crew = teams.members_by_task(db, [row['task_id'] for row in awards])
            credited = {task_id: {row[0] for row in db.execute('SELECT user_id FROM honors WHERE task_id=? AND stage=0', (task_id,))}
                        for task_id in crew}
        # 这一批之前是什么样：用来算"第一枚""新种类""凑齐一行""全收集""升级"这些要放大庆祝的时刻
        counts = dict(after['counts'])
        for row in awards:
            counts[row['medal_key']] -= row['n']
        # 碎片拼成的不再多给经验；还没看过的碎片带来的经验，跟着这种勋章一起报
        gained = [landed.pop(row['medal_key'], 0) if row['stage'] else award_xp(row) for row in awards]
        xp_before = after['xp'] - sum(gained)
        teams_now = teams_after - sum(row['kind'] == 'team' and not row['stage'] for row in awards)
        total_before = after['total'] - sum(row['n'] for row in awards)
        items = []
        for index, row in enumerate(awards):
            first = counts[row['medal_key']] == 0
            before = dict(counts)
            counts[row['medal_key']] += row['n']
            completed_row = next((label for label, members in progress.ROWS.values()
                                  if row['medal_key'] in members and first and all(counts[k] for k in members)), None)
            everything = first and all(counts.values())
            team_before = teams_now
            teams_now += row['kind'] == 'team' and not row['stage']
            items.append(dict(task_id=row['task_id'], medal_key=row['medal_key'], title=row['title'], owner=row['owner'],
                              praise=row['praise'], big=row['kind'] == 'team', name=MEDALS[row['medal_key']]['name'],
                              xp=gained[index], n=row['n'], bonus=row['bonus'], stage=row['stage'],
                              team=[person['name'] for person in crew.get(row['task_id'], [])
                                    if not row['stage'] and person['id'] != g.user['id'] and person['id'] in credited[row['task_id']]],
                              opens=unlocks.opened_by(before, counts, titles_before, None, team_before, teams_now),
                              debut=total_before == 0 and index == 0,
                              first=first, row=completed_row,
                              tier='all' if everything else 'row' if completed_row else 'new' if first else 'plain'))
        counts_before = dict(after['counts'])
        for row in awards:
            counts_before[row['medal_key']] -= row['n']
        return jsonify(awards=items, before=progress.level_info(xp_before),
                       unlocks=unlocks.opened_by(counts_before, after['counts'], titles_before, titles_before + len(fresh_titles),
                                                 teams_after - sum(row['kind'] == 'team' and not row['stage'] for row in awards), teams_after),
                       titles=[dict(key=t['key'], name=t['name'], how=t['how'], color=t['color']) for t in fresh_titles],
                       after={k: after[k] for k in ('xp', 'level', 'name', 'into', 'span', 'to_next', 'percent', 'kinds', 'complete')})

    # ---------------- 大任务：好几个人一起做的任务；页面和小任务共用 /tasks/<id> ----------------
    @app.get('/big')
    @login_required
    def big_list():
        with database() as db:
            active = home.moving(db, g.user['id'])
            done = teams.listing(db, g.user['id'], ('done',))
            archived_big = archive.archived_count(db, g.user['id'], kind='team')
        return render_template('big_list.html', active=active, done=done, archived_big=archived_big)

    @app.get('/big/new')
    def new_big():
        return redirect(url_for('new_task', kind='team'))

    @app.get('/big/<int:task_id>')
    def old_big(task_id):
        return redirect(url_for('detail', task_id=task_id))

    @app.post('/tasks/<int:task_id>/split')
    @login_required
    def split_task(task_id):
        row = {key: request.form.get(key, '') for key in ('tag', 'kind', 'note', 'place', 'deadline')}
        titles = [line for line in request.form.get('title', '').splitlines() if line.strip()]   # 一行一份
        try:
            path, files = app.config['DATABASE'], attach.numbers(request.form.getlist('attachments'))
            attach.ready(path, g.user['id'], files, big=task_id, pieces=len(titles))
            pieces = teams.split_many(path, task_id, g.user['id'], titles, row, g.tz)
            with database() as db:
                got = db.execute("SELECT importance||'-'||urgency FROM tasks WHERE parent_id=? ORDER BY id DESC LIMIT 1", (task_id,)).fetchone()[0]
            gain = f'得到 {len(titles)} 块「{MEDALS[got]["name"]}」碎片，+{len(titles) * piece_xp(got)} 经验。'
            flash((f'拆出了 {len(titles)} 份分工，谁都能接。' if len(titles) > 1 else f'拆出了一份分工「{titles[0].strip()}」，谁都能接。') + gain, 'success')
            trouble = attach.bind_new(path, g.user['id'], files, pieces[0] if len(pieces) == 1 else task_id)   # 拆几份时挂在大任务上，每份都看得到
            if trouble:
                flash(f'附件没挂上：{trouble}', 'error')
        except InvalidAction as error:
            flash(str(error), 'error')
            return detail(task_id)   # 留在原地，填过的还在
        return redirect(url_for('detail', task_id=task_id) + '#pieces')

    # ---------------- 縁側（游戏角）：全都随便玩；勋章解锁积木的颜色和零件、游戏的玩法和印章，解锁了就一直在 ----------------
    def json_error(error):
        return jsonify(error=str(error)), 400

    @app.get('/play')
    @login_required
    def play():
        with database(write=True) as db:
            board = unlocks.board(db, g.user['id'])
            state = games.lines_state(db, g.user['id'])
            best = games.stamp_best(db, g.user['id'])
            game_titles = [item for item in titles.board(db, g.user['id']) if item['key'] in games.GAME_TITLES]
            today_set = games.daily_state(db, g.user['id'], games.today())
            daily_count = games.daily_count(db)
            mine = blocks.mine(db, g.user['id'])
            wall = list(blocks.shown_by_user(db).values())
            unlocks.mark_seen(db, g.user['id'])   # 看过了，导航上的「新」收起来
        have = {item['id'] for item in board if item['open']}
        return render_template('play.html', board=board, lines=state, best=best, modes=games.MODES, have=have,
                               game_titles=game_titles, levels=games.LEVELS, today_set=today_set, daily_count=daily_count,
                               mine=mine[:4], builds=len(mine), wall=wall, colors=blocks.COLORS,
                               sample=blocks.settle([list(item) for item in blocks.SAMPLE]))

    # ---------- 积木 ----------
    @app.get('/play/blocks')
    @login_required
    def play_blocks():
        wanted = request.args.get('id', '')
        with database() as db:
            parts, colors = blocks.palette(db, g.user['id'])
            mine = blocks.mine(db, g.user['id'])
        build = next((item for item in mine if str(item['id']) == wanted), None)
        if wanted and not build:
            return redirect(url_for('play_blocks'))
        editor = dict(parts={part['id']: {k: part[k] for k in ('open', 'name', 'need')} for part in parts},
                      colors={color['id']: {k: color[k] for k in ('hex', 'open', 'name', 'need')} for color in colors},
                      build=build)
        return render_template('blocks.html', parts=parts, colors=colors, mine=mine, build=build, size=blocks.BOARD,
                               levels=blocks.LEVELS, backgrounds=blocks.BACKGROUNDS, max_parts=blocks.MAX_PARTS, editor=editor)

    @app.post('/play/blocks/save')
    @login_required
    def save_build():
        data = request.get_json(silent=True) or {}
        build_id = data.get('id')
        try:
            saved = blocks.save(app.config['DATABASE'], g.user['id'], build_id if isinstance(build_id, int) else None,
                                data.get('name', ''), data.get('bg', 'paper'), data.get('parts'), data.get('view', 0))
        except InvalidAction as error:
            return json_error(error)
        return jsonify(id=saved, url=url_for('play_blocks', id=saved))

    @app.post('/play/blocks/<int:build_id>/show')
    @login_required
    def show_build(build_id):
        try:
            shown = blocks.show(app.config['DATABASE'], g.user['id'], build_id)
        except InvalidAction as error:
            return json_error(error)
        return jsonify(shown=shown)

    @app.post('/play/blocks/<int:build_id>/delete')
    @login_required
    def delete_build(build_id):
        try:
            blocks.delete(app.config['DATABASE'], g.user['id'], build_id)
        except InvalidAction as error:
            flash(str(error), 'error')
        return redirect(url_for('play_blocks'))

    # ---------- 一笔画 ----------
    def lines_page(kind, value, board):
        with database() as db:
            state = games.lines_state(db, g.user['id'])
            days = games.daily_overview(db, g.user['id'])
            shown = value[0] if kind == 'daily' else games.today()
            daily = dict(count=games.daily_count(db, shown), day=next(day for day in days if day['day'] == shown))
        name, nodes, edges = board
        solve = {'level': lambda: url_for('solve_lines', level=value),
                 'daily': lambda: url_for('solve_daily', day=value[0], n=value[1]) if kind == 'daily' else '',
                 'random': lambda: url_for('solve_random', seed=value)}[kind]()
        return render_template('lines.html', kind=kind, value=value, state=state, name=name, levels=games.LEVELS,
                               board=dict(nodes=nodes, edges=edges), solve=solve, daily=daily, days=days,
                               random_need=unlocks.need_text(unlocks.BY_ID['random'][3]))

    @app.get('/play/lines')
    @login_required
    def play_lines():
        with database() as db:
            state = games.lines_state(db, g.user['id'])
        wanted = request.args.get('level', '')
        unsolved = [n for n in state['open'] if n not in state['solved']]
        level = int(wanted) if wanted.isdigit() else (unsolved[0] if unsolved else state['open'][-1])
        if level not in state['open']:
            return redirect(url_for('play_lines'))
        return lines_page('level', level, games.LEVELS[level - 1])

    # 每天的关卡：不带日期就去今天还没画的那一关
    @app.get('/play/lines/daily')
    @app.get('/play/lines/daily/<day>/<int:n>')
    @login_required
    def play_daily(day=None, n=None):
        with database() as db:
            if day is None:
                state = games.daily_state(db, g.user['id'], games.today())
                return redirect(url_for('play_daily', day=state['day'], n=state['next'] or state['total']))
            if day not in games.recent_days():
                return redirect(url_for('play_daily'))
            state = games.daily_state(db, g.user['id'], day)
        if n not in state['open']:
            return redirect(url_for('play_daily', day=day, n=state['next'] or state['total']))
        return lines_page('daily', (day, n), games.daily_board(day, n))

    @app.get('/play/lines/random')
    @app.get('/play/lines/random/<int:seed>')
    @login_required
    def play_random(seed=None):
        with database() as db:
            if not games.lines_state(db, g.user['id'])['random']:
                flash(f'随机一笔要{unlocks.need_text(unlocks.BY_ID["random"][3])}才开。', 'error')
                return redirect(url_for('play'))
        if seed is None or seed > 2 ** 31:
            return redirect(url_for('play_random', seed=secrets.randbelow(10 ** 6)))
        return lines_page('random', seed, games.random_board(seed))

    def solve_with(kind, value):
        raw = request.form.get('stroke', '')
        try:
            stroke = [int(part) for part in raw.split(',')] if raw else []
        except ValueError:
            return json_error('笔画数据不对。')
        try:
            result = games.solve(app.config['DATABASE'], g.user['id'], kind, value, stroke)
        except InvalidAction as error:
            return json_error(error)
        state = result['state']
        reply = dict(first=result['first'], titles=result['titles'], solved=len(state['solved']), total=state['total'],
                     daily=result['daily'])
        if kind == 'level' and value < state['total']:
            reply['next'] = url_for('play_lines', level=value + 1) if value + 1 in state['open'] else None
        elif kind == 'daily':
            day = result['day']
            reply.update(solved=len(day['solved']), total=day['total'], label=day['label'])
            reply['next'] = url_for('play_daily', day=value[0], n=value[1] + 1) if value[1] < day['total'] else None
        elif kind == 'random':
            reply['next'] = url_for('play_random')
        return jsonify(reply)

    @app.post('/play/lines/<int:level>')
    @login_required
    def solve_lines(level):
        return solve_with('level', level)

    @app.post('/play/lines/daily/<day>/<int:n>')
    @login_required
    def solve_daily(day, n):
        return solve_with('daily', (day, n))

    @app.post('/play/lines/random/<int:seed>')
    @login_required
    def solve_random(seed):
        return solve_with('random', seed)

    # ---------- 盖章挑战 ----------
    @app.get('/play/stamp')
    @login_required
    def play_stamp():
        with database() as db:
            best = games.stamp_best(db, g.user['id'])
            have = unlocks.unlocked(db, g.user['id'])
            title = titles.chosen_title(db, g.user['id']) or next(
                (item for item in titles.board(db, g.user['id']) if item['done'] and item['seen']), None)
        needs = {item[0]: unlocks.need_text(item[3]) for item in unlocks.ITEMS}
        modes = {key: dict(mode, open=games.mode_open(have, key), need=needs.get(mode['unlock'], ''))
                 for key, mode in games.MODES.items()}
        styles = [dict(key=key, name=name, open=unlock is None or unlock in have, need=needs.get(unlock, ''))
                  for key, name, unlock in games.STYLES]
        styles.append(dict(key='title', name=title['name'] if title else '称号', open=bool(title) and 'style:title' in have,
                           need=needs['style:title'], color=title['color'] if title else None))
        return render_template('stamp.html', best=best, modes=modes, styles=styles)

    @app.post('/play/stamp/start')
    @login_required
    def start_stamp():
        mode = request.form.get('mode', 'normal')
        try:
            run = games.start_stamp(app.config['DATABASE'], g.user['id'], mode)
        except InvalidAction as error:
            return json_error(error)
        return jsonify(run=run, finish=url_for('finish_stamp', run_id=run), mode=mode, **games.MODES[mode])

    @app.post('/play/stamp/<int:run_id>')
    @login_required
    def finish_stamp(run_id):
        try:
            score, combo = (int(request.form.get(name, '')) for name in ('score', 'combo'))
        except ValueError:
            return json_error('分数不对，没有记录。')
        try:
            result = games.finish_stamp(app.config['DATABASE'], g.user['id'], run_id, score, combo)
        except InvalidAction as error:
            return json_error(error)
        return jsonify(result)

    # ---------------- 学期绘卷 ----------------
    @app.get('/recap')
    @login_required
    def recap_page():
        current = recap.term_of(datetime.now(timezone.utc))
        term = request.args.get('term') or current
        if not recap.bounds(term):
            abort(404)
        requested_style = request.args.get('style')
        with database() as db:
            data = recap.build(db, g.user['id'], term)
            terms = recap.terms(db, g.user['id'])
            story = recap_story.load(db, g.user['id'], term, requested_style, data)
        share = recap_story.share_payloads(data, g.user['name'], story)
        return render_template('recap.html', recap=data, story=story, share=share, terms=terms, current=current,
                               label=recap.label, days_left=recap.days_left(term) if term == current else None)

    @app.post('/recap/refresh')
    @login_required
    def recap_refresh():
        current = recap.term_of(datetime.now(timezone.utc))
        term = request.form.get('term') or (request.get_json(silent=True) or {}).get('term') or current
        style = request.form.get('style') or (request.get_json(silent=True) or {}).get('style') or recap_story.DEFAULT_STYLE
        wants_json = request.is_json or 'application/json' in request.headers.get('Accept', '')
        try:
            res = recap_story.request_refresh(app.config['DATABASE'], g.user['id'], term, style)
        except InvalidAction as error:
            if wants_json:
                return json_error(error)
            flash(str(error), 'error')
            return redirect(url_for('recap_page', term=current))
        if wants_json:
            return jsonify(ok=True, **res)
        flash(f'已请图书管理员按「{recap_story.STYLES[style]}」重新编纂绘卷，稍后刷新即可看到。', 'success')
        return redirect(url_for('recap_page', term=term, style=style))

    @app.get('/recap/status')
    @login_required
    def recap_status():
        current = recap.term_of(datetime.now(timezone.utc))
        term = request.args.get('term') or current
        if not recap.bounds(term):
            abort(404)
        style = request.args.get('style')
        with database() as db:
            data = recap.build(db, g.user['id'], term)
            story = recap_story.load(db, g.user['id'], term, style, data)
        return jsonify(state=story['state'], style=story['style'], ready_projects=story['ready_projects'],
                       total_projects=story['total_projects'], updated_at=story['updated_at'], online=story['online'])

    @app.get('/tasks/<int:task_id>')
    @login_required
    def detail(task_id):
        with database() as db:
            task = db.execute('''SELECT t.*,u.name owner_name FROM tasks t JOIN users u ON u.id=t.owner_id WHERE t.id=?''',
                              (task_id,)).fetchone()
            if not task or (task['deleted_at'] is not None and task['owner_id'] != g.user['id']
                            and not archive.is_admin(g.user['id'])):
                abort(404)
            if task['purged']:
                abort(404)
            trashed = task['deleted_at'] is not None
            trash_days_left = archive.days_left_in_trash(task['deleted_at']) if trashed else 0
            team = task['kind'] == 'team'
            # 拆出来的分工：它属于哪个大任务
            big, siblings = None, []
            if task['parent_id']:
                big = db.execute('''SELECT t.*,u.name owner_name FROM tasks t JOIN users u ON u.id=t.owner_id WHERE t.id=?''',
                                 (task['parent_id'],)).fetchone()
                if big:
                    big = dict(big, members=teams.members_by_task(db, [big['id']])[big['id']])
                    if not trashed:
                        siblings = projects.siblings(db, big['id'], g.user['id'], task_id)
            # 一起做的人、拆出来的分工（只有大任务有）和各自在做的人、这次发了勋章的人
            members = teams.members_by_task(db, [task_id])[task_id]
            # 原成员仍显示在任务历史里；新的选人控件只给出当前有权限的成员。
            eligible = {person['id'] for person in roster(db)} if members else set()
            selectable_members = [person for person in members if person['id'] in eligible]
            pieces = teams.shares(db, [task_id], g.user['id'])[task_id] if team and not trashed else []
            piece_crews = teams.members_by_task(db, [piece['id'] for piece in pieces])
            credited = [dict(row) for row in db.execute('''SELECT h.user_id id,u.name,h.awarded_at FROM honors h
                JOIN users u ON u.id=h.user_id WHERE h.task_id=? AND h.stage=0 ORDER BY h.user_id''', (task_id,))]
            events = db.execute('SELECT e.*,u.name FROM events e JOIN users u ON u.id=e.user_id WHERE task_id=? ORDER BY e.id', (task_id,)).fetchall()
            award = db.execute('SELECT * FROM honors WHERE task_id=? AND stage=0 ORDER BY user_id=? DESC,user_id', (task_id, g.user['id'])).fetchone()
            tags = discover.tags_by_task(db, [task_id])[task_id]
            claps = db.execute('SELECT COUNT(*) n, COALESCE(SUM(user_id=?),0) mine FROM claps WHERE task_id=?',
                               (g.user['id'], task_id)).fetchone()
            earned = discover.earned_keys(db, g.user['id'])
            # 新人第一单：一起做的人里有还没拿过勋章的，提醒验收的人多给一点鼓励；做完后标出谁拿到了第一枚
            newcomers = [person['name'] for person in members if not trashed and task['status'] in ('active', 'review')
                         and person['id'] != g.user['id'] and not db.execute(
                             'SELECT 1 FROM honors h JOIN tasks t ON t.id=h.task_id WHERE h.user_id=?',
                             (person['id'],)).fetchone()]
            debuts = [person['name'] for person in credited if not trashed and not db.execute(
                'SELECT 1 FROM honors h JOIN tasks t ON t.id=h.task_id WHERE h.user_id=? '
                'AND (h.awarded_at<? OR (h.awarded_at=? AND h.task_id<?))',
                (person['id'], person['awarded_at'], person['awarded_at'], task_id)).fetchone()]
            team_tags = [row[0] for row in db.execute('SELECT name FROM org_tags ORDER BY position,name')] if team else []
            ext_pending = None if trashed else extend.pending(db, task_id)
            ext_done = extend.approved(db, task_id)
            ext_checker = False if trashed else extend.checker(db, task, g.user['id'])
            shame_active = [] if trashed else shame.active_for_task(db, task_id, g.user['id'])
            shame_can_manage = False if trashed else shame.can_manage(db, task, g.user['id'])
            shame_candidates = shame.candidates(db, task, g.user['id']) if shame_can_manage else []
            shame_default_kind = shame.default_kind(db, task) if shame_can_manage else 'overdue'
            topics = talk.for_task(db, task_id)
            chosen = private.current_people(db, task_id)   # 公开的任务是 None
            work = stages.board(db, task, events, g.user['id'])
            context = None if trashed else library.for_task(db, task, g.user['id'])
            files = attach.for_task(db, task, g.user['id'])
            files_dropped = attach.dropped(db, task, g.user['id'])
            files_add = attach.can_add(db, task_id, g.user['id'])
            attached = attach.unbound(db, g.user['id'], request.form.getlist('attachments'))   # 拆分工没过，传好的还在
            step_in = not trashed and can_step_in(db, task, g.user['id'], [person['id'] for person in members])
            why = []
            if not trashed and task['owner_id'] != g.user['id'] and task['status'] in ('open', 'active'):
                # 详情页按分量从高到低说理由（推荐卡上为了三张不重样，第一句会换）
                why = next((pick['reasons'] for pick in discover.recommend(db, g.user['id'], limit=None)
                            if pick['task']['id'] == task_id), [])
        feedback = session.pop('task_feedback', None)
        if feedback and feedback['task_id'] != task_id:
            feedback = None
        member = any(person['id'] == g.user['id'] for person in members)
        in_time = task['deadline'] > now() or (big and big['status'] in ('open', 'active') and big['deadline'] > now())
        parent_open = not task['parent_id'] or parent_allows_join(big, g.user['id'], [p['id'] for p in big['members']] if big else [])
        seat_open = not trashed and parent_open and task['status'] in ('open', 'active') and in_time and \
            (not task['team_size'] or len(members) < task['team_size'])
        return render_template('detail.html', task=task, events=events, award=award, feedback=feedback, tags=tags, big=big, siblings=siblings,
                               claps=claps, new_kind=medal_key(task) not in earned, why=why[:3], newcomers=newcomers,
                               debuts=debuts, team=team, members=members, selectable_members=selectable_members,
                               member=member, seat_open=seat_open,
                               pieces=pieces, piece_crews=piece_crews, team_tags=team_tags,
                               credited=credited, topics=topics, chosen=chosen, work=work, context=context, view=request.args.get('view', ''),
                               files=files, files_dropped=files_dropped, files_add=files_add, attached=attached,
                               on_own=on_own(task, big, [person['id'] for person in members] + [g.user['id']] * step_in), ext_pending=ext_pending, ext_done=ext_done, ext_checker=ext_checker,
                               ext_ask=not trashed and task['status'] == 'active' and member and not ext_checker,
                               ext_push=not trashed and ext_checker and task['status'] in ('open', 'active'),
                               shame_active=shame_active, shame_can_manage=shame_can_manage,
                               shame_candidates=shame_candidates, shame_default_kind=shame_default_kind,
                               trashed=trashed, trash_days_left=trash_days_left,
                               step_in=step_in, pieces_busy=sum(piece['status'] in ('active', 'review') for piece in pieces))

    @app.post('/tasks/<int:task_id>/extend/<move>')
    @login_required
    def extend_task(task_id, move):
        if move not in ('ask', 'yes', 'no', 'push'):
            abort(404)
        try:
            path, uid = app.config['DATABASE'], g.user['id']
            deadline, body = request.form.get('deadline', ''), request.form.get('body', '')
            if move == 'ask':
                extend.ask(path, task_id, uid, deadline, body, g.tz)
                with database() as db:
                    name = db.execute('SELECT u.name FROM tasks t JOIN users u ON u.id=t.owner_id WHERE t.id=?',
                                      (task_id,)).fetchone()[0]
                message = f'已申请延期，等 {name} 回复。'
            elif move == 'push':
                extend.push(path, task_id, uid, deadline, body, g.tz)
                message = '截止时间已延后。'
            else:
                extend.decide(path, task_id, uid, move == 'yes', body)
                message = '已同意，截止时间延后了。' if move == 'yes' else '已回复，这次不延。'
            flash(message, 'success')
        except InvalidAction as error:
            flash(str(error), 'error')
        return redirect(url_for('detail', task_id=task_id) + '#extend')

    @app.post('/tasks/<int:task_id>/clap')
    @login_required
    def clap_task(task_id):
        wants_json = request.accept_mimetypes.best == 'application/json'
        try:
            count = clap(app.config['DATABASE'], task_id, g.user['id'])
        except InvalidAction as error:
            if wants_json:
                return jsonify(error=str(error)), 400
            flash(str(error), 'error')
            return back()
        return jsonify(claps=count) if wants_json else back()

    @app.post('/tasks/<int:task_id>/dismiss')
    @login_required
    def dismiss_task(task_id):
        wants_json = request.accept_mimetypes.best == 'application/json'
        try:
            dismiss(app.config['DATABASE'], task_id, g.user['id'])
        except InvalidAction as error:
            if wants_json:
                return jsonify(error=str(error)), 400
            flash(str(error), 'error')
        return jsonify(ok=True) if wants_json else back()

    @app.post('/tasks/<int:task_id>/<action>')
    @login_required
    def task_action(task_id, action):
        try:
            # 大任务验收时勾选给谁发勋章；表单里没有这一栏时发给一起做的每个人
            credit = [int(uid) for uid in request.form.getlist('credit') if uid.isdigit()] if request.form.get('credit_form') else None
            noted = action == 'comment' and request.form.get('progress') == '1'
            state = act(app.config['DATABASE'], task_id, g.user['id'], action, request.form.get('body', ''), credit, progress=noted)
            if action in ('claim', 'join', 'submit', 'accept', 'return'):   # 小任务的「认领」就是加入
                session['task_feedback'] = {'task_id': task_id, 'action': {'claim': 'join', 'submit': 'finish' if state == 'done' else 'submit'}.get(action, action)}
            if noted:
                session['task_feedback'] = {'task_id': task_id, 'action': 'log'}
            if action == 'submit' or noted:
                with database() as db:
                    session['task_feedback'].update(stages.receipt(db, task_id, g.user['id']))
            if noted:
                return redirect(url_for('detail', task_id=task_id, view='talk') + '#receipt')
            flash({'accept': '验收通过，勋章已经发出去了。', 'join': '加入了，一起做吧。', 'claim': '接下了，开工吧。',
                   'leave': '已经退出。'}.get(action, '操作已保存。'),
                  'success')
        except InvalidAction as error:
            flash(str(error), 'error')
        if action == 'comment':
            return redirect(url_for('detail', task_id=task_id, view='talk') + '#talk')
        return redirect(url_for('detail', task_id=task_id))

    @app.errorhandler(400)
    @app.errorhandler(404)
    @app.errorhandler(413)
    def error_page(error):
        if request.path.startswith('/api/v1/') or request.endpoint == 'my_dingtalk':
            return jsonify(ok=False, error=dict(code='http_error', message=error.description)), error.code
        return render_template('error.html', error=error), error.code

    @app.errorhandler(OverflowError)
    def no_such_number(error):
        if 'SQLite' not in str(error):
            raise error
        return error_page(NotFound())   # 网址里的编号大得存不下，当然没有

    if app.config.get('TEAM_ACCOUNTS_DATABASE') or os.environ.get('TEAM_ACCOUNTS_DATABASE'):
        from bounty.team_auth import install
        install(app, app.config.get('TEAM_ACCOUNTS_DATABASE') or os.environ['TEAM_ACCOUNTS_DATABASE'])
    private.install(app)
    from bounty.api import install as install_api
    install_api(app)
    talk.install(app)
    from bounty import daily_pages
    daily_pages.install(app)
    notes.install(app)
    alerts.install(app)
    shame.install(app)
    archive.install(app)
    richtext.install(app)
    stages.install(app)
    work.install(app)
    library_pages.install(app)
    attach.install(app)
    return app


if __name__ == '__main__':
    create_app().run(host='127.0.0.1', port=int(os.environ.get('PORT', '5080')), debug=False)
