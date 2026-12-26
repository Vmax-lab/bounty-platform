"""Append one team-visible reading to the library. Never make a member the displayed writer."""
import json
import logging
import sqlite3
import time

from . import daily_links, library, private
from .daily_paper import BASIS
from .db import connect
from .service import InvalidAction

SOURCE = {**BASIS,'source':'项目说明','uncertain':'不确定'}
PENDING = """FROM daily_items i JOIN daily_issues d ON d.day=i.day
    WHERE i.library_state='pending' AND i.library_due<=? AND i.stage='selected'
    AND i.kind IN ('paper','github') AND d.published_at IS NOT NULL AND d.rehearsal=0"""


def _provenance(block):
    return '〔'+SOURCE[block['basis']]+'〕' if block.get('basis') else ''


def _table(head, values):
    def line(row):
        return '| '+' | '.join(str(x).replace('|','｜') for x in row)+' |'
    return [line(head),line(['---']*len(head)),*(line(r) for r in values)]


def _brief(b, original):
    lines = []
    for cell in b['cells']:
        lines.append(cell['label']+'　'+cell['text']+_provenance(cell))
        if cell['quote']:
            lines.append('　“'+cell['quote']+'”')
        if cell['key']!=('why' if b['kind']=='github' else 'problem'):
            continue
        flow = b['flow']
        lines += ['流程图'+_provenance(flow),'输入　'+flow['input']]
        lines += [f"{i}. "+('【新】' if step['new'] else '')+step['text'] for i,step in enumerate(flow['steps'],1)]
        lines.append('输出　'+flow['output'])
        if flow['quote']:
            lines.append('　“'+flow['quote']+'”')
        chart = b['chart']
        if chart:
            lines.append(chart['label']+'（'+('越高越好' if chart['higher'] else '越低越好')+'）〔实验结果〕')
            lines += _table(('对照组',chart['unit'],'原句'),[(r['label'],r['value'],r['quote']) for r in chart['rows']])
        elif b['chart_note']:
            lines.append(b['chart_note'])
    for link in b['links']:
        if link['url'] != original:
            lines.append(link['name']+'　'+link['url'])
    if b['omitted']:
        lines.append(f"有 {b['omitted']} 处没能核实，已去掉。")
    return lines


def _block(b):
    lines = []
    kind = b.get('type')
    if b.get('heading'):
        lines.append('#### '+b['heading'])
    if kind=='formula':
        lines += ['$$'+b['latex']+'$$',b['intuition']+_provenance(b)]
        lines += [f"\\({x['symbol']}\\)　{x['meaning']}" for x in b['symbols']]
    elif kind=='figure':
        label = '原文数据' if b['mode']=='paper' else '示意图'
        lines += [b['title']+'〔'+label+'〕',b['caption']]
        if b['kind']=='flow':
            lines += [f'{i}. {s}' for i,s in enumerate(b['steps'],1)]
        elif b['kind']=='interactive':
            lines.append(f"{b['fn']}　{b['x_label']} ∈ [{b['x_min']}, {b['x_max']}]　{b['y_label']}")
            lines += _table(('参数','下界','上界','步长','默认值'),
                            [(s['label'],s['min'],s['max'],s['step'],s['value']) for s in b['sliders']])
        else:
            lines += _table(('系列',b['x_label'],b['y_label']),
                            [(s['name'],x,y) for s in b['series'] for x,y in s['points']])
    else:
        lines.append(b['text']+_provenance(b))
    if b.get('quote'):
        lines.append('　“'+b['quote']+'”')
    for ref in b.get('refs',[]):
        lines.append('参考　'+ref['title']+'　'+ref['url'])
    return lines


def content(row):
    meta = daily_links.original(json.loads(row['meta']), row['kind'], row['source_key'])
    paper = row['kind']=='paper'
    identity = 'arXiv '+row['source_key'] if paper else 'GitHub '+row['source_key']
    authors = '、'.join(meta['authors']) or ('未披露' if paper else row['source_key'].split('/')[0])
    date = str(meta['published_at'] or '日期未披露')[:10]
    lines = [library.DAILY_LABEL+'。请先核对原文，不能据此判断项目进度。','',
             identity+'　'+row['original_title'],'作者　'+authors,
             '原文日期　'+date+'　早报日期　'+row['day'],'方向　'+'、'.join(json.loads(row['tags'])),
             '原文　'+meta['url'],f"讨论请到早报条目 /daily/item/{row['id']}",'','## 简读']
    lines += _brief(daily_links.brief(json.loads(row['brief_json']), row['kind'], meta['url']), meta['url'])
    if row['detail']:
        detail = daily_links.visible(json.loads(row['detail']))
        lines += ['','## 精读',detail['takeaway']]
        for section in detail['sections']+detail.get('quick',[]):
            lines.append('### '+section['label'])
            for block in section.get('blocks',[section]):
                lines += _block(block)
        if detail.get('omitted'):
            lines.append(f"有 {detail['omitted']} 处未能核实，已去掉。")
    body = daily_links.clean_text('\n'.join(lines))
    if len(body)>library.BODY_LIMIT:
        body = body[:library.BODY_LIMIT-80]+'\n\n篇幅超过资料库上限，完整精读与图表请查看同一早报条目。'
    library.check_secrets(body)
    return body


def data(db, doc):
    """The existing FK is the source marker. One copy of each structured report, never an audit or a raw PDF."""
    row = db.execute("""SELECT id,day,kind,source_key,meta,brief_json,
                        CASE WHEN library_state='stored' THEN detail END detail FROM daily_items
                        WHERE id=? AND stage='selected'""",(doc['daily_item_id'],)).fetchone()
    if not row:
        return None
    meta = daily_links.original(json.loads(row['meta']), row['kind'], row['source_key'])
    return daily_links.visible(dict(item_id=row['id'], day=row['day'], kind=row['kind'], identifier=row['source_key'],
                                    brief=daily_links.brief(json.loads(row['brief_json']), row['kind'], meta['url']),
                                    detail=json.loads(row['detail']) if row['detail'] else None))


def readable(db, doc):
    """Links come only from structured publication fields. The prose never supplies a target."""
    from .richtext import Reading
    targets = {}
    if doc['rev'] != doc['latest']:
        # Old revisions may link to the same original, never to work added by a later reading.
        row = db.execute('SELECT kind,source_key,meta FROM daily_items WHERE id=?', (doc['daily_item_id'],)).fetchone()
        if row:
            url = daily_links.original(json.loads(row['meta']), row['kind'], row['source_key'])['url']
            if url and '原文　' + url in doc['body'].splitlines():
                targets[url] = '原文'
        return Reading(doc['body'], targets)
    report = data(db, doc)
    if report:
        for link in report['brief']['links']:
            targets[link['url']] = link['name']
        detail = report.get('detail') or {}
        for section in detail.get('sections', []) + detail.get('quick', []):
            for block in section.get('blocks', [section]):
                for ref in block.get('refs', []):
                    targets.setdefault(ref['url'], ref['title'])
    return Reading(doc['body'], targets)


def _store(db, row, uid):
    if not db.execute('SELECT 1 FROM users WHERE id=?',(uid,)).fetchone():
        raise InvalidAction('早报托管人未配置完成。')
    if private.folk(db,library.DAILY_SHELF) is not None:
        raise InvalidAction('请先核对论文解读与已有私密项目的重名。')
    doc = db.execute('SELECT id,body FROM docs WHERE daily_item_id=?',(row['id'],)).fetchone()
    body = content(row)
    if not doc:
        title = row['title_zh'][:library.TITLE_LIMIT]
        library.check_secrets(title)
        library._new(db,uid,library.DAILY_SHELF,row['day'][:7],library.unique(db,library.DAILY_SHELF,title),
                     body,daily_item_id=row['id'],tidy='never')
    elif doc['body']!=body:
        # Only explicit writer paths reach this update. Preserve the old rev and all readers' links.
        db.execute("""UPDATE docs SET body=?,rev=rev+1,updated_at=?,updated_by=? WHERE id=?""",
                   (body,library.now(),uid,doc['id']))
        library._keep(db,doc['id'])
    db.execute("UPDATE daily_items SET library_state='stored',library_due=0 WHERE id=?",(row['id'],))


def flush(path, uid, now=None):
    """One independent transaction per report. Failure does not roll back an issue or hold up the next one."""
    if type(uid) is not int or not 0<uid<2**63:
        return False
    at = int(time.time()) if now is None else now
    with connect(path) as db:
        next_item = db.execute('SELECT i.id '+PENDING+' ORDER BY i.library_due,i.id LIMIT 1',(at,)).fetchone()
    if not next_item:
        return False
    try:
        with connect(path,write=True) as db:
            row = db.execute('SELECT i.* '+PENDING+' AND i.id=?',(at,next_item[0])).fetchone()
            if row:
                _store(db,row,uid)
    except (InvalidAction,ValueError,TypeError,AttributeError,KeyError,sqlite3.Error,OSError):
        logging.getLogger(__name__).warning('论文解读未入库，稍后重试。请核对托管配置和图书馆。')
        with connect(path,write=True) as db:
            db.execute("""UPDATE daily_items SET library_due=? WHERE id=? AND library_state='pending'""",
                       (at+300,next_item[0]))
    return True
