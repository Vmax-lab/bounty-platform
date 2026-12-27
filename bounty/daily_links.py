"""Reader-facing URLs only. Never use this list to authorize outbound requests."""
import re
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from . import daily_figures

BLOGS = {
    'OpenAI': ('openai.com', '/news/rss.xml'),
    'DeepMind': ('deepmind.google', '/blog/rss.xml'),
    'Google AI': ('blog.google', '/innovation-and-ai/technology/ai/rss/'),
    'Google Research': ('research.google', '/blog/rss/'),
    'Hugging Face': ('huggingface.co', '/blog/feed.xml'),
    'NVIDIA Research': ('research.nvidia.com', '/rss.xml'),
}
# Keep previously published NVIDIA links readable after moving the feed.
BLOG_HOSTS = frozenset(host for host, _ in BLOGS.values()) | {'blogs.nvidia.com'}
SITES = BLOG_HOSTS | {'arxiv.org', 'github.com', 'huggingface.co'}
LABEL = re.compile(r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?')
INLINE = re.compile(r"""(?:https?|ftp|file)://[^\s<>"'“”‘’。，、；]*""", re.I)


def https_parts(raw):
    """Syntax only. A configured local origin and an optional project signal are not external links."""
    if not isinstance(raw, str) or len(raw) > 1000 or re.search(r'[\s\\\x00-\x1f\x7f-\x9f\ud800-\udfff]', raw):
        return None
    try:
        parts = urlsplit(raw)
        host = parts.hostname or ''
    except ValueError:
        return None
    # Comparing the entire authority also rejects empty userinfo, empty ports and explicit :443.
    if (parts.scheme != 'https' or not parts.netloc.isascii() or parts.netloc.lower() != host
            or len(host) > 253 or not re.search(r'\.[a-z]{2,}$', host)
            or not all(LABEL.fullmatch(label) for label in host.split('.'))):
        return None
    return parts


def site_origin(origin):
    """Bulletins can point only to the configured Mission root, never an article-provided URL."""
    parts = https_parts(origin)
    if not parts or origin != 'https://' + parts.hostname:
        raise ValueError('请核对网站域名。')
    return origin


def public_url(raw):
    parts = https_parts(raw)
    if not parts or not (parts.hostname in SITES or parts.hostname.endswith('.github.io')):
        return ''
    try:
        args = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True, max_num_fields=50)
                if not k.lower().startswith('utm_') and k.lower() not in ('fbclid', 'gclid')]
    except ValueError:
        return ''
    return urlunsplit(('https', parts.hostname, parts.path, urlencode(args), ''))


def code_urls(values):
    result = []
    for value in values:
        url = public_url(value)
        if url and url not in result:
            result.append(url)
            if len(result) == 4:
                break
    return result


def clean_text(text):
    """Old quotes and already flattened library revisions can also contain plain URLs."""
    return INLINE.sub(lambda m: m[0] if public_url(m[0]) else '…', text) if '://' in text else text


def visible(value):
    """Filter persisted JSON at the point of use, without changing evidence or the original revision."""
    if isinstance(value, list):
        return [visible(v) for v in value]
    if not isinstance(value, dict):
        return clean_text(value) if isinstance(value, str) else value
    result = {}
    for key, item in value.items():
        if key == 'url':
            result[key] = public_url(item)
        elif key in ('sources', 'links', 'refs', 'search_sources'):
            result[key] = [link for raw in item or [] if isinstance(raw, dict)
                           and (link := visible(raw)).get('url')]
        else:
            result[key] = visible(item)
    if result.get('basis') == 'literature' and not result.get('refs'):
        result['basis'] = 'uncertain'
    return result


def brief(report, kind, url):
    """Build the original independently. Filtering a legacy URL must not shift the code links."""
    report = visible(report)
    figures = report.pop('figures', None)
    if kind == 'paper' and figures:
        report['figures'] = daily_figures.verified(url, figures)[:2]
    links = {}
    if url:
        links[url] = dict(name='仓库' if kind == 'github' else '原文', url=url)
    for link in report.get('links', []):
        links.setdefault(link['url'], link)
    return dict(report, links=list(links.values()))


def document(body, key):
    """Recover the old generated original line only, without accepting the old host elsewhere."""
    if key and re.fullmatch(r'\d{4}\.\d{4,5}', key):
        body = re.sub(r'(?im)^原文[ \t　]+(?:https?://)?www\.arxiv\.org/abs/' + re.escape(key)
                      + r'(?:v\d+)?[ \t\r]*$', '原文　https://arxiv.org/abs/' + key, body, count=1)
    return clean_text(body)


def original(meta, kind, key):
    """An old paper can still have its original arXiv ID when its saved URL is unusable."""
    result = visible(meta)
    if kind == 'paper' and re.fullmatch(r'\d{4}\.\d{4,5}', key):
        if not re.fullmatch(r'https://arxiv\.org/abs/' + re.escape(key) + r'(?:v\d+)?(?:\?.*)?', result.get('url', '')):
            result.update(url='https://arxiv.org/abs/' + key, source='arXiv')
        result['sources'] = [dict(name=result.get('source') or 'arXiv', url=result['url']),
                             *(s for s in result.get('sources', []) if s['url'] != result['url'])][:6]
    return result
