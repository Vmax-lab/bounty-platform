"""Reorder the existing reviews, then replace only selected titles and leads. No external source calls."""
import argparse
from contextlib import closing
import fcntl
import os
from pathlib import Path
import sys

from bounty import daily
from bounty.daily_copy import _grounded, _numbers, _text
from bounty.daily_digest import BASIS, LEVELS, POLICY as QUALITY, _quote, assess
from mission_daily import ERRORS
from mission_daily_final import drafts, notes
from mission_daily_issue import load, totals, write_json
from mission_daily_judge import SECURE, request
from mission_daily_pool import Budget, NANO, PRICES, Pool, amount, encode, openai, price
from mission_daily_reading import publish
from mission_daily_vote import POLICY, select
from mission_daily_schema import STRING, enum, obj, strict

EXTRA = 0.50


def headline(pool, budget, directory, row, source, quotes, decision):
    schema = strict('headline',obj(name=STRING,conclusion=STRING,lead=STRING,basis=enum(*BASIS),quote=STRING))
    prompt = '\n'.join((SECURE,POLICY['headline'],
        '只编辑标题和一句话，不再评审。name 是简称，conclusion 只写冒号后的主要结论，两格都不要带冒号。'
        '标题合计 55 字内，lead 32 字以内（排版后最多 40 字）。'
        '用 claim 表示原文声称、experiment 表示实测。quote 逐字抄一句完整连续原文，最多 320 字，'
        '不要翻译或拼接。可来自原文摘句或英文摘要。别把审稿意见当作原文。'))
    data = dict(kind=row['kind'],title=row['title'],abstract=row.get('abstract',''),
                excerpts=quotes,reason=decision['reason'])
    for attempt in (1,2):
        try:
            raw = request(pool,budget,directory,f'headline-{attempt}',prompt,schema,data,1050)
            name = _text(raw['name'],38)
            conclusion = _text(raw['conclusion'],54,chinese=True,display=True)
            title = _text(name+'：'+conclusion,70,chinese=True)
            lead = _text(raw['lead'],40,chinese=True,display=True)
            quote = _quote(raw['quote'],source)
            if (not quote or raw['basis'] not in BASIS or title.count('：')!=1 or ':' in title
                    or lead.rstrip('。')==conclusion.rstrip('。')
                    or any(s in title+lead for s in ('机器人团队','建图者','视频评测者'))):
                raise ValueError('请核对标题、补充句和原文依据。')
            if _numbers(name):
                _grounded(name,_numbers(source))
            _grounded(conclusion+' '+lead,_numbers(quote))
            return title,dict(text=lead,basis=raw['basis'],quote=quote)
        except (ValueError,AttributeError,KeyError,TypeError,IndexError):
            prompt += '\n上次未能核对。使用材料中较短的连续原句作 quote，保留原文符号。缩短标题和补充句，避免不必要的数字。'
    raise ValueError('标题未通过核对。')


def read(args):
    day,packets,work,audit = drafts(args.first)
    old = load(args.previous/'daily-real.json')
    if day!=old['issue']['day']:
        raise ValueError()
    approved = {r['id'] for r in old['entries']}
    if not approved <= work.keys():
        raise ValueError()
    for packet in packets:
        n = packet['id']
        packet.pop('published',None)
        row,draft,source,_ = work[n]
        # The original abstract, not the old headline or admission, supplies context on the central claim.
        packet['abstract'] = row.get('abstract','')[:1600]
        if n in approved:
            saved = load(args.previous/str(n)/'result.json')
            if not saved.get('brief') or saved['brief']['kind']!=row['kind']:
                raise ValueError()
            work[n] = row,draft,source,saved
        else:
            work[n] = row,draft,source,None
        audit[n]['previously_selected'] = n in approved
    return day,packets,work,audit


def relabel(pool,budget,directory,entry,a,decision):
    row,draft,source,saved = entry
    quotes = notes(row,draft,source,a['review'])['excerpts']
    if saved:
        for cell in saved['brief']['cells']:
            if cell['quote'] and cell['quote'] not in quotes:
                quotes.append(cell['quote'])
    title,lead = headline(pool,budget,directory,row,source,quotes,decision)
    if not saved:
        draft['cells']['one'] = lead
        # Names can include model digits, checked separately against the full article above.
        result = assess(row,dict(draft,title_zh='研究结果'),QUALITY,verdict=decision['grade'])
    else:
        result = saved
    result.update(grade=decision['grade'],title_zh=title,summary=lead['text'])
    result['brief']['cells'][0].update(lead)
    return result


def run(args,provider=openai):
    day,packets,work,audit = read(args)
    rates = load(args.prices)
    model = rates['forecast']['standard']
    n = len(packets)
    # Two complete passes plus an estimated quarter disputed, each group independently ordered.
    vote_cost = price(rates,model,5500+len(encode(packets))//2,0,115*n+2000,0)
    title_cost = price(rates,model,4000,0,450,0)
    print(f'复用 {n} 份全文审稿。打乱两遍，分组不超过 40 份，仅有分歧的再判。'
          f'按约四分之一有分歧及 10 份标题估算 {(2.25*vote_cost+10*title_cost)/NANO:.2f} 美元，'
          f'本轮追加上限 {EXTRA:.2f} 美元。',flush=True)
    if not args.execute:
        print('只估算。未联网、未读取密钥、未写文件。')
        return True
    root = args.out
    if not args.pool or any(root.resolve().is_relative_to(src.resolve()) for src in (args.first,args.previous)):
        raise ValueError()
    root.mkdir(mode=0o700,parents=True,exist_ok=True)
    if root.is_symlink() or root.stat().st_uid!=os.getuid() or root.stat().st_mode & 0o077:
        raise ValueError()
    with os.fdopen(os.open(root/'.lock',os.O_RDWR|os.O_CREAT|os.O_NOFOLLOW,0o600),'rb+') as lock:
        fcntl.flock(lock,fcntl.LOCK_NB|fcntl.LOCK_EX)
        inputs = dict(day=day,packets=packets,policy=POLICY)
        if (root/'inputs.json').exists():
            if load(root/'inputs.json')!=inputs:
                raise ValueError()
        elif any(f.name!='.lock' for f in root.iterdir()):
            raise ValueError()
        else:
            write_json(root,'inputs.json',inputs)
        issue = 'sample/digest/'+day
        budget,notice = dict(issue=issue),''
        with closing(Pool(args.pool,args.prices,transport=provider)) as pool:
            if not (root/'limit.json').exists():
                write_json(root,'limit.json',dict(start=pool._bucket('issue',issue)[0]))
            start = load(root/'limit.json')['start']
            pool.limits['issue'] = min(start+amount(EXTRA),pool.limits['issue'])
            try:
                order = select(pool,packets,budget,root,record=True)
                selected = []
                for pos,d in enumerate(order,1):
                    a = audit[d['id']]
                    a.update(final_rank=pos,defect=d['defect'],grade=d['grade'],reason=d['reason'],votes=d['votes'])
                    if d['grade'] in LEVELS[2:]:
                        selected.append(d)
                write_json(root,'decisions.json',audit)
                print(f'{sum(len(d["votes"])==3 for d in order)} 份有分歧，最终选出 {len(selected)} 份。',flush=True)
                for d in selected:
                    n = d['id']
                    directory = root/str(n)
                    directory.mkdir(mode=0o700,exist_ok=True)
                    if not (directory/'result.json').exists():
                        try:
                            result = relabel(pool,budget,directory,work[n],audit[n],d)
                        except ValueError:
                            audit[n]['edit_error'] = '标题、短引或已有简读未通过核对。'
                            notice = '部分入选稿件未通过核对。'
                            continue
                        write_json(directory,'result.json',result)
                    audit[n]['selected'] = True
                    print('已核对',n,flush=True)
            except Budget:
                notice = '已达预算，剩余标题暂停。'
            except (KeyboardInterrupt,)+ERRORS:
                notice = '终审或改标题中断，请核对后使用原命令续跑。'
            partial = bool(notice)
            missing = sum('未获取全文' in v.get('reason','') for v in audit.values())
            if missing:
                notice += f'上一轮 {missing} 条没拿到全文，未参评。'
            publish(root,day,[e[0] for e in work.values()],audit,notice)
            totals(pool,root,issue)
            print(f"本轮累计 {(pool._bucket('issue',issue)[0]-start)/NANO:.4f} 美元。",flush=True)
            return not partial


def main():
    p = argparse.ArgumentParser(description='复用已有审稿，独立比较两次，仅给分歧项加赛，入选后只改标题与一句话')
    p.add_argument('--first',type=Path,default=Path('sample/reading-1'))
    p.add_argument('--previous',type=Path,default=Path('sample/reading-2'))
    p.add_argument('--out',type=Path,default=Path('sample/reading-3'))
    p.add_argument('--prices',type=Path,default=PRICES)
    p.add_argument('--pool',type=Path)
    p.add_argument('--execute',action='store_true')
    os.umask(0o077)
    try:
        return 0 if run(p.parse_args()) else 1
    except BlockingIOError:
        print('这份样刊已有程序在写。',file=sys.stderr)
    except ERRORS:
        print('请核对前两期原始审稿、独占目录和预算配置。',file=sys.stderr)
    return 1


if __name__=='__main__':
    sys.exit(main())
