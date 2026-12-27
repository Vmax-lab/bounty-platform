"""Only the structured-output subset: objects with every key required, arrays, enums, nested anyOf."""
from bounty.daily_paper import BASIS, LABELS, QUICK

STRING = {'type': 'string'}
NUMBER = {'type': 'number'}


def obj(**fields):
    return dict(type='object', properties=fields, required=list(fields), additionalProperties=False)


def array(items, low=0, high=None):
    result = dict(type='array', items=items, minItems=low)
    if high is not None:
        result['maxItems'] = high
    return result


def enum(*names):
    return dict(type='string', enum=list(names))


def strict(name, schema):
    return dict(type='json_schema', json_schema=dict(name=name, strict=True, schema=schema))


def complete(value, schema):
    """Apply the requested shape before saving. Evidence and content checks still run per stage."""
    if 'anyOf' in schema:
        return any(complete(value, option) for option in schema['anyOf'])
    kind = schema['type']
    if kind == 'object':
        if not isinstance(value, dict):
            return False
        # The paper editor accepts missing empty layout slots on older, otherwise usable blocks.
        if 'refs' in schema['properties']:
            value = dict(heading='', quote='', refs=[]) | value
        if 'figures' in schema['properties'] and 'cells' in schema['properties']:
            # Optional figure suggestions must not discard a usable paid article.
            # assess() matches each actual suggestion to the paper and its caption.
            value = dict(value, figures=[])
        if value.get('type') == 'figure' and value.get('kind') != 'interactive':
            value = dict(fn='none', sliders=[], x_min=0, x_max=0, steps=[]) | value
        return all(key in value and complete(value[key], schema['properties'][key]) for key in schema['required'])
    if kind == 'array':
        return (isinstance(value, list) and schema.get('minItems', 0) <= len(value) <= schema.get('maxItems', len(value))
                and all(complete(item, schema['items']) for item in value))
    if kind == 'string':
        return isinstance(value, str) and ('enum' not in schema or value in schema['enum'])
    if kind == 'boolean':
        return type(value) is bool
    return type(value) is int or (kind == 'number' and type(value) is float)


def paper_schema(locations=None):
    attribution = dict(basis=enum(*BASIS), quote=STRING, refs=array(dict(type='integer', minimum=1, maximum=24), 0, 5))
    paragraph = obj(type=enum('paragraph'), heading=STRING, text=STRING, **attribution)
    formula = obj(type=enum('formula'), latex=STRING, symbols=array(obj(symbol=STRING, meaning=STRING), 1, 40),
                  intuition=STRING, **attribution)
    slider = obj(name=enum('a','b'), label=STRING, min=NUMBER, max=NUMBER, step=NUMBER, value=NUMBER)
    point = array(dict(anyOf=[STRING, NUMBER]), 2, 2)
    group = obj(name=STRING, points=array(point, 1, 80))
    # Three distinct type tags in the discriminated union. Each figure has only one applicable payload.
    figure = obj(type=enum('figure'), kind=enum('flow','line','scatter','distribution','bar','interactive'),
                 mode=enum('illustration','paper'), title=STRING, caption=STRING, quote=STRING,
                 steps=array(STRING, 0, 12), x_label=STRING, y_label=STRING, series=array(group, 0, 4),
                 fn=enum('none','linear','quadratic','gaussian'), x_min=NUMBER, x_max=NUMBER, sliders=array(slider, 0, 2))
    block = dict(anyOf=[paragraph, formula, figure])
    if locations:
        return obj(repairs=array(obj(location=enum(*locations), block=block), 1, len(locations)))
    section = obj(label=enum(*LABELS), blocks=array(block, 1, 12))
    quick = obj(label=enum(*QUICK), text=STRING, **attribution)
    return obj(title_zh=STRING, detail=obj(takeaway=STRING, sections=array(section, 4, 4), quick=array(quick, 3, 3)))
