"""Shared, stdlib-only checks. A number must belong to this item's source, not a neighbour or model example."""
import re
import unicodedata

BATCH = 6
RANK_LIMIT = 40
FEATURES = (('paper', 10), ('github', 2), ('news', 2))
SECTIONS = {
    'paper': ('研究问题', '已有工作', '核心直觉', '方法'),
    'github': ('用途', '可用性', '上手', '许可', '局限'),
    'news': ('发生了什么', '为什么重要', '还不确定的事'),
}
BASES = ('source', 'claim', 'experiment', 'inference')
NUMBER = re.compile(r'[-+]?(?:\d*?\.\d+|\d+)(?:[eE][+-]?\d+)?(?:\s*%)?')
CANNED = ('创新的方法', '提出了一种创新', '显著提升了性能', '具有广阔的应用前景', '里程碑式的突破', '开辟了新范式')


def spaced(value):
    """Editorial display only. Keep original quotes, identifiers, references and formulae verbatim."""
    return re.sub(r'(?<=[一-鿿])(?=[+\-−]?\d)|(?<=[\d%])(?=[一-鿿])', ' ', value)


def _text(value, limit, *, quote=False, chinese=False, display=False):
    if not isinstance(value, str) or len(value) > limit:
        raise ValueError('稿件缺少内容或超过字数。')
    text = ' '.join(value.replace('\x00', '').split())
    if quote:
        return text
    if not text or (chinese and not re.search('[一-鿿]', text)):
        raise ValueError('请用中文写清结论。')
    if any(c in text for c in CANNED) or re.search(r'<[a-zA-Z/!]|https?://|[*]{2}|[\x60]{3}', text, re.I):
        raise ValueError('请用具体的纯文字，不写链接、标记或套话。')
    if display:
        text = spaced(text)
        if len(text) > limit:
            raise ValueError('稿件排版后超过字数。')
    return text


def _normal(text):
    return ' '.join(unicodedata.normalize('NFKC', text).split())


def _numbers(text):
    # PDF/HTML math may spell 1,500 as 1{,}500. A JSON chart may omit a trailing .0.
    # Only normalize equivalent notation. Never infer % from a bare value, round, or remove minus.
    text = _normal(text).replace('−','-').replace(r'\%', '%').replace('{,}', ',')
    text = re.sub(r'(?<=\d),(?=\d{3}(?!\d))', '', text)
    # "21--35%" is a range, "near-100%" is an English compound. Neither denotes a negative value.
    text = re.sub(r'(?<=\d)--?(?=\d)', ' ', text)
    text = re.sub(r'\b(near|over|under|about|around)-(?=\d)', r'\1 ', text, flags=re.I)
    result = set()
    for raw in NUMBER.findall(text):
        raw = raw.replace(' ', '').lstrip('+')
        significand, e, exponent = raw.removesuffix('%').lower().partition('e')
        if '.' in significand:
            significand = significand.rstrip('0').rstrip('.')
        result.add((significand or '0') + e + exponent + ('%' if raw.endswith('%') else ''))
    return result


def _grounded(text, numbers):
    if not _numbers(text) <= numbers:
        raise ValueError('稿件中的数字找不到对应的原文。')


def validate(phase, source, item):
    """Only fields from the public feed are evidence. Ignore article IDs, URLs and tags."""
    number = source['id']
    if not isinstance(item, dict) or type(item.get('id')) is not int or item['id'] != number:
        raise ValueError('条目编号不对。')
    kind = source['kind']
    material = [source['title'], source['abstract']]
    if kind == 'github':
        material.extend(str(source[k]) for k in ('stars', 'stars_per_day', 'license') if source.get(k) is not None)
    if phase in ('brief', 'rerank', 'translate'):
        abstract = _text(item.get('abstract_zh'), 900, chinese=True, display=True)
        _grounded(abstract, _numbers(' '.join(material)))
        if phase == 'translate':
            return dict(id=number, abstract_zh=abstract)
    if phase in ('rerank', 'score'):
        if type(item.get('score')) is not int or not 0 <= item['score'] <= 100:
            raise ValueError('复评分数需要 0 到 100 的整数。')
        result = dict(id=number, score=item['score'])
        if phase == 'rerank':
            result['abstract_zh'] = abstract
        return result
    if phase == 'brief':
        title = _text(item.get('title_zh'), 80, chinese=True, display=True)
        summary = _text(item.get('summary'), 180, chinese=True, display=True)
        tags, score = item.get('tags'), item.get('score')
        if not isinstance(tags, list) or not 1 <= len(tags) <= 4 or type(score) is not int or not 0 <= score <= 100:
            raise ValueError('请提供方向标签和 0 到 100 的相关程度。')
        tags = list(dict.fromkeys(_text(t, 16) for t in tags))
        _grounded(' '.join([title, summary, *tags]), _numbers(' '.join(material)))
        return dict(id=number, title_zh=title, summary=summary, abstract_zh=abstract, tags=tags, score=score)

    if kind == 'paper':
        from .daily_paper import validate as validate_paper
        return validate_paper(source, item)
    detail = item.get('detail')
    sections = detail.get('sections') if isinstance(detail, dict) else None
    labels = SECTIONS[kind]
    if not isinstance(sections, list) or len(sections) != len(labels):
        raise ValueError('详解栏目不全。')
    originals = [_normal(s) for s in (*material, source['text'])]
    numbers = _numbers(' '.join(originals))
    takeaway = _text(detail.get('takeaway'), 180, chinese=True, display=True)
    _grounded(takeaway, numbers)
    clean = []
    for label, section in zip(labels, sections):
        if (not isinstance(section, dict) or section.get('label') != label
                or section.get('basis') not in BASES):
            raise ValueError('详解缺少栏目或依据类型。')
        basis = section['basis']
        text = _text(section.get('text'), 600, display=True)
        quote = _text(section.get('quote', ''), 300, quote=True)
        if quote and not any(_normal(quote) in original for original in originals):
            raise ValueError('短引在这条材料里找不到。')
        if (text == '文中没有' or basis == 'inference') and quote:
            raise ValueError('推断和未披露的内容不要附原文短引。')
        _grounded(text, numbers)
        if basis != 'inference':
            _grounded(text, _numbers(quote))
        clean.append(dict(label=label, basis=basis, text=text, quote=quote))
    return dict(id=number, detail=dict(takeaway=takeaway, sections=clean))
