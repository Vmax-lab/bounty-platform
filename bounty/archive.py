"""任务归档与删除回收站：
- 归档任务：已过截止时间且尚未完成的任务自动收入「归档任务」，不再散在发现、大任务和我的任务里；
  点进任务页仍可查看、延期（延后到未来即自动恢复活跃）、验收、钉上耻辱柱或删除。
- 发布人和任务管理员可归档、取消归档、删除、恢复可见任务。删除后进入 7 天回收站。
  只有发布人可立即彻底删除。超过 7 天由定期清理彻底清除。"""
from datetime import datetime, timedelta, timezone

from flask import Blueprint, flash, g, has_request_context, redirect, render_template, request, url_for

from .db import connect
from .private import can_see, people, see
from .service import InvalidAction, STATUSES, now

TRASH_DAYS = 7
ARCHIVED_STATUSES = ('open', 'active', 'review', 'done')
ARCHIVED = "(t.archived_by IS NOT NULL OR (t.status<>'done' AND t.deadline<=?))"


def _parse(value):
    moment = datetime.fromisoformat(value)
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def is_expired(task, at=None):
    """未完成且已过截止时间的任务属于已过期（归档任务）。"""
    return task['status'] != 'done' and task['deadline'] <= (at or now())


def days_left_in_trash(deleted_at, at=None):
    """回收站里距离自动彻底清除还剩几天（向上取整，最少 1 天，到期为 0）。"""
    current = at or datetime.now(timezone.utc)
    left = _parse(deleted_at) + timedelta(days=TRASH_DAYS) - current
    seconds = left.total_seconds()
    if seconds <= 0:
        return 0
    return max(1, int((seconds + 86399) // 86400))


def is_admin(user_id):
    return has_request_context() and user_id is not None and g.get('task_admin_id') == user_id


def _via(task, user_id, action):
    """只在替别人操作时标记管理身份。随大任务一起操作的分工沿用同一标记。"""
    if task['owner_id'] == user_id:
        return ''
    if not is_admin(user_id):
        raise InvalidAction(f'没有管理权限时，只有任务发布人才能{action}这个任务。')
    return 'admin'


def _record(db, task_id, user_id, kind, body, ts, via):
    db.execute('INSERT INTO events(task_id,user_id,kind,body,created_at,via) VALUES(?,?,?,?,?,?)',
               (task_id, user_id, kind, body, ts, via))


def set_archived(path, task_id, user_id, archived):
    """只改根任务的展示。重复请求不覆盖操作人，也不再写动态。"""
    with connect(path, write=True) as db:
        task = db.execute('SELECT * FROM tasks WHERE id=? AND deleted_at IS NULL', (task_id,)).fetchone()
        if not task or not can_see(db, user_id, task_id):
            raise InvalidAction('任务不存在。')
        if task['parent_id'] is not None:
            raise InvalidAction('分工不能单独归档或取消归档，请打开所属大任务。')
        via = _via(task, user_id, '归档或取消归档')
        if (task['archived_by'] is not None) != archived:
            db.execute('UPDATE tasks SET archived_by=? WHERE id=?', (user_id if archived else None, task_id))
            kind, body = ('archive', '归档了任务。') if archived else ('unarchive', '取消了任务归档。')
            _record(db, task_id, user_id, kind, body, now(), via)
        return archived or is_expired(task)


def soft_delete(path, task_id, user_id):
    """移入 7 天回收站并记录操作。大任务的未删分工一并移入。"""
    return soft_delete_many(path, [task_id], user_id)[0]


def soft_delete_many(path, task_ids, user_id):
    """一次移走几个任务，有一个不行就都不动。返回每个的 (标题, 所属大任务)。"""
    if not task_ids:
        raise InvalidAction('先勾上要删除的任务。')
    with connect(path, write=True) as db:
        return [_to_trash(db, task_id, user_id) for task_id in dict.fromkeys(task_ids)]


def _to_trash(db, task_id, user_id):
    task = db.execute('SELECT * FROM tasks WHERE id=? AND deleted_at IS NULL', (task_id,)).fetchone()
    if not task or not can_see(db, user_id, task_id):
        raise InvalidAction('任务不存在。')
    via = _via(task, user_id, '删除')
    ts = now()
    db.execute('UPDATE tasks SET deleted_at=?,deleted_by=? WHERE id=?', (ts, user_id, task_id))
    _record(db, task_id, user_id, 'delete', '把任务移入了回收站（7 天内可恢复）。', ts, via)
    if task['kind'] == 'team':
        pieces = db.execute('SELECT id FROM tasks WHERE parent_id=? AND deleted_at IS NULL', (task_id,)).fetchall()
        for row in pieces:
            db.execute('UPDATE tasks SET deleted_at=?,deleted_by=? WHERE id=?', (ts, user_id, row['id']))
            _record(db, row['id'], user_id, 'delete', '随所属大任务一起移入回收站。', ts, via)
    return task['title'], task['parent_id']


# 级联删除在同一写事务中先写父事件、再写子事件。单独删除的分工即使同秒也排在父事件前。
# 旧库缺少删除事件的记录仍按原时间关联。恢复和回收站计数使用同一条件。
CASCADED = '''c.parent_id=t.id AND c.deleted_at=t.deleted_at AND c.purged=0 AND COALESCE(
    (SELECT MAX(id) FROM events WHERE task_id=c.id AND kind='delete') >
    (SELECT MAX(id) FROM events WHERE task_id=t.id AND kind='delete'), 1)'''


def restore(path, task_id, user_id):
    """从回收站恢复任务。若属于大任务，需先恢复大任务。"""
    with connect(path, write=True) as db:
        task = db.execute('SELECT * FROM tasks WHERE id=? AND deleted_at IS NOT NULL AND purged=0', (task_id,)).fetchone()
        if not task or not can_see(db, user_id, task_id):
            raise InvalidAction('回收站里没有这个任务。')
        via = _via(task, user_id, '恢复')
        if task['parent_id']:
            parent = db.execute('SELECT deleted_at FROM tasks WHERE id=?', (task['parent_id'],)).fetchone()
            if parent and parent['deleted_at'] is not None:
                raise InvalidAction('它所属的大任务还在回收站里，请先恢复大任务。')
        ts = now()
        pieces = db.execute(f'''SELECT c.id FROM tasks t JOIN tasks c ON {CASCADED}
            WHERE t.id=?''', (task_id,)).fetchall() if task['kind'] == 'team' else []
        db.execute('UPDATE tasks SET deleted_at=NULL,deleted_by=NULL WHERE id=?', (task_id,))
        _record(db, task_id, user_id, 'restore', '从回收站恢复了任务。', ts, via)
        for row in pieces:
            db.execute('UPDATE tasks SET deleted_at=NULL,deleted_by=NULL WHERE id=?', (row['id'],))
            _record(db, row['id'], user_id, 'restore', '随所属大任务一起恢复。', ts, via)
        return task['title']


def _purge_ids(db, task_ids):
    """在写事务内彻底清除指定任务及其子分工与关联明细；保留队友的寄合话题、手帳记录和待办，仅解除任务关联。
    有人靠它拿过勋章或碎片的，留一个只有标题的空壳（purged），勋章、经验和贡献账都不动。附件跟着删。"""
    if not task_ids:
        return 0
    from . import attach, librarian, vault
    seen = set(task_ids)
    # 收集随大任务关联的子分工
    placeholders = ','.join('?' * len(seen))
    for row in db.execute(f'SELECT id FROM tasks WHERE parent_id IN ({placeholders})', list(seen)):
        seen.add(row['id'])
    all_ids = sorted(seen)
    marks = ','.join('?' * len(all_ids))
    shells = {row[0] for row in db.execute(f'''SELECT task_id FROM honors WHERE task_id IN ({marks}) UNION
        SELECT d.task_id FROM deliveries d JOIN delivery_people p ON p.delivery_id=d.id WHERE d.task_id IN ({marks})''', all_ids * 2)}
    shells |= {row[0] for row in db.execute(
        f"SELECT parent_id FROM tasks WHERE parent_id IS NOT NULL AND id IN ({','.join('?' * len(shells))})", sorted(shells))} & seen

    # 私密任务清掉以后，挂在它上面的话题、手帳和待办仍旧不公开
    secret = [row[0] for row in db.execute(f'''SELECT t.id FROM tasks t JOIN tasks r ON r.id=COALESCE(t.parent_id,t.id)
        WHERE r.private=1 AND t.id IN ({marks})''', all_ids)]
    closed = ','.join('?' * len(secret))
    shown = vault.seen(db, None, [*(('task', task_id) for task_id in all_ids), *(('doc', row[0]) for row in db.execute(f'SELECT id FROM docs WHERE task_id IN ({marks})', all_ids))])
    for task_id in secret:
        db.execute('UPDATE topics SET only_for=? WHERE task_id=?',
                   (',' + ','.join(str(person['id']) for person in people(db, task_id)) + ',', task_id))
    db.execute(f'DELETE FROM note_mentions WHERE note_id IN (SELECT id FROM notes WHERE task_id IN ({closed}))', secret)
    db.execute(f'UPDATE notes SET private=1 WHERE task_id IN ({closed})', secret)
    db.execute(f'UPDATE todos SET private=1 WHERE task_id IN ({closed})', secret)

    db.execute(f'UPDATE topics SET task_id=NULL WHERE task_id IN ({marks})', all_ids)
    db.execute(f'UPDATE notes SET task_id=NULL WHERE task_id IN ({marks})', all_ids)
    db.execute(f'UPDATE notes SET spawned_task_id=NULL WHERE spawned_task_id IN ({marks})', all_ids)
    db.execute(f'UPDATE todos SET task_id=NULL WHERE task_id IN ({marks})', all_ids)

    for table in ('shame_pins', 'extensions', 'task_members', 'task_viewers', 'claps', 'dismissals', 'task_tags'):
        db.execute(f'DELETE FROM {table} WHERE task_id IN ({marks})', all_ids)
    attach.forget(db, all_ids)
    # 任务的上下文和说明一样，跟着任务一起删
    db.execute(f'DELETE FROM doc_revs WHERE doc_id IN (SELECT id FROM docs WHERE task_id IN ({marks}))', all_ids)
    db.execute(f'DELETE FROM docs WHERE task_id IN ({marks})', all_ids)
    # 验收时的夸奖刻在勋章背面，跟着勋章留下；其他动态和成果正文清掉
    db.execute(f"DELETE FROM events WHERE kind<>'accept' AND task_id IN ({marks})", all_ids)
    db.execute(f"UPDATE deliveries SET body='' WHERE task_id IN ({marks})", all_ids)
    db.executemany("UPDATE tasks SET purged=1,description='',requirements='',brief='' WHERE id=?", [(task_id,) for task_id in shells])
    gone = sorted(seen - shells)
    marks = ','.join('?' * len(gone))
    for table in ('deliveries', 'events'):
        db.execute(f'DELETE FROM {table} WHERE task_id IN ({marks})', gone)

    # 先删子分工再删父任务，避免自引用外键 parent_id 冲突
    db.execute(f'DELETE FROM tasks WHERE id IN ({marks}) AND parent_id IS NOT NULL', gone)
    db.execute(f'DELETE FROM tasks WHERE id IN ({marks}) AND parent_id IS NULL', gone)
    librarian.let_go(db, vault.gone(db, shown))
    return len(all_ids)


def purge_one(path, task_id, user_id):
    """发布人立即彻底清除回收站里的单个任务。"""
    with connect(path, write=True) as db:
        task = db.execute('SELECT * FROM tasks WHERE id=? AND deleted_at IS NOT NULL AND purged=0', (task_id,)).fetchone()
        if not task:
            raise InvalidAction('回收站里没有这个任务。')
        if task['owner_id'] != user_id:
            raise InvalidAction('只有任务发布人才能彻底删除这个任务。')
        title = task['title']
        _purge_ids(db, [task_id])
    from . import attach
    attach.tidy(path)
    return title


def purge_expired(db, moment):
    """定期清理：把进入回收站超过 TRASH_DAYS 天的任务彻底清除。"""
    cutoff = (moment - timedelta(days=TRASH_DAYS)).isoformat(timespec='seconds')
    ids = [row[0] for row in db.execute('SELECT id FROM tasks WHERE deleted_at IS NOT NULL AND purged=0 AND deleted_at<?', (cutoff,))]
    return _purge_ids(db, ids)


# ---------------- 读 ----------------
def archived_count(db, viewer, mine=False, kind=None):
    clauses = ["t.deleted_at IS NULL", "t.parent_id IS NULL", ARCHIVED, see(db, viewer)]
    params = [now()]
    if mine:
        clauses.append('(t.owner_id=? OR EXISTS(SELECT 1 FROM task_members m WHERE m.task_id=t.id AND m.user_id=?))')
        params.extend([viewer, viewer])
    if kind in ('solo', 'team'):
        clauses.append('t.kind=?')
        params.append(kind)
    return db.execute('SELECT COUNT(*) FROM tasks t WHERE ' + ' AND '.join(clauses), params).fetchone()[0]


def archived_listing(db, user_id, scope='all', status='', kind='', query=''):
    clauses = ["t.deleted_at IS NULL", "t.parent_id IS NULL", ARCHIVED, see(db, user_id)]
    params = [now()]
    if scope == 'published':
        clauses.append('t.owner_id=?')
        params.append(user_id)
    elif scope == 'claimed':
        clauses.append('EXISTS(SELECT 1 FROM task_members m WHERE m.task_id=t.id AND m.user_id=?)')
        params.append(user_id)
    elif scope == 'mine':
        clauses.append('(t.owner_id=? OR EXISTS(SELECT 1 FROM task_members m WHERE m.task_id=t.id AND m.user_id=?))')
        params.extend([user_id, user_id])
    if status in ARCHIVED_STATUSES:
        clauses.append('t.status=?')
        params.append(status)
    if kind in ('solo', 'team'):
        clauses.append('t.kind=?')
        params.append(kind)
    if query:
        clauses.append('(t.title LIKE ? OR t.description LIKE ?)')
        params.extend([f'%{query}%', f'%{query}%'])
    return db.execute(
        '''SELECT t.*,u.name owner_name,s.name archived_name,
                  (SELECT COUNT(*) FROM task_members m WHERE m.task_id=t.id) people
           FROM tasks t JOIN users u ON u.id=t.owner_id LEFT JOIN users s ON s.id=t.archived_by
           WHERE ''' + ' AND '.join(clauses) + ' ORDER BY t.deadline DESC,t.id DESC',
        params,
    ).fetchall()


def _trash(db, user_id):
    visible = see(db, user_id) if is_admin(user_id) else 't.owner_id=:me'
    return f'''t.purged=0 AND t.deleted_at IS NOT NULL AND {visible}
        AND NOT EXISTS (SELECT 1 FROM tasks p WHERE p.id=t.parent_id AND p.deleted_at IS NOT NULL)'''


def trash_count(db, user_id):
    return db.execute('SELECT COUNT(*) FROM tasks t WHERE ' + _trash(db, user_id), dict(me=user_id)).fetchone()[0]


def trash_listing(db, user_id):
    rows = db.execute(f'''SELECT t.*,b.title big_title,d.name deleted_name,
            (SELECT COUNT(*) FROM task_members m WHERE m.task_id=t.id) people,
            (SELECT COUNT(*) FROM tasks c WHERE {CASCADED}) pieces_trashed
        FROM tasks t LEFT JOIN tasks b ON b.id=t.parent_id
        LEFT JOIN users d ON d.id=t.deleted_by
        WHERE {_trash(db, user_id)}
        ORDER BY t.deleted_at DESC,t.id DESC''', dict(me=user_id)).fetchall()
    current = datetime.now(timezone.utc)
    return [dict(row, days_left=days_left_in_trash(row['deleted_at'], current)) for row in rows]


def install(app):
    path = app.config['DATABASE']
    page = Blueprint('archive', __name__)
    app.jinja_env.globals['is_expired'] = is_expired
    app.jinja_env.globals['is_task_admin'] = is_admin
    app.jinja_env.globals['trash_days'] = TRASH_DAYS

    @page.before_request
    def signed_in():
        if not g.get('user'):
            return redirect(url_for('auth', mode='login'))

    @page.get('/tasks/archive')
    def board():
        scope = request.args.get('scope', 'all')
        if scope not in ('all', 'mine', 'published', 'claimed'):
            scope = 'all'
        status = request.args.get('status', '')
        if status not in ARCHIVED_STATUSES:
            status = ''
        kind = request.args.get('kind', '')
        if kind not in ('solo', 'team'):
            kind = ''
        query = request.args.get('q', '').strip()[:100]
        with connect(path) as db:
            tasks = archived_listing(db, g.user['id'], scope=scope, status=status, kind=kind, query=query)
            total = archived_count(db, g.user['id'])
            mine_total = archived_count(db, g.user['id'], mine=True)
            my_trash = trash_count(db, g.user['id'])
        return render_template('archive.html', tasks=tasks,
                               scope=scope, status=status, kind=kind, query=query,
                               total=total, mine_total=mine_total, my_trash=my_trash,
                               archived_statuses={k: STATUSES[k] for k in ARCHIVED_STATUSES})

    @page.get('/tasks/trash')
    def trash():
        with connect(path) as db:
            items = trash_listing(db, g.user['id'])
            archived_total = archived_count(db, g.user['id'], mine=True)
        return render_template('trash.html', items=items, archived_total=archived_total)

    @page.post('/tasks/<int:task_id>/archive', defaults={'archived': True})
    @page.post('/tasks/<int:task_id>/unarchive', defaults={'archived': False})
    def archive_task(task_id, archived):
        try:
            in_archive = set_archived(path, task_id, g.user['id'], archived)
            if not archived and in_archive:
                flash('已取消手动归档。任务已过期，延期或完成后会移出归档。', 'success')
            else:
                flash('任务已归档。' if archived else '已取消归档。', 'success')
        except InvalidAction as error:
            flash(str(error), 'error')
        return redirect(url_for('detail', task_id=task_id))

    @page.post('/tasks/<int:task_id>/delete')
    def delete_task(task_id):
        try:
            title, parent_id = soft_delete(path, task_id, g.user['id'])
            flash(f'任务「{title}」已移入回收站，{TRASH_DAYS} 天内可在回收站恢复。', 'success')
            if parent_id:
                return redirect(url_for('detail', task_id=parent_id))
            return redirect(url_for('mine'))
        except InvalidAction as error:
            flash(str(error), 'error')
            return redirect(url_for('detail', task_id=task_id))

    @page.post('/tasks/delete-many')
    def delete_many():
        """「我的」里一次收掉几个重复的、不用做了的任务。"""
        try:
            gone = soft_delete_many(path, [int(i) for i in request.form.getlist('ids') if i.isdecimal()], g.user['id'])
            flash(f'{len(gone)} 个任务移入了回收站，{TRASH_DAYS} 天内可以恢复。', 'success')
        except InvalidAction as error:
            flash(str(error), 'error')
        return redirect(url_for('mine'))

    @page.post('/tasks/<int:task_id>/restore')
    def restore_task(task_id):
        try:
            title = restore(path, task_id, g.user['id'])
            flash(f'任务「{title}」已恢复。', 'success')
            return redirect(url_for('detail', task_id=task_id))
        except InvalidAction as error:
            flash(str(error), 'error')
            return redirect(url_for('archive.trash'))

    @page.post('/tasks/<int:task_id>/purge')
    def purge_task(task_id):
        try:
            title = purge_one(path, task_id, g.user['id'])
            flash(f'任务「{title}」已彻底删除。', 'success')
        except InvalidAction as error:
            flash(str(error), 'error')
        return redirect(url_for('archive.trash'))

    app.register_blueprint(page)
