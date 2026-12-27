"""Extract arXiv text without running scripts, retaining section boundaries for budgeted reading."""
from html.parser import HTMLParser
import re

from .daily_figures import Figures


class PaperHTML(HTMLParser):
    def __init__(self):
        super().__init__()
        self.hidden = ''
        self.fields = []
        self.anchors = []
        self.figures = Figures()
        self.head = False
        self.data = []

    def flush(self):
        text = ' '.join(''.join(self.data).replace('\0', '').split())
        if text:
            self.fields.append(('## ' if self.head else '') + text)
        self.data.clear()

    def handle_starttag(self, tag, attrs):
        if self.hidden:
            return
        self.figures.start(tag, attrs)
        if tag in ('nav', 'style', 'script', 'svg', 'noscript', 'footer', 'template', 'head'):
            self.hidden = tag
        elif tag=='a' and len(self.anchors)<100:
            url = dict(attrs).get('href') or ''
            if url.startswith('https://github.com/') and len(url)<200:
                # The href is an evidence hint only. Do not insert it into the quoted text.
                self.anchors.append((''.join(self.data[-12:])[-180:],url))
        elif tag == 'math' and dict(attrs).get('alttext'):
            self.data.append(' ' + dict(attrs)['alttext'] + ' ')
            self.hidden = tag
        elif tag in ('h1','h2','h3','h4','h5','h6'):
            self.flush()
            self.head = True
        elif tag in ('p', 'tr','li','section','figcaption'):
            self.flush()
        elif tag in ('th','td','br'):
            self.data.append(' ')

    def handle_endtag(self, tag):
        if not self.hidden:
            self.figures.end(tag)
        if self.hidden:
            if self.hidden == tag:
                self.hidden = ''
        elif tag in ('h1','h2','h3','h4','h5','h6'):
            self.flush()
            self.head = False
        elif tag in ('p','tr','li','section','figcaption'):
            self.flush()

    def handle_data(self, data):
        if not self.hidden:
            self.figures.data(data)
            self.data.append(data)

    def text(self):
        self.close()
        self.flush()
        return '\n'.join(self.fields)


def extract(raw):
    doc = PaperHTML()
    doc.feed(raw.decode('utf8', 'replace'))
    return doc.text()


def _clip(text, size):
    data = text.encode()
    if len(data) <= size:
        return text
    mark = '\n[…]\n'
    n = size-len(mark.encode())
    if n < 4:
        return ''
    head = n*2//3
    return data[:head].decode('utf-8','ignore') + mark + data[-(n-head):].decode('utf-8','ignore')


def excerpt(text, limit):
    """One UTF-8 byte per possible input token. Preserve whole papers that fit."""
    if len(text.encode()) <= limit:
        return text
    groups, which = [[],[],[],[],[]], 3
    for part in re.split(r'(?m)(?=^## )', text):
        heading = part.partition('\n')[0][:180].lower()
        if re.search(r'limitation|discussion|conclusion|failure|broader impact', heading):
            which = 2
        elif re.search(r'experiment|ablation|result|evaluation|comparison|benchmark|metric', heading):
            which = 1
        elif re.search(r'method|approach|architecture|framework|algorithm|model|implementation|training', heading):
            which = 0
        elif re.search(r'references|acknowledg|bibliography', heading):
            which = 4
        elif re.search(r'introduction|related work|abstract|appendix|supplement', heading):
            which = 3
        groups[which].append(part)
    rows = [''.join(group) for group in groups]
    if not any(rows[:3]):
        return _clip(text, limit)
    available = max(0,limit-64)
    sizes = [len(t.encode()) for t in rows]
    amounts = [min(size, available*w//100) for w, size in zip((38,34,15,13,0), sizes)]
    for i in range(len(rows)):
        amounts[i] += min(sizes[i]-amounts[i], available-sum(amounts))
    return '\n[…]\n'.join(_clip(row, n) for row,n in zip(rows,amounts) if n)


def pdf_prose(text):
    """Keep intact sentences, never reconstruct a broken column or infer a missing table label."""
    if not isinstance(text,str) or len(text)<1500 or len(text)>524288:
        return ''
    if sum(c=='\ufffd' or ord(c)<32 and c not in '\n\t\r\f' or '\ue000'<=c<='\uf8ff' for c in text)>len(text)//200:
        return ''
    lines = []
    for raw in text.splitlines():
        line = ' '.join(raw.split())
        words = re.findall(r'[a-zA-Z]{2,}',line)
        numeric = re.findall(r'\d+(?:[.,]\d+)?',line)
        if line and (re.search(r'(?i)^table\s+[\dIVX]+',line)
                     or numeric and (re.search(r'\S(?:\t| {4,})\S',raw) or len(words)<3 or len(numeric)>len(words)//2)):
            if lines and lines[-1]!='[…]':
                lines.append('[…]')
        elif line:
            lines.append(line)
    text = '\n'.join(lines)
    if (len(text)<1500 or len(re.findall(r'\b[A-Za-z]{3,}\b',text))<150
            or sum(c.isalpha() for c in text)<len(text)*0.5):
        return ''
    # The private POST has the same 128 KiB ceiling as every other client.
    return excerpt(text,90000)
