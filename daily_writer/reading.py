"""Continue the original screened sample. No website, group bot or library connection."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import fcntl
import os
from pathlib import Path
import re
import sys

from bounty import daily, daily_links
from bounty.daily_digest import LEVELS, prose
from bounty.daily_evidence import Evidence, FAILURES, technical
from daily_writer.writer import ERRORS
from daily_writer.issue import load, save, totals, write_json
from daily_writer.judge import QUALITY, compare, evaluate
from daily_writer.pool import PRICES, Budget, Pool, Unavailable, openai


def shortlist(args, policy):
    source = load(args.first/'inputs.json')
    issue = load(args.first/'daily-real.json')
    raw = load(args.raw)
    day = source['day']
    if not daily.valid_day(day) or issue['issue']['day']!=day or raw['day']!=day:
        raise ValueError()
    originals = {r['id']:r for r in raw['items']}
    cards = {r['id']:r for r in issue['entries']}
    rows, audit = [], {}
    for r in source['items']:
        n = r['id']
        a, c = originals[n], cards[n]
        if (type(n) is not int or n<1 or r['kind'] not in daily.KINDS or not daily.public_url(r['url'])
                or r['url']!=c['url'] or daily.public_url(a['url'])!=r['url']):
            raise ValueError()
        score = c.get('score')
        entry = audit[n] = dict(title=r['title'],kind=r['kind'],first=score)
        if r['kind']=='paper':
            # This threshold only bridges the old sample. The production screener assigns grades directly.
            comment = daily.plain(a.get('comment'),500)
            r.update(comment=comment,code_urls=daily_links.code_urls(a.get('code_urls', [])),
                     hf_upvotes=a.get('hf_upvotes') or 0)
            if (score is not None and score < policy['pilot_paper_floor'] and not r['hf_upvotes']
                    and not a.get('has_project_page') and not any(map(daily_links.https_parts, a.get('code_urls', [])))
                    and not re.search(r'accept|oral|spotlight',comment,re.I)):
                entry.update(reason='初筛未进入比较且无新增录用、代码或热度信号。')
                continue
        elif r['kind']=='github':
            r['text'] = a.get('text','')[:24000]
        elif not technical(r):
            entry.update(reason='非原始研究或技术发布。')
            continue
        rows.append(r)
    rows.sort(key=lambda r: (r['kind']!='paper',-(cards[r['id']].get('score') or 0),r['id']))
    return day, rows, audit


def material(evidence, row, root):
    file = root/f"source-{row['id']}.json"
    if file.is_file():
        row.update(load(file))
        return True
    try:
        if row['kind']=='paper':
            evidence.fulltext(row)
        else:
            evidence.supplement(row)
    except FAILURES:
        return False
    write_json(root,file.name,{k:row[k] for k in ('text','code_urls','files') if k in row})
    return True


def prepare(rows, audit, evidence, root, day):
    """Freeze comparisons across resumes. Retries of missing full texts remain possible after ranking."""
    file = root/'groups.json'
    if file.exists():
        data = load(file)
        for k, reason in data['rejected'].items():
            audit[int(k)]['reason'] = reason
        return data['groups']
    groups, rejected = [], {}
    for kind in daily.KINDS:
        ready = []
        for r in rows:
            if r['kind']!=kind:
                continue
            if kind!='paper' and not material(evidence,r,root):
                reason = '缺 README 或根目录。' if kind=='github' else '未取得官方正文。'
                audit[r['id']]['reason'] = rejected[r['id']] = reason
                continue
            ready.append(r)
        for i in range(0,len(ready),40):
            group = ready[i:i+40]
            if kind=='paper':
                evidence.bibliography(group,day)
            groups.append(group)
            print(f'{kind} 已备好 {len(group)} 条比较材料。',flush=True)
    write_json(root,file.name,dict(groups=groups,rejected=rejected))
    return groups


def publish(root, day, rows, audit, notice):
    result, cards, doc = [], [], ['实验室早报　'+day, '模型写的，未经人工核对。',notice]
    for r in rows:
        n = r['id']
        a = audit[n]
        if a.get('selected'):
            result.append((r,a,load(root/str(n)/'result.json')))
    result.sort(key=lambda v:(v[1].get('final_rank',-v[2]['points']),v[1]['rank'],v[0]['id']))
    counts = {k:sum(r['kind']==k for r,_,_ in result) for k in daily.KINDS}
    issue = dict(day=day,counts=counts,total=len(result),completed=len(result),
                 lead=result[0][2]['title_zh'] if result else '',published_at=None,
                 state='partial' if notice else 'published',paper_state='ready',notice=notice)
    out = root/'daily-items-real'
    out.mkdir(mode=0o700, exist_ok=True)
    for i,(row,decision,item) in enumerate(result):
        n = row['id']
        meta = daily._meta(row,daily.sources(row))
        card = dict(id=n,kind=row['kind'],**meta,day=day,title=item['title_zh'],original_title=row['title'],
                    summary=item['summary'],tags=item['tags'],grade=item['grade'],
                    score=None if 'final_rank' in decision else item['points']*5,
                    featured=i<5,saved=False,brief_state='ready',detail_state='idle',notice='')
        cards.append(card)
        entry = dict(card,detail=None,brief=daily_links.visible(item['brief']),material='full',can_generate=True,talk_url=None)
        write_json(out,f'{n}.json',dict(issue=issue,entry=entry))
        doc += ['',f"{i+1}. 【{card['grade']}】{card['title']}",prose(entry['brief'])]
    if not cards and not notice:
        doc.append('今天没有特别值得看的。')
    write_json(root,'daily-real.json',dict(issue=issue,entries=cards,picks=cards[:5],weekly=[],previous=None,following=None))
    write_json(root,'decisions.json',audit)
    save(root,'简读.txt','\n'.join(doc).encode())
    print(f"已选论文 {counts['paper']}、项目 {counts['github']}、资讯 {counts['news']}。{notice}",flush=True)


def run(args, provider=openai, evidence=None):
    policy, rates = load(args.policy), load(args.prices)
    day, rows, audit = shortlist(args,policy)
    expected = sum(r['kind']=='paper' for r in rows)
    print(f"起点 {len(audit)} 条，拟比较论文 {expected}、项目和资讯 {len(rows)-expected}。"
          f"假设审读 15–30 篇、每篇输入约 25000 输出 3000 token，预计约 1.5–3.2 美元。"
          f"本期连初筛上限 {rates['limits_usd']['issue']} 美元。",flush=True)
    if not args.execute:
        print('仅估算，不联网、不读取密钥。')
        return True
    if not args.pool:
        raise ValueError()
    root = args.out
    root.mkdir(mode=0o700,parents=True,exist_ok=True)
    if root.is_symlink() or root.stat().st_uid!=os.getuid() or root.stat().st_mode & 0o077:
        raise ValueError()
    with os.fdopen(os.open(root/'.lock',os.O_RDWR|os.O_CREAT|os.O_NOFOLLOW,0o600),'rb+') as lock:
        fcntl.flock(lock,fcntl.LOCK_NB|fcntl.LOCK_EX)
        inputs = dict(day=day,rows=rows,policy=policy)
        if (root/'inputs.json').exists():
            if load(root/'inputs.json')!=inputs:
                raise Unavailable('原料或标准已变，请换空目录。')
        elif any(f.name!='.lock' for f in root.iterdir()):
            raise ValueError()
        else:
            write_json(root,'inputs.json',inputs)
        evidence = evidence or Evidence(policy)
        groups = prepare(rows,audit,evidence,root,day)
        by_id = {r['id']:r for group in groups for r in group}
        budget = dict(issue='sample/digest/'+day)
        notice = ''
        with closing(Pool(args.pool,args.prices,transport=provider)) as pool:
            def review(row):
                target = root/str(row['id'])
                if (target/'result.json').exists():
                    return load(target/'result.json')
                with closing(Pool(args.pool,args.prices,transport=provider,gate=pool.gate)) as writer:
                    checked = evaluate(writer,row,budget,target,policy)
                    write_json(target,'result.json',checked)
                    return checked
            try:
                queue = []
                for i,group in enumerate(groups):
                    ranked = compare(pool,group,budget,root/f'group-{i}',policy)
                    for pos,v in enumerate(ranked,1):
                        audit[v['id']].update(rank=pos,comparison=v['grade'],reason=v['reason'])
                        if v['grade'] in LEVELS[2:]:
                            queue.append((LEVELS.index(v['grade']),pos,v['id']))
                    print(f'第 {i+1}/{len(groups)} 组比较结束，待审共 {len(queue)} 条。',flush=True)
                    write_json(root,'decisions.json',audit)
                queue.sort(key=lambda x:(-x[0],x[1],x[2]))
                with ThreadPoolExecutor(max_workers=3) as executor:
                    for offset in range(0,len(queue),3):
                        wave = {}
                        for _,_,n in queue[offset:offset+3]:
                            row = by_id[n]
                            if row['kind']=='paper' and not material(evidence,row,root):
                                audit[n]['reason'] = '未获取全文，不能用摘要代替审稿。'
                                continue
                            wave[n] = executor.submit(review,row)
                        interrupted = None
                        for n,future in wave.items():
                            try:
                                reviewed = future.result()
                                audit[n].update({k:v for k,v in reviewed.items() if k not in ('brief','summary')})
                                audit[n]['selected'] = 'brief' in reviewed
                            except ValueError:
                                audit[n]['reason'] = '简读两次未通过核对，请查看条目目录。'
                            except ERRORS+(Budget,) as exc:
                                interrupted = exc
                        if interrupted:
                            raise interrupted
                        print(f"审稿 {min(offset+3,len(queue))}/{len(queue)}。",flush=True)
                        write_json(root,'decisions.json',audit)
                if any('未通过核对' in a.get('reason','') or '未获取全文' in a.get('reason','') or
                       '缺 README' in a.get('reason','') or '未取得官方' in a.get('reason','') for a in audit.values()):
                    notice = '部分材料未取到或未通过核对，保留已核实的简读。'
            except Budget:
                notice = '已达预算，剩余条目暂停。'
            except (KeyboardInterrupt,) + ERRORS:
                notice = '中断，已保存稿件。相同命令可继续。'
            publish(root,day,rows,audit,notice)
            totals(pool,root,budget['issue'])
            return not notice.startswith(('中断','已达'))


def main():
    p = argparse.ArgumentParser(description='从已完成的初筛接着比较、全文审稿和写简读')
    p.add_argument('--first',type=Path,default=Path('sample/issue-1'))
    p.add_argument('--raw',type=Path,default=Path('sample/raw.json'))
    p.add_argument('--out',type=Path,default=Path('sample/reading-1'))
    p.add_argument('--policy',type=Path,default=QUALITY)
    p.add_argument('--prices',type=Path,default=PRICES)
    p.add_argument('--pool',type=Path)
    p.add_argument('--execute',action='store_true')
    args = p.parse_args()
    os.umask(0o077)
    try:
        if not run(args):
            return 1
    except BlockingIOError:
        print('同一份样刊已经在写。',file=sys.stderr)
        return 1
    except ERRORS:
        print('请核对样刊目录、原料、独占输出目录、配置和网络。',file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
