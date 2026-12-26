"""工作量：每个人一段时间里做了哪些事、拿了哪些勋章，每一笔都点得到原处。

「大家 → 工作量」先并排看所有人，再点进一个人看按任务分好的明细和每枚勋章的来源。数的是贡献账（stages.py），
不另外打分，也不排名次。私密任务算数，但不该看到的人只看到「私密任务」。"""
from datetime import datetime, timedelta, timezone

from flask import Blueprint, abort, g, redirect, render_template, request, url_for

from . import private, recap, stages
from .db import connect, roster
from .honors import MEDALS, award_xp, medal_key
from .progress import earned_xp
from .service import InvalidAction, now

PERIODS = {'week': '这周', 'month': '这个月', 'term': '这学期', 'all': '全部'}
SHOWN = 40   # 一个人一行最多画这么多条小绶带，其余写成 +N


def since(period, tz):
    """这段时间从哪一刻开始（UTC）；按看的人当地的周一、1 号算，学期跟着团队时区。"""
    if period not in PERIODS:
        raise InvalidAction('时间段只能是 week、month、term 或 all。')
    if period == 'all':
        return ''
    if period == 'term':
        start = recap.bounds(recap.term_of(datetime.now(timezone.utc)))[0]
    else:
        today = datetime.now(tz).replace(hour=0, minute=0, second=0, microsecond=0)
        start = today - timedelta(days=today.weekday()) if period == 'week' else today.replace(day=1)
    return start.astimezone(timezone.utc).isoformat(timespec='seconds')


def settle_medals(path):
    """以前的手帳进展先算进来，攒齐了还没拼的先拼好，数出来的勋章才对。平时没有要补的，不写库。"""
    stages.catch_up(path)
    with connect(path) as db:
        waiting = db.execute('''SELECT 1 FROM delivery_people p JOIN deliveries d ON d.id=p.delivery_id JOIN tasks t ON t.id=d.task_id
            WHERE p.used=0 GROUP BY p.user_id,t.importance,t.urgency HAVING COUNT(*)>=? LIMIT 1''', (stages.PIECES,)).fetchone()
    if waiting:
        with connect(path, write=True) as db:
            stages.assemble_all(db)


def everyone(db, viewer, start):
    """每个人一行：贡献几份、各是什么、拿了哪些勋章、多少经验、手上还开着几件。做得多的在前；这段时间没有记录的单独放。"""
    people = {row['id']: dict(id=row['id'], name=row['name'], tally=dict.fromkeys(stages.CONTRIBUTIONS, 0), ribbons=[], medals={}, total=0,
                              open=0, late=0) for row in roster(db)}
    for row in db.execute('''SELECT p.user_id,d.kind,t.importance||'-'||t.urgency key,COUNT(*) n FROM delivery_people p
            JOIN deliveries d ON d.id=p.delivery_id JOIN tasks t ON t.id=d.task_id WHERE d.created_at>=? GROUP BY 1,2,3''', (start,)):
        person = people.get(row['user_id'])
        if person is None:
            continue
        person['tally'][row['kind']] += row['n']
        person['total'] += row['n']
        person['ribbons'].append((row['kind'], row['key'], row['n']))
    for row in db.execute('SELECT user_id,medal_key,COUNT(*) n FROM honors WHERE awarded_at>=? GROUP BY 1,2', (start,)):
        if row['user_id'] in people:
            people[row['user_id']]['medals'][row['medal_key']] = row['n']
    for row in db.execute('''SELECT m.user_id,COUNT(*) n,SUM(t.deadline<=:now) late FROM task_members m JOIN tasks t ON t.id=m.task_id
            LEFT JOIN tasks b ON b.id=t.parent_id WHERE t.status='active' AND t.deleted_at IS NULL AND b.deleted_at IS NULL
              AND COALESCE(b.status,'')<>'done' AND NOT EXISTS (SELECT 1 FROM tasks c WHERE c.parent_id=t.id AND c.deleted_at IS NULL)
            GROUP BY 1''', dict(now=now())):
        if row['user_id'] in people:
            people[row['user_id']].update(open=row['n'], late=row['late'])
    gained, kinds, keys = earned_xp(db, since=start), list(stages.CONTRIBUTIONS), list(MEDALS)
    for person in people.values():
        person['xp'] = gained.get(person['id'], 0)
        person['medals'] = [(key, person['medals'][key]) for key in keys if key in person['medals']]
        person['count'] = sum(n for _, n in person['medals'])
        # 同一种贡献挨在一起，一眼看得出主要在做什么；太多时按比例留
        scale = min(1, SHOWN / person['total']) if person['total'] else 1
        person['ribbons'] = [(kind, key) for kind, key, n in sorted(person['ribbons'], key=lambda r: (kinds.index(r[0]), keys.index(r[1])))
                             for _ in range(max(1, round(n * scale)))][:SHOWN]
    rows = list(people.values())
    busy = sorted((p for p in rows if p['total'] or p['count']), key=lambda p: (-p['xp'], p['name']))
    return dict(people=busy, idle=[p for p in rows if not (p['total'] or p['count'])],
                total=sum(p['total'] for p in busy), medals=sum(p['count'] for p in busy))


def medals(db, user_id, viewer, start=''):
    """拿到的每枚勋章从哪来：做完整个任务得的，写是哪个任务、谁验收、夸了什么；碎片拼成的，列出那几份小贡献。"""
    secret = private.hidden(db, viewer)
    parts = {}
    for row in stages.ledger(db, user_id, viewer, limit=100000):
        if row['medal']:
            parts.setdefault(row['medal'], []).append(row)
    found = []
    for row in db.execute('''SELECT h.task_id,h.stage,h.medal_key,h.awarded_at at,h.bonus,t.title,t.brief,t.kind task_kind,t.deleted_at,t.purged,t.category,
            (SELECT u.name FROM events e JOIN users u ON u.id=e.user_id WHERE h.stage=0 AND e.task_id=h.task_id AND e.kind='accept' ORDER BY e.id DESC LIMIT 1) by,
            (SELECT e.id FROM events e WHERE h.stage=0 AND e.task_id=h.task_id AND e.kind='accept' ORDER BY e.id DESC LIMIT 1) event_id,
            (SELECT e.body FROM events e WHERE h.stage=0 AND e.task_id=h.task_id AND e.kind='accept' ORDER BY e.id DESC LIMIT 1) praise
            FROM honors h JOIN tasks t ON t.id=h.task_id WHERE h.user_id=? AND h.awarded_at>=? ORDER BY h.awarded_at DESC,h.task_id DESC,h.stage DESC''',
                          (user_id, start)):
        title, opens = stages.name_for(row, viewer, user_id, secret)
        shown = opens or viewer == user_id and row['task_id'] not in secret
        found.append(dict(key=row['medal_key'], name=MEDALS[row['medal_key']]['name'], at=row['at'], whole=not row['stage'], title=title,
                          task_id=row['task_id'] if opens else None, view='results', anchor=f"e{row['event_id']}" if row['event_id'] else '',
                          by=row['by'], praise=row['praise'] if shown and row['praise'] and row['praise'] != '成果验收通过。' else '',
                          xp=award_xp(row) if not row['stage'] else 0, parts=parts.get((row['task_id'], row['stage']), [])))
    return found


def by_task(rows):
    """贡献账按任务分好，最近动过的任务在前。"""
    groups = {}
    for row in rows:
        group = groups.setdefault(row['group'], dict(title=row['title'], task_id=row['task_id'], key=row['key'], status=row['status'],
                                                     deadline=row['deadline'], at=row['at'], rows=[], xp=0))
        group['rows'].append(row)
        group['xp'] += row['xp']
    return list(groups.values())


def one(db, user_id, viewer, start):
    """一个人这段时间的全部：贡献账、按任务分好的明细、勋章来源。"""
    person = db.execute('SELECT id,name FROM users WHERE id=?', (user_id,)).fetchone()
    if not person:
        return None
    rows = stages.ledger(db, user_id, viewer, limit=100000, since=start)
    tally = dict.fromkeys(stages.CONTRIBUTIONS, 0)
    for row in rows:
        tally[row['kind']] += 1
    return dict(person=dict(person), tally=tally, rows=rows, tasks=by_task(rows), medals=medals(db, user_id, viewer, start),
                xp=earned_xp(db, user_id, start).get(user_id, 0))


def install(app):
    path = app.config['DATABASE']
    page = Blueprint('work', __name__, url_prefix='/team/work')

    @page.before_request
    def signed_in():
        if not g.get('user'):
            return redirect(url_for('auth', mode='login'))

    def period():
        chosen = request.args.get('period', 'week')
        return chosen if chosen in PERIODS else 'week'

    @page.get('')
    def board():
        settle_medals(path)
        with connect(path) as db:
            data = everyone(db, g.user['id'], since(period(), g.tz))
        return render_template('work_team.html', data=data, period=period(), periods=PERIODS)

    @page.get('/<int:user_id>')
    def person(user_id):
        settle_medals(path)
        with connect(path) as db:
            data = one(db, user_id, g.user['id'], since(period(), g.tz))
        if not data:
            abort(404)
        return render_template('work_person.html', data=data, person=data['person'], period=period(), periods=PERIODS)

    app.register_blueprint(page)
