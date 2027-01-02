"""Local, resumable issue assembly. Estimate only by default. No Mission access or notifications."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import fcntl
from html import escape
import json
import os
from pathlib import Path
import sys

from bounty import daily, daily_links, daily_sources
from bounty.daily_copy import BATCH, FEATURES, RANK_LIMIT
from daily_writer.writer import ERRORS, Writer
from daily_writer.paper import save, write_json
from daily_writer.pool import Budget, NANO, PRICES, Pool, Unavailable, openai, price
from daily_writer.preview import STYLE

WRITING_ERRORS = ERRORS + (Budget,)


def load(path):
    return json.loads(path.read_bytes())


def candidates(raw):
    if not daily.valid_day(raw['day']):
        raise ValueError()
    items, seen, titles = {}, {}, {}
    for row in sorted(raw['items'], key=lambda r:r['kind']!='paper'):
        n, kind, title = row['id'], row['kind'], row['title']
        if type(n) is not int or n<=0 or n in items or kind not in daily.KINDS:
            raise ValueError()
        links = daily.sources(row)
        if not links:
            raise ValueError()
        if kind=='github' and ((row.get('stars_per_day') or 0)<=0 or not daily_sources.keep_repository(row)):
            continue
        if kind=='news' and not daily_sources.keep_news(title,row.get('abstract',''),links[0]['name']):
            continue
        key = daily._key(kind,links[0]['url'])
        if kind=='news':
            key = titles.setdefault(daily._story(title),key)
        if key in seen:
            old = items[seen[key]]
            old['sources'] = daily.sources(dict(old, sources=old['sources']+links))
            continue
        seen[key] = n
        items[n] = dict(id=n,kind=kind,title=daily.plain(title,300),
                        abstract=daily.plain(row.get('abstract'),4000), **daily._meta(row,links))
    return list(items.values())



def estimate(rows, rates):
    """Counts and per-batch token assumptions only. No credentials, ledger, network or writes."""
    forecast = rates['forecast']
    def usd(tier, op):
        return price(rates,forecast[tier],*forecast[op])/NANO
    n, ranked = len(rows), min(len(rows),RANK_LIMIT) if len(rows)>1 else 0
    cost = (n+BATCH-1)//BATCH * usd('fast','brief')
    if ranked:
        cost += usd('standard','rerank') + (ranked+BATCH-1)//BATCH * usd('standard','translate')
    return dict(counts={k:sum(r['kind']==k for r in rows) for k in daily.KINDS},brief=n,rerank=ranked,
                low=cost,high=cost*forecast['margin'],cap=rates['limits_usd']['issue'])


def quote(data):
    counts = data['counts']
    print(f"预计 {data['low']:.2f}–{data['high']:.2f} 美元，自动写作上限 {data['cap']:.2f} 美元。"
          f"论文 {counts['paper']}、GitHub {counts['github']}、资讯 {counts['news']}。"
          f"短评和摘要 {data['brief']} 条，复评和重译 {data['rerank']} 条，精读 0 篇。", flush=True)


def page(body):
    return ('<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" '
            'content="width=device-width,initial-scale=1"><meta http-equiv="Content-Security-Policy" '
            'content="default-src \'none\'; style-src \'unsafe-inline\'"><title>实验室早报</title>'
            f'<style>{STYLE}</style><main>{body}</main></html>').encode()


def export(root, day, rows, ranked, notice):
    ready = sorted((r for r in rows if r.get('summary')), key=lambda r:(-r['score'],r['id']))
    picks = {r['id'] for kind,n in FEATURES for r in [x for x in ready if x['kind']==kind][:n]}
    cards = []
    by_id = {r['id']:r for r in rows}
    for r in rows:
        metadata = {k:r.get(k) for k in ('id','kind','source','url','sources','authors','published_at',
                                         'stars','stars_per_day','growth_basis','license','score')}
        cards.append(dict(**daily_links.visible(metadata),day=day,title=r.get('title_zh') or r['title'],original_title=r['title'],
                          summary=r.get('summary',''),featured=r['id'] in picks,saved=False,tags=r.get('tags',[]),
                          brief_state='ready' if 'summary' in r else 'queued',notice='',detail_state='idle'))
    cards.sort(key=lambda c:(c['score'] is None,-(c['score'] or 0),c['id']))
    leads = daily.picks(cards)
    counts = {k:sum(c['kind']==k for c in cards) for k in daily.KINDS}
    pending = bool(notice or len(ready)<len(rows) or not ranked)
    issue = dict(day=day,counts=counts,total=len(cards),completed=len(ready),lead=leads[0]['title'] if leads else '',
                 state='partial' if pending else 'published',paper_state='ready' if counts['paper'] else 'none',
                 published_at=None,notice=notice or (('部分短评未完成。' if len(ready)<len(rows) else '') +
                                                   ('复评未完成。' if not ranked else '')))
    write_json(root,'daily-real.json',dict(issue=issue,entries=cards,picks=leads,weekly=[],previous=None,following=None))
    out = root/'daily-items-real'
    out.mkdir(mode=0o700,exist_ok=True)
    html = f'<header>实验室早报　{escape(day)}　·　离线样刊</header><p>{escape(issue["notice"])}</p>'
    html += '<h1>今天的精选</h1>' + ''.join(
        f'<p><a href="#item-{r["id"]}">{escape(r["title"])}</a>　{escape(r["summary"])}</p>' for r in leads)
    for k,label in zip(daily.KINDS,('论文','GitHub','资讯')):
        html += f'<h2>{label}　{counts[k]}</h2>'
        for c in cards:
            if c['kind']!=k:
                continue
            n = c['id']
            row = by_id[n]
            entry = dict(c,detail=None,material='pending',talk_url=None,can_generate=False,
                         abstract_zh=row.get('abstract_zh',''),abstract=row['abstract'] if k=='paper' else '')
            write_json(out,f'{n}.json',dict(issue=issue,entry=entry))
            html += (f'<article id="item-{n}"><h3>{escape(c["title"])}</h3>'
                     f'<p>{escape(c["summary"] or "短评待补")}</p>'
                     f'<p>{escape(" · ".join(c["tags"]))}　{c["score"] if c["score"] is not None else "待评分"}'
                     f'　<a rel="noreferrer" href="{escape(c["url"])}">来源</a></p>'
                     f'<p>{escape(entry["abstract_zh"])}</p>')
            if entry['abstract']:
                html += '<details><summary>英文原摘要</summary><p>'+escape(entry['abstract'])+'</p></details>'
            html += '</article>'
    save(root,'index.html',page(html))
    return not pending


def totals(pool, root, issue):
    rows = pool.db.execute("""SELECT model,count(*),sum(inputs),sum(cached),sum(outputs),sum(cost),
                                count(*)-count(inputs) FROM calls WHERE issue=? GROUP BY model""", (issue,))
    usage = [dict(model=m,calls=n,inputs=i,cached=c,outputs=o,usd=v/NANO,reserved=u) for m,n,i,c,o,v,u in rows]
    write_json(root,'usage.json',usage)
    print(f"累计 {sum(r['usd'] for r in usage):.4f} 美元，"
          f"{sum(r['reserved'] for r in usage)} 次按预留计。",flush=True)


def assemble(args, rows, day, provider):
    """One lock per edition. Separate connections share the ledger and API backoff."""
    root = args.out
    identity = dict(day=day,items=rows)
    if (root/'inputs.json').exists():
        if load(root/'inputs.json') != identity:
            raise Unavailable('原材料与已有样刊不同，请使用新目录。')
    elif any(f.name!='.lock' for f in root.iterdir()):
        raise Unavailable('输出目录已被占用。')
    else:
        write_json(root,'inputs.json',identity)
    budget = dict(issue='sample/digest/'+day)
    by_id = {row['id']:row for row in rows}
    ranked, message = False, ''
    def short(offset):
        with closing(Pool(args.pool,args.prices,transport=provider,gate=pool.gate)) as worker:
            return Writer(worker,'').batch('brief', rows[offset:offset+BATCH], budget, root/f'brief-{offset}')
    with closing(Pool(args.pool,args.prices,transport=provider)) as pool:
        try:
            # Limit paid work after an interruption to the already running wave.
            with ThreadPoolExecutor(max_workers=3) as executor:
                for pos in range(0,len(rows),3*BATCH):
                    wave = [executor.submit(short,i) for i in range(pos,min(pos+3*BATCH,len(rows)),BATCH)]
                    error = None
                    for future in wave:
                        try:
                            for item in future.result():
                                by_id[item['id']].update(item)
                        except WRITING_ERRORS as exc:
                            error = exc
                    print(f"已核对短评 {sum('summary' in r for r in rows)}/{len(rows)}。",flush=True)
                    if error:
                        raise error
            ready = sorted((r for r in rows if 'summary' in r),key=lambda r:(-r['score'],r['id']))[:RANK_LIMIT]
            if len(ready)>1:
                print(f'开始复评并按原文重译 {len(ready)} 条。',flush=True)
                ranked = Writer(pool,'').batch('rerank',ready,budget,root/'rerank')
                for item in ranked:
                    by_id[item['id']].update(item)
            else:
                ranked = True
        except Budget:
            message = '预算不足，已暂停。'
        except KeyboardInterrupt:
            message = '已中断。'
        except ERRORS:
            message = '写作中断，保留已收到的原稿。'
        complete = export(root,day,rows,ranked,message)
        totals(pool,root,budget['issue'])
        if message:
            print(message+'再次执行相同命令可从已有稿件继续。',file=sys.stderr)
        return complete


def run(args, provider=openai):
    source = load(args.raw)
    rows = candidates(source)
    if not rows:
        raise ValueError()
    quote(estimate(rows,load(args.prices)))
    if not args.execute:
        print('仅估价。正式运行需同时指定 --execute 和 --pool。')
        return True
    if not args.pool:
        raise ValueError()
    root = args.out
    root.mkdir(parents=True,mode=0o700,exist_ok=True)
    info = root.stat()
    if root.is_symlink() or info.st_uid!=os.getuid() or info.st_mode & 0o077:
        raise Unavailable('请使用本用户独占的输出目录（0700）。')
    with os.fdopen(os.open(root/'.lock',os.O_CREAT|os.O_NOFOLLOW|os.O_RDWR,0o600),'rb+') as lock:
        try:
            fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:
            raise Unavailable('这期样刊已经在写。') from None
        return assemble(args,rows,source['day'],provider)


def main():
    parser = argparse.ArgumentParser(description='离线样刊，默认只估价。明确执行后仅调用写作接口。')
    parser.add_argument('--raw',type=Path,default=Path('sample/raw.json'))
    parser.add_argument('--out',type=Path,default=Path('sample/issue-1'))
    parser.add_argument('--pool',type=Path)
    parser.add_argument('--prices',type=Path,default=PRICES)
    parser.add_argument('--execute',action='store_true',help='允许实际调用写作接口并计费')
    args = parser.parse_args()
    os.umask(0o077)
    if args.execute and not args.pool:
        parser.error('正式执行需要 --pool。')
    try:
        done = run(args)
    except Unavailable as exc:
        raise SystemExit(str(exc)) from None
    except ERRORS:
        raise SystemExit('请检查输入文件、配置、目录和权限。') from None
    if not done:
        raise SystemExit('仅完成部分内容，详见输出目录 index.html 和各批次核对记录。')
    if args.execute:
        print('已完成。请打开输出目录下的 index.html。')


if __name__ == '__main__':
    main()
