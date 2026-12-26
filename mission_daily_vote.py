"""Balanced comparisons for a whole issue, with one independent run for disputed admissions."""
import json
from pathlib import Path

from bounty.daily_copy import _text
from bounty.daily_digest import DEFECTS, LEVELS
from mission_daily_cache import digest
from mission_daily_judge import SECURE, request, write_json
from mission_daily_schema import STRING, array, enum, obj, strict

RULES = Path(__file__).with_name('bounty')/'daily-selection.json'
POLICY = json.loads(RULES.read_text(encoding='utf8'))
CHANGES = ('换基线','换训练方法','换数据来源','推翻常见看法','立即可用的数据或工具','无')
EVIDENCE = ('真机','多场景','强基线','无')


def shuffled(root, ids, previous, seed):
    path = root/'order.json'
    if path.is_file():
        order = json.loads(path.read_bytes())
        if sorted(order)!=sorted(ids):
            raise ValueError('比较材料已变。')
    else:
        order = sorted(ids, key=lambda n: digest([seed, n]))
        if len(order)>1 and order==previous:
            order = order[1:]+order[:1]
        write_json(root,path.name,order)
    return order


def vote(pool, budget, folder, rows, policy):
    prompt = '\n'.join((SECURE,policy['selection'],policy['change'],policy['evidence'],
        '以下为一部分随机顺序的匿名候选。逐篇独立审视后按推荐程度降序列出全部 id，每个出现一次。'
        'change 是对同行的实际改变，proof 是支持这一改变的最强证据，undermined 表示疑点能推翻主结论。'
        '不知道是否有足够支持就选无。defect 只标有证据的硬伤。每个 id 都给理由。'))
    item = obj(id={'type':'integer'},grade=enum(*LEVELS),change=enum(*CHANGES),proof=enum(*EVIDENCE),
               undermined={'type':'boolean'},defect=enum(*DEFECTS),reason=STRING)
    schema = strict('selection',obj(items=array(item,len(rows),len(rows))))
    raw = request(pool,budget,folder,'vote',prompt,schema,rows,1200+len(rows)*175)
    pending, votes = {r['id'] for r in rows}, {}
    for i,r in enumerate(raw['items']):
        n = r['id']
        if (type(n) is not int or n not in pending or r['grade'] not in LEVELS or r['change'] not in CHANGES
                or r['proof'] not in EVIDENCE or r['defect'] not in DEFECTS or type(r['undermined']) is not bool):
            raise ValueError('比较结果不完整。')
        pending.remove(n)
        passes = (r['change']!='无' and r['proof']!='无' and not r['undermined']
                  and r['defect']=='无' and r['grade'] in LEVELS[2:])
        votes[n] = dict(r,passes=passes,position=(i+1)/len(rows),reason=_text(r['reason'],160,chinese=True))
    if pending:
        raise ValueError('比较结果缺少条目。')
    return votes


def rounds(pool, rows, budget, root, policy=POLICY, *, record=False, checkpoints=None):
    """Send neither prior votes nor admission scores. A 41-item set splits into 21 and 20."""
    candidates = {r['id']:r for r in rows}
    if not rows or len(candidates)!=len(rows):
        raise ValueError('请提供可区分的候选。')
    trail = {n:[] for n in candidates}
    ids, last = list(candidates), []
    seed = checkpoints.key if checkpoints else digest([rows, policy])
    for i in range(3):
        if i==2:
            ids = [n for n,v in trail.items() if v[0]['passes']!=v[1]['passes']]
            if not ids:
                break
        folder = root/f'pass-{i+1}'
        folder.mkdir(parents=True,mode=0o700,exist_ok=True)
        last = shuffled(folder, ids, last, [seed, i])
        count = (len(ids)+39)//40
        for j in range(count):
            one = folder/str(j+1)
            one.mkdir(mode=0o700,exist_ok=True)
            batch = [candidates[n] for n in last[j::count]]
            def collect():
                return list(vote(pool, budget, one, batch, policy).values())

            if checkpoints:
                votes = checkpoints.run(f'pass-{i+1}-{j+1}', collect)
                # Persist a valid in-flight reply even if this renewal finds a replacement.
                budget['before_charge']()
            else:
                votes = collect()
            for v in votes:
                trail[v['id']].append(v)
        yield None  # When multiple groups are active, finish this pass for all before the next one.
    results = []
    for n,all_votes in trail.items():
        win = sum(r['passes'] for r in all_votes)>=2
        same = [r for r in all_votes if r['passes']==win]
        best = min(same,key=lambda r:r['position'])
        fault = next((r for r in same if r['defect']!='无'),None)
        grade = '必看' if sum(r['grade']=='必看' for r in same)>=2 else '值得看'
        if not win:
            grade = '不上' if fault or any(r['grade']=='不上' for r in same) else '一般'
        order = (-LEVELS.index(grade),len(all_votes),sum(r['position'] for r in same)/len(same),n)
        decision = dict(id=n,grade=grade,reason=(fault or best)['reason'],defect=(fault or best)['defect'])
        if record:
            decision['votes'] = all_votes
        results.append((order,decision))
    yield results


def select(*args, **kwargs):
    results = next(result for result in rounds(*args, **kwargs) if result is not None)
    return [d for _,d in sorted(results)]
