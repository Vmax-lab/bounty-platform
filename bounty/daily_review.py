"""One queue for the public feeds. A candidate is private until the full review commits."""
from collections import Counter
from datetime import date, datetime, timedelta
import hashlib
import json
import re
import time

from . import daily, daily_digest, daily_figures
from .daily_copy import _text
from .daily_links import code_urls
from .daily_evidence import (FAILURES, MINI_TEXT_LIMIT, PROJECT, author_code, html_failure,
                             paper_version, technical)
from .daily_sources import ARXIV, BLOGS, RELEASES, Backoff, LocalWait, MissingHTML, TOPICS
from .daily_text import pdf_prose
from .db import connect

LIMITS = {'screen': 36, 'compare': 40, 'review': 1, 'pdf': 1, 'decide': 120, 'edit': 1}
# Three full standard groups for papers, one for verified projects.
# Sixteen official releases fit a small comparison without filling it with variants.
CANDIDATES = {'paper': 120, 'github': 40, 'news': 16}
# Use explicit affiliations in the listing, without ranking institutions by name.
AFFILIATION = re.compile(r'\b(?:universit(?:y|ies)|institute|laborator(?:y|ies)|research group)\b|大学|研究院|实验室',re.I)
TOPICAL = {'高斯泼溅','三维重建','数字人与服装','具身智能','机器人操作','机器人','VLA','世界模型'}
FINAL_LEASE = 30 * 60
PAID = LIMITS.keys() - {'pdf'}
COMPARISONS = ('screen','compare')
HINTS = ('comment','code_urls','hf_upvotes','signals','files')
PENDING = "stage IN ('screen','compare','review','pdf','decide','edit')"
MATERIAL = "stage IN ('source','read')"
CUT = '同组比较排在后面，本期未进全文审稿'
SLOTS = daily_digest.POLICY['review_slots']
HTML_ERRORS = {'timeout': '读取超时', 'budget': '超出传输限制', 'invalid': '正文无法识别',
               'limited': '来源限流', 'unavailable': '来源暂不可用'}


def signals(item, day):
    comment = daily.plain(item.get('comment'),500)
    urls = list(item.get('code_urls') or []) + PROJECT.findall(comment+' '+(item.get('abstract') or ''))
    growth = item.get('stars_per_day') if item.get('growth_basis')=='observed' else 0
    official = author_code(comment+'\n'+(item.get('abstract') or '')) if item['kind']=='paper' else []
    return dict(growth=round(growth or 0,2),comment=comment, official=official, code_urls=code_urls(urls),
                topic=item.get('topic',''),
                hf_upvotes=max(0,int(item.get('hf_upvotes') or 0)), signals=daily.plain(item.get('signals'),300),
                recent=bool(item.get('recent')), replacement=bool(item.get('replacement')), first_seen=day)


def claimed(row, info):
    # A retry is queued with tries intact. A paid hold can reset tries to zero.
    # turn also counts earlier stages and cannot identify this stage's first lease.
    return 'hold' in info or (row['stage'] in PAID and
                              (row['brief_state']=='writing' or row['tries']>0 or 'comparison_batch' in info))


def eligible(db, day, key, item):
    """Do not replay published work. Only new evidence can bring back a recent rejection."""
    old = None
    # An older unresolved charge still matters if a newer edition rejected the item.
    for row in db.execute("""SELECT day,stage,assessment,brief_state,tries FROM daily_items
                             WHERE source_key=? AND day<>? ORDER BY day DESC""",(key,day)):
        if row['stage'] in ('selected','legacy') or row['day']>=day:
            return False
        info = json.loads(row['assessment'])
        if claimed(row,info) or old is not None:
            return False
        old, prior = row, info
    if not old:
        return not item.pop('replacement',False)
    start = prior.get('first_seen',old['day'])
    if date.fromisoformat(day)-date.fromisoformat(start) >= timedelta(days=14):
        return False
    item['recent'], item['first_seen'] = True,start
    if prior.get('reason','').startswith(('没拿到全文，','未取得完整来源或代码目录。','原始来源持续限流，')):
        return True
    if old['stage']=='failed':
        return False
    votes = prior.get('hf_upvotes',0)
    growth = prior.get('growth',0)
    return ((growth>0 and item.get('growth',0)>=max(2*growth,growth+20))
            or item.get('hf_upvotes',0)>=max(2*votes,votes+20)
            or bool(item.get('official') and not prior.get('official')))


def _reject(db, ids, reason=CUT):
    db.executemany("""UPDATE daily_items SET stage='rejected',brief_state='rejected',body='',due=0,
                   assessment=json_set(assessment,'$.reason',?) WHERE id=?""", ((reason,n) for n in ids))


def _projects(db, day):
    """Keep the whole star sample. Only the shortlist may start a README, including after restart."""
    cutoff = (date.fromisoformat(day)-timedelta(days=14)).isoformat()
    room = daily_digest.POLICY['projects']
    lanes = Counter()
    ranked = []
    for r in db.execute("""SELECT id,stage,tries,tags,assessment,meta,brief_state FROM daily_items
            WHERE day=? AND kind='github' ORDER BY json_extract(meta,'$.growth_basis')='observed' DESC,
            json_extract(meta,'$.stars_per_day') DESC,id""",(day,)):
        info = json.loads(r['assessment'])
        if info.get('project_slot') or r['tries'] or claimed(r,info) or 'compare' in info or r['stage']=='failed':
            room -= 1
            continue
        if r['stage'] not in ('source','compare'):
            continue
        meta = json.loads(r['meta'])
        topic = info.get('topic') or next((t for t in json.loads(r['tags']) if t in TOPICS), 'all')
        old = (meta.get('published_at') or day)[:10] < cutoff
        # Alternate new and established projects within each topic, then rotate topics.
        ranked.append(((r['stage']=='source',2*lanes[topic,old]+old), r['id']))
        lanes[topic,old] += 1
    ranked.sort(key=lambda pair: pair[0])
    count = max(0, room)
    db.executemany("UPDATE daily_items SET assessment=json_set(assessment,'$.project_slot',1) WHERE id=?",
                   [(n,) for _,n in ranked[:count]])
    _reject(db, (n for _,n in ranked[count:]), '本期项目候选已满。')


def _retry_html(info):
    return info.get('html_status') == 'timeout' and 'mini_html' not in info


def prepare(path, collector):
    """Use the collector's rate limits and never wait on a network inside a write transaction."""
    now = int(time.time())
    # Rotate extraction, not admission. A backlog of slow papers must not consume
    # the review budget before any projects or official announcements are read.
    last = getattr(collector, 'last_material', None)
    order = {'news': ('github', 'paper'), 'github': ('paper', 'news')}.get(last, ('news', 'github'))
    with connect(path) as db:
        row = db.execute(f"""SELECT id,day,kind,stage,meta,original_title,abstract,assessment,tries,turn
            FROM daily_items WHERE {MATERIAL} AND due<=?
            ORDER BY day DESC,kind=? DESC,kind=? DESC,review_order,id LIMIT 1""", (now, *order)).fetchone()
    if not row:
        return False
    info = json.loads(row['assessment'])
    with connect(path,write=True) as db:
        if row['kind']=='github' and not row['tries'] and not info.get('project_slot'):
            _intake(db,row['day'],projects=True)
            info['project_slot'] = 1
        if not db.execute("""UPDATE daily_items SET due=?,tries=tries+1 WHERE id=? AND stage=? AND due<=?
                             AND turn=?""",(now+120,row['id'],row['stage'],now,row['turn'])).rowcount:
            return True
    collector.last_material = row['kind']
    item = dict(kind=row['kind'],title=row['original_title'],abstract=row['abstract'],
                **json.loads(row['meta']),code_urls=code_urls(info.get('code_urls', [])))
    stage, body, delay, tries = 'screen', '', 0, 0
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
                info.pop('html_status', None)
                if item.get('figures'):
                    info['figures'] = item['figures']
                info['official'] = list(dict.fromkeys(info.get('official',[])+item.get('official',[])))[:4]
                info['code_urls'] = code_urls(info['official'] + item['code_urls'])
            elif item['kind']=='github':
                info['files'] = item['files']
    except MissingHTML:
        stage, info['html_status'] = 'pdf', 'missing'
    except LocalWait as pause:
        # No request hit the origin. Drain other local deferrals on the same turn
        # so an already collected batch can reach comparison before the next window.
        collector.last_material = last
        stage, tries = row['stage'], row['tries']
        delay = int(time.time() + pause.args[0]) + 1
    except Backoff as pause:
        # A public quota is not a missing article. Defer once for the actual retry window.
        if item['kind'] == 'paper':
            info['html_status'] = 'limited'
        if row['tries']<1:
            stage, delay, tries = row['stage'],int(time.time()+min(3600,max(60,pause.args[0])))+1,1
        else:
            stage, info['reason'] = 'failed','原始来源持续限流，暂时不能核实。'
    except FAILURES as exc:
        paper = item['kind'] == 'paper'
        if paper:
            info['html_status'] = html_failure(exc)
        if paper and row['stage'] == 'read' and _retry_html(info) and paper_version(item.get('url')):
            stage = 'pdf'  # Existing unpaid, single-item lease. No new comparison or screening.
        elif row['tries']<1:
            stage, delay, tries = row['stage'], int(time.time())+60, 1
        else:
            stage = 'failed'
            info['reason'] = ('没拿到全文，HTML ' + HTML_ERRORS[info['html_status']] + '。'
                              if paper else '未取得完整来源或代码目录。')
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
    if row['stage']=='pdf':
        # An older mini only understands 'url'. It must not fetch PDF on a timeout.
        if _retry_html(notes):
            return dict(id=row['id'], kind=row['kind'], html_url=public['url'])
        return dict(id=row['id'],kind=row['kind'],url=public['url'])
    if row['stage']=='decide':
        return daily_digest.ballot(row,notes)
    item = dict(id=row['id'],kind=row['kind'],title=row['original_title'],abstract=row['abstract'],
                tags=json.loads(row['tags']),**{k:v for k,v in public.items() if k!='sources'})
    hints = notes.get('batch_hints',notes)
    for name in HINTS:
        if name in hints:
            item[name] = code_urls(hints[name]) if name == 'code_urls' else hints[name]
    if row['stage'] in ('review','edit'):
        item['text'] = row['body']
        if notes.get('pdf'):
            item['coverage'] = '仅依据 PDF 中可辨认的正文。已去掉疑似错位表格，不从表格猜测数字。'
        if row['stage']=='edit':
            item.update(review=notes['review'],grade=row['grade'],
                        evidence_notes=[notes['strength'],notes['doubt']])
            if row['kind']=='paper' and notes.get('figures'):
                item['figures'] = notes['figures']
    elif row['stage'] in COMPARISONS and row['kind']!='paper':
        item['text'] = row['body'][:1600]
    return item


def _intake(db, day, projects=False):
    # A writer can start after collection. Recheck untouched queues under the
    # same rules as fresh intake, without changing a paid batch or a retry.
    skip = []
    for row in db.execute("""SELECT id,source_key,assessment FROM daily_items i
            WHERE day=? AND stage IN ('screen','compare','source') AND tries=0 AND brief_state='queued'
            AND json_extract(assessment,'$.hold') IS NULL AND json_extract(assessment,'$.comparison_batch') IS NULL
            AND json_extract(assessment,'$.first_seen')<day""",(day,)):
        if not eligible(db,day,row['source_key'],json.loads(row['assessment'])):
            skip.append(row['id'])
    _reject(db,skip,'往期已收录，本期没有新的实质证据。')
    if projects or db.execute("""SELECT 1 FROM daily_items WHERE day=? AND kind='github' AND stage='compare'
            AND tries=0 AND json_extract(assessment,'$.project_slot') IS NULL LIMIT 1""",(day,)).fetchone():
        _projects(db,day)


def _priority(row):
    """Signals only break close calls between eligible candidates, never set the verdict."""
    info = json.loads(row['assessment'])
    score = info.get('screen', {}).get('score', 0)
    if row['kind'] == 'paper':
        score += 3 * bool(TOPICAL.intersection(json.loads(row['tags'])))
        score += min(3, info.get('hf_upvotes', 0).bit_length())
        score += 2 * bool(info.get('code_urls'))
        score += bool(info.get('signals'))
        score += bool(AFFILIATION.search(row['authors'] or ''))
    elif row['kind'] == 'github':
        score += min(3, max(0,int(info.get('growth', 0))).bit_length()//2)
        score += 3 * bool(info.get('signals'))
    else:
        score += 2 * (row['source'] in RELEASES or row['source'] in BLOGS)
    # Omissions had no score. Give them the promised standard judgement
    # inside the same cap, without fabricating a fast grade.
    return not info.get('screen_missing'), -score, row['id']


def _shortlist(db, day, now):
    """Spend each comparison place once, including interrupted and already rejected work."""
    for kind, limit in CANDIDATES.items():
        # Finish the current wave before ranking it. A cooling source or a
        # paid hold cannot block eligible material from this or other columns.
        if db.execute("""SELECT 1 FROM daily_items WHERE day=? AND kind=? AND stage IN ('screen','source')
                AND (brief_state='writing' OR due<=?) AND json_extract(assessment,'$.hold') IS NULL LIMIT 1""",
                (day,kind,now)).fetchone():
            continue
        fresh = db.execute("""SELECT id,kind,tags,assessment,json_extract(meta,'$.source') AS source,
            json_extract(meta,'$.authors') AS authors
            FROM daily_items WHERE day=? AND kind=? AND stage='compare' AND brief_state='queued' AND tries=0
            AND due<=? AND json_extract(assessment,'$.comparison_batch') IS NULL
            AND json_extract(assessment,'$.hold') IS NULL AND json_extract(assessment,'$.compare_slot') IS NULL""",
            (day,kind,now)).fetchall()
        if not fresh:
            continue
        early = False
        if kind == 'paper':
            issue = db.execute("SELECT * FROM daily_issues WHERE day=?", (day,)).fetchone()
            if (not issue['rehearsal'] and not issue['published_at'] and issue['final_window'] < 2
                    and day == datetime.fromtimestamp(now,daily.BEIJING).date().isoformat()):
                # Let the first recent batch start, but never spend the day's
                # shortlist on whichever arXiv category returned first.
                recent = all(json.loads(r['assessment']).get('recent') for r in fresh)
                if not recent:
                    # Unpolled categories do not yet have a row for today.
                    feeds = dict(db.execute("""SELECT name,json_extract(value,'$.state') FROM daily_sources
                        WHERE name LIKE 'feed/paper/%' AND json_extract(value,'$.day')=?""",(day,)))
                    if feeds and any(feeds.get('feed/paper/'+c,'new') in ('new','paging') for c in ARXIV):
                        continue
                early = recent and issue['paper_state'] in ('waiting','failed')
                if early:
                    limit = LIMITS['compare']
        used = db.execute("""SELECT count(*) FROM daily_items WHERE day=? AND kind=? AND
            (json_extract(assessment,'$.compare_slot') OR json_extract(assessment,'$.compare') IS NOT NULL
             OR (stage='compare' AND (tries>0 OR json_extract(assessment,'$.comparison_batch') IS NOT NULL)))""",
            (day,kind)).fetchone()[0]
        room = max(0,limit-used)
        fresh.sort(key=_priority)
        chosen = fresh[:room]
        # Spread the leaders across groups. Only their order inside the
        # standard comparison decides who gets a full-text review.
        groups = (len(chosen)+LIMITS['compare']-1)//LIMITS['compare']
        db.executemany("""UPDATE daily_items SET review_order=?,assessment=json_set(assessment,'$.compare_slot',1)
                          WHERE id=?""", ((rank % groups * LIMITS['compare'] + rank // groups, r['id'])
                                          for rank,r in enumerate(chosen)))
        if not early:
            rest = fresh[room:]
            missing = {r['id'] for r in rest if json.loads(r['assessment']).get('screen_missing')}
            _reject(db,missing,'未能判断')
            _reject(db,(r['id'] for r in rest if r['id'] not in missing),'本期比较候选已满。')


def _places(db, day, now):
    issue = db.execute('SELECT * FROM daily_issues WHERE day=?',(day,)).fetchone()
    used = Counter(dict(db.execute("""SELECT kind,count(*) FROM daily_items WHERE day=? AND (
        json_extract(assessment,'$.review_slot') OR stage IN ('decide','edit','selected')
        OR (stage IN ('failed','rejected') AND json_extract(assessment,'$.review') IS NOT NULL)
        OR (stage='review' AND (tries>0 OR brief_state='writing' OR json_extract(assessment,'$.hold') IS NOT NULL)))
        GROUP BY kind""",(day,))))
    left = SLOTS['total']-sum(used.values())
    if left<=0:
        _reject(db,[r[0] for r in db.execute("""SELECT id FROM daily_items WHERE day=? AND stage IN ('review','read','pdf')
            AND brief_state='queued' AND tries=0 AND json_extract(assessment,'$.hold') IS NULL
            AND json_extract(assessment,'$.review_slot') IS NULL""",(day,))])
        return
    early = (issue['paper_state'] in ('waiting','failed') and issue['final_window']<2
             and not issue['rehearsal'] and not issue['published_at']
             and day==datetime.fromtimestamp(now,daily.BEIJING).date().isoformat())
    waiting = Counter(dict(db.execute("""SELECT kind,count(*) FROM daily_items WHERE day=?
        AND stage IN ('source','screen','compare','review') AND tries=0 AND json_extract(assessment,'$.hold') IS NULL
        AND json_extract(assessment,'$.review_slot') IS NULL AND (due<=? OR ?<2)
        GROUP BY kind""",(day,now,issue['final_window']))))
    reserved = {k:max(0,SLOTS[k]-used[k]) for k in ('github','news')}
    if issue['final_window']:
        reserved = {k:min(v,waiting[k]) for k,v in reserved.items()}
    # A late listing can still use its places. Release unused shares after intake.
    for kind in ('news','github','paper'):
        if left<=sum(reserved.values())-reserved.get(kind,0):
            condition = '1'
        elif kind=='paper' and early and used[kind]>=SLOTS['early']:
            condition = "json_extract(assessment,'$.recent')"
        else:
            continue
        db.execute("""UPDATE daily_items SET due=? WHERE day=? AND kind=? AND stage='review'
            AND brief_state='queued' AND tries=0 AND due<=? AND json_extract(assessment,'$.hold') IS NULL
            AND json_extract(assessment,'$.review_slot') IS NULL AND """+condition,(now+45,day,kind,now))


def lease(db, now, ttl):
    for day, in db.execute("""SELECT DISTINCT day FROM daily_items WHERE stage IN ('review','compare','screen')
            AND brief_state='queued' AND due<=? AND tries=0 AND json_extract(assessment,'$.hold') IS NULL""",
            (now,)).fetchall():
        _intake(db,day)
        _shortlist(db,day,now)
        _places(db,day,now)
    # Final comparison spans all kinds. Keep one lease per edition and leave time for the editors.
    # Serialize edits per edition so a pending charge cannot crowd out the next story.
    # After a first verdict (including a rejection), avoid buying two votes per
    # follow-up paper when same-grade reviews can run now. Never delay a retry.
    # Clear a ready group before its outstanding draft allowance fills the issue.
    first = db.execute(f"""WITH ballots AS (
        SELECT day FROM daily_items WHERE stage='decide' AND brief_state='queued' AND due<=?
        AND json_extract(assessment,'$.hold') IS NULL GROUP BY day HAVING count(*)>=?
    ), admitted AS (
        SELECT day,kind,count(*) used FROM daily_items WHERE json_extract(assessment,'$.review_slot')
        GROUP BY day,kind
    )
        SELECT i.day,i.stage,i.kind,json_extract(i.assessment,'$.hold'),
               json_extract(i.assessment,'$.vote_retry') AS vote_retry,
               json_extract(i.assessment,'$.comparison_batch') AS comparison_batch
        FROM daily_items i JOIN daily_issues d ON d.day=i.day
        WHERE {PENDING} AND i.due<=? AND i.brief_state='queued'
        AND json_extract(i.assessment,'$.missing_decision') IS NULL
        AND NOT (i.stage='decide' AND i.kind='paper' AND d.final_window=2 AND i.tries=0
            AND comparison_batch IS NULL AND vote_retry IS NULL AND json_extract(i.assessment,'$.hold') IS NULL
            AND EXISTS(SELECT 1 FROM daily_items x WHERE x.day=i.day AND x.grade<>'')
            AND EXISTS(SELECT 1 FROM daily_items x WHERE x.day=i.day AND x.stage='review' AND x.kind=i.kind
                AND x.brief_state='queued' AND x.due<=? AND json_extract(x.assessment,'$.hold') IS NULL
                AND json_extract(x.assessment,'$.missing_decision') IS NULL
                AND json_extract(x.assessment,'$.compare.grade')=json_extract(i.assessment,'$.compare.grade'))
            AND i.day NOT IN ballots)
        AND (i.stage<>'review' OR i.tries>0 OR json_extract(i.assessment,'$.hold') IS NOT NULL
             OR (i.day NOT IN ballots AND NOT EXISTS(
                SELECT 1 FROM daily_items x WHERE x.day=i.day AND x.stage IN ('decide','edit')
                AND x.brief_state='writing' AND json_extract(x.assessment,'$.hold') IS NULL)))
        AND (i.stage<>'edit' OR NOT EXISTS(
            SELECT 1 FROM daily_items x WHERE x.day=i.day AND x.stage='edit'
              AND x.brief_state='writing' AND x.due>? AND json_extract(x.assessment,'$.hold') IS NULL))
        AND (stage<>'compare' OR comparison_batch IS NOT NULL OR i.tries>0
             OR json_extract(i.assessment,'$.compare_slot'))
        AND (stage<>'screen' OR i.kind='paper' OR comparison_batch IS NOT NULL OR NOT EXISTS(
            SELECT 1 FROM daily_items x WHERE x.day=i.day AND x.kind=i.kind AND x.stage='source' AND x.due<=?))
        AND (stage<>'decide' OR (d.final_window>0 AND NOT EXISTS(
            SELECT 1 FROM daily_items x WHERE x.day=i.day AND x.stage='decide' AND x.brief_state='writing'
              AND json_extract(x.assessment,'$.hold') IS NULL)
            AND (d.final_window=2 OR i.day IN ballots OR NOT EXISTS(SELECT 1 FROM daily_items x WHERE x.day=i.day
             AND x.stage IN ('screen','compare','review','pdf','read','source')
             AND json_extract(x.assessment,'$.hold') IS NULL))))
        ORDER BY i.day DESC,vote_retry IS NOT NULL DESC,stage='edit' DESC,stage='decide' DESC,stage='compare' DESC,
                 stage='screen' DESC,CASE WHEN i.stage='review' THEN coalesce(
                    (SELECT used FROM admitted a WHERE a.day=i.day AND a.kind=i.kind),0) END,
                 review_order,i.id LIMIT 1""",(now,SLOTS['settle'],now,now,now,now)).fetchone()
    if not first:
        return None
    day, phase, kind, hold, vote_retry, comparison_batch = first
    columns = 'id,kind,original_title,meta,turn,assessment,stage' if phase=='decide' else '*'
    rows = db.execute(f"""SELECT {columns} FROM daily_items WHERE day=? AND stage=? AND (kind=? OR stage='decide')
                  AND brief_state='queued' AND due<=? AND json_extract(assessment,'$.hold') IS ?
                  AND json_extract(assessment,'$.vote_retry') IS ?
                  AND json_extract(assessment,'$.comparison_batch') IS ?
                  AND (stage<>'compare' OR json_extract(assessment,'$.compare_slot') OR tries>0
                       OR json_extract(assessment,'$.comparison_batch') IS NOT NULL)
                  AND json_extract(assessment,'$.missing_decision') IS NULL
                  ORDER BY review_order,id LIMIT ?""",(day,phase,kind,now,hold,vote_retry,comparison_batch,LIMITS[phase]))
    batch, size, turn = [], 0, 1
    for row in rows:
        item = inputs(row)
        # Bound the API context even when authors or files have very long multilingual names.
        size += len(daily.encode(item).encode())
        if batch and size>195000:
            break
        batch.append(item)
        turn = max(turn,row['turn']+1)
    if phase == 'review':
        db.execute("UPDATE daily_items SET assessment=json_set(assessment,'$.review_slot',1) WHERE id=?",
                   (batch[0]['id'],))
        _places(db,day,now)
    if phase == 'decide':
        ttl = FINAL_LEASE
    if comparison_batch is None and (phase in COMPARISONS or phase == 'decide'):
        # Freeze the whole lease before splitting final ballots. A late arrival
        # could otherwise reshuffle paid groups and change their cache keys on retry.
        group_id = batch[0]['id']
        db.executemany("UPDATE daily_items SET assessment=json_set(assessment,'$.comparison_batch',?) WHERE id=?",
                       [(group_id, item['id']) for item in batch])
    db.executemany("""UPDATE daily_items SET turn=?,brief_state='writing',due=?,tries=tries+1,
                   assessment=json_remove(assessment,'$.hold') WHERE id=?""",
                   [(turn,now+ttl,item['id']) for item in batch])
    job = dict(phase=phase, day=day, turn=turn, items=batch)
    if phase in PAID:
        # Include unabridged source material in the cache key even for short ballots.
        # Stream after sorting so we never load 120 full articles into memory.
        ids = [item['id'] for item in batch]
        # Keep each balanced voting group independently recoverable if another needs a human.
        count = (len(ids) + 39) // 40 if phase == 'decide' else 1
        digests = [hashlib.blake2b(digest_size=24) for _ in range(count)]
        by_id = {n: digests[i % count] for i, n in enumerate(ids)}
        for source in db.execute(f"""SELECT id,source_key,abstract,body FROM daily_items
                                     WHERE id IN ({','.join('?'*len(ids))}) ORDER BY id""", ids):
            by_id[source['id']].update(daily.encode(tuple(source)).encode())
        job['source_digest'] = [d.hexdigest() for d in digests] if count > 1 else digests[0].hexdigest()
    return job


def _material(row, value, info, changes):
    if row['kind'] != 'paper':
        raise ValueError()
    if _retry_html(info):
        status = value['html_status']
        info['mini_html'] = status
        if status == 'missing':
            # Same unpaid phase, fresh turn, now eligible for the ordinary PDF path.
            return
        if status in HTML_ERRORS:
            info['reason'] = '没拿到全文，HTML 补取时' + HTML_ERRORS[status] + '。'
            changes.update(stage='failed', brief_state='failed')
            return
        body = daily.material_text('paper', value['text'])
        if status != 'ok' or len(body) < 1500 or len(body.encode()) > MINI_TEXT_LIMIT:
            raise ValueError()
        figures = daily_figures.verified(json.loads(row['meta'])['url'],value.get('figures'))[:6]
        if figures:
            info['figures'] = figures
    else:
        if 'html_status' in value:
            raise ValueError()
        body = pdf_prose(value['text'])
        if not body:
            info['reason'] = '没拿到全文，PDF 过短、乱码或无法提取。'
            changes.update(stage='failed', brief_state='failed')
            return
        info['pdf'] = True
    info['official'] = list(dict.fromkeys(info.get('official',[])+author_code(body)))[:4]
    info['code_urls'] = code_urls(info['official'] + info.get('code_urls', []))
    changes.update(stage='review', material='full', body=body)


def checked(row, phase, value, position):
    info = json.loads(row['assessment'])
    info.pop('comparison_batch',None)
    info.pop('batch_hints',None)
    changes = dict(tries=0,due=0,brief_state='queued')
    if phase=='pdf':
        _material(row, value, info, changes)
    elif phase=='review' and value==dict(id=row['id'],outside=True):
        info['reason'] = CUT
        changes.update(stage='rejected',brief_state='rejected',body='')
    elif phase=='review':
        info.update(daily_digest.examine(inputs(row),value['manuscript']))
        if info['defect']!='无':
            info['reason'] = info['doubt']['reason']
            changes.update(stage='rejected',brief_state='rejected',body='')
        else:
            changes.update(stage='decide')
    elif phase=='edit':
        raw = dict(value['manuscript'],review=info['review'])
        result = daily_digest.assess(inputs(row),raw,daily_digest.POLICY,verdict=row['grade'],named=True)
        changes.update(stage='selected',brief_state='ready',title_zh=result['title_zh'],tags=daily.encode(result['tags']),
                       score=None,summary=result['summary'],brief_json=daily.encode(result['brief']),
                       library_state='pending' if row['kind']!='news' else '')
    else:
        grade = value.get('grade')
        if grade not in daily_digest.LEVELS:
            raise ValueError('请按约定的四档给出判断。')
        if phase=='decide':
            info.pop('vote_retry', None)
            defect = value['defect']
            if defect not in daily_digest.DEFECTS:
                raise ValueError('终审未标注硬伤。')
            if defect!='无':
                grade = '不上'
            info.update(defect=defect,reason=_text(value.get('reason'),160,chinese=True))
            changes['grade'] = grade
        info[phase] = dict(grade=grade,reason=_text(value.get('reason'),160,chinese=True))
        if phase=='screen':
            score = value['score']
            if type(score) is not int or not 0 <= score <= 100:
                raise ValueError('初筛分数须为 0 到 100 的整数。')
            info[phase]['score'] = score
        if phase=='compare' and position>SLOTS['per_group']:
            info['reason'] = CUT
            changes.update(stage='rejected',brief_state='rejected',body='')
        elif grade in daily_digest.LEVELS[:2]:
            info['reason'] = info[phase]['reason']
            changes.update(stage='rejected',brief_state='rejected',body='')
        else:
            next_stage = {'screen':'compare','compare':'read' if row['kind']=='paper' else 'review','decide':'edit'}
            order = position if phase=='compare' or grade=='必看' else 1000000+position
            changes.update(stage=next_stage[phase],review_order=order)
    changes['assessment'] = daily.encode(info)
    return changes


def group(db, records, phase, turn, release, now):
    """Validate the entire lease before advancing or releasing any of its rows."""
    from .service import InvalidAction
    ids = [v if release else v.get('id') if isinstance(v,dict) else None for v in records]
    if any(type(n) is not int or not 0<n<2**63 for n in ids):
        raise InvalidAction('审稿条目编号不对。')
    # Unlike final votes, simultaneous comparisons may share a day and turn.
    scope = 'day' if phase == 'decide' else "json_extract(assessment,'$.comparison_batch')"
    active = [r[0] for r in db.execute(f"""SELECT id FROM daily_items WHERE stage=? AND turn=?
        AND brief_state='writing' AND due>? AND json_extract(assessment,'$.hold') IS NULL
        AND {scope}=(SELECT {scope} FROM daily_items WHERE id=?)""",(phase,turn,now,ids[0]))]
    if not active:
        return False
    if sorted(ids)!=sorted(active):
        raise InvalidAction('请一次交回本批待比较的全部条目。')
    return True


def _repositories(db, day, repos):
    """Only register candidates here. A published issue never reopens for a late repository."""
    issue = db.execute('SELECT state,published_at,rehearsal FROM daily_issues WHERE day=?', (day,)).fetchone()
    if not issue['published_at'] and issue['state'] != 'published':
        daily.ingest(None, day, repos, connection=db)
        return
    if issue['rehearsal']:
        return  # A single-day rehearsal cannot create a production edition.
    last = db.execute("""SELECT max(day) FROM daily_issues WHERE day>=?
                         AND (published_at IS NOT NULL OR state='published')""", (day,)).fetchone()[0]
    following = date.fromisoformat(last) + timedelta(days=1)
    ids = daily.ingest(None, following.isoformat(), repos, connection=db)
    midnight = int(datetime.combine(following, datetime.min.time(), daily.BEIJING).timestamp())
    db.executemany('UPDATE daily_items SET due=? WHERE id=?', [(midnight, n) for n in ids])


def park(db, where, args, cohort, now):
    # The original input and turn stay isolated from newly arriving candidates.
    db.execute("""UPDATE daily_items SET due=?,turn=turn+1,tries=max(0,tries-1),
                  assessment=json_set(assessment,'$.hold',?) WHERE """ + where,
               [now + FINAL_LEASE, cohort, *args])


def finish(db, data, records, release, now, retry, update):
    from .service import InvalidAction
    phase = data['phase']
    whole = phase == 'decide' or (not release and phase in COMPARISONS
                                  and any(isinstance(v,dict) and ('budget' in v or 'paid_hold' in v) for v in records))
    if whole and not group(db,records,phase,data['turn'],release,now):
        return dict(accepted=[])
    accepted, seen, days = [], set(), set()
    for pos,v in enumerate(records,1):
        n = v if release else v.get('id') if isinstance(v,dict) else None
        if type(n) is not int or not 0<n<2**63 or n in seen:
            raise InvalidAction('审稿条目编号不对。')
        seen.add(n)
        row = db.execute("""SELECT * FROM daily_items WHERE id=? AND stage=? AND brief_state='writing'
                     AND turn=? AND due>? AND json_extract(assessment,'$.hold') IS NULL""",
                             (n,data['phase'],data['turn'],now)).fetchone()
        if not row:
            continue
        if not release and whole and 'budget' in v:
            # A budget shortfall is neither a decision nor a paid hold.
            if v['budget'] not in ('issue','key') or any(k in v for k in ('grade','hold','retry','missing_decision','paid_hold')):
                raise InvalidAction('请核对审稿分组的预算状态。')
            retry(db, row, 'brief', now, budget=v['budget'])
            days.add(row['day'])
            continue
        if not release and phase in COMPARISONS and v.get('paid_hold') is True:
            # The accounting record exists but the reply cannot be verified.
            # Keep its original batch out of automatic retries.
            info = dict(json.loads(row['assessment']),hold=n,missing_decision=True,paid_hold=True,
                        reason='已计费的补判回包缺失，请核对。')
            update(db,n,dict(brief_state='queued',turn=row['turn']+1,due=0,assessment=daily.encode(info)))
            continue
        if not release and phase in COMPARISONS and v.get('missing_decision') is True:
            info = json.loads(row['assessment'])
            info.pop('comparison_batch',None)
            info.pop('batch_hints',None)
            if phase=='screen':
                info['screen_missing'] = True
                update(db,n,dict(stage='compare',brief_state='queued',tries=0,due=0,assessment=daily.encode(info)))
            else:
                info['reason'] = '未能判断'
                update(db,n,dict(stage='rejected',brief_state='rejected',body='',tries=0,due=0,assessment=daily.encode(info)))
            days.add(row['day'])
            continue
        if not release and data['phase'] == 'decide' and ('hold' in v or 'retry' in v):
            # group() checked the whole lease. Preserve group membership for checkpoint replay.
            action = 'hold' if 'hold' in v else 'retry'
            cohort = v[action]
            if (type(cohort) is not int or ('hold' in v and 'retry' in v)
                    or not any(r['id'] == cohort and r.get(action) == cohort for r in records)):
                raise InvalidAction('请核对待处理的终审分组。')
            if action == 'hold':
                park(db, 'id=?', [n], cohort, now)
            else:
                retry(db, row, 'brief', now, transient=True, vote_retry=cohort)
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
            if changes.get('stage')=='selected' and row['kind']=='paper':
                # Registration only. README, source tree, comparative review and the final vote still apply.
                repos = [dict(kind='github',url=url,source='GitHub',title=url.split('github.com/')[-1],
                              abstract='入选论文公开的代码，仍需独立核实。',signals='入选论文公开代码',
                              tags=json.loads(changes['tags'])) for url in json.loads(changes['assessment']).get('official',[])]
                if repos:
                    _repositories(db, row['day'], repos)
        accepted.append(n)
        days.add(row['day'])
    for day in days:
        select(db,day)
    return dict(accepted=accepted)


IN_PROGRESS = '部分简读还在审稿。'


def stats(db, day):
    # Only a positive final vote turns a candidate into a promised brief.
    return db.execute("""SELECT count(*) n,sum(stage='selected') accepted, sum(stage='edit') editing,
        sum(brief_state IN ('queued','writing') AND json_extract(assessment,'$.hold') IS NULL) pending,
        sum(stage='edit' AND brief_state IN ('queued','writing')
            AND json_extract(assessment,'$.hold') IS NOT NULL) held,
        sum(brief_state='failed' AND grade IN ('必看','值得看')) failed,
        sum(brief_state='failed' AND grade IN ('必看','值得看') AND budget IN ('issue','key')) stopped,
        sum(kind='paper' AND NOT coalesce(json_extract(assessment,'$.recent'),0)) new_papers,
        sum(kind='paper') papers
        FROM daily_items WHERE day=?""", (day,)).fetchone()


def finished(counts):
    return not (counts['pending'] or counts['failed'] or counts['held'])


def settle_candidates(db, day):
    # No active leases here. Old omitted IDs can be retired, while an actual
    # billing hold and its frozen input must remain available for reconciliation.
    db.execute("""UPDATE daily_items SET stage='rejected',brief_state='rejected',budget='',due=0,
        body=CASE WHEN json_extract(assessment,'$.hold') IS NOT NULL THEN body ELSE '' END,
        assessment=CASE WHEN json_extract(assessment,'$.missing_decision')
                             AND json_extract(assessment,'$.paid_hold') IS NULL THEN
            json_set(json_remove(assessment,'$.hold','$.missing_decision','$.comparison_batch','$.batch_hints'),
                     '$.reason','未能判断')
            WHEN json_extract(assessment,'$.hold') IS NOT NULL THEN json_set(assessment,'$.held_stage',stage)
            ELSE assessment END
        WHERE day=? AND stage NOT IN ('legacy','selected','edit','rejected')
            AND NOT (stage='failed' AND grade IN ('必看','值得看'))""", (day,))


def select(db, day):
    db.execute("UPDATE daily_items SET featured=0 WHERE day=? AND featured=1",(day,))
    db.execute("""UPDATE daily_items SET featured=1 WHERE id IN (
             SELECT id FROM daily_items WHERE day=? AND stage='selected'
             ORDER BY score DESC,review_order,id LIMIT 5)""",(day,))
    # The last writer can finish an already visible edition before the next
    # collector tick. Keep the source notice and the original push receipt.
    issue = db.execute("""SELECT notice FROM daily_issues WHERE day=? AND state='partial'
                       AND sources_ready AND published_at IS NOT NULL""", (day,)).fetchone()
    if issue and finished(stats(db, day)):
        settle_candidates(db, day)
        db.execute("UPDATE daily_issues SET selected=1,state='published',notice=? WHERE day=?",
                   (issue['notice'].removesuffix(IN_PROGRESS), day))
