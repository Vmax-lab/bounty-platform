"""学期绘卷的图书管理员编纂层（网站侧）：卷宗聚合、增量哈希、排队租约、结果校验与公开脱敏。

- 采用分治（Map-Reduce）结构：
  1. Map（按项目）：每个参与的项目单独总结并按 source_hash 缓存到 recap_project_stories；
     只有有新进展的项目才需要重新总结，不管项目大小都会被纳入，不丢工作。
  2. Reduce（整学期总览）：读齐全部项目摘要和节奏指标，生成总主题、节奏便签、4 字定制印章和馆长来信。
- 网站只负责出题、收卷、核对权限与套话黑名单，模型调用全在图书管理员机器（mission_recap.py）完成。
- 公开分享脱敏：私密项目（is_private=1）在公开版长图里自动折叠为匿名「内部专项」，不暴露项目名和任务名。"""
import hashlib
import json
import re
from datetime import datetime, timezone

from . import library, private, recap, stages
from .db import connect
from .librarian import ago, online
from .service import InvalidAction, now

STYLES = {
    'factual': '克制纪实',
    'playful': '轻松吐槽',
    'briefing': '硬核战报',
}
DEFAULT_STYLE = 'factual'
TRIES = 3
LEASE_MIN = 15       # 机器断掉超过这么多分钟，把这一步放回队列
QUIET_MIN = 30       # 闲时自动编纂：最近一条活动过去这么久才开始，免得刚改完就反复跑
AGAIN_MIN = 24 * 60  # 闲时自动更新的间隔；本人手动点重编不受限

BANNED_PHRASES = (
    '砥砺前行', '不负韶华', '星辰大海', '彰显了', '赋能', '再创辉煌',
    '圆满收官', '携手共进', '凝心聚力', '硕果累累', '不忘初心', '勇攀高峰',
    '谱写新篇', '奋楫笃行', '交出了满意的答卷', '长足进步', '可喜成绩',
)
THREAD_STATUSES = ('done', 'active', 'mixed')
MAX_PROJECT_TASKS = 24
MAX_TASK_SAMPLES = 4


def _clean_text(value, what, limit, min_len=0):
    if not isinstance(value, str):
        raise InvalidAction(f'{what} 需要是文字。')
    cleaned = ' '.join(re.sub(r'[\x00-\x1f\x7f]', ' ', value).split()).strip()
    if len(cleaned) < min_len:
        raise InvalidAction(f'{what} 太短了，至少 {min_len} 个字。')
    if len(cleaned) > limit:
        cleaned = cleaned[:limit].strip()
    library.check_secrets(cleaned, what)
    return cleaned


def find_cliches(*texts):
    """返回命中的套话列表（去重保序）。"""
    joined = '\n'.join(t for t in texts if isinstance(t, str))
    return [phrase for phrase in BANNED_PHRASES if phrase in joined]


def _check_cliches(what, *texts):
    hits = find_cliches(*texts)
    if hits:
        raise InvalidAction(f'{what} 带有模板套话（{"、".join(hits[:4])}），换具体事实来写。')


def _digest(payload):
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
    return hashlib.sha256(raw.encode('utf-8', 'ignore')).hexdigest()[:16]


def _task_excerpts(db, user_id, task_ids, span):
    """补充每个任务的简短背景与本人最新几条真实记录，给图书管理员写具体细节用。"""
    if not task_ids:
        return {}
    marks = ','.join('?' * len(task_ids))
    info = {}
    for row in db.execute(f'SELECT id,description,requirements FROM tasks WHERE id IN ({marks})', list(task_ids)):
        desc = stages.headline(row['description'] or '', 120)
        info[row['id']] = dict(desc=desc, entries=[])
    # 按时间倒序取本人在该任务下的若干条进展/成果（去掉过长日志）
    for row in db.execute(f'''SELECT d.task_id,d.kind,d.created_at,COALESCE(NULLIF(d.body,''),e.body,n.body,'') body
        FROM delivery_people p JOIN deliveries d ON d.id=p.delivery_id
        LEFT JOIN events e ON e.id=d.event_id AND e.task_id=d.task_id
        LEFT JOIN notes n ON n.id=d.note_id
        WHERE p.user_id=? AND d.task_id IN ({marks}) AND d.created_at>=? AND d.created_at<?
        ORDER BY d.created_at DESC,d.id DESC''', (user_id, *task_ids, *span)):
        slot = info.setdefault(row['task_id'], dict(desc='', entries=[]))
        if len(slot['entries']) >= MAX_TASK_SAMPLES:
            continue
        text = stages.headline(row['body'] or '', 90)
        if text and text not in slot['entries']:
            slot['entries'].append(f"[{stages.CONTRIBUTIONS.get(row['kind'], row['kind'])} {row['created_at'][:10]}] {text}")
    return info


def dossier(db, user_id, term, recap_data=None):
    """为一个成员的某学期构造确定性卷宗，包含每个项目的 source_hash 和整学期的 projects_hash。"""
    span_bounds = recap.bounds(term)
    if not span_bounds:
        return None
    span = (span_bounds[0].isoformat(), span_bounds[1].isoformat())
    user = db.execute('SELECT id,name FROM users WHERE id=?', (user_id,)).fetchone()
    if not user:
        return None
    data = recap_data or recap.build(db, user_id, term)
    secret = private.hidden(db, user_id)

    all_task_ids = [t['raw_id'] for p in data['projects'] for t in p['tasks'][:MAX_PROJECT_TASKS] if t['raw_id'] not in secret]
    excerpts = _task_excerpts(db, user_id, all_task_ids, span)

    projects_out = []
    project_hashes = []
    for p in data['projects']:
        shown_tasks = []
        for t in p['tasks'][:MAX_PROJECT_TASKS]:
            ex = excerpts.get(t['raw_id'], dict(desc='', entries=[]))
            samples = ex['entries'] or t['sample_lines'][:MAX_TASK_SAMPLES]
            shown_tasks.append(dict(
                id=t['id'],
                title=t['title'],
                status=t['status'] or ('done' if t['done'] else 'active'),
                kind=t['kind'],
                count=t['count'],
                tally=t['tally'],
                desc=ex['desc'],
                samples=samples,
            ))
        extra_tasks = max(0, len(p['tasks']) - len(shown_tasks))
        # source_hash 只看本项目自身的工作内容，避免别的项目新增记录引起占比变化而误失效缓存
        hash_basis = dict(
            project=p['name'],
            count=p['count'],
            xp=p['xp'],
            tally=p['tally'],
            done_count=p['done_count'],
            active_count=p['active_count'],
            partners=p['partners'][:6],
            tasks=shown_tasks,
            extra_tasks=extra_tasks,
        )
        payload = dict(hash_basis, share_pct=p['share_pct'])
        s_hash = _digest(hash_basis)
        project_hashes.append((p['name'], s_hash))
        projects_out.append(dict(
            name=p['name'],
            is_private=p['is_private'],
            source_hash=s_hash,
            payload=payload,
        ))

    stats = dict(
        user_name=user['name'],
        term=term,
        term_label=data['label'],
        done=data['done'],
        steps=data['steps'],
        gained=data['gained'],
        level_from=f"Lv.{data['level_from']['level']} {data['level_from']['name']}",
        level_to=f"Lv.{data['level_to']['level']} {data['level_to']['name']}",
        tally=data['tally'],
        project_count=len(data['projects']),
        active_days=data['active_days'],
        active_weeks=data['active_weeks'],
        months=[dict(label=m['label'], count=m['count']) for m in data['months']],
        peak_month=dict(label=data['peak_month']['label'], count=data['peak_month']['count']) if data['peak_month'] else None,
        best_week=dict(monday=str(data['best_week']['monday']), count=data['best_week']['count']) if data['best_week'] else None,
        partners=[dict(name=pt['name'], count=pt['count'], projects=pt['projects'][:3]) for pt in data['partners'][:8]],
        praises=[dict(by=pr['by'], text=pr['text']) for pr in data['praises'][:3]],
        titles=[t['name'] for t in data['titles'][:6]],
        lines=data['lines'],
        stamp=data['stamp'],
    )
    p_hash = _digest(dict(projects=project_hashes, done=data['done'], steps=data['steps'], gained=data['gained'], active_days=data['active_days']))
    return dict(
        user_id=user['id'],
        user_name=user['name'],
        term=term,
        term_label=data['label'],
        projects_hash=p_hash,
        projects=projects_out,
        stats=stats,
    )


# ---------------- 排队与租约 ----------------
def request_refresh(path, user_id, term, style=DEFAULT_STYLE):
    """本人点「请图书管理员编纂 / 换一种风格」：立刻入队并清零失败次数。"""
    if style not in STYLES:
        raise InvalidAction('风格只能是 factual（克制纪实）、playful（轻松吐槽）或 briefing（硬核战报）。')
    if not recap.bounds(term):
        raise InvalidAction('学期格式不对。')
    with connect(path, write=True) as db:
        db.execute('''INSERT INTO recap_stories (user_id,term,style,status,requested,tries,leased_at,note)
            VALUES (?,?,?,'queued',1,0,NULL,'')
            ON CONFLICT(user_id,term,style) DO UPDATE SET
                status='queued',requested=1,tries=0,leased_at=NULL,note='' ''', (user_id, term, style))
    return dict(term=term, style=style, status='queued')


def _reclaim_leases(db):
    db.execute("""UPDATE recap_stories SET status=CASE WHEN requested=1 THEN 'queued' ELSE 'idle' END, leased_at=NULL
        WHERE status='running' AND (leased_at IS NULL OR leased_at<=?)""", (ago(LEASE_MIN),))


def _candidates(db):
    """按优先级列出待编纂的 (user_id, term, style, requested)：先手动点过的，再闲时自动补全本学期活跃成员。"""
    seen = set()
    rows = db.execute('''SELECT user_id,term,style,projects_hash,status,requested,tries,tried_hash,updated_at
        FROM recap_stories WHERE requested=1 AND status IN ('queued','idle','ready')
        ORDER BY updated_at ASC,user_id ASC''').fetchall()
    for row in rows:
        key = (row['user_id'], row['term'], row['style'])
        seen.add(key)
        yield row['user_id'], row['term'], row['style'], True, dict(row)

    # 闲时自动编纂：当前学期里最近一条活动已过去 QUIET_MIN 的活跃成员（只自动做默认 factual 风格）
    current = recap.term_of(datetime.now(timezone.utc))
    start, end = recap.bounds(current)
    span = (start.isoformat(), end.isoformat())
    quiet_cutoff = ago(QUIET_MIN)
    again_cutoff = ago(AGAIN_MIN)
    active_users = db.execute('''SELECT user_id,MAX(at) latest FROM (
            SELECT p.user_id,d.created_at at FROM delivery_people p JOIN deliveries d ON d.id=p.delivery_id WHERE d.created_at>=? AND d.created_at<?
            UNION ALL SELECT h.user_id,h.awarded_at at FROM honors h WHERE h.awarded_at>=? AND h.awarded_at<?
        ) GROUP BY user_id HAVING MAX(at)<=? ORDER BY MAX(at) DESC,user_id ASC''', (*span, *span, quiet_cutoff)).fetchall()
    for u in active_users:
        key = (u['user_id'], current, DEFAULT_STYLE)
        if key in seen:
            continue
        existing = db.execute('SELECT * FROM recap_stories WHERE user_id=? AND term=? AND style=?', key).fetchone()
        if existing and existing['status'] == 'running':
            continue
        if existing and existing['updated_at'] and existing['updated_at'] > again_cutoff and existing['status'] == 'ready':
            continue
        yield u['user_id'], current, DEFAULT_STYLE, False, dict(existing) if existing else None


def next_one(path):
    """给图书管理员挑下一步要做的活：优先把还没缓存的项目总结完（Map），齐了再写总览和来信（Reduce）。"""
    with connect(path, write=True) as db:
        _reclaim_leases(db)
        for user_id, term, style, requested, existing in _candidates(db):
            doc = dossier(db, user_id, term)
            if not doc or not doc['projects']:
                if existing and requested:
                    db.execute("UPDATE recap_stories SET status='idle',requested=0,leased_at=NULL WHERE user_id=? AND term=? AND style=?",
                               (user_id, term, style))
                continue
            p_hash = doc['projects_hash']
            tries = existing['tries'] if existing and existing['tried_hash'] == p_hash else 0
            if not requested and tries >= TRIES:
                continue
            if existing and existing['status'] == 'ready' and existing['projects_hash'] == p_hash and not requested:
                continue
            if requested and tries >= TRIES:
                db.execute("UPDATE recap_stories SET status='failed',requested=0,leased_at=NULL WHERE user_id=? AND term=? AND style=?",
                           (user_id, term, style))
                continue

            cached = {row['project']: row for row in db.execute(
                'SELECT project,source_hash,is_private,story_json FROM recap_project_stories WHERE user_id=? AND term=?',
                (user_id, term))}
            # 同一秒内可能暂退后马上重领。只让这次领取交回当前工作。
            stamp = datetime.now(timezone.utc).isoformat(timespec='microseconds')
            db.execute('''INSERT INTO recap_stories (user_id,term,style,status,requested,leased_at)
                VALUES (?,?,?,'running',?,?)
                ON CONFLICT(user_id,term,style) DO UPDATE SET status='running',leased_at=?''',
                       (user_id, term, style, int(requested), stamp, stamp))

            # Map：找第一个尚未缓存或 source_hash 变了的项目
            for proj in doc['projects']:
                old = cached.get(proj['name'])
                if not old or old['source_hash'] != proj['source_hash']:
                    return dict(
                        kind='project', turn=stamp,
                        user_id=user_id,
                        user_name=doc['user_name'],
                        term=term,
                        term_label=doc['term_label'],
                        style=style,
                        project=proj['name'],
                        source_hash=proj['source_hash'],
                        is_private=proj['is_private'],
                        projects_hash=p_hash,
                        dossier=proj['payload'],
                        rules=library.rules(),
                    )

            # Reduce：所有项目都已缓存，汇总全部项目摘要写整学期总览与来信
            project_summaries = []
            for proj in doc['projects']:
                story = json.loads(cached[proj['name']]['story_json'])
                project_summaries.append(dict(
                    project=proj['name'],
                    count=proj['payload']['count'],
                    share_pct=proj['payload']['share_pct'],
                    done_count=proj['payload']['done_count'],
                    active_count=proj['payload']['active_count'],
                    headline=story.get('headline', ''),
                    summary=story.get('summary', ''),
                    threads=[dict(title=th.get('title', ''), status=th.get('status', 'active')) for th in story.get('threads', [])],
                ))
            return dict(
                kind='overview', turn=stamp,
                user_id=user_id,
                user_name=doc['user_name'],
                term=term,
                term_label=doc['term_label'],
                style=style,
                style_label=STYLES[style],
                projects_hash=p_hash,
                projects=project_summaries,
                stats=doc['stats'],
                rules=library.rules(),
            )
    return None


# ---------------- 收卷与校验 ----------------
def _normalize_project_story(story, allowed_refs):
    if not isinstance(story, dict):
        raise InvalidAction('项目总结需要是 JSON 对象。')
    headline = _clean_text(story.get('headline'), 'headline', 80, min_len=4)
    summary = _clean_text(story.get('summary'), 'summary', 220, min_len=8)
    _check_cliches('项目总结', headline, summary)
    threads_raw = story.get('threads') or []
    if not isinstance(threads_raw, list):
        raise InvalidAction('threads 需要是数组。')
    threads = []
    for item in threads_raw[:5]:
        if not isinstance(item, dict):
            continue
        title = _clean_text(item.get('title'), '线索标题', 32, min_len=2)
        text = _clean_text(item.get('summary'), '线索说明', 140, min_len=4)
        _check_cliches('项目线索', title, text)
        status = item.get('status') if item.get('status') in THREAD_STATUSES else 'active'
        refs = []
        for ref in item.get('refs') or []:
            if not isinstance(ref, bool) and isinstance(ref, int) and ref in allowed_refs and ref not in refs:
                refs.append(ref)
        threads.append(dict(title=title, summary=text, status=status, refs=refs[:5]))
    return dict(headline=headline, summary=summary, threads=threads)


def _check_turn(db, user_id, term, style, turn):
    # 领题回执丢失时，旧模型可能还在算。不能用它迟到的结果交掉新领取的工作。
    if turn is not None and not db.execute("""SELECT 1 FROM recap_stories
            WHERE user_id=? AND term=? AND style=? AND status='running' AND leased_at=?""",
            (user_id, term, style, turn)).fetchone():
        raise InvalidAction('这份绘卷已不属于本次领取。')


def save_project(path, user_id, term, project, source_hash, story, style=DEFAULT_STYLE, turn=None):
    """收下单个项目的 Map 总结，核对套话和任务编号可见性，释放租约让下一步立刻继续。"""
    if not recap.bounds(term):
        raise InvalidAction('学期格式不对。')
    project = _clean_text(project, 'project', 120, min_len=1)
    source_hash = _clean_text(source_hash, 'source_hash', 64, min_len=4)
    with connect(path, write=True) as db:
        _check_turn(db, user_id, term, style, turn)
        doc = dossier(db, user_id, term)
        target = next((p for p in (doc['projects'] if doc else ()) if p['name'] == project), None)
        if not target:
            raise InvalidAction('这个学期里没有这个项目的记录。')
        secret = private.hidden(db, user_id)
        allowed_refs = {t['id'] for t in target['payload']['tasks'] if t['id'] and t['id'] not in secret}
        cleaned = _normalize_project_story(story, allowed_refs)
        stamp = now()
        db.execute('''INSERT INTO recap_project_stories (user_id,term,project,source_hash,is_private,story_json,updated_at)
            VALUES (?,?,?,?,?,?,?)
            ON CONFLICT(user_id,term,project) DO UPDATE SET
                source_hash=excluded.source_hash,is_private=excluded.is_private,
                story_json=excluded.story_json,updated_at=excluded.updated_at''',
                   (user_id, term, project, source_hash, int(target['is_private']), json.dumps(cleaned, ensure_ascii=False), stamp))
        # 放开当前租约，下一轮立刻接下一个项目或 Reduce
        db.execute("""UPDATE recap_stories SET status=CASE WHEN requested=1 THEN 'queued' ELSE 'idle' END, leased_at=NULL
            WHERE user_id=? AND term=? AND style=? AND status='running'""", (user_id, term, style if style in STYLES else DEFAULT_STYLE))
        return dict(user_id=user_id, term=term, project=project, saved=True)


def _normalize_overview_story(story):
    if not isinstance(story, dict):
        raise InvalidAction('整学期总览需要是 JSON 对象。')
    tagline = _clean_text(story.get('tagline'), 'tagline', 38, min_len=4)
    rhythm_note = _clean_text(story.get('rhythm_note'), 'rhythm_note', 72, min_len=6)
    seal = _clean_text(story.get('seal'), 'seal', 4, min_len=2)
    seal = re.sub(r'[\s·•.,，。！!？?：:；;“”"\'（）()\[\]-]', '', seal)[:4]
    if len(seal) < 2:
        raise InvalidAction('seal 需要是 2 到 4 个字的印章短语。')
    letter = _clean_text(story.get('letter'), 'letter', 260, min_len=24)
    _check_cliches('学期总览', tagline, rhythm_note, seal, letter)
    return dict(tagline=tagline, rhythm_note=rhythm_note, seal=seal, letter=letter)


def finish(path, user_id, term, style, projects_hash, story, turn=None):
    """收下 Reduce 总览，标记本学期绘卷编纂完成。"""
    if style not in STYLES:
        raise InvalidAction('风格不对。')
    if not recap.bounds(term):
        raise InvalidAction('学期格式不对。')
    projects_hash = _clean_text(projects_hash, 'projects_hash', 64, min_len=4)
    cleaned = _normalize_overview_story(story)
    stamp = now()
    with connect(path, write=True) as db:
        _check_turn(db, user_id, term, style, turn)
        db.execute('''INSERT INTO recap_stories
            (user_id,term,style,projects_hash,status,requested,tries,tried_hash,leased_at,note,story_json,updated_at)
            VALUES (?,?,?,?,'ready',0,0,?,NULL,'',?,?)
            ON CONFLICT(user_id,term,style) DO UPDATE SET
                projects_hash=excluded.projects_hash,status='ready',requested=0,tries=0,
                tried_hash=excluded.tried_hash,leased_at=NULL,note='',
                story_json=excluded.story_json,updated_at=excluded.updated_at''',
                   (user_id, term, style, projects_hash, projects_hash, json.dumps(cleaned, ensure_ascii=False), stamp))
    return dict(user_id=user_id, term=term, style=style, status='ready')


def pause_story(db, user_id, term, style, turn):
    db.execute("""UPDATE recap_stories SET status=CASE WHEN requested=1 THEN 'queued' ELSE 'idle' END, leased_at=NULL
                  WHERE user_id=? AND term=? AND style=? AND status='running' AND leased_at=?""",
               (user_id, term, style, turn))


def release(path, user_id, term, style=DEFAULT_STYLE, projects_hash='', why='', transient=False, turn=None):
    """某一步没编成：记一次失败原因并释放租约；超过 TRIES 次标记 failed。
    transient=True 表示模型暂不在线或网络抖动，只放回队列，不消耗重试次数。"""
    if style not in STYLES:
        style = DEFAULT_STYLE
    why = ' '.join((why or '模型没有交上来').split())[:200]
    if library.spot(why):
        why = '编纂结果未通过检查'
    with connect(path, write=True) as db:
        row = db.execute('SELECT tries,tried_hash,requested,status,leased_at FROM recap_stories WHERE user_id=? AND term=? AND style=?',
                         (user_id, term, style)).fetchone()
        if not row or turn is not None and (row['status'] != 'running' or row['leased_at'] != turn):
            return dict(released=False)
        if transient:
            next_status = 'queued' if row['requested'] else 'idle'
            db.execute('UPDATE recap_stories SET status=?,leased_at=NULL WHERE user_id=? AND term=? AND style=?',
                       (next_status, user_id, term, style))
            return dict(released=True, tries=row['tries'], status=next_status)
        tries = (row['tries'] + 1) if row['tried_hash'] == projects_hash else 1
        failed = tries >= TRIES
        next_status = 'failed' if failed else ('queued' if row['requested'] else 'idle')
        db.execute('''UPDATE recap_stories SET tries=?,tried_hash=?,status=?,requested=?,leased_at=NULL,note=?
            WHERE user_id=? AND term=? AND style=?''',
                   (tries, projects_hash, next_status, 0 if failed else row['requested'], why, user_id, term, style))
        return dict(released=True, tries=tries, status=next_status)


# ---------------- 读取与公开分享脱敏 ----------------
def load(db, user_id, term, style=None, recap_data=None):
    """给 /recap 页面组装图书管理员编纂结果和当前状态（没生成完时也能平滑降级）。"""
    rows = {row['style']: dict(row) for row in db.execute(
        'SELECT * FROM recap_stories WHERE user_id=? AND term=?', (user_id, term))}
    if style not in STYLES:
        # 默认优先展示最近生成好的，否则看正在排队/生成的，最后回退 factual
        ready = sorted((r for r in rows.values() if r['status'] == 'ready'), key=lambda r: r['updated_at'], reverse=True)
        pending = sorted((r for r in rows.values() if r['status'] in ('queued', 'running')), key=lambda r: r['updated_at'], reverse=True)
        style = (ready[0]['style'] if ready else pending[0]['style'] if pending else DEFAULT_STYLE)

    row = rows.get(style)
    proj_rows = {r['project']: dict(r) for r in db.execute(
        'SELECT project,source_hash,is_private,story_json,updated_at FROM recap_project_stories WHERE user_id=? AND term=?',
        (user_id, term))}
    projects_story = {}
    for pname, prow in proj_rows.items():
        try:
            projects_story[pname] = json.loads(prow['story_json'])
        except ValueError:
            continue

    overview = None
    if row and row['story_json']:
        try:
            overview = json.loads(row['story_json'])
        except ValueError:
            overview = None

    total_projects = len(recap_data['projects']) if recap_data else len(projects_story)
    ready_projects = sum(1 for p in (recap_data['projects'] if recap_data else ()) if p['name'] in projects_story)
    status = row['status'] if row else 'none'
    state = 'generating' if status in ('queued', 'running') else ('ready' if overview and status == 'ready' else status)
    if state == 'idle':
        state = 'ready' if overview else 'none'

    return dict(
        style=style,
        styles=STYLES,
        state=state,
        note=row['note'] if row else '',
        updated_at=row['updated_at'] if row else '',
        online=online(db),
        overview=overview,
        projects=projects_story,
        ready_projects=ready_projects,
        total_projects=total_projects,
        available_styles=[s for s, r in rows.items() if r['status'] == 'ready' and r['story_json']],
    )


def share_payloads(recap_data, user_name, story):
    """生成导出长图的两套数据：public（默认，私密项目折叠为匿名内部专项）与 full（个人完整存档版）。"""
    overview = (story or {}).get('overview') or {}
    proj_stories = (story or {}).get('projects') or {}

    def project_item(p):
        ps = proj_stories.get(p['name']) or {}
        headline = ps.get('headline') or f"{p['count']} 次推进" + (f" · {p['done_count']} 项收尾" if p['done_count'] else '')
        return dict(name=p['name'], color=p['color'], count=p['count'], share_pct=p['share_pct'],
                    done_count=p['done_count'], headline=headline, is_private=bool(p['is_private']))

    full_projects = [project_item(p) for p in recap_data['projects']]

    public_projects = []
    private_count, private_share, private_done, private_num = 0, 0, 0, 0
    for p in recap_data['projects']:
        if p['is_private']:
            private_count += p['count']
            private_share += p['share_pct']
            private_done += p['done_count']
            private_num += 1
        else:
            public_projects.append(project_item(p))
    if private_num:
        public_projects.append(dict(
            name='内部专项',
            color='#5E6278',
            count=private_count,
            share_pct=max(1, private_share),
            done_count=private_done,
            headline=f'{private_num} 个内部项目推进（已匿名）',
            is_private=True,
        ))
        public_projects.sort(key=lambda item: (-item['count'], item['is_private']))

    public_quote = next((dict(text=pr['text'], by=pr['by']) for pr in recap_data['praises'] if not pr.get('is_private')), None)
    full_quote = dict(text=recap_data['praises'][0]['text'], by=recap_data['praises'][0]['by']) if recap_data['praises'] else None

    base = dict(
        term=recap_data['label'],
        name=user_name,
        done=recap_data['done'],
        steps=recap_data['steps'],
        gained=recap_data['gained'],
        helped=len(recap_data['partners']) or len(recap_data['helped']),
        medals=recap_data['medals'],
        level=recap_data['level_to']['level'],
        level_name=recap_data['level_to']['name'],
        tag=recap_data['tags'][0][0] if recap_data['tags'] else None,
        tally=recap_data['tally'],
        seal=overview.get('seal') or '',
        tagline=overview.get('tagline') or '',
        has_private=private_num > 0,
    )
    # 公开版若存在私密项目，tagline 如直接提到私密项目名则自动替换为安全概括
    public_tagline = base['tagline']
    for p in recap_data['projects']:
        if p['is_private'] and p['name'] and p['name'] in public_tagline:
            public_tagline = f"共推进 {len(recap_data['projects'])} 条战线 · {recap_data['steps']} 次记录"
            break

    return dict(
        public=dict(base, projects=public_projects, quote=public_quote, tagline=public_tagline, mode='public'),
        full=dict(base, projects=full_projects, quote=full_quote, mode='full'),
    )
