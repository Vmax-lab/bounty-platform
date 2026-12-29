"""Leased public writing jobs, isolated from members, questions and the project library."""
from datetime import datetime
import json
import time

from . import daily, daily_review
from .daily import encode, material_text
from .daily_copy import BATCH, FEATURES, RANK_LIMIT, SECTIONS, validate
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
    rows = db.execute("""SELECT id,kind,original_title AS title,title_zh,summary,tags,score,abstract,meta
                         FROM daily_items WHERE day=? AND brief_state='ready' ORDER BY score DESC,id LIMIT ?""",
                      (day,RANK_LIMIT))
    result = []
    for row in rows:
        item = dict(row,tags=json.loads(row['tags']))
        meta = json.loads(item.pop('meta'))
        item.update({k:meta[k] for k in ('license','stars','stars_per_day','growth_basis')})
        result.append(item)
    return result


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
    candidates = {i['id']:i for i in _candidates(db,row['day'])}
    if sorted(ids)!=sorted(candidates):
        raise InvalidAction('复评须一次交回同一批全部条目。')
    if release:
        _rank_retry(db,row,now,data.get('transient') is True,data.get('budget') in BUDGETS)
    else:
        try:
            checked = [validate('rerank',candidates[r['id']],r) for r in records]
        except ValueError as error:
            raise InvalidAction(str(error)) from None
        db.executemany('UPDATE daily_items SET score=?,abstract_zh=? WHERE id=?',
                       [(r['score'],r['abstract_zh'],r['id']) for r in checked])
        db.execute("UPDATE daily_issues SET rank_state='ready' WHERE day=?", (row['day'],))
        select_features(db,row['day'])
        _late_copy(db,row['day'])
    return dict(accepted=ids)


def request_detail(db, row, me):
    if not row['can_generate']:
        return False
    # Keep a concurrent brief's lease intact. Its successful return unlocks the detail.
    db.execute("""UPDATE daily_items SET detail_state='queued',on_demand=1,budget='',requested_by=?,requested_day=?,
        brief_state=CASE WHEN brief_state='failed' THEN 'queued' ELSE brief_state END,
        tries=CASE WHEN brief_state='failed' THEN 0 ELSE tries END,
        due=CASE WHEN brief_state='failed' THEN 0 ELSE due END WHERE id=?""", (me,daily.today(),row['id']))
    return True


def _cancel_pending(db, where, args, budget=''):
    # Only withdraw detail requests. Briefs can still be in flight for these same items.
    db.execute(f"""UPDATE daily_items SET detail_state='failed',requested_by=NULL,
            due=CASE WHEN brief_state='ready' THEN 0 ELSE due END,
            tries=CASE WHEN brief_state='ready' THEN 0 ELSE tries END,
            body=CASE WHEN stage='selected' THEN body ELSE '' END,
            material=CASE WHEN stage='selected' THEN material ELSE 'pending' END,budget=?
            WHERE detail_state IN ('queued','fetching') AND {where}""", (budget,*args))


def _retry(db, row, phase, now, transient=False, budget='', *, vote_retry=None):
    failed = bool(budget) or row['tries'] >= MAX_TRIES
    wait = 60 * row['tries'] if transient else 10
    updates = {phase + '_state': 'failed' if failed else 'queued', 'due': 0 if failed else now + wait}
    if failed:
        if phase=='brief' and row['stage']!='legacy':
            info = json.loads(row['assessment'])
            info['reason'] = ('没拿到全文，PDF 取回失败。' if row['stage']=='pdf'
                              else '写作预算不足。' if budget else '未能完成审稿。')
            updates.update(stage='failed',assessment=encode(info))
        updates.update(tries=0,budget=budget,requested_by=None)
        if row['stage']!='selected':
            updates.update(body='',material='pending')
        if budget=='demand' and phase=='detail' and row['requested_day']==daily.today():
            db.execute("INSERT OR REPLACE INTO daily_sources(name,value) VALUES('demand_stop',?)",
                       (row['requested_day'],))
            _cancel_pending(db, 'requested_day=?', (row['requested_day'],), 'demand')
        if row['detail_state'] != 'idle':
            updates['detail_state'] = 'failed'
    elif vote_retry is not None:
        updates['assessment'] = encode(dict(json.loads(row['assessment']), vote_retry=vote_retry))
    _update(db, row['id'], updates)


def _update(db, number, changes):
    # Keys come only from the explicit fields returned by our validators.
    sql = ','.join(key + '=?' for key in changes)
    db.execute(f'UPDATE daily_items SET {sql} WHERE id=?', (*changes.values(), number))


def _expire(db, now):
    for row in db.execute(f"""SELECT id,brief_state,detail_state,tries,requested_day,stage,assessment FROM daily_items WHERE {DUE}
                           AND (brief_state='writing' OR detail_state='writing')""", (now,)).fetchall():
        _retry(db, row, 'brief' if row['brief_state'] == 'writing' else 'detail', now, transient=True)
    # A request waiting past Beijing midnight must be initiated again, even after an outage.
    _cancel_pending(db, '(requested_day<>? OR requested_by IS NULL)', (daily.today(),))


def _input(row, detail):
    meta = json.loads(row['meta'])
    coverage = {}
    if detail and json.loads(row['assessment']).get('pdf'):
        coverage['coverage'] = '仅依据 PDF 可辨正文，略去疑似错位表格。'
    return dict(id=row['id'], kind=row['kind'], title=row['original_title'], abstract=row['abstract'],**coverage,
                tags=json.loads(row['tags']), text=row['body'] if detail else '',
                material=row['material'] if detail else 'abstract', featured=bool(row['featured']),
                on_demand=bool(row['on_demand']) if detail else False,
                **{k: meta[k] for k in ('source', 'url', 'authors', 'stars', 'stars_per_day', 'growth_basis', 'license')})


def next_one(path, demand_only=False):
    now = int(time.time())
    # Cheap idle checks avoid a write transaction per poll. A dedicated poller leaves batch work alone.
    extra = (" AND detail_state IN ('queued','fetching','writing')" if demand_only
             else " AND json_extract(assessment,'$.missing_decision') IS NULL")
    with connect(path) as db:
        if (not db.execute('SELECT 1 FROM daily_items WHERE ' + DUE + extra + ' LIMIT 1', (now,)).fetchone()
                and (demand_only or not db.execute('SELECT 1 FROM daily_issues WHERE '+RANK_DUE+' LIMIT 1',(now,)).fetchone())):
            return None
    with connect(path, write=True) as db:
        _expire(db, now)
        rows = db.execute(f"""SELECT * FROM daily_items WHERE {DUE} AND brief_state='ready'
            AND detail_state='queued' AND material<>'pending' ORDER BY id LIMIT 1""", (now,)).fetchall()
        phase = 'detail' if rows else 'brief'
        if not rows:
            rows = db.execute(f"""SELECT * FROM daily_items WHERE {DUE} AND brief_state='queued'
                AND detail_state='queued' ORDER BY id LIMIT ?""",(now,BATCH)).fetchall()
        if not rows:
            if demand_only:
                return None
            # A partial list or a transient failure can precede the main announcement.
            # Leave the issue budget available for new papers until the voting window.
            today = datetime.fromtimestamp(now, daily.BEIJING).date().isoformat()
            db.execute("""UPDATE daily_items SET due=? WHERE stage='review' AND kind='paper'
                AND brief_state='queued' AND tries=0 AND due<=?
                AND json_extract(assessment,'$.recent') AND json_extract(assessment,'$.hold') IS NULL
                AND day IN (SELECT day FROM daily_issues WHERE day=? AND paper_state IN ('waiting','failed')
                    AND rehearsal=0 AND final_window<2 AND published_at IS NULL)""", (now+45, now, today))
            current = daily_review.lease(db, now, LEASE)
            if current:
                return current
            ranking = _next_rank(db, now)
            if ranking:
                return ranking
            rows = db.execute(f"""SELECT * FROM daily_items WHERE {DUE} AND brief_state='queued' AND stage='legacy'
                ORDER BY day DESC,id LIMIT ?""", (now, BATCH)).fetchall()
            if not rows:
                return None
        rows = [r for r in rows if r['day'] == rows[0]['day']]
        turn = max(r['turn'] for r in rows) + 1
        lease = 3*LEASE if phase=='detail' and rows[0]['kind']=='paper' else LEASE
        db.executemany(f"""UPDATE daily_items SET {phase}_state='writing',turn=?,due=?,tries=tries+1,
                        assessment=json_remove(assessment,'$.hold') WHERE id=?""",
                       [(turn, now + lease, r['id']) for r in rows])
        job = dict(day=rows[0]['day'], phase=phase, turn=turn, items=[_input(r, phase == 'detail') for r in rows])
        if phase == 'detail':
            job['requested_day'] = rows[0]['requested_day']
        return job


def select_features(db, day):
    db.execute('UPDATE daily_items SET featured=0 WHERE day=? AND featured=1', (day,))
    for kind, limit in FEATURES:
        db.execute("""UPDATE daily_items SET featured=1
            WHERE id IN (SELECT id FROM daily_items WHERE day=? AND kind=? AND brief_state='ready'
                         ORDER BY score DESC,id LIMIT ?)""", (day, kind, limit))
    db.execute('UPDATE daily_issues SET selected=1 WHERE day=?', (day,))


def _late_copy(db, day):
    """A reply may arrive after midnight. Complete the existing page without re-arming its push."""
    row = db.execute("""SELECT selected FROM daily_issues WHERE day=? AND state='partial'
                     AND sources_ready AND published_at IS NOT NULL""", (day,)).fetchone()
    if db.execute("SELECT 1 FROM daily_issues WHERE day=? AND curated=1",(day,)).fetchone():
        daily_review.select(db,day)
        return
    if not row or db.execute("SELECT 1 FROM daily_items WHERE day=? AND brief_state<>'ready' LIMIT 1",
                             (day,)).fetchone():
        return
    if not row['selected'] and not schedule_features(db, day):
        return
    db.execute("UPDATE daily_issues SET state='published',notice='' WHERE day=?", (day,))


def _check(row, phase, item):
    try:
        clean = validate(phase, _input(row, phase == 'detail'), item)
    except ValueError as error:
        raise InvalidAction(str(error)) from None
    if phase == 'brief':
        return dict(title_zh=clean['title_zh'], summary=clean['summary'], abstract_zh=clean['abstract_zh'],
                    tags=encode(clean['tags']),
                    score=clean['score'], brief_state='ready', tries=0, due=0)
    changes = dict(detail=encode(clean['detail']), detail_state='ready', body='', tries=0, due=0, requested_by=None, budget='')
    if row['stage']=='selected' and row['kind']!='news':
        changes.update(library_state='pending',library_due=0)
    return changes


def renew(path, data):
    """Check before paying. A missing paid result holds this lease without using up its retry limit."""
    phase, turn, day, ids = (data.get(k) for k in ('phase', 'turn', 'day', 'ids'))
    if (not isinstance(phase, str) or phase not in daily_review.PAID | {'detail'}
            or type(turn) is not int or not 0 < turn < 2**63 or not daily.valid_day(day)
            or not isinstance(ids, list) or not 1 <= len(ids) <= daily_review.LIMITS.get(phase, 1)
            or any(type(n) is not int or not 0 < n < 2**63 for n in ids) or len(set(ids)) != len(ids)):
        raise InvalidAction('请核对续期的日期、阶段、轮次和条目。')
    hold = data.get('hold') is True
    waiting = phase == 'edit' and data.get('waiting') is True
    with connect(path, write=hold or phase == 'decide' or waiting) as db:
        now = int(time.time())
        if phase == 'detail':
            where = "day=? AND turn=? AND due>? AND detail_state='writing' AND on_demand=1 AND requested_day=?"
            args = [day, turn, now, daily.today()]
        else:
            where = "day=? AND stage=? AND turn=? AND brief_state='writing' AND due>?"
            args = [day, phase, turn, now]
        if phase != 'decide':
            # Independent batches can legitimately have the same turn on the same day.
            where += f" AND id IN ({','.join('?'*len(ids))})"
            args.extend(ids)
        where += " AND json_extract(assessment,'$.hold') IS NULL"
        current = {r[0] for r in db.execute('SELECT id FROM daily_items WHERE ' + where, args)}
        if current != set(ids):
            return dict(active=False)
        if hold:
            daily_review.park(db, where, args, min(ids), now)
        elif phase == 'decide' or waiting:
            ttl = LEASE if waiting else daily_review.FINAL_LEASE
            db.execute('UPDATE daily_items SET due=? WHERE ' + where, [now + ttl, *args])
        return dict(active=True)


def finish(path, data, release=False):
    phase, turn = data.get('phase'), data.get('turn')
    records = data.get('ids' if release else 'items')
    limits = {'brief':BATCH, 'detail':1, 'rerank':RANK_LIMIT, **daily_review.LIMITS}
    if (not isinstance(phase,str) or phase not in limits or type(turn) is not int or turn <= 0
            or not isinstance(records,list) or not 1 <= len(records) <= limits[phase]
            or ('budget' in data and (not release or data['budget'] not in BUDGETS))):
        raise InvalidAction('请按领取的阶段、轮次和条目交稿。')
    accepted, changed = [], set()
    with connect(path, write=True) as db:
        now = int(time.time())
        if phase in daily_review.LIMITS:
            return daily_review.finish(db,data,records,release,now,_retry,_update)
        if phase == 'rerank':
            return _finish_rank(db,data,records,release,now)
        for value in records:
            number = value if release else value.get('id') if isinstance(value, dict) else None
            if type(number) is not int or not 0 < number < 2**63:
                raise InvalidAction('条目编号不对。')
            row = db.execute('SELECT * FROM daily_items WHERE id=?', (number,)).fetchone()
            if not row or row['turn'] != turn or row[phase + '_state'] != 'writing' or row['due'] <= now:
                continue
            if phase=='brief' and row['stage']!='legacy':
                continue
            if release:
                _retry(db, row, phase, now, data.get('transient') is True, data.get('budget',''))
            else:
                _update(db, number, _check(row, phase, value))
                changed.add(row['day'])
                if phase == 'brief':
                    # A successful retry may be the first available entry after the partial edition.
                    db.execute("""UPDATE daily_issues SET selected=0,rank_state='idle',rank_tries=0,rank_due=0
                                  WHERE day=? AND state<>'published' AND (selected=1 OR rank_state<>'idle')""", (row['day'],))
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
            AND requested_day=? AND requested_by IS NOT NULL ORDER BY id LIMIT 1""", (now,daily.today())).fetchone()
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
