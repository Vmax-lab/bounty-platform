"""Balanced comparisons for a whole issue, with one independent run for disputed admissions."""
import json
from pathlib import Path

from bounty.daily_copy import _text
from bounty.daily_digest import DEFECTS, LEVELS
from daily_writer.cache import digest
from daily_writer.judge import SECURE, request, write_json
from daily_writer.schema import STRING, array, enum, obj, strict

RULES = Path(__file__).resolve().parent.parent/'bounty'/'daily-selection.json'
POLICY = json.loads(RULES.read_text(encoding='utf8'))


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
    # The schema, instructions and checks use the same vocabulary. A batch can mix all three kinds.
    rules = policy['kinds']
    kinds = {r['id']:r['kind'] for r in rows}
    if not set(kinds.values()) <= rules.keys():
        raise ValueError('候选类别不明。')
    changes = {'无':None}
    proofs = {'无':None}
    options = []
    for kind, rule in rules.items():
        if kind not in kinds.values():
            continue
        changes.update(dict.fromkeys(rule['change']))
        proofs.update(dict.fromkeys(rule['proof']))
        options.append(f"{kind} 的 change 可选{'、'.join(rule['change'])}，proof 可选{'、'.join(rule['proof'])}。")
    prompt = '\n'.join((SECURE,policy['selection'],policy['change'],policy['evidence'],
        *options,
        '以下为一部分随机顺序的匿名候选。逐篇独立审视后按推荐程度降序列出全部 id，每个出现一次。'
        'change 写价值，proof 写支持它的最强证据。两项都只能选本类选项或无，拿不准填无。'
        'undermined 表示疑点能推翻主结论。defect 只标有证据的硬伤。每个 id 都给理由。'))
    item = obj(id={'type':'integer'},grade=enum(*LEVELS),change=enum(*changes),proof=enum(*proofs),
               undermined={'type':'boolean'},defect=enum(*DEFECTS),reason=STRING)
    schema = strict('selection',obj(items=array(item,len(rows),len(rows))))
    raw = request(pool,budget,folder,'vote',prompt,schema,rows,1200+len(rows)*175)
    pending, votes = {r['id'] for r in rows}, {}
    for i,r in enumerate(raw['items']):
        n = r['id']
        if (type(n) is not int or n not in pending or r['grade'] not in LEVELS or r['change'] not in changes
                or r['proof'] not in proofs or r['defect'] not in DEFECTS or type(r['undermined']) is not bool):
            raise ValueError('比较结果不完整。')
        pending.remove(n)
        rule = rules[kinds[n]]
        wrong_kind = any(r[key]!='无' and r[key] not in rule[key] for key in ('change','proof'))
        supported = not wrong_kind and '无' not in (r['change'],r['proof'])
        recommended = r['defect']=='无' and r['grade'] in LEVELS[2:]
        passes = supported and not r['undermined'] and recommended
        # Don't validate discarded prose. A bad reason on this invalid ballot must
        # not strand other candidates sharing the same paid response.
        if wrong_kind or (not supported and recommended):
            reason = '没有给出本栏可核实的入选依据。'
        else:
            reason = _text(r['reason'],160,chinese=True)
        votes[n] = dict(r,passes=passes,position=(i+1)/len(rows),reason=reason)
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
