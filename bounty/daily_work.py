"""Leased public writing jobs, isolated from members, questions and the project library."""
import json
import time

from .daily import encode, plain
from .daily_copy import BATCH, SECTIONS, validate
from .db import connect
from .service import InvalidAction

LEASE = 600
MAX_TRIES = 3
# Keep this predicate identical to daily_pending so idle scans exclude finished editions.
DUE = """due<=? AND (brief_state IN ('queued','writing') OR detail_state IN ('queued','fetching','writing'))"""


def request_detail(db, row):
    if row['detail_state'] not in ('idle', 'failed'):
        return
    # If the short review is being written, keep its current lease.
    db.execute("""UPDATE daily_items SET detail_state='queued',
        brief_state=CASE WHEN brief_state='failed' THEN 'queued' ELSE brief_state END,
        tries=CASE WHEN brief_state='failed' THEN 0 ELSE tries END,
        due=CASE WHEN brief_state='failed' THEN 0 ELSE due END WHERE id=?""", (row['id'],))


def _retry(db, row, phase, now, transient=False):
    failed = row['tries'] >= MAX_TRIES
    wait = 60 * row['tries'] if transient else 10
    updates = {phase + '_state': 'failed' if failed else 'queued', 'due': 0 if failed else now + wait}
    if failed:
        updates.update(tries=0, body='', material='pending')
        if row['detail_state'] != 'idle':
            updates['detail_state'] = 'failed'
    _update(db, row['id'], updates)


def _update(db, number, changes):
    # Keys come only from the explicit fields returned by our validators.
    sql = ','.join(key + '=?' for key in changes)
    db.execute(f'UPDATE daily_items SET {sql} WHERE id=?', (*changes.values(), number))


def _expire(db, now):
    for row in db.execute(f"""SELECT id,brief_state,detail_state,tries FROM daily_items WHERE {DUE}
                           AND (brief_state='writing' OR detail_state='writing')""", (now,)).fetchall():
        _retry(db, row, 'brief' if row['brief_state'] == 'writing' else 'detail', now, transient=True)


def _input(row, detail):
    meta = json.loads(row['meta'])
    return dict(id=row['id'], kind=row['kind'], title=row['original_title'], abstract=row['abstract'],
                tags=json.loads(row['tags']), text=row['body'] if detail else '',
                material=row['material'] if detail else 'abstract', featured=bool(row['featured']),
                **{k: meta[k] for k in ('source', 'url', 'authors', 'stars', 'stars_per_day', 'growth_basis', 'license')})


def next_one(path):
    now = int(time.time())
    with connect(path) as db:
        if not db.execute('SELECT 1 FROM daily_items WHERE ' + DUE + ' LIMIT 1', (now,)).fetchone():
            return None
    with connect(path, write=True) as db:
        _expire(db, now)
        rows = db.execute(f"""SELECT * FROM daily_items WHERE {DUE} AND brief_state='ready'
            AND detail_state='queued' AND material<>'pending' ORDER BY featured,day DESC,score DESC,id LIMIT 1""", (now,)).fetchall()
        phase = 'detail' if rows else 'brief'
        if not rows:
            rows = db.execute(f"""SELECT * FROM daily_items WHERE {DUE} AND brief_state='queued'
                ORDER BY detail_state='queued' DESC,day DESC,id LIMIT ?""", (now, BATCH)).fetchall()
            if not rows:
                return None
            rows = [r for r in rows if r['day'] == rows[0]['day']]
        turn = max(r['turn'] for r in rows) + 1
        db.executemany(f"UPDATE daily_items SET {phase}_state='writing',turn=?,due=?,tries=tries+1 WHERE id=?",
                       [(turn, now + LEASE, r['id']) for r in rows])
        return dict(day=rows[0]['day'], phase=phase, turn=turn, items=[_input(r, phase == 'detail') for r in rows])


def select_features(db, day):
    db.execute('UPDATE daily_items SET featured=0 WHERE day=? AND featured=1', (day,))
    for kind, limit in (('paper', 10), ('github', 2), ('news', 2)):
        db.execute("""UPDATE daily_items SET featured=1,
            detail_state=CASE WHEN detail_state='idle' THEN 'queued' ELSE detail_state END
            WHERE id IN (SELECT id FROM daily_items WHERE day=? AND kind=? AND brief_state='ready'
                         ORDER BY score DESC,id LIMIT ?)""", (day, kind, limit))
    db.execute('UPDATE daily_issues SET selected=1 WHERE day=?', (day,))


def _late_copy(db, day):
    """A reply may arrive after midnight. Complete the existing page without re-arming its push."""
    row = db.execute("""SELECT selected FROM daily_issues WHERE day=? AND state='partial'
                     AND sources_ready AND published_at IS NOT NULL""", (day,)).fetchone()
    if not row or db.execute("SELECT 1 FROM daily_items WHERE day=? AND brief_state<>'ready' LIMIT 1",
                             (day,)).fetchone():
        return
    if not row['selected']:
        select_features(db, day)
    db.execute("""UPDATE daily_issues SET state='published',notice='' WHERE day=?
        AND NOT EXISTS(SELECT 1 FROM daily_items WHERE day=? AND featured=1 AND detail_state<>'ready')""",
        (day, day))


def _check(row, phase, item):
    try:
        clean = validate(phase, _input(row, phase == 'detail'), item)
    except ValueError as error:
        raise InvalidAction(str(error)) from None
    if phase == 'brief':
        return dict(title_zh=clean['title_zh'], summary=clean['summary'], tags=encode(clean['tags']),
                    score=clean['score'], brief_state='ready', tries=0, due=0)
    return dict(detail=encode(clean['detail']), detail_state='ready', body='', tries=0, due=0)


def finish(path, data, release=False):
    phase, turn = data.get('phase'), data.get('turn')
    records = data.get('ids' if release else 'items')
    if (phase not in ('brief', 'detail') or type(turn) is not int or turn <= 0
            or not isinstance(records, list) or not 1 <= len(records) <= (1 if phase == 'detail' else BATCH)):
        raise InvalidAction('请按领取的阶段、轮次和条目交稿。')
    accepted, changed = [], set()
    with connect(path, write=True) as db:
        now = int(time.time())
        for value in records:
            number = value if release else value.get('id') if isinstance(value, dict) else None
            if type(number) is not int or not 0 < number < 2**63:
                raise InvalidAction('条目编号不对。')
            row = db.execute('SELECT * FROM daily_items WHERE id=?', (number,)).fetchone()
            if not row or row['turn'] != turn or row[phase + '_state'] != 'writing' or row['due'] <= now:
                continue
            if release:
                _retry(db, row, phase, now, data.get('transient') is True)
            else:
                _update(db, number, _check(row, phase, value))
                changed.add(row['day'])
                if phase == 'brief':
                    # A successful retry may be the first available entry after the partial edition.
                    db.execute('UPDATE daily_issues SET selected=0 WHERE day=? AND selected=1', (row['day'],))
            accepted.append(number)
        for day in changed:
            _late_copy(db, day)
    return dict(accepted=accepted)


def prepare_one(path, read):
    """Fetch public material outside the write lock. After interruption the short fetch lease expires."""
    now = int(time.time())
    with connect(path) as db:
        candidate = db.execute(f"""SELECT id FROM daily_items WHERE {DUE} AND brief_state='ready'
            AND detail_state IN ('queued','fetching') AND material='pending'
            ORDER BY featured,day DESC,score DESC,id LIMIT 1""", (now,)).fetchone()
    if not candidate:
        return False
    with connect(path, write=True) as db:
        row = db.execute("""SELECT kind,source_key FROM daily_items WHERE id=? AND due<=? AND brief_state='ready'
            AND detail_state IN ('queued','fetching') AND material='pending'""", (candidate['id'], now)).fetchone()
        if not row:
            return False
        db.execute("UPDATE daily_items SET detail_state='fetching',due=? WHERE id=?", (now + 120, candidate['id']))
    body = plain(read(row['kind'], row['source_key']), 32000)
    with connect(path, write=True) as db:
        db.execute("""UPDATE daily_items SET body=?,material=?,detail_state='queued',due=0
            WHERE id=? AND detail_state='fetching' AND due=?""",
            (body, 'full' if body else 'abstract', candidate['id'], now + 120))
    return True
