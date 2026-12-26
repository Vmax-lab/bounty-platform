"""One queue for the public feeds. A candidate is private until the full review commits."""
from datetime import date, timedelta
import json
import time

from . import daily, daily_digest
from .daily_copy import _text
from .daily_evidence import FAILURES, PROJECT, technical
from .db import connect

LIMITS = {'screen': 36, 'compare': 40, 'review': 1}
PENDING = "stage IN ('screen','compare','review')"
MATERIAL = "stage IN ('source','read')"


def signals(item, day):
    comment = daily.plain(item.get('comment'),500)
    urls = list(item.get('code_urls') or []) + PROJECT.findall(comment+' '+(item.get('abstract') or ''))
    return dict(comment=comment, code_urls=[u for url in urls[:4] if (u:=daily.public_url(url))],
                hf_upvotes=max(0,int(item.get('hf_upvotes') or 0)), signals=daily.plain(item.get('signals'),300),
                recent=bool(item.get('recent')), replacement=bool(item.get('replacement')), first_seen=day)


def eligible(db, day, key, item):
    """Do not replay published work. Only new evidence can bring back a recent rejection."""
    old = db.execute("""SELECT day,stage,assessment,meta FROM daily_items WHERE source_key=? AND day<>?
                       ORDER BY stage IN ('legacy','selected') DESC,day DESC LIMIT 1""",(key,day)).fetchone()
    if not old:
        return not item.pop('replacement',False)
    if old['stage'] in ('selected','legacy') or old['day']>=day:
        return False
    prior = json.loads(old['assessment'])
    start = prior.get('first_seen',old['day'])
    if date.fromisoformat(day)-date.fromisoformat(start) >= timedelta(days=14):
        return False
    item['recent'], item['first_seen'] = True,start
    if old['stage']=='failed':
        return True
    return (item['hf_upvotes']>prior.get('hf_upvotes',0)
            or bool(set(item['code_urls'])-set(prior.get('code_urls',[])))
            or bool(item['signals'] and item['signals']!=prior.get('signals')))


def prepare(path, collector):
    """Use the collector's rate limits and never wait on a network inside a write transaction."""
    now = int(time.time())
    with connect(path) as db:
        row = db.execute(f"""SELECT id,day,kind,stage,meta,original_title,abstract,assessment,tries,turn
            FROM daily_items WHERE {MATERIAL} AND due<=? ORDER BY day DESC,stage='read' DESC,review_order,id LIMIT 1""",
                         (now,)).fetchone()
    if not row:
        return False
    with connect(path,write=True) as db:
        if not db.execute("""UPDATE daily_items SET due=?,tries=tries+1 WHERE id=? AND stage=? AND due<=?
                             AND turn=?""",(now+120,row['id'],row['stage'],now,row['turn'])).rowcount:
            return True
    info = json.loads(row['assessment'])
    item = dict(kind=row['kind'],title=row['original_title'],abstract=row['abstract'],
                **json.loads(row['meta']),code_urls=info.get('code_urls',[]))
    stage, body, delay, tries = 'compare', '', 0, 0
    try:
        if not technical(item):
            stage, info['reason'] = 'rejected', '没有可核实的一手技术发布。'
        else:
            collector.evidence(item)
            body = daily.material_text(item['kind'],item['text'])
            if not body:
                raise ValueError()
            if item['kind']=='paper':
                stage = 'review'
                info['code_urls'] = item['code_urls']
            elif item['kind']=='github':
                info['files'] = item['files']
    except FAILURES:
        if row['tries']<1:
            stage, delay, tries = row['stage'], int(time.time())+60, 1
        else:
            stage = 'failed'
            info['reason'] = '未取得论文全文。' if item['kind']=='paper' else '未取得完整来源或代码目录。'
    state = 'failed' if stage=='failed' else 'rejected' if stage=='rejected' else 'queued'
    with connect(path,write=True) as db:
        db.execute("""UPDATE daily_items SET stage=?,brief_state=?,assessment=?,material=?,body=?,tries=?,due=?
             WHERE id=? AND stage=? AND turn=? AND due=?""",
             (stage,state,daily.encode(info),'full' if body else 'pending',body,tries,delay,
              row['id'],row['stage'],row['turn'],now+120))
    return True


def inputs(row):
    public = json.loads(row['meta'])
    notes = json.loads(row['assessment'])
    item = dict(id=row['id'], kind=row['kind'], title=row['original_title'], abstract=row['abstract'],
                tags=json.loads(row['tags']),**{k:v for k,v in public.items() if k!='sources'})
    for name in ('comment','code_urls','hf_upvotes','signals','files'):
        if name in notes:
            item[name] = notes[name]
    if row['stage']=='review':
        item['text'] = row['body']
    elif row['stage']=='compare' and row['kind']!='paper':
        item['text'] = row['body'][:1600]
    return item


def lease(db, now, ttl):
    # Collect in parallel with screening. Do not fragment the final comparison into one-item groups.
    first = db.execute(f"""SELECT day,stage,kind FROM daily_items i WHERE {PENDING} AND due<=?
        AND brief_state='queued' AND (stage<>'compare' OR
            NOT EXISTS(SELECT 1 FROM daily_items x WHERE x.day=i.day AND x.kind=i.kind
                       AND x.stage IN ('screen','source')) OR
            (SELECT count(*) FROM daily_items x WHERE x.day=i.day AND x.kind=i.kind AND x.stage='compare'
             AND x.brief_state='queued')>=40)
        ORDER BY day DESC,stage='compare' DESC,stage='screen' DESC,review_order,id LIMIT 1""",(now,)).fetchone()
    if not first:
        return None
    day, phase, kind = first
    rows = db.execute("""SELECT * FROM daily_items WHERE day=? AND stage=? AND kind=? AND brief_state='queued'
                  AND due<=? ORDER BY review_order,id LIMIT ?""",(day,phase,kind,now,LIMITS[phase])).fetchall()
    turn = max(r['turn'] for r in rows)+1
    db.executemany("""UPDATE daily_items SET turn=?,brief_state='writing',due=?,tries=tries+1 WHERE id=?""",
                   [(turn,now+ttl,r['id']) for r in rows])
    return dict(phase=phase,day=day,turn=turn,items=[inputs(r) for r in rows])


def checked(row, phase, value, position):
    info = json.loads(row['assessment'])
    updates = dict(tries=0,due=0,brief_state='queued')
    if phase!='review':
        grade = value.get('grade')
        if grade not in daily_digest.LEVELS:
            raise ValueError('请按约定的四档给出判断。')
        info[phase] = dict(grade=grade, reason=_text(value.get('reason'),160,chinese=True))
        if grade in daily_digest.LEVELS[:2]:
            updates.update(stage='rejected',brief_state='rejected',body='')
        else:
            stage = ('compare' if phase=='screen' else 'read' if row['kind']=='paper' else 'review')
            updates.update(stage=stage,review_order=(0 if grade=='必看' else 1000)+position)
    else:
        result = daily_digest.assess(inputs(row), value['manuscript'], daily_digest.POLICY)
        info.update({k:v for k,v in result.items() if k in ('grade','review','reason','points')})
        if 'brief' not in result:
            updates.update(stage='rejected',brief_state='rejected',body='')
        else:
            updates.update(stage='selected',brief_state='ready',title_zh=result['title_zh'],tags=daily.encode(result['tags']),
                           grade=result['grade'],score=result['points']*5,summary=result['summary'],
                           brief_json=daily.encode(result['brief']),library_state='pending' if row['kind']!='news' else '')
    updates['assessment'] = daily.encode(info)
    return updates


def finish(db, data, records, release, now, retry, update):
    from .service import InvalidAction
    accepted, seen, days = [], set(), set()
    for pos,v in enumerate(records,1):
        n = v if release else v.get('id') if isinstance(v,dict) else None
        if type(n) is not int or not 0<n<2**63 or n in seen:
            raise InvalidAction('审稿条目编号不对。')
        seen.add(n)
        row = db.execute("""SELECT * FROM daily_items WHERE id=? AND stage=? AND brief_state='writing'
                     AND turn=? AND due>?""",(n,data['phase'],data['turn'],now)).fetchone()
        if not row:
            continue
        if release:
            retry(db,row,'brief',now,data.get('transient') is True,data.get('budget',''))
        else:
            try:
                changes = checked(row,data['phase'],v,pos)
            except (ValueError,KeyError,TypeError,AttributeError,IndexError,OverflowError):
                raise InvalidAction('这份简读未通过原文或格式核对，请检查后重交。') from None
            if changes.get('stage')=='selected':
                # An earlier publication can have completed while the current job was in flight.
                if db.execute("""SELECT 1 FROM daily_items WHERE source_key=? AND stage IN ('selected','legacy')
                                 AND id<>? LIMIT 1""",(row['source_key'],n)).fetchone():
                    changes = dict(stage='rejected',brief_state='rejected',body='',due=0,
                                   assessment=daily.encode(dict(reason='已经刊登。')))
            update(db,n,changes)
        accepted.append(n)
        days.add(row['day'])
    for day in days:
        select(db,day)
    return dict(accepted=accepted)


def select(db, day):
    db.execute("UPDATE daily_items SET featured=0 WHERE day=? AND featured=1",(day,))
    db.execute("""UPDATE daily_items SET featured=1 WHERE id IN (
             SELECT id FROM daily_items WHERE day=? AND stage='selected'
             ORDER BY score DESC,review_order,id LIMIT 5)""",(day,))
    # A reply after midnight may finish yesterday's page, never queue another message.
    db.execute("""UPDATE daily_issues SET selected=1,state='published',notice='' WHERE day=? AND state='partial'
               AND sources_ready AND published_at IS NOT NULL AND NOT EXISTS(
                 SELECT 1 FROM daily_items WHERE day=? AND brief_state IN ('writing','queued','failed'))""",(day,day))
