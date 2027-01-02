"""Reuse an existing sample's reviews and source excerpts. No catalogue, website or source requests."""
import argparse
from contextlib import closing
import fcntl
import json
import os
from pathlib import Path
import sys

from bounty import daily
from bounty.daily_copy import _grounded, _numbers, _text
from bounty.daily_digest import LEVELS, QUALITY, _quote, check_review, packet
from bounty.daily_text import excerpt
from daily_writer.writer import ERRORS
from daily_writer.issue import load, totals, write_json
from daily_writer.judge import decide, edit
from daily_writer.pool import Budget, NANO, PRICES, Pool, Unavailable, amount, encode, openai, price
from daily_writer.reading import publish

EXTRA = 0.75


def drafts(root):
    """Recheck previously stored quotes, not the model's score. Never use an abstract in place of full text."""
    manifest = load(root/'inputs.json')
    day = manifest['day']
    if not daily.valid_day(day):
        raise ValueError()
    audit = {int(k):v for k,v in load(root/'decisions.json').items()}
    rows = {r['id']:r for group in load(root/'groups.json')['groups'] for r in group}
    packets, material = [], {}
    for n,a in audit.items():
        if a.get('comparison') not in LEVELS[2:]:
            continue
        folder = root/str(n)
        if type(n) is not int or n<=0 or rows[n]['id']!=n or not daily.public_url(rows[n]['url']):
            raise ValueError()
        if not (folder/'result.json').is_file():
            if 'review' in a or a.get('selected'):
                raise ValueError('缺少已完成的稿件。')
            continue
        saved = load(folder/'result.json')
        row = dict(rows[n])
        row.update(load(root/f'source-{n}.json'))
        row['text'] = excerpt(row['text'],min(190000,manifest['policy']['max_article_bytes']))
        response = folder/('review-2.json' if (folder/'review-2.json').exists() else 'review-1.json')
        draft = json.loads(load(response)['choices'][0]['message']['content'])
        checks, omitted, source, _ = check_review(row,draft)
        if not any(c['quote'] for c in checks):
            a.update(reason='没有可核实的原文依据。',selected=False)
            continue
        old = saved if 'brief' in saved else None
        packets.append(packet(row,checks,old=old))
        material[n] = (row, draft, source, old)
        a.update(previously_selected=bool(old),selected=False,review=checks,unverified=omitted,
                 previous_reason=a.get('reason'),reason='等待终审。')
    return day,packets,material,audit


def notes(row, draft, source, checks):
    """Distil the previous full-text pass, retaining original passages, not a translated abstract."""
    excerpts = [v['quote'] for v in checks if v['quote']]
    quotes = list(draft['cells'].values()) + [draft.get('flow',{})] + draft.get('chart',{}).get('rows',[])
    for block in quotes:
        try:
            q = _quote(block.get('quote',''),source,512)
        except ValueError:
            continue
        if q and q not in excerpts:
            excerpts.append(q)
    data = {k:row[k] for k in ('kind','title','abstract','stars','stars_per_day','growth_basis','license',
                                 'files','code_urls','comment') if row.get(k)}
    data.update(excerpts=excerpts,review_notes=[v['reason'] for v in checks],
                draft={k:v for k,v in draft.items() if k!='review'})
    return data


def retitle(old, decision):
    """An already published brief is retained. Polish only its headline within the original evidence."""
    cell = old['brief']['cells'][0]
    try:
        title = _text(decision['title_zh'],40,chinese=True,display=True)
        lead = _text(decision['lead'],40,chinese=True,display=True)
        if cell['quote']:
            _grounded(title+' '+lead,_numbers(cell['quote']))
            old.update(title_zh=title,summary=lead)
            cell['text'] = lead
    except ValueError:
        pass
    return old


def run(args, provider=openai):
    day,packets,work,audit = drafts(args.first)
    policy, rates = load(args.policy),load(args.prices)
    model = rates['forecast']['standard']
    size = len(encode(packets))
    if not packets or size > 245000:
        raise ValueError('本期终审需能放在同一组。')
    # Estimated tokens for mixed Chinese/English. Pool reserves by the full UTF-8 byte count instead.
    estimate = price(rates,model,2500+size//2,0,1200+90*len(packets),0)
    lengths = [len(encode(notes(r,d,s,audit[n]['review']))) for n,(r,d,s,old) in work.items() if not old]
    per = price(rates,model,2200+sum(lengths)//max(1,len(lengths))//2,0,2400,0)
    print(f'送审 {sum(v.get("comparison") in LEVELS[2:] for v in audit.values())} 条，'
          f'同组终审 {len(packets)} 条，原有 {len(work)-len(lengths)} 份简读。'
          f'估计终审 {estimate/NANO:.3f} 美元，每份新增约 {per/NANO:.3f} 美元，'
          f'假设新入选 5–12 份约 {(estimate+5*per)/NANO:.2f}–{(estimate+12*per)/NANO:.2f} 美元。'
          f'本轮追加上限 {EXTRA:.2f} 美元。',flush=True)
    if not args.execute:
        print('仅估算，未联网、未写文件、未读取密钥。')
        return True
    if not args.pool or args.out.resolve().is_relative_to(args.first.resolve()):
        raise ValueError()
    root = args.out
    root.mkdir(mode=0o700,parents=True,exist_ok=True)
    if root.is_symlink() or root.stat().st_uid!=os.getuid() or root.stat().st_mode & 0o077:
        raise ValueError()
    issue = 'sample/digest/'+day
    with os.fdopen(os.open(root/'.lock',os.O_RDWR|os.O_CREAT|os.O_NOFOLLOW,0o600),'rb+') as lock:
        fcntl.flock(lock,fcntl.LOCK_NB|fcntl.LOCK_EX)
        inputs = dict(day=day,packets=packets,policy=policy)
        if (root/'inputs.json').exists():
            if load(root/'inputs.json')!=inputs:
                raise Unavailable('待比较条目或标准已变。')
        elif any(f.name!='.lock' for f in root.iterdir()):
            raise ValueError()
        else:
            write_json(root,'inputs.json',inputs)
        with closing(Pool(args.pool,args.prices,transport=provider)) as pool:
            if not (root/'limit.json').exists():
                write_json(root,'limit.json',dict(start=pool._bucket('issue',issue)[0]))
            start = load(root/'limit.json')['start']
            pool.limits['issue'] = min(start+amount(EXTRA),pool.limits['issue'])
            budget = dict(issue=issue)
            notice = ''
            missing = sum('未获取全文' in v.get('reason','') for v in audit.values())
            try:
                ordered = decide(pool,packets,budget,root,policy)
                todo = []
                for i,d in enumerate(ordered,1):
                    n = d['id']
                    a = audit[n]
                    a.update(final_rank=i,grade=d['grade'],defect=d['defect'],reason=d['reason'])
                    if d['grade'] in LEVELS[2:]:
                        todo.append(d)
                print(f'终审入选 {len(todo)} 条，按推荐顺序整理。',flush=True)
                write_json(root,'decisions.json',audit)
                for d in todo:
                    n = d['id']
                    a, (row,draft,source,old) = audit[n],work[n]
                    directory = root/str(n)
                    directory.mkdir(mode=0o700,exist_ok=True)
                    if not (directory/'result.json').exists():
                        if old:
                            result = retitle(old,d)
                        else:
                            data = notes(row,draft,source,a['review'])
                            try:
                                _,result = edit(pool,row,budget,directory,policy,data,draft['review'],d['grade'])
                            except ValueError:
                                a['edit_error'] = '简读两次未通过核对。'
                                notice = '部分入选稿件缺少可核实的简读。'
                                continue
                        result['grade'] = d['grade']
                        write_json(directory,'result.json',result)
                    a['selected'] = True
                    print('已整理',n,flush=True)
                    write_json(root,'decisions.json',audit)
            except Budget:
                notice = '已达预算，尚未完成的简读暂停。'
            except (KeyboardInterrupt,) + ERRORS:
                notice = '终审或编辑中断，请核对后用原命令续跑。'
            if missing:
                notice += f'上一轮 {missing} 条未取到全文，没有参评。'
            publish(root,day,[w[0] for w in work.values()],audit,notice)
            totals(pool,root,issue)
            print(f"本目录本轮累计 {(pool._bucket('issue',issue)[0]-start)/NANO:.4f} 美元。",flush=True)
            return not notice.startswith(('终审','已达','部分入选'))


def main():
    p = argparse.ArgumentParser(description='复用上轮全文审稿，仅做一次终审并给新入选条目写简读')
    p.add_argument('--first',type=Path,default=Path('sample/reading-1'))
    p.add_argument('--out',type=Path,default=Path('sample/reading-2'))
    p.add_argument('--policy',type=Path,default=QUALITY)
    p.add_argument('--prices',type=Path,default=PRICES)
    p.add_argument('--pool',type=Path)
    p.add_argument('--execute',action='store_true')
    args = p.parse_args()
    os.umask(0o077)
    try:
        return 0 if run(args) else 1
    except BlockingIOError:
        print('同一份样刊已有程序在写。',file=sys.stderr)
    except ERRORS:
        print('请核对原始审稿、独占输出目录和预算配置。',file=sys.stderr)
    return 1


if __name__ == '__main__':
    sys.exit(main())
