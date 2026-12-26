"""任务说明、成果、讨论、寄合和手帳的正文：先整段转义，再认一小部分 Markdown（标题、粗体、列表、引用、表格、
代码、链接），外加 #12 这样的任务编号。其余原样显示，不认 HTML，链接只认 http 和 https。"""
import re
from flask import current_app, g, has_request_context, url_for
from markupsafe import Markup, escape

from .db import connect
from .private import see

FENCE = re.compile(r'^```[^\n`]*\n(.*?)(?:^```[ \t]*$|\Z)', re.M | re.S)
HEADING = re.compile(r'^(#{1,6})[ \t]+(.+?)[ \t#]*$')
BULLET = re.compile(r'^([ \t]*)(?:[-*+•]|(\d{1,3})[.)、])[ \t]+(.*)$')
RULE = re.compile(r'^[ \t]*([-*_])(?:[ \t]*\1){2,}[ \t]*$')
TABLE_LINE = re.compile(r'^[ \t]*\|?[ \t]*:?-{2,}:?[ \t]*(?:\|[ \t]*:?-{2,}:?[ \t]*)*\|?[ \t]*$')
INLINE = re.compile(
    r'`(?P<code>[^`\n]+)`'
    r'|\[(?P<label>[^\]\n]+)\]\((?P<href>https?://[^\s()]+(?:\([^\s()]*\)[^\s()]*)*)\)'
    r'|(?P<url>https?://[^\s<>"\'`|，。；：！？、（）「」【】]+)'
    r'|\*\*(?P<bold>[^*\n]+(?:\*[^*\n]+)*)\*\*'
    r'|\[(?P<inner>[^\]\n]+)\]\(/library/(?P<page>\d{1,6})\)'
    r'|[\[【](?P<from>资料|任务|手帳|寄合)[ \t]*#?(?P<doc>\d{1,6})[\]】]'
    r'|(?<![A-Za-z0-9_&#.\-])#(?P<task>\d{1,6})(?![A-Za-z0-9_])')
CITED = re.compile(r'(?<![A-Za-z0-9])(?:PR|MR|issue|pull|commit)s?[ \t]*(?:#\d+[ \t]*[、,，/和及～~\-–]*[ \t]*)*$', re.I)
WHERE = {'资料': ('library.show', 'doc_id'), '任务': ('detail', 'task_id'), '手帳': ('notes.go', 'note_id'), '寄合': ('talk.thread', 'topic_id')}
FOLD_CHARS, FOLD_LINES = 420, 12
POINT_CHARS = 56


def _titles():
    """#12 只有真有这个任务才变成链接：一次请求里第一次碰到编号时查一遍标题。"""
    if not has_request_context():
        return {}
    if 'task_titles' not in g:
        with connect(current_app.config['DATABASE']) as db:
            g.task_titles = {row[0]: row[1] for row in db.execute(
                f"SELECT id,title FROM tasks t WHERE deleted_at IS NULL AND {see(db, g.user['id'] if g.get('user') else None)}")}
    return g.task_titles


def _link(href, label):
    return Markup('<a href="{}" target="_blank" rel="noopener noreferrer">{}</a>').format(href, label)


def inline(text):
    out, last = [], 0
    for found in INLINE.finditer(text):
        out.append(escape(text[last:found.start()]))
        last = found.end()
        if found['code'] is not None:
            out.append(Markup('<code>{}</code>').format(found['code']))
        elif found['href']:
            out.append(_link(found['href'], found['label']))
        elif found['url']:
            url = found['url'].rstrip('.,;:!?)')
            last = found.start() + len(url)
            out.append(_link(url, url if len(url) <= 64 else url[:63] + '…'))
        elif found['bold'] is not None:
            out.append(Markup('<strong>{}</strong>').format(inline(found['bold'])))
        elif found['doc'] or found['page']:   # 资料里的双链，和图书管理员标的出处
            end, key = WHERE[found['from'] or '资料']
            words = found['inner'] or f"[{found['from']} {found['doc']}]"
            out.append(Markup('<a class="tref" href="{}">{}</a>').format(url_for(end, **{key: int(found['doc'] or found['page'])}), words)
                       if has_request_context() else escape(words))
        else:
            number, titles = int(found['task']), _titles()
            # 「PR #190」「issue #3」说的是代码仓库，不是这里的任务
            if number in titles and not CITED.search(text[:found.start()]):
                out.append(Markup('<a class="tref" href="{}" title="{}">#{}</a>').format(
                    url_for('detail', task_id=number), titles[number], number))
            else:
                out.append(escape(found.group(0)))
    out.append(escape(text[last:]))
    return Markup('').join(out)


def _cells(line):
    line = line.strip()
    line = line[1:] if line.startswith('|') else line
    line = line[:-1] if line.endswith('|') else line
    return [cell.strip() for cell in re.split(r'(?<!\\)\|', line)]


def _table(rows):
    head, body = _cells(rows[0]), [_cells(row) for row in rows[2:]]
    line = lambda tag, cells: Markup('<tr>{}</tr>').format(
        Markup('').join(Markup(f'<{tag}>{{}}</{tag}>').format(inline(cell)) for cell in cells))
    return Markup('<div class="rt-table"><table><thead>{}</thead><tbody>{}</tbody></table></div>').format(
        line('th', head), Markup('').join(line('td', (row + [''] * len(head))[:len(head)]) for row in body))


def _items(rows):
    """缩进的列表项收成一层嵌套；再深的也并到第二层。"""
    base = min(len(row[0].expandtabs(4)) for row in rows)
    tag = 'ol' if rows[0][1] else 'ul'
    out, index = [], 0
    while index < len(rows):
        text, inner = rows[index][2], []
        index += 1
        while index < len(rows) and len(rows[index][0].expandtabs(4)) > base + 1:
            inner.append(rows[index])
            index += 1
        out.append(Markup('<li>{}{}</li>').format(
            Markup('<br>').join(inline(part) for part in text.split('\n')), _items(inner) if inner else ''))
    start = Markup(' start="{}"').format(int(rows[0][1])) if rows[0][1] and int(rows[0][1]) != 1 else ''
    return Markup(f'<{tag}{{}}>{{}}</{tag}>').format(start, Markup('').join(out))


def _blocks(text):
    lines, out, para, index = text.split('\n'), [], [], 0

    def flush():
        if para:
            out.append(Markup('<p>{}</p>').format(Markup('\n').join(inline(line) for line in para)))
            para.clear()

    while index < len(lines):
        line = lines[index]
        heading, bullet = HEADING.match(line), BULLET.match(line)
        if not line.strip():
            flush()
        elif heading:
            flush()
            out.append(Markup('<h{0}>{1}</h{0}>').format(4 if len(heading[1]) < 3 else 5, inline(heading[2])))
        elif '|' in line and index + 1 < len(lines) and '|' in lines[index + 1] and TABLE_LINE.match(lines[index + 1]):
            flush()
            end = index + 2
            while end < len(lines) and '|' in lines[end] and lines[end].strip():
                end += 1
            out.append(_table(lines[index:end]))
            index = end
            continue
        elif RULE.match(line):
            flush()
            out.append(Markup('<hr>'))
        elif bullet:
            flush()
            rows = []
            while index < len(lines):
                found = BULLET.match(lines[index])
                if found and not RULE.match(lines[index]):
                    rows.append([found[1], found[2], found[3]])
                elif lines[index].strip() and lines[index][:1] in ' \t' and rows:   # 列表项折行写的后半句
                    rows[-1][2] += '\n' + lines[index].strip()
                else:
                    break
                index += 1
            out.append(_items(rows))
            continue
        elif line.lstrip().startswith('>'):
            flush()
            quote = []
            while index < len(lines) and lines[index].lstrip().startswith('>'):
                quote.append(lines[index].lstrip()[1:].removeprefix(' '))
                index += 1
            out.append(Markup('<blockquote>{}</blockquote>').format(Markup('<br>').join(inline(part) for part in quote)))
            continue
        else:
            para.append(line)
        index += 1
    flush()
    return Markup('').join(out)


class Reading(str):
    """Generated reading text and its separately vetted navigation targets."""
    def __new__(cls, body, targets):
        value = super().__new__(cls, body)
        value.targets = targets
        return value


def render(body):
    if isinstance(body, Reading):
        # No Markdown, bare URLs, task numbers or document references from outside text.
        links = Markup(' · ').join(Markup('<a href="{}" rel="noopener noreferrer">{}</a>').format(url, title)
                                   for url, title in body.targets.items())
        text = Markup('<br>').join(body.splitlines())
        return (Markup('<p>{}</p>').format(links) if links else Markup('')) + Markup('<p>{}</p>').format(text)
    body, parts, last = (body or '').replace('\r\n', '\n').strip('\n'), [], 0
    for block in FENCE.finditer(body):
        parts.append(_blocks(body[last:block.start()]))
        parts.append(Markup('<pre><code>{}</code></pre>').format(block.group(1).rstrip('\n')))
        last = block.end()
    parts.append(_blocks(body[last:]))
    return Markup('').join(parts)


def plain(body):
    """卡片上的摘要：去掉 Markdown 记号，只留字。"""
    text = re.sub(r'^[ \t]*(?:#{1,6}[ \t]+|>[ \t]?|[-*+][ \t]+)', '', body or '', flags=re.M)
    text = re.sub(r'^[ \t]*\|?[ \t]*:?-{2,}.*$', '', text, flags=re.M)
    text = re.sub(r'\[([^\]\n]+)\]\(https?://[^)\s]+\)', r'\1', text)
    return re.sub(r'\*\*|`', '', text.replace('|', ' ')).strip()


def points(body, limit=3):
    """交付要求拣出头几条短句，做事的人一眼看完；返回 (短句, 是不是还有没列出来的)。"""
    lines = [line.strip() for line in plain(body).split('\n')]
    lines = [re.sub(r'^(?:\d{1,3}[.)、]|[•·])\s*', '', line) for line in lines if line and not line.endswith(('：', ':'))]
    if len(lines) == 1:   # 写成一段的，按句子拆
        lines = [part.strip() for part in re.split(r'(?<=[。；！])', lines[0]) if part.strip()]
    lines = [line.rstrip('。；;，,') for line in lines]
    short = [line if len(line) <= POINT_CHARS else line[:POINT_CHARS - 1] + '…' for line in lines[:limit]]
    return short, len(lines) > limit or short != lines[:limit]


def is_long(body):
    return len(body or '') > FOLD_CHARS or (body or '').count('\n') >= FOLD_LINES


def install(app):
    app.jinja_env.filters.update(rich=render, plain=plain, points=points)
    app.jinja_env.tests['long_text'] = is_long
