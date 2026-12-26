"""Public task transitions only. SQLite stores references, never rendered messages or phone numbers."""
from datetime import datetime
import json
import logging
from pathlib import Path
import re
import sqlite3
import threading
import time
import unicodedata

from flask import current_app, has_app_context

from . import dingtalk, dingtalk_contacts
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


def reviewers(owner, root_owner, submitter):
    # Both roles in alerts.CHECKER can review a share. Exclude the submitter and deduplicate.
    return sorted({owner, root_owner} - {submitter})


def _current(db, row, active):
    from .alerts import LATEST
    from .service import members_of
    from .teams import CAN_TAKE
    task_id, event, kind = row['task_id'], row['event_id'], row['kind']
    task = db.execute(f'''SELECT t.title,t.deadline,t.status,t.kind,t.parent_id,t.owner_id,r.owner_id root_owner,
        {LATEST} latest,{CAN_TAKE} joinable {PUBLIC}
        AND NOT EXISTS (SELECT 1 FROM events WHERE task_id=t.id AND id>? AND kind='delete')''',
        (task_id, event)).fetchone()
    if not task:
        return
    people = json.loads(row['recipients'])
    if kind == 'review':
        if task['status'] != 'review' or task['latest'] != event:
            return
        people = reviewers(task['owner_id'], task['root_owner'], row['actor'])
    elif people:
        if task['status'] != 'active' or (task['latest'] or 0) > event:
            return
        if kind == 'returned' and task['latest'] != event:
            return
        # Leaving and then rejoining does not reinstate an assignment.
        still_in = {m[0] for m in db.execute('''SELECT user_id FROM task_members m WHERE task_id=?
            AND NOT EXISTS (SELECT 1 FROM events e WHERE e.task_id=m.task_id AND e.user_id=m.user_id
                            AND e.kind='leave' AND e.id>?)''', (task_id, event))}
        people = [uid for uid in people if uid in still_in]
        if not people:
            return

    targets = [uid for uid in people if uid in active]
    if targets:
        return task, targets
    # An open invitation can still be useful when the original recipients have lost access.
    if (kind == 'published' and not task['parent_id'] and task['joinable'] and not task['latest']
            and (task['kind'] == 'team' or members_of(db, task_id) != [row['actor']])):
        return task, []


def _plain(value):
    text = unicodedata.normalize('NFKC', value)
    text = ' '.join(''.join(' ' if unicodedata.category(c).startswith('C') else c for c in text).split())
    text = re.sub(r'(?i)(?:\w+://|www\.)\S+|\S*@\S*', '…', text)
    text = re.sub(r'\+ ?\d(?:[ -]?\d){5,14}(?!\d)', '…', text)
    # Keep an ISO date from combining with a nearby count or time into an 11-digit number.
    parts = re.split(r'((?<![\d-])(?:19|20)\d{2}-\d{1,2}-\d{1,2}(?![\d-]))', text)
    return ''.join(re.sub(r'(?<!\d)1(?:[ -]?\d){10}(?!\d)', '…', part) for part in parts)


def _message(contacts, origin, batch, targets, members):
    def name(uid):
        raw, login, _ = members[uid]
        clean = _plain(raw)
        if (not clean or '…' in clean or not any(c.isalpha() for c in clean)
                or login and clean != login and re.search(r'(?<![a-z0-9_])' + re.escape(login) + r'(?![a-z0-9_])', clean, re.I)):
            return '一位成员'
        return clean[:24]

    from .service import TEAM_TZ

    mobiles, recipients = [], []
    for uid in targets:
        try:
            number = contacts.read(members[uid][2])
        except dingtalk_contacts.UNAVAILABLE:
            number = None
        if not number:
            recipients.append(name(uid))
        elif number not in mobiles:
            mobiles.append(number)
            recipients.append('@' + number)
    kind = batch[0][0]['kind']
    count = f' {len(batch)} 个' if len(batch) > 1 else ''
    if not targets:
        heading = f'有{count}新任务，大家可以加入' if count else '新任务，大家可以加入'
    else:
        action = {'published': f'有{count}新任务给你', 'assigned': f'有{count}任务指定给你',
                  'review': f'有{count}任务等你验收',
                  'returned': ('有' + count if count else '') + '任务被退回，请看修改意见'}[kind]
        heading = ' '.join([*recipients, action])
    lines = [heading]
    for row, task in batch:
        lines.append(f"「{_plain(task['title'])}」")
        if task['deadline']:
            deadline = datetime.fromisoformat(task['deadline']).astimezone(TEAM_TZ)
            lines.append(f'{deadline.month} 月 {deadline.day} 日 {deadline:%H:%M} 前完成')
        lines.append(f"{origin}/tasks/{row['task_id']}")
    return dict(msgtype='text', text=dict(content='\n'.join(lines)),
                at=dict(isAtAll=False, atMobiles=mobiles))


def _due(db, now):
    return db.execute("""SELECT 1 FROM dingtalk_events WHERE state='queued' AND due<=?
        AND NOT EXISTS (SELECT 1 FROM dingtalk_pause WHERE id=1 AND until_ms>?) LIMIT 1""", (now, now)).fetchone()


class Channel:
    def __init__(self, path, contacts, origin, members, enabled, send):
        self.path, self.contacts, self.origin = path, contacts, origin
        self.members, self.enabled, self.send = members, enabled, send
        self.clock = lambda: time.time_ns() // 1_000_000
        self.next_cleanup = 0
        self.daily = None
        with connect(path, write=True) as db:
            db.executemany("UPDATE dingtalk_events SET state='cancelled' WHERE kind=? AND state='queued'",
                           [(kind,) for kind in dingtalk.KINDS if kind not in enabled])

    def _claim(self, db, now, members):
        if not _due(db, now):
            return
        batch = []
        for row in db.execute("SELECT rowid,* FROM dingtalk_events WHERE state='queued' ORDER BY due,rowid").fetchall():
            if batch and row['kind'] != chosen[0]:
                continue
            # A delayed retry must not take the first item of a newer burst before its window closes.
            if row['due'] > now and (not batch or row['attempts'] or row['created_at'] > batch[0][0]['created_at'] + WINDOW):
                continue
            current = _current(db, row, members) if row['kind'] in self.enabled else None
            if not current:
                db.execute("UPDATE dingtalk_events SET state='cancelled' WHERE rowid=?", (row['rowid'],))
                continue
            task, targets = current
            # Batch by handler, or publisher for open calls. Never defer the first item indefinitely.
            group = row['kind'], targets, None if targets else row['actor']
            if not batch:
                chosen = group
            if group == chosen:
                batch.append((row, task))
        if not batch:
            return
        while batch:
            message = _message(self.contacts, self.origin, batch, chosen[1], members)
            if len(json.dumps(message, ensure_ascii=False).encode()) <= 16_384:
                break
            if len(batch) == 1:
                db.execute("UPDATE dingtalk_events SET state='failed' WHERE rowid=?", (batch[0][0]['rowid'],))
                return
            batch = batch[:len(batch)//2]
        # Commit uncertainty *before* sending. A process death or lost reply must never replay a POST.
        if not self.reserve(db, self.clock()):
            return
        db.executemany("UPDATE dingtalk_events SET state='unknown',attempts=attempts+1 WHERE rowid=?",
                       [(row['rowid'],) for row, _ in batch])
        return batch, message

    @staticmethod
    def reserve(db, now):
        return db.execute('''INSERT INTO dingtalk_pause VALUES(1,?) ON CONFLICT(id)
            DO UPDATE SET until_ms=excluded.until_ms WHERE until_ms<=?''', (now + INTERVAL, now)).rowcount == 1

    @staticmethod
    def pause(db, now):
        db.execute('INSERT OR REPLACE INTO dingtalk_pause VALUES(1,?)', (now + 600_000,))

    def tick(self):
        if self.daily:
            try:
                if self.daily(self):
                    return
            except Exception:
                # Daily publishing must not block unrelated task notifications.
                logging.getLogger(__name__).warning('早报投递暂不可用，继续处理任务通知。')
        now = self.clock()
        with connect(self.path) as db:
            due = _due(db, now)
            if not due and (now < self.next_cleanup or not self.contacts.path.exists()):
                return
        # Never wait for the directory or the robot with the business database locked.
        granted, accounts = self.members()
        active = {key: (name, login, key) for key, name, login in granted}
        try:
            self.contacts.prune(accounts)
        except dingtalk_contacts.UNAVAILABLE:
            pass  # A storage outage must not prevent group messages.
        with connect(self.path, write=True) as db:
            members = {uid: active[key] for uid, key in db.execute('SELECT id,identity_id FROM users') if key in active}
            now = self.clock()
            db.execute("UPDATE dingtalk_events SET state='expired' WHERE state='queued' AND created_at<=?",
                       (now - LIFETIME,))
            claim = self._claim(db, now, members)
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
                self.pause(db, now)
            for row, _ in batch:
                attempts = row['attempts']
                state = 'sent' if result == 'sent' else 'failed' if attempts >= 2 else 'queued'
                db.execute("""UPDATE dingtalk_events SET state=?,due=? WHERE task_id=? AND kind=? AND event_id=?
                              AND state='unknown'""", (state, now + 30_000 * 2**attempts,
                              row['task_id'], row['kind'], row['event_id']))


def install(app, origin, members):
    root, path = Path(app.instance_path), app.config['DATABASE']
    try:
        contacts = app.extensions['ding_contacts']
        channel = Channel(path, contacts, origin, members, *dingtalk.configure(root, origin))
        if not channel.enabled and not contacts.path.exists():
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
