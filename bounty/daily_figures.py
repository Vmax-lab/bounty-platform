"""Original figures from the same version of an arXiv article already read for review."""
import re

PAPER = re.compile(r'https://arxiv\.org/abs/([0-9]{4}\.[0-9]{4,5})(v[1-9][0-9]{0,3})?')
IMAGE = re.compile(r'(?:[a-zA-Z0-9_-]+/){0,6}[a-zA-Z0-9_-][a-zA-Z0-9_.-]{0,160}\.(?:png|jpe?g|webp)', re.I)
ANCHOR = re.compile(r'[a-zA-Z0-9_.:-]{1,100}')
CAPTION = re.compile(r'Fig(?:ure|\.)?\s*([1-9][0-9]{0,2})[.:\s]+(.+)', re.I)


def paper_version(url):
    match = PAPER.fullmatch(url) if isinstance(url, str) else None
    return match[1] + (match[2] or 'v1') if match else ''


def article(url):
    version = paper_version(url)
    return 'https://arxiv.org/html/' + version if version else ''


def verified(url, figures):
    """Filter at both ingestion and display. Never follow a model-supplied image URL."""
    base = article(url)
    if not base or not isinstance(figures, list):
        return []
    results, seen = [], set()
    for item in figures[:12]:
        if not isinstance(item, dict):
            continue
        image, source, label, caption = (item.get(k) for k in ('image','source','label','caption'))
        if not all(isinstance(x, str) and x.strip() for x in (image, source, label, caption)):
            continue
        if (not image.startswith(base + '/') or not IMAGE.fullmatch(image[len(base)+1:])
                or not source.startswith(base + '#') or not ANCHOR.fullmatch(source[len(base)+1:])
                or not re.fullmatch(r'图 [1-9][0-9]{0,2}', label)
                or len(caption) > 320 or re.search(r'://|[<>\x00-\x1f]', caption)
                or seen.intersection((image, source, label))):
            continue
        seen.update((image, source, label))
        results.append(dict(image=image, source=source, label=label, caption=caption))
    return results


class Figures:
    """Observe the text parser. A table or one panel of a composite is not a complete figure."""
    def __init__(self):
        self.rows = []
        self.depth = 0
        self.caption = False

    def start(self, tag, attrs):
        if tag == 'figure':
            if not self.depth:
                self.anchor = dict(attrs).get('id') or ''
                self.image = ''
                self.title = ''
                self.caption = False
            else:
                self.anchor = ''
            self.depth += 1
        elif self.depth:
            if tag == 'figcaption':
                self.caption = True
            elif tag == 'img':
                if self.image or self.caption:
                    self.anchor = ''
                self.image = dict(attrs).get('src') or ''
            elif tag == 'table':
                self.anchor = ''

    def data(self, text):
        if self.caption and len(self.title) < 400:
            self.title += text[:400]

    def end(self, tag):
        if tag == 'figcaption':
            self.caption = False
        if tag == 'figure' and self.depth:
            self.depth -= 1
            self.caption = False
            if not self.depth and self.anchor and self.image and len(self.rows) < 24:
                title = CAPTION.fullmatch(' '.join(self.title.split()))
                if title:
                    self.rows.append((self.image, self.anchor, '图 ' + title[1], title[2]))

    def candidates(self, url):
        base = article(url)
        if not base:
            return []
        prefix = base.rsplit('/', 1)[1] + '/'
        rows = [dict(image=base + '/' + src[len(prefix):], source=base + '#' + anchor,
                     label=label, caption=text if len(text) <= 320 else text[:319] + '…')
                for src, anchor, label, text in self.rows if src.startswith(prefix)]
        return verified(url, rows)[:6]
