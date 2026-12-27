"""One-minute reads. Only the editorial verdict and a short, grounded report leave the review queue."""
import json
import math
from pathlib import Path

from . import daily, daily_figures, daily_links
from .daily_copy import _grounded, _normal, _numbers, _text

QUALITY = Path(__file__).with_name('daily-quality.json')
POLICY = json.loads(QUALITY.read_text(encoding='utf8'))
LEVELS = ('不上', '一般', '值得看', '必看')
BASIS = ('claim', 'experiment', 'inference', 'uncertain')
RUBRIC = {
    'paper': ('问题的重要性', '方法的新意', '实验的扎实程度', '结论的可信度', '可复现性'),
    'github': ('问题的重要性', '技术差异', '可运行证据', '效果的可信度', '可复用性'),
    'news': ('研究影响', '新信息', '一手证据', '可信度', '行动价值'),
}
LEAD = ('one', '一句话', 40)
FACT_CELLS = frozenset(('one', 'what'))
CELLS = {
    'paper': (LEAD, ('why', '为什么选它', 60), ('problem', '卡在哪', 80), ('limits', '别全信', 80),
              ('use', '对我们有什么用', 60), ('access', '权重与数据', 60)),
    'github': (LEAD, ('why', '为什么火', 60), ('start', '怎么上手', 80),
               ('license', '许可', 60), ('limits', '局限', 80)),
    'news': (LEAD, ('what', '发生了什么', 80), ('why', '为什么重要', 80), ('limits', '还不确定的', 80)),
}


def links(row):
    original = daily.public_url(row['url'])
    if not original:
        return []
    result = [dict(name='原文' if row['kind'] != 'github' else '仓库', url=original)]
    if row['kind'] == 'paper':
        for url in row.get('code_urls', []):
            url = daily.public_url(url)
            if url and url not in {v['url'] for v in result}:
                result.append(dict(name='代码' if url.startswith('https://github.com/') else '项目页', url=url))
                if len(result) >= 4:
                    break
    return result


def _basis(obj):
    if obj.get('basis') not in BASIS:
        raise ValueError('请标注来历。')
    return obj['basis']


def _quote(value, source, limit=360):
    q = _text(value, limit, quote=True)
    # Match exact original wording, including case in symbols and proper names.
    if q and _normal(q) not in source and q.partition(' ')[0].lower() in ('it','the','we','a','an','this','our'):
        adjusted = q[0].swapcase()+q[1:]
        if _normal(adjusted) in source:
            return adjusted
    if q and (len(q) < 4 or _normal(q) not in source):
        raise ValueError('短引不是这篇里的连续原文。')
    return q


def _sentence(value, n, numbers, chinese=True):
    text = _text(value, n, chinese=chinese, display=True)
    _grounded(text, numbers)
    return text


def _chart(raw, source, numbers):
    if not raw or not raw.get('rows'):
        return None
    if not 2 <= len(raw['rows']) <= 4 or type(raw.get('higher')) is not bool:
        raise ValueError('对比要有两到四组同一指标。')
    rows = []
    unit = _text(raw['unit'], 16)
    for item in raw['rows']:
        quote = _quote(item['quote'], source)
        v = item['value']
        if type(v) not in (int, float) or not math.isfinite(v) or abs(v)>1e12:
            raise ValueError('图表数值不正确。')
        # A model identifier may occur in the method section, outside the sentence with its result.
        label = _text(item['label'], 48)
        if _normal(label) not in source or label in ('甲策略','乙策略','本文','基线'):
            raise ValueError('请照抄论文中对应方法或实验组的名字。')
        _grounded(str(v) + ('%' if unit in ('%', '％') else ''), _numbers(quote))
        rows.append(dict(label=label, value=v, quote=quote))
    if len({r['label'] for r in rows}) != len(rows):
        raise ValueError('对比组重复。')
    return dict(label=_sentence(raw['label'], 48, numbers, False), unit=unit, higher=raw['higher'],
                rows=rows, basis='experiment')


def check_review(row, raw):
    """A private reviewer can quote a longer exact passage than a one-minute reading cell."""
    kind = row['kind']
    material = '\n'.join(str(row.get(k) or '') for k in
                         ('title', 'abstract', 'text', 'comment', 'stars', 'stars_per_day', 'license'))
    source = _normal(material)
    numbers = _numbers(source)
    if len(raw['review']) != 5:
        raise ValueError('审稿缺项。')
    reviews, omitted = [], 0
    for label, criterion in zip(RUBRIC[kind], raw['review']):
        score = criterion['score']
        if type(score) is not int or not 0 <= score <= 4:
            raise ValueError('每项打分范围为 0 到 4。')
        try:
            quote = _quote(criterion['quote'], source, 512)
            reason = _sentence(criterion['reason'], 140, numbers)
        except ValueError:
            quote, reason = '', '原文依据未核实。'
            omitted += 1
        reviews.append(dict(label=label, score=score if quote else min(1, score), reason=reason, quote=quote))
    return reviews, omitted, source, numbers


def illustrations(row, choices):
    """A caption is optional. Bad captions cannot reject a verified paper or supply links."""
    selected = []
    originals = {f['label']: f for f in daily_figures.verified(row.get('url'), row.get('figures'))}
    for choice in choices[:2] if isinstance(choices, list) else ():
        try:
            original = originals[choice['label']]
            caption = _text(choice['caption'], 90, chinese=True)
            _grounded(caption, _numbers(original['caption']))
        except (TypeError, KeyError, ValueError):
            continue
        selected.append(dict(original,caption=caption))
        del originals[choice['label']]
    return selected


def assess(row, raw, policy, *, verdict=None, named=False):
    """The last comparison decides. Old sample replays without a verdict keep the original threshold."""
    kind = row['kind']
    reviews, omitted, source, numbers = check_review(row, raw)
    total = sum(x['score'] for x in reviews)
    level = 3 if total >= policy['important'] else 2 if total >= policy['worthwhile'] else int(total >= 9)
    if (min(x['score'] for x in reviews[2:4]) < policy['minimum_evidence']
            or sum(bool(x['quote']) for x in reviews) < policy['minimum_quotes']):
        level = min(level, 1)
    if verdict is not None:
        level = LEVELS.index(verdict)
    audit = dict(review=reviews, grade=LEVELS[level], points=total)
    if level < 2:
        return dict(audit, reason=min(reviews, key=lambda x:x['score'])['reason'])
    title = _sentence(raw['title_zh'], 80, numbers)
    if verdict is not None:
        conclusion = title
        if named:
            name, _, conclusion = title.partition('：')
            if (not name.strip() or not conclusion.strip() or '：' in conclusion
                    or any(x in title for x in ('机器人团队','建图者','视频评测者'))):
                raise ValueError('请按名字加全角冒号和主要结论写标题。')
            if raw['cells']['one']['text'].strip('。 ') in (title.strip('。 '),conclusion.strip('。 ')):
                raise ValueError('一句话请补充条件或代价，避免重复标题。')
        _grounded(conclusion, _numbers(raw['cells']['one']['quote']))
    tags = [_sentence(v, 20, numbers, False) for v in raw['tags']]
    if not 1 <= len(tags) <= 4:
        raise ValueError('请给出方向。')
    cells = []
    for key, label, size in CELLS[kind]:
        item = raw['cells'][key]
        if named and key in FACT_CELLS and item['basis'] not in ('claim','experiment'):
            raise ValueError('一句话和资讯事实都要有本条原文短引支持。')
        try:
            text = _sentence(item['text'], size, numbers)
            quote = _quote(item['quote'], source)
            basis = _basis(item)
            if basis in ('claim', 'experiment'):
                if not quote:
                    raise ValueError('原文声称或实验结果须有引文。')
                _grounded(text, _numbers(quote))
        except ValueError:
            if key in ('one', 'why'):
                raise ValueError('一句话或入选理由需缩短并核准引文数字。') from None
            if named and key in ('problem', 'what'):
                raise ValueError('请核准论文的问题背景或资讯事实，缩短并保留原文证据。') from None
            omitted += 1
            basis, text, quote = 'uncertain', '未能核实。', ''
        cells.append(dict(key=key, label=label, text=text, basis=basis, quote=quote))
    if named and _numbers(conclusion) and not cells[0]['quote']:
        raise ValueError('标题数字要有一句话中的原句支持。')
    flow = chart = None
    if kind != 'news':
        f = raw['flow']
        if not 3 <= len(f['steps']) <= 5 or any(type(s['new']) is not bool for s in f['steps']):
            raise ValueError('流程需要三到五步。')
        steps = [dict(text=_sentence(s['text'], 65, numbers), new=s['new']) for s in f['steps']]
        if kind == 'paper' and not any(s['new'] for s in steps):
            raise ValueError('请标出新方法所在步骤。')
        start, end = _sentence(f['input'], 55, numbers), _sentence(f['output'], 55, numbers)
        basis = _basis(f)
        try:
            quote = _quote(f.get('quote', ''), source)
            if basis in ('claim', 'experiment') and not quote:
                raise ValueError('流程中的论文结论需要原句。')
            _grounded(' '.join([start, end, *(s['text'] for s in steps)]), _numbers(quote))
        except ValueError:
            basis, quote, omitted = 'uncertain', '', omitted+1
        flow = dict(input=start, output=end, steps=steps, basis=basis, quote=quote)
    note = ''
    if kind == 'paper':
        try:
            chart = _chart(raw['chart'], source, numbers)
            if not chart:
                note = '论文没有给出可直接比较的同口径数据。'
        except ValueError:
            note, omitted = '对比组名称、数值或引文未能核实，已去掉。', omitted+1
    brief = dict(kind=kind, cells=cells, flow=flow, chart=chart, chart_note=note, links=links(row), omitted=omitted)
    if kind == 'paper' and row.get('figures'):
        brief['figures'] = illustrations(row, raw.get('figures'))
    return dict(audit, title_zh=title, tags=list(dict.fromkeys(tags)), summary=cells[0]['text'],
                brief=brief, reason=cells[1]['text'])


def prose(brief):
    """Plain text for the operator's offline reading copy and the library's search index."""
    out = []
    for cell in brief['cells']:
        out.append(cell['label'] + '　' + cell['text'])
        if cell['quote']:
            out.append('　“'+cell['quote']+'”')
        if cell['key'] == 'problem' or (cell['key']=='why' and brief['kind']=='github'):
            flow = brief['flow']
            if flow:
                out += ['输入　'+flow['input']]
                out += [str(i)+'. '+('【新】' if s['new'] else '')+s['text'] for i,s in enumerate(flow['steps'],1)]
                out += ['输出　'+flow['output']]
        if cell['key'] == 'problem':
            chart = brief['chart']
            if chart:
                out += ['效果　'+chart['label']+'（'+('越高越好' if chart['higher'] else '越低越好')+'）']
                out += [f"{r['label']}　{r['value']} {chart['unit']}　“{r['quote']}”" for r in chart['rows']]
            else:
                out.append(brief['chart_note'])
    out.extend(link['name']+'　'+link['url'] for link in daily_links.visible(brief)['links'])
    if brief['omitted']:
        out.append(f"有 {brief['omitted']} 处没能核实，已去掉。")
    return '\n'.join(out)


def packet(row, review, *, old=None):
    """Short, source-local notes for comparison. Do not anchor the decision on preliminary scores."""
    evidence, caveat = review[2],review[3]
    out = dict(id=row['id'],kind=row['kind'],title=row['title'],problem=review[0]['reason'][:100],
               method=review[1]['reason'][:100],test=evidence['reason'],concern=caveat['reason'],
               access=review[4]['reason'][:100],evidence=(evidence['quote'] or caveat['quote'])[:320])
    if old:
        out['published'] = dict(title=old['title_zh'],**old['brief']['cells'][0])
    return out


DEFECTS = ('无','结论缺证','对比不公','数据泄漏','夸大')


def examine(row, raw):
    """Confirm the basis of a veto or a recommendation against this article, before the group vote."""
    review, omitted, source, numbers = check_review(row,raw)
    defect = raw['defect']
    if defect not in DEFECTS:
        raise ValueError('请指出具体硬伤，没有确切证据就填无。')
    notes = {}
    for key in ('strength','doubt'):
        item = raw[key]
        text = _sentence(item['reason'],120,numbers)
        quote = _quote(item['quote'],source,512)
        if (key=='strength' or defect!='无') and not quote:
            raise ValueError('入选证据和否决依据都要来自原文。')
        _grounded(text,_numbers(quote))
        notes[key] = dict(reason=text,quote=quote)
    return dict(review=review,defect=defect,unverified=omitted,**notes)


def ballot(row, audit):
    """Only text and checked evidence. Neither earlier grades nor investigators are voting signals."""
    return dict(id=row['id'],kind=row['kind'],title=row['original_title'],
                problem=audit['review'][0]['reason'][:100],method=audit['review'][1]['reason'][:100],
                test=audit['strength']['reason'],evidence=audit['strength']['quote'][:320],
                concern=audit['doubt']['reason'],caveat=audit['doubt']['quote'][:200])
