"""Public task transitions only. SQLite stores references, never rendered messages or phone numbers."""
import json
from pathlib import Path
import re
import sqlite3
import threading
import time
import unicodedata

from flask import current_app, has_app_context

from . import dingtalk
from .db import connect

WINDOW = 60_000
LIFETIME = 24 * 60 * 60_000
# Shared 20/min robot: the portal and its probe may already use 15 + 2.
INTERVAL = 20_000
PUBLIC = '''FROM tasks t JOIN tasks r ON r.id=COALESCE(t.parent_id,t.id)
    WHERE t.id=? AND t.private=0 AND r.private=0 AND t.deleted_at IS NULL AND r.deleted_at IS NULL
      AND t.status<>'done' AND r.status<>'done'
      AND NOT EXISTS (SELECT 1 FROM projects WHERE private=1 AND name IN (t.project,r.project))'''


def capture(db, kind, task_id, actor, event_id, recipients):
    """Called inside the task write. No historical scan on first enable."""
    channel = current_app.extensions.get('dingtalk') if has_app_context() else None
    if not channel or kind not in channel.enabled or (not recipients and kind != 'published'):
        return
    now = channel.clock()
    try:
        db.execute('''INSERT OR IGNORE INTO dingtalk_events
            (task_id,kind,event_id,actor,recipients,state,created_at,due)
            SELECT ?,?,?,?,?,CASE WHEN (SELECT count(*) FROM dingtalk_events WHERE state='queued')>=100
                THEN 'full' ELSE 'queued' END,?,? ''' + PUBLIC,
            (task_id, kind, event_id, actor, json.dumps(sorted(recipients)), now, now + WINDOW, task_id))
    except sqlite3.Error:
        if not db.in_transaction:  # The business transaction itself was rolled back.
            raise
        current_app.logger.warning('钉钉群通知暂时无法登记。')


def _current(db, row):
    from .alerts import LATEST
    from .service import members_of
    from .teams import CAN_TAKE
    task_id, event, kind = row['task_id'], row['event_id'], row['kind']
    task = db.execute(f'''SELECT t.title,t.status,t.parent_id,r.owner_id checker,
        {LATEST} latest,{CAN_TAKE} joinable {PUBLIC}
        AND NOT EXISTS (SELECT 1 FROM events WHERE task_id=t.id AND id>? AND kind='delete')''',
        (task_id, event)).fetchone()
    if not task:
        return
    people = json.loads(row['recipients'])
    if kind == 'review':
        if task['status'] == 'review' and task['latest'] == event and people == [task['checker']]:
            return task['title'], people
        return
    if not people:
        if (kind == 'published' and not task['parent_id'] and task['joinable'] and not task['latest']
                and members_of(db, task_id) != [row['actor']]):
            return task['title'], []
        return
    if task['status'] != 'active' or (task['latest'] or 0) > event:
        return
    if kind == 'returned' and task['latest'] != event:
        return
    # Leaving and then rejoining (even in the same second) does not reinstate an assignment.
    still_in = {m[0] for m in db.execute('''SELECT user_id FROM task_members m WHERE task_id=?
        AND NOT EXISTS (SELECT 1 FROM events e WHERE e.task_id=m.task_id AND e.user_id=m.user_id
                        AND e.kind='leave' AND e.id>?)''', (task_id, event))}
    current = [uid for uid in people if uid in still_in]
    if current:
        return task['title'], current


def _plain(value, logins):
    text = unicodedata.normalize('NFKC', value)
    text = ' '.join(''.join(' ' if unicodedata.category(c).startswith('C') else c for c in text).split())
    text = re.sub(r'(?i)(?:\w+://|www\.)\S+|\S*@\S*', '…', text)
    text = re.sub(r'(?:\d[ .()+/-]*){6,}', '…', text)
    return logins.sub('…', text)


def _message(db, root, origin, batch, targets, names, logins):
    def name(uid):
        raw = names.get(uid, '')
        clean = _plain(raw, logins)
        if not clean or '…' in clean or not any(c.isalpha() for c in clean):
            return '一位成员'
        return clean[:24]

    mobiles = set()
    for uid in targets:
        if uid in names:
            try:
                number = dingtalk.read(db, root, uid)
            except (OSError, ValueError):
                continue  # Missing key: still tell the group, without an @.
            if number:
                mobiles.add(number)
    kind = batch[0][0]['kind']
    to = '、'.join(name(uid) for uid in targets)
    heading = {'published': '新任务' + ('，指定给' + to if to else '，可以加入'),
               'assigned': to + '，有任务指定给你', 'review': to + '，等你验收',
               'returned': to + '，有修改意见，去看看'}[kind]
    lines = [f'【結 YUI】{heading}（{len(batch)} 件）']
    verb = {'published': '发布', 'assigned': '指定', 'review': '提交', 'returned': '·'}[kind]
    for row, title in batch:
        lines.append(f"{name(row['actor'])} {verb} 「{_plain(title, logins)}」\n{origin}/tasks/{row['task_id']}")
    return dict(msgtype='text', text=dict(content='\n'.join(lines)),
                at=dict(isAtAll=False, atMobiles=sorted(mobiles)))


def _due(db, now):
    return db.execute("""SELECT 1 FROM dingtalk_events WHERE state='queued' AND due<=?
        AND NOT EXISTS (SELECT 1 FROM dingtalk_pause WHERE id=1 AND until_ms>?) LIMIT 1""", (now, now)).fetchone()


class Channel:
    def __init__(self, path, root, origin, members, enabled, send):
        self.path, self.root, self.origin = path, root, origin
        self.members, self.enabled, self.send = members, enabled, send
        self.clock = lambda: time.time_ns() // 1_000_000
        self.next_cleanup = 0
        with connect(path, write=True) as db:
            db.executemany("UPDATE dingtalk_events SET state='cancelled' WHERE kind=? AND state='queued'",
                           [(kind,) for kind in dingtalk.KINDS if kind not in enabled])

    def _claim(self, db, now, names, logins):
        if not _due(db, now):
            return
        batch = []
        for row in db.execute("SELECT rowid,* FROM dingtalk_events WHERE state='queued' ORDER BY due,rowid").fetchall():
            if batch and row['kind'] != chosen[0]:
                continue
            # A delayed retry must not take the first item of a newer burst before its window closes.
            if row['due'] > now and (not batch or row['attempts'] or row['created_at'] > batch[0][0]['created_at'] + WINDOW):
                continue
            current = _current(db, row) if row['kind'] in self.enabled else None
            if not current:
                db.execute("UPDATE dingtalk_events SET state='cancelled' WHERE rowid=?", (row['rowid'],))
                continue
            title, targets = current
            # Batch by handler, or publisher for open calls. Never defer the first item indefinitely.
            group = row['kind'], targets, None if targets else row['actor']
            if not batch:
                chosen = group
            if group == chosen:
                batch.append((row, title))
        if not batch:
            return
        while batch:
            message = _message(db, self.root, self.origin, batch, chosen[1], names, logins)
            if len(json.dumps(message, ensure_ascii=False).encode()) <= 16_384:
                break
            if len(batch) == 1:
                db.execute("UPDATE dingtalk_events SET state='failed' WHERE rowid=?", (batch[0][0]['rowid'],))
                return
            batch = batch[:len(batch)//2]
        # Commit uncertainty *before* sending. A process death or lost reply must never replay a POST.
        db.executemany("UPDATE dingtalk_events SET state='unknown',attempts=attempts+1 WHERE rowid=?",
                       [(row['rowid'],) for row, _ in batch])
        db.execute('INSERT OR REPLACE INTO dingtalk_pause VALUES(1,?)', (self.clock() + INTERVAL,))
        return batch, message

    def tick(self):
        now = self.clock()
        with connect(self.path) as db:
            due = _due(db, now)
            if not due:
                if now < self.next_cleanup:
                    return
                if not db.execute('SELECT 1 FROM dingtalk_contacts LIMIT 1').fetchone():
                    self.next_cleanup = now + WINDOW
                    return
        # Never wait for the directory or the robot with the business database locked.
        directory = self.members()
        active = {key: name for key, name, _ in directory}
        aliases = '|'.join(re.escape(login) for _, _, login in directory if login)
        logins = re.compile(r'(?<![a-z0-9_])(?:' + (aliases or '(?!)') + r')(?![a-z0-9_])', re.I)
        with connect(self.path, write=True) as db:
            names = {uid: active[key] for uid, key in db.execute('SELECT id,identity_id FROM users') if key in active}
            removed = [(uid,) for uid, in db.execute('SELECT user_id FROM dingtalk_contacts') if uid not in names]
            db.executemany('DELETE FROM dingtalk_contacts WHERE user_id=?', removed)
            now = self.clock()
            db.execute("UPDATE dingtalk_events SET state='expired' WHERE state='queued' AND created_at<=?",
                       (now - LIFETIME,))
            claim = self._claim(db, now, names, logins)
        self.next_cleanup = now + WINDOW
        if not claim:
            return
        batch, message = claim
        result = self.send(message)
        if result not in ('sent', 'limited', 'rejected'):
            return
        now = self.clock()
        with connect(self.path, write=True) as db:
            if result == 'limited':
                db.execute('INSERT OR REPLACE INTO dingtalk_pause VALUES(1,?)', (now + 600_000,))
            for row, _ in batch:
                attempts = row['attempts']
                state = 'sent' if result == 'sent' else 'failed' if attempts >= 2 else 'queued'
                db.execute("""UPDATE dingtalk_events SET state=?,due=? WHERE task_id=? AND kind=? AND event_id=?
                              AND state='unknown'""", (state, now + 30_000 * 2**attempts,
                              row['task_id'], row['kind'], row['event_id']))


def install(app, origin, members):
    root, path = Path(app.instance_path), app.config['DATABASE']
    try:
        channel = Channel(path, root, origin, members, *dingtalk.configure(root, origin))
        with connect(path) as db:
            if not channel.enabled and not db.execute('SELECT 1 FROM dingtalk_contacts LIMIT 1').fetchone():
                return
    except sqlite3.Error:
        app.logger.warning('钉钉群通知暂时不可用。')
        return
    app.extensions['dingtalk'] = channel
    lock = threading.Lock()
    started = False

    def dispatch():
        while True:
            try:
                channel.tick()
            except Exception:
                app.logger.warning('钉钉群通知或号码清理暂不可用，稍后再试。')
                time.sleep(60)
            else:
                time.sleep(4)

    @app.before_request
    def start_after_fork():
        # gunicorn preloads this module in the master; the first request runs in the worker.
        nonlocal started
        if not started:
            with lock:
                if not started:
                    try:
                        threading.Thread(target=dispatch, name='mission-dingtalk', daemon=True).start()
                        started = True
                    except RuntimeError:
                        app.logger.warning('无法启动钉钉群通知。')
