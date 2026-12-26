"""Leased public writing jobs, isolated from members, questions and the project library."""
import json
import time

from .daily import encode, material_text
from .daily_copy import BATCH, RANK_LIMIT, SECTIONS, validate
from .db import connect
from .service import InvalidAction

LEASE = 600
MAX_TRIES = 3
# Keep this predicate identical to daily_pending so idle scans exclude finished editions.
DUE = """due<=? AND (brief_state IN ('queued','writing') OR detail_state IN ('queued','fetching','writing'))"""


RANK_DUE = "rank_state IN ('queued','writing') AND rank_due<=?"
BUDGETS = ('paper','issue','demand','key')


def schedule_features(db, day):
    """Only a batch with at least two comparable briefs needs a second pass."""
    if db.execute("SELECT 1 FROM daily_items WHERE day=? AND brief_state='ready' LIMIT 1 OFFSET 1",
                  (day,)).fetchone():
        db.execute("""UPDATE daily_issues SET rank_state='queued',rank_due=0,rank_tries=0
                      WHERE day=? AND rank_state='idle'""", (day,))
        return False
    select_features(db,day)
    return True


def _candidates(db, day):
    rows = db.execute("""SELECT id,kind,original_title AS title,title_zh,summary,tags,score,substr(abstract,1,800) abstract
                         FROM daily_items WHERE day=? AND brief_state='ready' ORDER BY score DESC,id LIMIT ?""",
                      (day,RANK_LIMIT))
    return [dict(row,tags=json.loads(row['tags'])) for row in rows]


def _rank_retry(db, row, now, transient=False, budget=False):
    if budget or row['rank_tries'] >= MAX_TRIES:
        db.execute('UPDATE daily_issues SET rank_state=? WHERE day=?', ('budget' if budget else 'failed', row['day']))
        select_features(db,row['day'])
        _late_copy(db,row['day'])
    else:
        wait = 60 * row['rank_tries'] if transient else 10
        db.execute("UPDATE daily_issues SET rank_state='queued',rank_due=? WHERE day=?", (now+wait,row['day']))


def _next_rank(db, now):
    row = db.execute('SELECT * FROM daily_issues WHERE '+RANK_DUE+' ORDER BY day DESC LIMIT 1',(now,)).fetchone()
    if not row:
        return None
    if row['rank_state']=='writing':
        _rank_retry(db,row,now,True)
        return None
    db.execute("""UPDATE daily_issues SET rank_state='writing',rank_turn=rank_turn+1,rank_tries=rank_tries+1,
                  rank_due=? WHERE day=?""", (now+LEASE,row['day']))
    return dict(phase='rerank', day=row['day'], turn=row['rank_turn']+1, items=_candidates(db,row['day']))


def _finish_rank(db,data,records,release,now):
    ids = [v if release else v.get('id') if isinstance(v,dict) else None for v in records]
    if any(type(n) is not int or not 0<n<2**63 for n in ids):
        raise InvalidAction('复评编号不对。')
    row = db.execute("""SELECT * FROM daily_issues WHERE day=(SELECT day FROM daily_items WHERE id=?)
                     AND rank_state='writing' AND rank_due>?""", (ids[0],now)).fetchone()
    if not row or row['rank_turn']!=data['turn']:
        return dict(accepted=[])
    if sorted(ids)!=sorted(i['id'] for i in _candidates(db,row['day'])):
        raise InvalidAction('复评须一次交回同一批全部条目。')
    if release:
        _rank_retry(db,row,now,data.get('transient') is True,data.get('budget') in BUDGETS)
    else:
        if any(type(r.get('score')) is not int or not 0<=r['score']<=100 for r in records):
            raise InvalidAction('请用 0 到 100 的整数复评。')
        db.executemany('UPDATE daily_items SET score=? WHERE id=?', [(r['score'],r['id']) for r in records])
        db.execute("UPDATE daily_issues SET rank_state='ready' WHERE day=?", (row['day'],))
        select_features(db,row['day'])
        _late_copy(db,row['day'])
    return dict(accepted=ids)


def request_detail(db, row):
    if row['detail_state'] not in ('idle', 'failed'):
        return
    # If the short review is being written, keep its current lease.
    db.execute("""UPDATE daily_items SET detail_state='queued',on_demand=1,budget='',
        brief_state=CASE WHEN brief_state='failed' THEN 'queued' ELSE brief_state END,
        tries=CASE WHEN brief_state='failed' THEN 0 ELSE tries END,
        due=CASE WHEN brief_state='failed' THEN 0 ELSE due END WHERE id=?""", (row['id'],))


def _retry(db, row, phase, now, transient=False, budget=''):
    failed = bool(budget) or row['tries'] >= MAX_TRIES
    wait = 60 * row['tries'] if transient else 10
    updates = {phase + '_state': 'failed' if failed else 'queued', 'due': 0 if failed else now + wait}
    if failed:
        updates.update(tries=0, body='', material='pending', budget=budget)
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
                on_demand=bool(row['on_demand']) if detail else False,
                **{k: meta[k] for k in ('source', 'url', 'authors', 'stars', 'stars_per_day', 'growth_basis', 'license')})


def next_one(path):
    now = int(time.time())
    with connect(path) as db:
        if (not db.execute('SELECT 1 FROM daily_items WHERE ' + DUE + ' LIMIT 1', (now,)).fetchone()
                and not db.execute('SELECT 1 FROM daily_issues WHERE ' + RANK_DUE + ' LIMIT 1',(now,)).fetchone()):
            return None
    with connect(path, write=True) as db:
        _expire(db, now)
        ranking = _next_rank(db, now)
        if ranking:
            return ranking
        rows = db.execute(f"""SELECT * FROM daily_items WHERE {DUE} AND brief_state='ready'
            AND detail_state='queued' AND material<>'pending' ORDER BY on_demand DESC,day DESC,score DESC,id LIMIT 1""", (now,)).fetchall()
        phase = 'detail' if rows else 'brief'
        if not rows:
            rows = db.execute(f"""SELECT * FROM daily_items WHERE {DUE} AND brief_state='queued'
                ORDER BY detail_state='queued' DESC,day DESC,id LIMIT ?""", (now, BATCH)).fetchall()
            if not rows:
                return None
            rows = [r for r in rows if r['day'] == rows[0]['day']]
        turn = max(r['turn'] for r in rows) + 1
        lease = 3*LEASE if phase=='detail' and rows[0]['kind']=='paper' else LEASE
        db.executemany(f"UPDATE daily_items SET {phase}_state='writing',turn=?,due=?,tries=tries+1 WHERE id=?",
                       [(turn, now + lease, r['id']) for r in rows])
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
    if not row['selected'] and not schedule_features(db, day):
        return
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
    limits = {'brief':BATCH, 'detail':1, 'rerank':RANK_LIMIT}
    if (not isinstance(phase,str) or phase not in limits or type(turn) is not int or turn <= 0
            or not isinstance(records,list) or not 1 <= len(records) <= limits[phase]
            or ('budget' in data and (not release or data['budget'] not in BUDGETS))):
        raise InvalidAction('请按领取的阶段、轮次和条目交稿。')
    accepted, changed = [], set()
    with connect(path, write=True) as db:
        now = int(time.time())
        if phase == 'rerank':
            return _finish_rank(db,data,records,release,now)
        for value in records:
            number = value if release else value.get('id') if isinstance(value, dict) else None
            if type(number) is not int or not 0 < number < 2**63:
                raise InvalidAction('条目编号不对。')
            row = db.execute('SELECT * FROM daily_items WHERE id=?', (number,)).fetchone()
            if not row or row['turn'] != turn or row[phase + '_state'] != 'writing' or row['due'] <= now:
                continue
            if release:
                _retry(db, row, phase, now, data.get('transient') is True, data.get('budget',''))
            else:
                _update(db, number, _check(row, phase, value))
                changed.add(row['day'])
                if phase == 'brief':
                    # A successful retry may be the first available entry after the partial edition.
                    db.execute("""UPDATE daily_issues SET selected=0,rank_state='idle',rank_tries=0,rank_due=0
                                  WHERE day=? AND (selected=1 OR rank_state<>'idle')""", (row['day'],))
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
            ORDER BY on_demand DESC,day DESC,score DESC,id LIMIT 1""", (now,)).fetchone()
    if not candidate:
        return False
    with connect(path, write=True) as db:
        row = db.execute("""SELECT kind,source_key FROM daily_items WHERE id=? AND due<=? AND brief_state='ready'
            AND detail_state IN ('queued','fetching') AND material='pending'""", (candidate['id'], now)).fetchone()
        if not row:
            return False
        db.execute("UPDATE daily_items SET detail_state='fetching',due=? WHERE id=?", (now + 120, candidate['id']))
    body = material_text(row['kind'], read(row['kind'], row['source_key']))
    with connect(path, write=True) as db:
        db.execute("""UPDATE daily_items SET body=?,material=?,detail_state='queued',due=0
            WHERE id=? AND detail_state='fetching' AND due=?""",
            (body, 'full' if body else 'abstract', candidate['id'], now + 120))
    return True
