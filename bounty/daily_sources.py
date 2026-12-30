"""Fixed public feeds only. No browser, cookies, credentials, redirects or requests to links in an article."""
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
import http.client
import json
import math
import re
import time
import zlib
from urllib.parse import urlencode, urlsplit
from xml.etree import ElementTree

from .daily import BEIJING, encode, plain, valid_day
from .daily_links import BLOGS, BLOG_HOSTS, code_urls, https_parts, public_url
from .db import connect

ARXIV = ('cs.RO', 'cs.CV', 'cs.GR', 'cs.AI', 'cs.LG', 'cs.MM', 'eess.IV', 'cs.HC', 'cs.CL')
TOPICS = ('robotics', 'embodied-ai', 'vision-language-action', 'world-model', '3d-reconstruction',
          'gaussian-splatting', '3d-gaussian-splatting', 'computer-vision', 'machine-learning', 'llm')
GITHUB_FEEDS = ('all', *TOPICS)
PUBLISHERS = ('openai','google','meta-llama','facebook','Qwen','deepseek-ai','nvidia','allenai')
RELEASES = {f'{org} {kind}':(org,kind) for org in PUBLISHERS for kind in ('models','datasets')}
RELEASES.update({f'{org} models': (org, 'models') for org in ('inclusionAI', 'baai-brain')})
HF_PAPERS = ('HF Papers', 'HF-1', 'HF-2')
NEWS = (*BLOGS, *HF_PAPERS, *RELEASES)
HF_MIRROR = 'hf-mirror.com'
HOSTS = {'arxiv.org', 'api.github.com', HF_MIRROR, 'api.openalex.org',
         'huggingface.co', *BLOG_HOSTS}
PAPER = re.compile(r'\d{4}\.\d{4,5}')
REPO = re.compile(r'[A-Za-z0-9][-A-Za-z0-9]{0,38}/[A-Za-z0-9_.-]{1,100}')
PER_PAGE = 500  # arXiv /new offers this page size and rejects show=200.
DIRECTIONS = {
    '高斯泼溅': r'gaussian (?:splat|surf|represent|primitive|render|slam)|\b(?:[234]d|dyn|sparse)gs\b|splatting',
    '三维重建': r'\b[34]d\b|reconstruct(?:ion|ing) of (?:scenes|objects)|scene reconstruct|'
                r'\bnerf\b|neural radiance|novel.view|multi.view|structure.from.motion|view synthesis|'
                r'radiance field|neural rendering|relighting|mesh reconstruction|'
                r'photogrammetr|inverse rendering|point cloud|surface reconstruct|monocular depth|'
                r'simultaneous localization|\bslam\b|text.to.3d|mesh generation',
    '数字人与服装': r'avatar|digital human|human (?:mesh|body|reconstruction|pose|motion)|'
                  r'try.on\b|garment|cloth(?:ing|es|ed)?\b|draping|talking head|human digitization|'
                  r'\bsmpl|motion capture|mocap|hand (?:pose|reconstruction)|motion retargeting',
    '具身智能': r'embodied|humanoid|physical ai|vision.language.action|agent navigation|sim.to.real|'
                r'sim2real|tactile|visuomotor|imitation learning|diffusion polic|locomotion|action chunking',
    '机器人操作': r'robot|bimanual|grasp(?:ing| synthesis)|dexterous|manipulation polic|manipulator|teleoperat|'
                  r'dual.arm|pick.and.place|bipedal|quadruped|whole.body control|motion planning|trajectory optim',
    'VLA': r'\bvlas?\b|vision.language.action|openvla',
    '视觉': r'\b(?:computer vision|vision transformer|object detection|image segmentation|visual grounding|visual reasoning|scene understanding)\b',
    '生成模型': r'\b(?:generative model|diffusion model|flow matching|image generation|text.to.image|video generation|text.to.video)',
    '多模态': r'\b(?:multi.modal|multimodal|vlms?|vision.language|visual question answering|audio.visual)',
    '智能体': r'\b(?:agentic|llm agents?|ai agents?|tool use|multi.agent|autonomous agents?)\b',
    '大模型': r'\b(?:large language models?|llms?|reasoning models?|language modeling|mixture.of.experts|foundation models?)\b',
    '世界模型': r'world.model|world.simulat|action.conditioned video|video prediction',
}


def _tags(text, robotics):
    hits = [name for name, pattern in DIRECTIONS.items() if re.search(pattern, text, re.I)]
    if robotics and '机器人操作' not in hits and '具身智能' not in hits:
        hits.append('机器人')
    return hits


def _stamp(value):
    try:
        stamp = datetime.fromisoformat(value.replace('Z', '+00:00'))
    except (ValueError, TypeError, AttributeError):
        try:
            stamp = parsedate_to_datetime(value)
        except (ValueError, TypeError, OverflowError, AttributeError):
            return None
    return stamp.astimezone(timezone.utc) if stamp.tzinfo else stamp.replace(tzinfo=timezone.utc)


class _Text(HTMLParser):
    def __init__(self):
        super().__init__()
        self.hide = None
        self.parts = []

    def handle_starttag(self, tag, attrs):
        if not self.hide and tag in ('script', 'style', 'svg', 'nav', 'footer', 'noscript', 'template'):
            self.hide = tag

    def handle_endtag(self, tag):
        if tag == self.hide:
            self.hide = None

    def handle_data(self, data):
        if not self.hide and not data.isspace():
            self.parts.append(data)


def as_text(html, limit):
    parser = _Text()
    parser.feed(html)
    parser.close()
    text = plain(' '.join(parser.parts), len(html) * 2)
    if len(text) <= limit:
        return text
    # Keep the end too, where results and limitations often appear.
    tail = limit // 3
    return text[:limit - tail - 3] + ' … ' + text[-tail:]


class _Announcements(HTMLParser):
    """Read /list/<category>/new, keep cross-lists and recent revisions that add a real signal."""
    def __init__(self, category):
        super().__init__()
        self.category, self.rows, self.day = category, [], None
        self.count = 0
        self.in_dt = self.replacements = False
        self.field = self.stop = ''
        self.data = {}

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        classes = (attrs.get('class') or '').split()
        if tag == 'h3':
            self.field, self.stop, self.data = 'heading', tag, {'heading': []}
        elif tag == 'dt':
            self.in_dt, self.data = True, {}
        elif tag == 'a' and self.in_dt:
            match = re.fullmatch(r'/abs/(\d{4}\.\d{4,5})(?:v\d+)?', attrs.get('href') or '')
            if match:
                self.data['id'] = match[1]
        elif tag == 'div':
            for name in ('title', 'authors', 'subjects', 'comments'):
                if 'list-' + name in classes:
                    self.field, self.stop, self.data[name] = name, tag, []
        elif tag == 'p' and 'mathjax' in classes:
            self.field, self.stop, self.data['abstract'] = 'abstract', tag, []

    def handle_data(self, data):
        if self.field:
            self.data[self.field].append(data)

    def handle_endtag(self, tag):
        if tag == self.stop:
            self.field = self.stop = ''
        if tag == 'h3':
            heading = ' '.join(' '.join(self.data.get('heading', [])).split())
            when = re.search(r'\b(\d{1,2} [A-Za-z]+ \d{4})\b', heading)
            if when and not self.day:
                pattern = '%d %b %Y' if len(when[1].split()[1]) == 3 else '%d %B %Y'
                self.day = datetime.strptime(when[1], pattern).date().isoformat()
            self.replacements = 'replace' in heading.lower()
        elif tag == 'dt':
            self.in_dt = False
        elif tag == 'dd':
            self.count += 1
            comment = ' '.join(self.data.get('comments',[]))[:500]
            added = re.search(r'\b(?:accept(?:ed)? (?:at|to)|oral|spotlight|code (?:now |is )?(?:public|available|released))\b',comment,re.I)
            if self.replacements and not added:
                return
            number = self.data.get('id')
            text = lambda name: ' '.join(''.join(self.data.get(name, [])).split())
            title = re.sub('^Title: *', '', text('title'))
            if not number or not title:
                raise ValueError('arXiv listing format')
            abstract = text('abstract')
            tags = _tags(title + ' ' + abstract, self.category == 'cs.RO' or 'cs.RO' in text('subjects'))
            # Keywords are useful labels, never an admission gate for a new announcement.
            if not tags and self.category in ARXIV:
                tags = [{'cs.CV':'视觉','cs.GR':'图形学','cs.MM':'多模态','cs.CL':'自然语言处理',
                         'cs.AI':'人工智能','cs.HC':'人机交互','eess.IV':'图像视频'}.get(self.category,'机器学习')]
            if tags:
                authors = text('authors').removeprefix('Authors:').split(',')
                self.rows.append(dict(kind='paper', title=title, abstract=abstract, tags=tags, source='arXiv',
                                      comment=comment, recent=self.replacements, signals=comment if added else '',
                                      replacement=self.replacements,
                                      authors=[a.strip() for a in authors if a.strip()],
                                      url=f'https://arxiv.org/abs/{number}'))


def announcements(raw, category, day, skip):
    page = _Announcements(category)
    html = raw.decode('utf8', 'replace')
    page.feed(html)
    page.close()
    if not page.day:
        raise ValueError('missing arXiv announcement date')
    if page.day < day:
        return None, 0
    if page.day > day:
        raise ValueError('future arXiv announcement date')
    count = re.search(r'Total of\s+([\d,]+)\s+entr(?:y|ies)', html, re.I)
    total = int(count[1].replace(',', '')) if count else None
    if not page.count and (skip or total or 'No updates today' not in html):
        raise ValueError('incomplete arXiv listing')
    next_page = skip + page.count
    more = next_page < total if total is not None else page.count >= PER_PAGE
    return page.rows, next_page if more else 0


# Do not give a fast-growing spam/list repository or a corporate announcement a slot.
_GH_ADULT_SPAM_TERMS = (
    'uncensored', 'nsfw', '18+', 'adult', 'porn', 'hentai', 'erotic', 'nude', 'nudity',
    'waifu', 'girlfriend', 'boyfriend', 'pour-adultes', 'deepnude', 'undress', 'onlyfans',
    'hot ai photo', 'without limits', 'no filter', 'anime-ai-image', 'ai-photo-video-generator',
    'ai-image-video-generator', 'best-video-tool', 'crack', 'keygen', 'activator', 'free-nitro',
    '成人', '色情', '无审查', '无限制生成', '涩图',
)
_GH_LIST_SHELL_TERMS = (
    'awesome-', 'awesome_', 'awesome list', 'curated list', 'collection of papers',
    'paper-list', 'papers-list', 'reading-list', 'must-read', 'interview-questions',
    'roadmap', 'bookmarks', 'resources-list', 'prompts-list', 'skills for coding agents',
    'prompt-collection', 'system-prompts',
)
_GH_FAMOUS_CLONES = {
    'chatdev': ('openbmb',),
    'plandex': ('plandex-ai',),
    'milvus': ('milvus-io',),
    'openai-agents-sdk': ('openai',),
    'ollama': ('ollama',),
    'vllm': ('vllm-project',),
    'comfyui': ('comfyanonymous',),
    'open-webui': ('open-webui',),
    'dify': ('langgenius',),
    'langchain': ('langchain-ai',),
    'transformers': ('huggingface',),
    'llama.cpp': ('ggml-org', 'ggerganov'),
}


def keep_repository(repo):
    """Apply the same spam, shell and copy filters to the sample and the live GitHub API."""
    name = (repo.get('full_name') or repo.get('key') or repo.get('title') or '').lower()
    if (not REPO.fullmatch(name) or name.split('/')[1] in ('.', '..')
            or repo.get('visibility', 'public') != 'public'
            or any(repo.get(k) for k in ('archived', 'fork', 'private', 'disabled', 'mirror_url'))):
        return False
    desc = repo.get('description') or repo.get('abstract') or ''
    readme = (repo.get('readme') or repo.get('text') or '').strip()
    text = ' '.join((name, desc, ' '.join(repo.get('topics') or []))).lower()
    if any(term in text for term in _GH_ADULT_SPAM_TERMS + _GH_LIST_SHELL_TERMS):
        return False
    if re.search(r'uncensored|nsfw|18\+|porn|hentai|adult only', readme[:2500], re.I):
        return False
    owner, short = name.split('/')
    if short in _GH_FAMOUS_CLONES and owner not in _GH_FAMOUS_CLONES[short]:
        return False
    language = (repo.get('language') or '').strip().lower()
    if language in ('', 'n/a', 'markdown', 'html', 'css', 'tex', 'text') or not (desc.strip() or readme):
        return False
    stars = repo.get('stargazers_count', repo.get('stars')) or 0
    forks = repo.get('forks_count',repo.get('forks')) or 0
    issues = repo.get('open_issues_count',repo.get('open_issues')) or 0
    size = repo.get('size_kb',repo.get('size'))
    if not forks and not issues and (stars >= 200 or 'plug-in' in short or 'plugin-free' in short):
        return False
    if readme and len(readme) < 180 and stars >= 150 and forks < 5:
        return False
    return size is None or size >= (20 if stars >= 200 else 1)


TECH = re.compile(r'\b(?:ai|ml|llms?|vlms?|gpt|cuda|openai|deepmind|pytorch|transformer|inference|'
                  r'quantization|dataset|diffusion|benchmark|deep learning|machine learning|generative|'
                  r'genai|chatgpt|gemini|open.weight|embeddings?|neural|multimodal|models?|training)\b|人工智能|大模型', re.I)
COMPANY = re.compile(r'new office|opening an |office in |board of directors|fundraising|financial services|'
                     r'finance app|tips and prompts|what artists taught us|what should companies invest|'
                     r'washington fight|future shock|lobbying|\bvaluations?\b|series [abc]\b|raises \$|\bipo\b|lawsuit|'
                     r'sues |antitrust|acquisition|partnership with|advertising|上市|融资|估值|高管|财报|商业合作', re.I)
RESEARCH = re.compile(r'open[ -](?:source|weight)|benchmark|paper|arxiv|embedding|inference|robot|simulation|'
                      r'world model|physicist|biomedicine|safety case|attractor|开源|论文|推理|具身|仿真', re.I)
MODELS = re.compile(r'weights|release|introducing |agentic|guardrail|alignment|evaluation|reasoning|transformer|'
                    r'openai|claude|deepseek|qwen|opus|研究进展|模型|基准|权重', re.I)


def keep_news(title, summary, source):
    if source == 'HF Papers' or source.startswith('hf-mirror'):
        return True
    text = title+' '+summary
    if re.search(r'christmas carol|brass band|spacewalk|grug brained|datasette plugin|fiction books|sports', text, re.I):
        return False
    return not COMPANY.search(text) and bool(RESEARCH.search(text) or TECH.search(text)
                                             or MODELS.search(text) or _tags(text, False))


def repositories(raw, now, previous):
    payload = json.loads(raw)
    if payload.get('incomplete_results') or not isinstance(payload.get('items'), list):
        raise ValueError('incomplete repository search')
    observations, rows = {}, []
    for repo in payload['items']:
        name, stars = repo.get('full_name'), repo.get('stargazers_count')
        created = _stamp(repo.get('created_at'))
        if (not REPO.fullmatch(name or '') or type(stars) is not int or stars < 0 or not created
                or created > now or not keep_repository(repo)):
            continue
        key = name.lower()
        observations[key] = [int(now.timestamp()), stars]
        old = previous.get(key)
        age = (now - created).total_seconds()
        if old and created.timestamp() <= old[0]:
            seconds, gain = now.timestamp() - old[0], stars - old[1]
            if not 3600 <= seconds <= 14*86400:
                continue  # A second search within the hour isn't a new discovery.
            rate, basis = gain * 86400 / seconds, 'observed'
            comment = f'两次观测相隔 {seconds:.0f} 秒，净增 {gain} 星，折合日均 {rate:.2f} 星。'
        elif age <= 14*86400:
            rate, basis = stars / max(1, age / 86400), 'since_creation'
            comment = (f'创建以来日均 {rate:.2f} 星。' if age >= 86400
                       else f'创建不足一天，按一天估算为 {rate:.2f} 星。')
        else:
            continue  # Keep a baseline, never infer a spike from an older project's total.
        if rate <= 0:
            continue
        rows.append(dict(kind='github', title=name, abstract=repo.get('description') or '',
                         url='https://github.com/' + name, source='GitHub', tags=repo.get('topics') or [], comment=comment,
                         published_at=created.isoformat(), stars=stars, stars_per_day=rate, growth_basis=basis,
                         license=(repo.get('license') or {}).get('spdx_id') or ''))
    rows.sort(key=lambda r: (-r['stars_per_day'], -r['stars'], r['title']))
    return rows, observations


def releases(raw, source, now, catalogue=None):
    """Creation is not release. A pre-uploaded card can appear in the public list days later."""
    organization, kind = RELEASES[source]
    items = json.loads(raw)
    if not isinstance(items,list):
        raise ValueError('invalid catalogue')
    prefix = 'datasets/' if kind=='datasets' else ''
    rows, visible = [], []
    last = _stamp(catalogue.get('at')) if catalogue else None
    baseline = catalogue['visible'] if last and now-timedelta(days=3) <= last < now else None
    for entry in items:
        if not isinstance(entry,dict) or entry.get('private') or entry.get('disabled'):
            continue
        name = entry.get('id')
        stamp = _stamp(entry.get('createdAt'))
        if (not isinstance(name,str) or not REPO.fullmatch(name)
                or entry.get('author', organization) != organization
                or not name.startswith(organization+'/') or name.split('/')[1] in ('.','..')
                or not stamp or stamp>now):
            continue
        visible.append(name)
        recent = stamp >= now-timedelta(days=3)
        if not recent and (baseline is None or name in baseline or stamp < now-timedelta(days=14)):
            continue
        what = 'Dataset' if prefix else 'Model'
        tags = [t for t in (entry.get('tags') or [])[:8] if isinstance(t,str)]
        rows.append(dict(kind='news', title=f'{what} card for {name}',
                         abstract=', '.join(tags), url='https://huggingface.co/'+prefix+name,
                         source=source, published_at=None, tags=['数据集卡' if prefix else '模型卡']))
        if not recent:
            rows[-1]['signals'] = '近期首次在公开目录中看到，不代表刚刚发布。'
    if catalogue is not None:
        catalogue.clear()
        # A full page might hide an older card. Do not treat absence there as evidence.
        if visible and len(visible) == len(items) < 32:
            catalogue.update(at=now.isoformat(), visible=visible)
    return rows


def _hf_candidates(rows):
    return [dict(r,kind='paper',recent=True,tags=_tags(r['title']+' '+r['abstract'],False))
            for r in rows if r['hf_upvotes']>=10 or r['code_urls'] or r['has_project_page']]


class HFIncomplete(ValueError):
    """Keep usable candidates, but a damaged list cannot confirm an empty intake."""
    def __init__(self, rows):
        super().__init__('incomplete paper list')
        self.rows = _hf_candidates(rows)


def news(raw, source, now):
    floor = now - timedelta(days=14 if source=='HF Papers' else 3)
    rows = []
    broken = False

    def add(title, abstract, url, at, extra=None):
        nonlocal broken
        if source == 'Hugging Face' and url and url.startswith(f'https://{HF_MIRROR}/blog/'):
            url = 'https://huggingface.co' + url.removeprefix(f'https://{HF_MIRROR}')
        stamp, url = _stamp(at), public_url(url)
        title = as_text(title or '', 260)
        if not title or not url or not stamp:
            broken = True
            return
        if not floor <= stamp <= now:
            return
        if source in BLOGS:
            parts = urlsplit(url)
            if (parts.hostname != BLOGS[source][0] or not parts.path.strip('/')
                    or (source == 'Hugging Face' and not parts.path.startswith('/blog/'))):
                return
        summary = as_text(abstract or '', 1200)
        if not keep_news(title, summary, source):
            return
        rows.append(dict(kind='news', title=title, abstract=summary,
                         url=url, source=source, published_at=stamp.isoformat(),
                         sources=[extra] if extra else [], tags=['AI 资讯']))

    if source == 'HF Papers':
        items = json.loads(raw)
        if not isinstance(items, list):
            raise ValueError('invalid paper list')
        for hit in items:
            paper = hit.get('paper') if isinstance(hit, dict) else None
            aid = paper.get('id') if isinstance(paper, dict) else None
            if (isinstance(aid, str) and PAPER.fullmatch(aid) and isinstance(paper.get('title'), str)
                    and isinstance(paper.get('summary') or '', str) and isinstance(paper.get('authors') or [], list)):
                before = len(rows)
                add(paper.get('title'), paper.get('summary'), 'https://arxiv.org/abs/' + aid,
                    paper.get('publishedAt') or hit.get('publishedAt'),
                    dict(name=source, url='https://huggingface.co/papers/' + aid))
                if len(rows)>before:
                    row = rows[-1]
                    votes = paper.get('upvotes') or hit.get('upvotes') or 0
                    row.update(hf_upvotes=votes if type(votes) is int else 0,
                               authors=[plain(a.get('name'),80) for a in (paper.get('authors') or [])[:20]
                                        if isinstance(a,dict)],
                               # Keep the screening signal without storing or visiting an unlisted homepage.
                               has_project_page=bool(https_parts(paper.get('projectPage'))),
                               code_urls=code_urls([paper.get('githubRepo'), paper.get('projectPage')]))
            else:
                broken = True
    elif source == 'Hacker News':
        for hit in json.loads(raw)['hits']:
            number = str(hit.get('objectID', ''))
            if not number.isdigit():
                continue
            # The article may be an official release, but the aggregator thread is not a source link.
            add(hit.get('title'), hit.get('story_text'), hit.get('url'), hit.get('created_at'))
    else:
        if source not in BLOGS:
            raise ValueError('unknown news source')
        if b'\0' in raw or re.search(br'<!DOCTYPE|<!ENTITY', raw, re.I):
            raise ValueError('unexpected XML declarations')
        doc = ElementTree.fromstring(raw)
        for node in doc.iter():
            node.tag = node.tag.rsplit('}', 1)[-1]
        if doc.tag not in ('feed', 'rss', 'RDF'):
            raise ValueError('invalid news feed')
        for item in doc.iter():
            if item.tag not in ('item', 'entry'):
                continue
            # Atom can put a self link or an enclosure before the article. RSS uses link text.
            for link in item.findall('link'):
                mime = link.get('type', 'text/html').split(';')[0].strip().lower()
                if link.get('rel', 'alternate') != 'alternate' or mime not in ('text/html', 'application/xhtml+xml'):
                    continue
                href = (link.get('href') or link.text or '').strip()
                if href.startswith('/') and not href.startswith('//'):
                    href = 'https://' + BLOGS[source][0] + href
                before = len(rows)
                add(item.findtext('title'), item.findtext('description') or item.findtext('summary')
                    or item.findtext('encoded') or item.findtext('content'), href,
                    item.findtext('pubDate') or item.findtext('published') or item.findtext('date')
                    or item.findtext('updated'))
                if len(rows) > before:
                    break
    rows.sort(key=lambda r: r['published_at'], reverse=True)
    if source == 'HF Papers' and broken:
        raise HFIncomplete(rows)
    return rows


class MissingHTML(OSError):
    """Only a confirmed article 404 permits a bounded PDF read on the mini."""


class HFDatePending(OSError):
    """The official list does not accept this date yet. A mirror cannot confirm an empty day."""


def _hf_date_pending(body, requested):
    try:
        data = json.loads(body)
    except (ValueError, RecursionError):
        return False
    if not isinstance(data, dict) or not isinstance(data.get('error'), str):
        return False
    bound = re.fullmatch(r'✖ "date" must be less than or equal to "(\d{4}-\d\d-\d\d)T00:00:00\.000Z"\n  → at date',
                         data['error'])
    return bool(bound and valid_day(bound[1]) and valid_day(requested) and requested > bound[1])


class _OfficialListing(OSError):
    """The mirror redirects to exactly the same public path on the official site."""


class Backoff(OSError):
    """Don't hold up other sources while one origin is rate limited."""


class LocalWait(Backoff):
    """This call did not reach the origin. Wait for the shared slot."""


class _SearchLimit(Backoff):
    """GitHub supplied neither an explicit pause nor an exhausted search quota reset."""


def _limited(reply, search):
    retry = (reply.getheader('Retry-After') or '').strip()
    delay = None
    if re.fullmatch(r'[0-9]{1,10}', retry):
        delay = int(retry)
    elif retry and (stamp := _stamp(retry)):
        delay = stamp.timestamp() - time.time()
    if not search:
        return Backoff(max(60, delay if delay is not None else 600))
    if delay is not None:
        return Backoff(max(1, math.ceil(delay)))
    reset = (reply.getheader('X-RateLimit-Reset') or '').strip()
    if (reply.getheader('X-RateLimit-Remaining') or '').strip() == '0' and re.fullmatch(r'[0-9]{1,10}', reset):
        return Backoff(max(1, math.ceil(int(reset) - time.time())))
    return _SearchLimit(60)


def _get(host, path, limit):
    if host not in HOSTS or not path.startswith('/') or path.startswith('//'):
        raise ValueError('unknown feed')
    headers = {'User-Agent': 'MissionDaily/1.0', 'Accept-Encoding': 'gzip, identity'}
    if host == 'api.github.com' and path.endswith('/readme'):
        headers['Accept'] = 'application/vnd.github.raw+json'
    connection = http.client.HTTPSConnection(host, timeout=8)
    try:
        connection.request('GET', path, headers=headers)
        reply = connection.getresponse()
        if (host == HF_MIRROR and reply.status in (301,302,307,308)
                and reply.getheader('Location') == 'https://huggingface.co'+path):
            raise _OfficialListing()
        if reply.status==404 and host=='arxiv.org' and path.startswith('/html/'):
            raise MissingHTML()
        if reply.status in (403, 429, 503):
            raise _limited(reply, host == 'api.github.com' and path.startswith('/search/'))
        check_date = (reply.status == 400 and host == 'huggingface.co'
                      and re.fullmatch(r'/api/daily_papers\?date=(\d{4}-\d\d-\d\d)', path))
        if check_date:
            limit = min(limit, 2048)
        elif reply.status != 200:
            raise OSError('source unavailable')
        encoding = reply.getheader('Content-Encoding', 'identity').strip().lower()
        if encoding not in ('identity', 'gzip'):
            raise OSError('source unavailable')
        decoder = zlib.decompressobj(16 + zlib.MAX_WBITS) if encoding == 'gzip' else None
        body, received = bytearray(), 0
        started = time.monotonic()
        while chunk := reply.read1(min(65536, limit - received + 1)):
            received += len(chunk)
            if received > limit:
                raise OSError('source budget exceeded')
            if decoder:
                # A single small chunk may expand beyond the entire budget. Never inflate it first.
                chunk = decoder.decompress(chunk, limit - len(body) + 1)
                if decoder.unused_data or decoder.unconsumed_tail:
                    raise OSError('invalid or oversized gzip response')
            body.extend(chunk)
            # Allow for a shared 5 Mbit/s link at one quarter throughput. Only bytes
            # received buy time. Keep a hard ceiling even for the mini's larger PDFs.
            budget = min(90, 15 + received / 156_250)
            if len(body) > limit:
                raise OSError('source budget exceeded')
            if time.monotonic() - started > budget:
                raise TimeoutError('source transfer timeout')
        if decoder and not decoder.eof:
            raise OSError('incomplete gzip response')
        if check_date:
            if _hf_date_pending(body, check_date[1]):
                raise HFDatePending(check_date[1])
            raise OSError('source unavailable')
        return bytes(body)
    except zlib.error as exc:
        raise OSError('invalid gzip response') from exc
    finally:
        connection.close()


def previous(db, name):
    row = db.execute('SELECT value FROM daily_sources WHERE name=?', (name,)).fetchone()
    return json.loads(row[0]) if row else {}


def record(db, name, values):
    db.execute('INSERT OR REPLACE INTO daily_sources(name,value) VALUES(?,?)', (name, encode(values)))


class Collector:
    def __init__(self, path, get=_get):
        self.path, self.get = path, get
        self._recent = {}

    def _read(self, host, path, limit=2_000_000, *, with_root=False):
        # Both listings and articles use the same persistent clock, even after a worker restart.
        search = host == 'api.github.com' and path.startswith('/search/')
        github = host == 'api.github.com' and not search
        gap = 3.2 if host == 'arxiv.org' else 6.2 if search else 1.1
        while True:
            with connect(self.path, write=True) as db:
                now = time.time()
                slot = previous(db, host)
                wait = slot.get('after', 0) - now
                history = [t for t in slot.get('reads', []) if t + 3600 > now]
                if github:
                    # Check room for both files before starting a pair. Charge only actual reads.
                    excess = len(history) + (2 if with_root else 1) - 55
                    if excess > 0:
                        wait = max(wait, history[excess - 1] + 3600 - now)
                if wait <= 0:
                    if github:
                        history.append(now)
                    # A successful search clears its streak. Local waits and other APIs do not.
                    if search:
                        last_delay = slot.pop('search_delay', 0)
                    slot.update(after=now + gap, reads=history)
                    record(db, host, slot)
                    break
            if wait > 7:
                raise LocalWait(wait)
            time.sleep(wait)
        try:
            return self.get(host, path, limit)
        except _OfficialListing:
            if host != HF_MIRROR or path.startswith('/api/daily_papers?'):
                raise
            # Rebuild the request locally. Do not follow an arbitrary Location.
            return self._read('huggingface.co', path, limit)
        except Backoff as exc:
            with connect(self.path, write=True) as db:
                slot = previous(db, host)
                delay = exc.args[0]
                if search and isinstance(exc, _SearchLimit):
                    delay = slot['search_delay'] = min(3600, max(delay, 2 * last_delay))
                slot['after'] = max(slot['after'], time.time() + delay)
                record(db, host, slot)
            raise Backoff(delay) from exc

    def read(self, kind, key):
        try:
            if kind == 'paper' and PAPER.fullmatch(key):
                data = self._read('arxiv.org', '/html/' + key + 'v1', 5_000_000)
                from .daily_text import extract
                return extract(data)
            if kind == 'github' and REPO.fullmatch(key) and key.split('/')[1] not in ('.', '..'):
                data = self._read('api.github.com', '/repos/' + key + '/readme', 512_000)
                return as_text(data.decode('utf-8', 'replace'), 16000)
        except (OSError, http.client.HTTPException, ValueError):
            pass
        return ''  # Missing HTML or README: make the lower evidence level explicit.

    def evidence(self, item):
        from .daily_evidence import Evidence
        from .daily_digest import POLICY

        def read(host, path, limit):
            if host == 'api.github.com' and path.endswith('/readme'):
                return self._read(host, path, limit, with_root=True)
            return self._read(host, path, limit)

        reader = Evidence(POLICY, get=read)
        if item['kind']=='paper':
            reader.fulltext(item)
        else:
            reader.supplement(item)

    def papers(self, category, day, skip):
        if category not in ARXIV:
            raise ValueError('unknown category')
        params = urlencode(dict(skip=skip, show=PER_PAGE))
        data = self._read('arxiv.org', f'/list/{category}/new?' + params, 4_000_000)
        rows, cursor = announcements(data, category, day, skip)
        if rows:
            for r in rows:
                r['published_at'] = day
        return rows, cursor

    def projects(self, topic, now, stars):
        if topic not in GITHUB_FEEDS:
            raise ValueError('unknown topic')
        start = (now - timedelta(days=14)).date().isoformat()
        scope = '' if topic == 'all' else f'topic:{topic} '
        q = f'{scope}created:>={start} archived:false fork:false stars:>=3'
        params = urlencode(dict(q=q, sort='stars', order='desc', per_page=100))
        # Don't spend the next search slot repeating a completed half of this topic.
        cached = self._recent.get(topic)
        if cached is None or cached[0] != start:
            data = self._read('api.github.com', '/search/repositories?' + params)
            self._recent[topic] = start, *repositories(data, now, stars)
        _, rows, observations = self._recent[topic]
        # The second search catches existing projects taking off. Old totals alone are never a signal.
        active = f'{scope}created:<{start} pushed:>={start} archived:false fork:false stars:>=3'
        # Sample recently updated projects outside the lifetime star leaders.
        order = 'updated' if topic == 'all' else 'stars'
        params = urlencode(dict(q=active, sort=order, order='desc', per_page=100))
        older, seen = repositories(self._read('api.github.com','/search/repositories?'+params),now,stars)
        self._recent.pop(topic)
        observations.update(seen)
        if topic == 'all':
            # Keep the full sample for future comparisons, but read at most eight
            # README/root pairs per lane. Estimates can only fill new-project slots.
            selected = {}
            for old, group in ((False, rows), (True, older)):
                limit = len(selected) + 8
                for r in sorted(group, key=lambda r: (r['growth_basis'] != 'observed',
                                                       -r['stars_per_day'], r['title'].lower())):
                    if r['stars_per_day'] < 5 or (r['published_at'][:10] < start) != old:
                        continue
                    if old and r['growth_basis'] != 'observed':
                        continue
                    selected.setdefault(r['title'].lower(), r)
                    if len(selected) == limit:
                        break
            return list(selected.values()), observations
        fast = {r['title'].lower():r for r in rows+older if r['stars_per_day']>=5}
        return sorted(fast.values(),key=lambda r:-r['stars_per_day']), observations

    def headlines(self, source, now, *, catalogue=None, pending_date=None):
        if source not in NEWS:
            raise ValueError('unknown news source')
        if source in RELEASES:
            publisher, kind = RELEASES[source]
            params = urlencode(dict(author=publisher,sort='createdAt',direction=-1,limit=32))
            return releases(self._read(HF_MIRROR,f'/api/{kind}?'+params),source,now,catalogue)
        if source in HF_PAPERS:
            offset = 0 if source=='HF Papers' else int(source[3:])
            when = (now-timedelta(days=offset)).date().isoformat()
            path = '/api/daily_papers?'+urlencode(dict(date=when))
            try:
                data = self._read('huggingface.co',path,4_000_000)
            except (Backoff, HFDatePending):
                raise
            except OSError:
                if pending_date == when:
                    raise
                data = self._read(HF_MIRROR,path,4_000_000)
            return _hf_candidates(news(data,'HF Papers',now))
        host, path = BLOGS[source]
        if host == 'huggingface.co':
            host = HF_MIRROR
        return news(self._read(host, path, 4_000_000), source, now)
