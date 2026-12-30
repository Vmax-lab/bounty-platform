"""实验室早报。条目独立于项目资料，页面只读短评、来源和成稿。"""
from contextlib import nullcontext
from datetime import date, datetime, timedelta, timezone
import json
import math
import re
from urllib.parse import urlsplit

from . import daily_links
from .daily_links import public_url
from .db import connect

BEIJING = timezone(timedelta(hours=8))
KINDS = ('paper', 'github', 'news')
PAGE = 30
CARD = '''SELECT i.id,i.day,i.kind,i.source_key,i.original_title,i.title_zh,i.summary,i.tags,i.score,i.grade,i.meta,
    i.featured,i.brief_state,i.detail_state,i.budget,s.user_id IS NOT NULL saved'''
SAVED = ' FROM daily_items i LEFT JOIN daily_saves s ON s.item_id=i.id AND s.user_id=:me '
RANK = 'i.score IS NULL,i.score DESC,i.review_order,i.id'
VISIBLE = "i.stage IN ('legacy','selected')"


def today():
    return datetime.now(BEIJING).date().isoformat()


def valid_day(day):
    try:
        return date.fromisoformat(day).isoformat() == day
    except (ValueError, TypeError):
        return False


def encode(value):
    return json.dumps(value, ensure_ascii=False, separators=(',', ':'))


def plain(value, limit):
    if not isinstance(value, str):
        return ''
    return ' '.join(value.encode('utf-8', 'ignore').decode().replace('\0', '').split())[:limit]


def sources(item):
    result = []
    for info in [dict(name=item.get('source'), url=item.get('url')), *(item.get('sources') or [])]:
        if not isinstance(info, dict):
            continue
        url = public_url(info.get('url'))
        if url and not any(old['url'] == url for old in result):
            result.append(dict(name=plain(info.get('name'), 50) or urlsplit(url).hostname, url=url))
            if len(result) == 6:
                break
    return result


def _key(kind, link):
    u = urlsplit(link)
    if kind in ('paper', 'news'):
        match = re.fullmatch(r'/abs/(\d{4}\.\d{4,5})(?:v\d+)?', u.path)
        if match and u.hostname in ('arxiv.org', 'www.arxiv.org'):
            return match[1]
    if kind == 'github' and u.hostname == 'github.com':
        return u.path.strip('/').lower()
    return link.rstrip('/')


def _meta(item, links):
    meta = dict(url=links[0]['url'], source=links[0]['name'], sources=links,
                authors=[plain(a, 80) for a in (item.get('authors') or [])[:20] if isinstance(a, str)],
                published_at=plain(item.get('published_at'), 40) or None,
                stars=None, stars_per_day=None, growth_basis='', license='')
    if item['kind'] == 'github':
        stars, rate = item.get('stars'), item.get('stars_per_day')
        if type(stars) is int and stars >= 0:
            meta['stars'] = stars
        if type(rate) in (float, int) and math.isfinite(rate) and item.get('growth_basis') in ('observed', 'since_creation'):
            meta.update(stars_per_day=round(rate, 2), growth_basis=item['growth_basis'])
        meta['license'] = plain(item.get('license'), 100)
    return meta


def _story(title):
    title = re.sub(r'^(?:show hn|ask hn):\s*', '', title.casefold())
    return re.sub(r'[^\w.]+|\.(?!\d)', ' ', title).strip()


def material_text(kind, text):
    if kind != 'paper':
        return plain(text, 32000)
    if not isinstance(text,str):
        return ''
    from .daily_text import excerpt
    return excerpt(text.replace('\0','').encode('utf-8','ignore').decode().strip(), 260000)


def ingest(path, day, items, *, legacy=False, connection=None):
    """Import one bounded source batch. Refresh links without erasing a draft or a member's save."""
    if not valid_day(day):
        from .service import InvalidAction
        raise InvalidAction('早报日期不对。')
    from . import daily_review
    ids, changed = [], False
    # An elected paper can submit its own repository to the same queue in the same transaction.
    with (nullcontext(connection) if connection is not None else connect(path, write=True)) as db:
        db.execute('INSERT OR IGNORE INTO daily_issues(day) VALUES(?)', (day,))
        if db.execute("SELECT 1 FROM daily_issues WHERE day=? AND state='published'", (day,)).fetchone():
            return []
        if not legacy:
            db.execute("UPDATE daily_issues SET curated=1 WHERE day=? AND curated=0", (day,))
        by_title = {_story(row['original_title']): row['source_key'] for row in db.execute(
            "SELECT original_title,source_key FROM daily_items WHERE day=? AND kind='news'", (day,))}
        for item in items:
            kind, title = item.get('kind'), plain(item.get('title'), 300)
            links = sources(item)
            if not title or not links or kind not in KINDS:
                continue
            key = _key(kind, links[0]['url'])
            if kind == 'news' and _story(title):
                key = by_title.setdefault(_story(title), key)
            # A mirror can announce a paper before arXiv. Keep its item, saves and topic,
            # but invalidate any news-format lease when the real paper arrives.
            related = ('news' if kind == 'paper' else 'paper') if re.fullmatch(r'\d{4}\.\d{4,5}', key) else kind
            old = db.execute("""SELECT id,kind,meta,stage,assessment,brief_state,tries FROM daily_items
                                WHERE day=? AND kind IN (?,?) AND source_key=?""",
                             (day, kind, related, key)).fetchone()
            info = {} if legacy else daily_review.signals(item,day)
            if old:
                meta = json.loads(old['meta'])
                if kind == 'paper' and old['kind'] == 'news':
                    links = sources(dict(item, sources=links + meta['sources']))
                else:
                    meta['sources'] = sources(dict(meta, sources=meta['sources'] + links))
                    prior = json.loads(old['assessment'])
                    if not legacy:
                        # Snapshot only the hints the current lease saw. checked()
                        # drops this snapshot when the next stage can use new evidence.
                        if 'batch_hints' not in prior and daily_review.claimed(old,prior):
                            prior['batch_hints'] = {k:prior[k] for k in daily_review.HINTS if k in prior}
                        prior['official'] = list(dict.fromkeys(prior.get('official',[])+info['official']))[:4]
                        prior['hf_upvotes'] = max(prior.get('hf_upvotes',0),info['hf_upvotes'])
                        prior['code_urls'] = daily_links.code_urls(prior.get('code_urls', []) + info['code_urls'])
                        if info['comment']:
                            prior['comment'] = info['comment']
                        if info['signals']:
                            prior['signals'] = info['signals']
                        if old['kind']=='paper' and item.get('source')=='arXiv' and not item.get('recent'):
                            prior['recent'] = False
                    db.execute('UPDATE daily_items SET meta=?,assessment=? WHERE id=?',
                               (encode(meta), encode(prior), old['id']))
                    continue
            # arXiv cross-lists and recurring news feeds may show the same link over several days.
            if not legacy and not daily_review.eligible(db,day,key,info):
                continue
            if legacy and kind != 'github' and db.execute('SELECT 1 FROM daily_items WHERE kind IN (?,?) AND source_key=? LIMIT 1',
                                               (kind, related if kind == 'news' else kind, key)).fetchone():
                continue
            tags = list(dict.fromkeys(plain(t, 16) for t in (item.get('tags') or []) if plain(t, 16)))
            text = material_text(kind,item.get('text'))
            fields = (title, encode(_meta(item, links)), plain(item.get('abstract'), 4000),
                      encode(tags[:4]), 'full' if text else 'pending', text)
            if old:
                db.execute("""UPDATE daily_items SET kind='paper',original_title=?,meta=?,abstract=?,tags=?,
                    material=?,body=?,title_zh='',summary='',abstract_zh='',score=NULL,featured=0,detail=NULL,brief_state='queued',
                    detail_state=CASE WHEN requested_by IS NOT NULL THEN 'queued' ELSE 'idle' END,turn=turn+1,
                    due=0,tries=0,budget='' WHERE id=?""", (*fields, old['id']))
            else:
                row = db.execute('''INSERT INTO daily_items(day,kind,source_key,original_title,meta,abstract,tags,material,body)
                    VALUES(?,?,?,?,?,?,?,?,?)''', (day, kind, key, *fields))
                ids.append(row.lastrowid)
            if not legacy:
                stage = 'screen' if kind=='paper' else 'source'
                db.execute("UPDATE daily_items SET stage=?,assessment=? WHERE id=?",
                           (stage,encode(info),old['id'] if old else row.lastrowid))
            changed = True
        if changed:
            db.execute("""UPDATE daily_issues SET state=CASE WHEN published_at IS NULL THEN 'writing' ELSE 'partial' END,
                          selected=0,rank_state='idle',rank_tries=0,rank_due=0 WHERE day=?""", (day,))
    return ids


def _summary(db, day=None):
    # This is also the home-page lookup. One consistent SELECT, no source material or personal saves.
    target = "published_at IS NOT NULL AND rehearsal=0 ORDER BY day DESC LIMIT 1" if day is None else "day=?"
    return db.execute(f"""WITH edition AS (
            SELECT day,state,paper_state,notice,published_at,rank_state,rehearsal FROM daily_issues WHERE {target}
        ), lead AS (
            SELECT coalesce(nullif(title_zh,''),original_title) AS title,tags,kind FROM daily_items
            WHERE day=(SELECT day FROM edition) AND featured=1 AND brief_state='ready' AND stage IN ('legacy','selected')
            ORDER BY score DESC,review_order,id LIMIT 1
        ) SELECT e.*,l.title,l.tags,l.kind,max(i.budget IN ('issue','key') AND i.brief_state='failed') paused,count(i.id) AS total,count(CASE WHEN i.brief_state='ready' THEN 1 END) completed,
            count(CASE WHEN i.kind='paper' THEN 1 END) paper,count(CASE WHEN i.kind='github' THEN 1 END) github,
            count(CASE WHEN i.kind='news' THEN 1 END) news
            FROM edition e LEFT JOIN lead l ON 1 LEFT JOIN daily_items i ON i.day=e.day AND {VISIBLE} GROUP BY e.day""",
                      () if day is None else (day,)).fetchone()


def teaser(db):
    row = _summary(db)
    if row:
        return dict(day=row['day'], state=row['state'], counts={k: row[k] for k in KINDS},
                    title=daily_links.clean_text(row['title'] or ''), tags=json.loads(row['tags'] or '[]'), kind=row['kind'] or '')


def unfinished_notice(db, day):
    held = db.execute("""SELECT count(*) FROM daily_items WHERE day=? AND stage='edit' AND brief_state IN ('queued','writing')
                         AND json_extract(assessment,'$.hold') IS NOT NULL""", (day,)).fetchone()[0]
    return f'{held} 篇还没定稿' if held else ''


def issue(db, day):
    row = _summary(db, day)
    if not row:
        if day == today():
            return dict(day=day, state='waiting', paper_state='waiting', notice='', published_at=None,
                        counts=dict.fromkeys(KINDS, 0), total=0, completed=0, lead='')
        return None
    note = row['notice']
    unfinished = unfinished_notice(db, row['day'])
    if unfinished:
        note += unfinished + '。'
    if row['rehearsal']:
        note = '演练刊，不会推送。' + note
    if row['rank_state'] in ('failed','budget'):
        note += '复评未完成，当前按短评分排序。'
    if row['paused'] or row['rank_state'] == 'budget':
        note += '写作预算不足，部分内容已暂停。'
    return dict({k: row[k] for k in ('day','state','paper_state','published_at','total','completed')},
                counts={k: row[k] for k in KINDS}, lead=daily_links.clean_text(row['title'] or ''), notice=note)


def _card(row):
    card = dict(row)
    card.update(daily_links.original(json.loads(card.pop('meta')), card['kind'], card.pop('source_key')))
    budget = card.pop('budget')
    card['notice'] = '写作预算不足，暂时停在这里。' if budget in ('issue','key') else ''
    card.update(title=card.pop('title_zh') or card['original_title'], tags=json.loads(row['tags']),
                saved=bool(row['saved']), featured=bool(row['featured']))
    if 'detail' in card:
        card['detail'] = json.loads(row['detail']) if row['detail'] else None
        brief = card.pop('brief_json')
        card['brief'] = daily_links.brief(json.loads(brief), card['kind'], card['url']) if brief else None
        topic = card.pop('topic_id')
        card['talk_url'] = f'/talk/{topic}' if topic else None
    return daily_links.visible(card)


def picks(entries, limit=5):
    selected = [entry for entry in entries if entry['featured']]
    return selected[:limit]


def edition(db, me, day):
    current = issue(db, day)
    if not current:
        return None
    entries = [_card(row) for row in db.execute(CARD + SAVED + f'WHERE i.day=:day AND {VISIBLE} ORDER BY {RANK}', dict(me=me, day=day))]
    weekly = []
    when = date.fromisoformat(day)
    if when.weekday() == 6:
        weekly = [_card(row) for row in db.execute(CARD + SAVED + f"""WHERE i.kind='paper' AND i.day>=:start
                  AND i.day<:day AND {VISIBLE} AND i.brief_state='ready' ORDER BY {RANK} LIMIT 10""",
                  dict(me=me, day=day, start=(when - timedelta(days=6)).isoformat()))]
    previous = db.execute('SELECT max(day) FROM daily_issues WHERE day<?', (day,)).fetchone()[0]
    following = db.execute('SELECT min(day) FROM daily_issues WHERE day>?', (day,)).fetchone()[0]
    return dict(issue=current, entries=entries, picks=picks(entries), weekly=weekly, previous=previous, following=following)


DEMAND_STOP = '今天的精读额度用完了，明天再来'


def entry(db, me, item_id):
    row = db.execute(CARD + ',i.detail,i.material,i.topic_id,i.brief_json,i.requested_day' +
                     SAVED + 'WHERE i.id=:item AND ' + VISIBLE, dict(me=me, item=item_id)).fetchone()
    if not row:
        return None
    card = _card(row)
    day = today()
    requested = card.pop('requested_day')
    card['can_generate'] = False
    if card['detail_state'] not in ('idle','failed'):
        return card
    # The POST re-reads these predicates under BEGIN IMMEDIATE. No requester ID leaves this database.
    if db.execute("SELECT 1 FROM daily_sources WHERE name='demand_stop' AND value=?", (day,)).fetchone():
        card['notice'] = DEMAND_STOP
    elif requested == day and row['budget'] in ('paper','demand','key'):
        card['notice'] = DEMAND_STOP if row['budget']=='demand' else '这篇暂时没有足够的写作额度，明天再试。'
    elif db.execute("""SELECT 1 FROM daily_items WHERE requested_by=?
                       AND detail_state IN ('queued','fetching','writing') LIMIT 1 OFFSET 1""",(me,)).fetchone():
        card['notice'] = '你已有 2 篇精读在排队或撰写，等其中一篇完成后再试。'
    else:
        card['can_generate'] = True
        if card['brief_state']=='ready':
            card['notice'] = ''
    return card


def archive(db, me, q='', kind='', tag='', saved=False, page=1):
    params = dict(q=q, kind=kind, tag=tag, saved=saved, page=page)
    result = dict(params, entries=[], issues=[])
    args = dict(params, me=me, token=encode(tag), limit=PAGE, offset=(page - 1) * PAGE)
    if q or kind or tag or saved:
        where = SAVED + f"""WHERE {VISIBLE} AND (NOT :saved OR s.user_id IS NOT NULL) AND (:kind='' OR i.kind=:kind)
            AND (:tag='' OR instr(i.tags,:token)>0) AND (:q='' OR instr(lower(i.original_title || ' ' || i.title_zh
            || ' ' || i.summary || ' ' || coalesce(i.brief_json,'') || ' ' || i.tags || ' ' || coalesce(i.detail,'')),lower(:q))>0)"""
        total = db.execute('SELECT COUNT(*)' + where, args).fetchone()[0]
        result['entries'] = [_card(row) for row in db.execute(CARD + where +
            f' ORDER BY i.day DESC,{RANK} LIMIT :limit OFFSET :offset', args)]
    else:
        total = db.execute('SELECT COUNT(*) FROM daily_issues').fetchone()[0]
        result['issues'] = [issue(db, row[0]) for row in db.execute(
            'SELECT day FROM daily_issues ORDER BY day DESC LIMIT :limit OFFSET :offset', args)]
    return dict(result, total=total, pages=(total + PAGE - 1) // PAGE)
