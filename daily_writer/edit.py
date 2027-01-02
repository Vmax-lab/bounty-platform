"""Repair only invalid parts of an article. Nothing unverified is promoted to a fact."""
import re

from bounty.daily_copy import _grounded, _normal, _numbers, _text
from bounty.daily_paper import LABELS, QUICK, checker, validate


def _typed(raw, sources):
    if not isinstance(raw, dict):
        raise ValueError('该块缺少字段。')
    b = dict(raw)
    if not b.get('text') and isinstance(b.get('content'), str):
        b['text'] = b['content']
    if b.get('type') not in ('formula','figure','paragraph'):
        if 'latex' in b:
            b['type'] = 'formula'
        elif 'kind' in b:
            b['type'] = 'figure'
        elif b.get('text'):
            b['type'] = 'paragraph'
    if b.get('type') == 'formula':
        code = b.get('latex')
        if isinstance(code, str):
            b['latex'] = code.strip().strip('$').strip()
    if b.get('type') != 'figure':
        ids = b.get('refs', [])
        if not isinstance(ids, list) or any(type(i) is not int or not 1 <= i <= len(sources) for i in ids):
            raise ValueError('文献引用不在本次检索结果中。')
        b['refs'] = [sources[i-1] for i in ids]
    return b


def review(paper, sources, draft, replacements=None):
    """Return a checked article, only its bad blocks, editor notes and missing bodies."""
    check, numbers = checker(paper, sources)
    replacements = replacements or {}
    problems, notes, missing = [], [], []
    detail = draft.get('detail') if isinstance(draft,dict) else None
    if not isinstance(detail, dict):
        return None, [], ['精读缺少正文。'], list(LABELS)

    def verify(path, raw, quick=False, length=0):
        replacement = replacements.get(path)
        value = replacement if isinstance(replacement, dict) else raw
        try:
            if length:
                text = _text(value.get('text') if isinstance(value,dict) else value, length, chinese=True, display=True)
                _grounded(text, numbers)
                result = text
            else:
                normalized = _typed(value, sources)
                quote = normalized.get('quote')
                trimmed = False
                if (isinstance(quote,str) and 500 < len(quote) <= 1000 and
                        any(_normal(quote) in _normal(paper.get(k,'')) for k in ('title','abstract','text'))):
                    # Shorten only at sentence boundaries and re-check the exact remaining evidence.
                    boundaries = [m.end() for m in re.finditer(r'[.?!。！？](?=\s)',quote) if m.end()<=500]
                    if boundaries:
                        normalized['quote'] = quote[:boundaries[-1]]
                        trimmed = True
                result = check(normalized, quick)
                if trimmed or (not replacement and not quick and
                        (value.get('type') != result['type'] or value.get('latex') != result.get('latex'))):
                    notes.append(path + '的排版格式已在本机修正。')
            if replacement:
                notes.append(path + '已单独修订并通过核对。')
            return result
        except (ValueError,TypeError,AttributeError,KeyError) as error:
            reason = str(error) if type(error) is ValueError else '内容格式不对。'
            problems.append(dict(location=path, reason=reason, original=raw))

    def find(rows, label):
        if isinstance(rows,list):
            return next((r for r in rows if isinstance(r,dict) and r.get('label') == label), {} )
        return {}

    title = verify('标题', draft.get('title_zh'), length=80) or '论文精读'
    takeaway = verify('一句话结论', detail.get('takeaway'), length=240)
    sections, quick = [], []
    for label in LABELS:
        group = find(detail.get('sections'), label)
        blocks = group.get('blocks')
        blocks = blocks[:12] if isinstance(blocks,list) and blocks else [None]
        good = []
        for index, b in enumerate(blocks,1):
            part = verify(f'{label}第{index}块', b)
            if part:
                if label=='方法' and part['type']=='paragraph' and not part.get('heading'):
                    # Earlier drafts put stage headings in the first sentence.
                    match = re.fullmatch(r'((?:阶段\s*[一二三四五六七八九十\d]+|第\s*[一二三四五六七八九十\d]+\s*步)[，：、 ][^。]{1,34})。\s*(.+)',part['text'])
                    if match:
                        part.update(heading=match[1],text=match[2])
                good.append(part)
        first = next((i for i,b in enumerate(good) if b['type']=='paragraph'), None)
        if first is None:
            missing.append(label)
        elif first:
            good.insert(0,good.pop(first))
        sections.append(dict(label=label, blocks=good))
    for label in QUICK:
        raw = find(detail.get('quick'),label)
        piece = verify(label, raw, quick=True)
        if not piece:
            piece = dict(basis='uncertain', text='没有足够依据，暂不能确认。', quote='', refs=[])
        quick.append(dict(label=label, **piece))
    for issue in problems:
        path = issue['location']
        action = ('已标为不确定' if path in QUICK else '已改用提示文字'
                  if path in ('标题','一句话结论') else '已移除')
        notes.append(path + '未通过核对，' + action + '。' + issue['reason'])
    if missing:
        return None, problems, notes, missing
    detail = dict(takeaway=takeaway or '一句话结论未能核实，请以各节的依据为准。', sections=sections, quick=quick)
    detail['omitted'] = len(problems)
    result = validate(paper, dict(detail=detail, search_sources=sources))
    return (title, result), problems, notes, []


def relevant_text(paper, problems, limit=10000):
    """Short source windows, never a re-submission of the good parts of the generated article."""
    text = paper['text']
    snippets = []
    for issue in problems:
        row = issue['original']
        if not isinstance(row,dict):
            continue
        quote = str(row.get('quote','')).strip()
        needles = ([quote[:36],quote[-32:]] if len(quote) >= 8 else [])
        needles += sorted(_numbers(str(row.get('text',''))),key=len,reverse=True)[:5]
        start = next((text.find(q) for q in needles if q and q in text), -1)
        if start>=0:
            snippets.append(text[max(0,start-350):start+700])
    return '\n[…]\n'.join(dict.fromkeys(snippets)).encode()[:limit].decode('utf-8','ignore')
