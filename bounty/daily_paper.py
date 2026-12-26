"""Only validated editorial fields reach the page. No scripts, arbitrary chart functions or model-authored URLs."""
import json
import math
import re
from urllib.parse import urlsplit

from .daily_copy import SECTIONS, _grounded, _normal, _numbers, _text
from .daily_math import Formula

LABELS = SECTIONS['paper']
QUICK = ('关键数字', '局限', '代码与数据')
BASIS = {'claim': '论文声称', 'experiment': '实验结果', 'literature': '文献已有结论',
         'inference': '合理推断', 'uncertain': '不确定的猜测'}
SITES = ('arxiv.org', 'openreview.net', 'openaccess.thecvf.com', 'proceedings.mlr.press', 'aclanthology.org',
         'neurips.cc', 'ieee.org', 'dl.acm.org', 'nature.com', 'sciencedirect.com', 'link.springer.com',
         'doi.org', 'roboticsproceedings.org', 'pmlr.press', 'semanticscholar.org', 'science.org', 'aaai.org')


def valid_link(url):
    if not isinstance(url, str) or len(url) > 1000 or re.search(r'[\s\\\x00-\x1f]', url):
        return False
    try:
        u = urlsplit(url)
        return (u.scheme == 'https' and u.username is None and u.port in (None, 443) and u.hostname
                and any(u.hostname == s or u.hostname.endswith('.'+s) for s in SITES))
    except ValueError:
        return False


def reference(raw):
    if not isinstance(raw, dict) or not valid_link(raw.get('url')):
        raise ValueError('引用必须来自学术搜索结果。')
    return dict(title=_text(raw.get('title'), 360), url=raw['url'])


def _rows(value, low, high):
    if not isinstance(value, list) or not low <= len(value) <= high:
        raise ValueError('请检查精读各节、段落、图和符号表的数量。')
    return value


def _object(value):
    if not isinstance(value, dict):
        raise ValueError('请按结构提交每个段落。')
    return value


def _number(value):
    if type(value) not in (int, float) or not -1e12 <= value <= 1e12 or not math.isfinite(value):
        raise ValueError('图中请使用有限数字。')
    return value


def _figure(row, quote):
    kind, mode = row.get('kind'), row.get('mode')
    if (mode not in ('paper', 'illustration') or bool(quote) != (mode == 'paper')
            or kind not in ('flow', 'line', 'scatter', 'distribution', 'bar', 'interactive')):
        raise ValueError('请检查图类型及来源。论文图须带短引，示意图不带。')
    result = dict(type='figure', kind=kind, mode=mode, quote=quote, title=_text(row.get('title'), 90, display=True),
                  caption=_text(row.get('caption'), 400, display=True))
    if kind == 'flow':
        result['steps'] = [_text(s, 100, display=True) for s in _rows(row.get('steps'), 2, 12)]
    else:
        result.update(x_label=_text(row.get('x_label'), 64, display=True), y_label=_text(row.get('y_label'), 64, display=True))
        if kind == 'interactive':
            fn = row.get('fn')
            x0, x1 = _number(row.get('x_min')), _number(row.get('x_max'))
            if (mode != 'illustration' or fn not in ('linear', 'quadratic', 'gaussian') or x1 <= x0):
                raise ValueError('交互图请用白名单函数和递增区间。')
            sliders = []
            for name, raw in zip('ab', _rows(row.get('sliders'), 1, 2)):
                slider = _object(raw)
                lo, hi, step, value = [_number(slider.get(k)) for k in ('min', 'max', 'step', 'value')]
                if (slider.get('name') != name or not lo <= value <= hi or not 0 < step <= hi-lo
                        or (name == 'a' and fn == 'gaussian' and lo <= 0)):
                    raise ValueError('滑块须按 a、b 排列且默认值合法。')
                sliders.append(dict(name=name, label=_text(slider.get('label'), 60, display=True), min=lo, max=hi,
                                    step=step, value=value))
            result.update(fn=fn, x_min=x0, x_max=x1, sliders=sliders)
        else:
            series = []
            for raw in _rows(row.get('series'), 1, 4):
                group, points = _object(raw), []
                for pair in _rows(group.get('points'), 1, 80):
                    x, y = _rows(pair, 2, 2)
                    x = _text(x, 64) if kind in ('bar','distribution') else _number(x)
                    if kind == 'distribution' and _number(y) < 0:
                        raise ValueError('频数不能为负。')
                    points.append([x, _number(y)])
                series.append(dict(name=_text(group.get('name'), 80), points=points))
            result['series'] = series
    if quote:
        # A digit in a position, title, or caption is also a factual claim for a paper chart.
        _grounded(json.dumps(result, ensure_ascii=False), _numbers(quote))
    return result


def _formula(row):
    code = row.get('latex')
    formula = Formula(code)
    formula.row()
    explained, glossary = set(), []
    for raw in _rows(row.get('symbols'), 1, 40):
        entry = _object(raw)
        symbol = _text(entry.get('symbol'), 90)
        fragment = Formula(symbol)
        fragment.row()
        explained.update(fragment.letters)
        glossary.append(dict(symbol=symbol, meaning=_text(entry.get('meaning'), 200, display=True)))
    if formula.letters - explained:
        raise ValueError('符号表未覆盖全部字母和上下标，请逐项补全。')
    return dict(latex=code, symbols=glossary, intuition=_text(row.get('intuition'), 600, display=True))


def checker(source, references):
    originals = [_normal(source.get(k, '')) for k in ('title','abstract','text')]
    numbers = _numbers(' '.join(originals))

    def block(raw, quick=False):
        row = _object(raw)
        kind = 'quick' if quick else row.get('type')
        quote = _text(row.get('quote', ''), 500, quote=True)
        if quote and not any(_normal(quote) in original for original in originals):
            raise ValueError('短引在本篇原文中找不到。请逐字摘录。')
        if kind == 'figure':
            obj = _figure(row, quote)
            if quote:
                _grounded(quote, numbers)
            return obj
        basis = row.get('basis')
        if not isinstance(basis, str) or basis not in BASIS:
            raise ValueError('请给每个段落标明来历。')
        refs = [reference(s) for s in _rows(row.get('refs', []), 0, 5)]
        if (basis == 'literature' and not refs) or any(r not in references for r in refs):
            raise ValueError('文献引用须与本次网页搜索条目一致。无依据时标不确定。')
        if quote and basis not in ('claim','experiment'):
            raise ValueError('仅论文声称和实验结果可使用论文短引。')
        obj = dict(basis=basis, quote=quote, refs=refs)
        if kind == 'formula':
            obj.update(type=kind, **_formula(row))
            text = obj['intuition']
        elif kind in ('paragraph', 'quick'):
            text = _text(row.get('text'), 600 if quick else 2400, display=True)
            obj.update(text=text)
            if not quick:
                obj.update(type=kind)
                if row.get('heading'):
                    obj['heading'] = _text(row['heading'], 48, display=True)
                    _grounded(obj['heading'], numbers)
        else:
            raise ValueError('请选择段落、公式或图。')
        _grounded(text, numbers)
        if basis in ('claim', 'experiment'):
            _grounded(text, _numbers(quote))
        return obj

    return block, numbers


def validate(source, item):
    detail = _object(item.get('detail'))
    references = [reference(r) for r in _rows(item.get('search_sources', []), 0, 24)]
    block, numbers = checker(source, references)
    takeaway = _text(detail.get('takeaway'), 240, chinese=True, display=True)
    _grounded(takeaway, numbers)
    sections, quick = [], []
    for label, raw in zip(LABELS, _rows(detail.get('sections'), 4, 4)):
        if _object(raw).get('label') != label:
            raise ValueError('四节必须依次为研究问题、已有工作、核心直觉、方法。')
        blocks = [block(s) for s in _rows(raw.get('blocks'), 1, 12)]
        if blocks[0]['type'] != 'paragraph':
            raise ValueError('请从正文段落开始每节。')
        sections.append(dict(label=label, blocks=blocks))
    for label, raw in zip(QUICK, _rows(detail.get('quick'), 3, 3)):
        if _object(raw).get('label') != label:
            raise ValueError('请依次补充关键数字、局限、代码与数据。')
        quick.append(dict(label=label, **block(raw, True)))
    answer = dict(id=source['id'], detail=dict(takeaway=takeaway, sections=sections, quick=quick),
                  search_sources=references)
    omitted = detail.get('omitted',0)
    if type(omitted) is not int or not 0 <= omitted <= 64:
        raise ValueError('请核对未能核实的段落数量。')
    answer['detail']['omitted'] = omitted
    if len(json.dumps(answer, ensure_ascii=False, separators=(',', ':')).encode()) > 120 * 1024:
        raise ValueError('请将论文稿件缩短到 120 KiB 之内。')
    return answer
