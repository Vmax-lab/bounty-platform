"""Bounded public evidence for screening and full-text review. No model-generated destinations."""
from http.client import HTTPException
import json
import re
import time
from urllib.parse import urlencode, urlsplit

from . import daily
from .daily_links import BLOG_HOSTS, code_urls, public_url
from .daily_sources import HF_MIRROR, PAPER, RELEASES, REPO, Backoff, _get, as_text
from .daily_text import PaperHTML

HTML_LIMIT = 5_000_000
MINI_TEXT_LIMIT = 90_000
NEWS_HOSTS = BLOG_HOSTS | {'huggingface.co'}
FAILURES = (OSError, HTTPException, ValueError, KeyError, IndexError, TypeError, AttributeError, RecursionError)
PROJECT = re.compile(r'https://(?:github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+|[A-Za-z0-9-]+\.github\.io/[\w./-]*)')


AUTHOR_CODE = re.compile(
    r'\b(?:(?:our |the |official |source )?(?:source )?(?:code|implementation|repository|software)'
    r'(?: (?:and|with) (?:our |the )?(?:trained models?|checkpoints?|data(?:sets?)?|weights|models?|code))?'
    r'(?: (?:is|are|will be|has been|can be))?(?: (?:publicly )?(?:available|released|found|accessed))?'
    r'(?: (?:at|on|from|here))?|we (?:open.source|release|provide) our (?:code|implementation)(?: at)?)'
    r'[\s:(\[]*$', re.I)


def author_code(text, anchors=()):
    """Only an explicit release in the author's own text. Baselines, user links and bibliographies don't qualify."""
    before_refs = re.split(r'(?im)^#{0,4}\s*(?:references|bibliography)\s*$', text, maxsplit=1)[0]
    links = [(before_refs[max(0,m.start()-180):m.start()],m[0]) for m in PROJECT.finditer(before_refs)]
    result = []
    for context, raw in [*links,*anchors]:
        context = ' '.join(context.split())
        # A comparison/baseline repository in a methods section is not an author's release.
        if re.search(r"\b(?:their|its|baseline|third.party|original|previous|unofficial|reference)"
                     r"\s+(?:source\s+)?(?:code|implementation|repository)\b[^.!?]*$",context,re.I):
            continue
        link = raw.rstrip('/.,)')
        name = link.removeprefix('https://github.com/')
        if (name==link or not REPO.fullmatch(name) or name.split('/')[1] in ('.','..')
                or not AUTHOR_CODE.search(context)):
            continue
        if link not in result:
            result.append(link)
    return result[:4]


def technical(item):
    if item['kind']!='news':
        return True
    host = urlsplit(public_url(item['url'])).hostname
    title = item['title']
    if host not in NEWS_HOSTS or re.search(r'politic|lobby|election|washington|policy update|quarterly|'
                                          r'funding|fundrais|office in|year in review|partnership|ceo\b|'
                                          r'copyright|regulation|acquisition|融资|政治|人事', title, re.I):
        return False
    return bool(re.search(r'research|model|dataset|bench|inference|transformer|introducing|reasoning|robot|'
                          r'diffusion|machine learning|weights|training|\bai\b|GPT-|gemini|learning|worlds|'
                          r'simulation|multimodal|embedding|safety cases|vision|数据集|模型|开源', title+' '+item['abstract'], re.I))


def paper_version(url):
    """Only a canonical arXiv identifier may cross the mini's public fetch boundary."""
    if not isinstance(url, str):
        return ''
    match = re.fullmatch(r'https://arxiv\.org/abs/([0-9]{4}\.[0-9]{4,5})(v[0-9]+)?', url)
    return match[1] + (match[2] or 'v1') if match else ''


def html_failure(error):
    """Return a fixed category, never the network error, path or response."""
    if isinstance(error, Backoff):
        return 'limited'
    if isinstance(error, TimeoutError):
        return 'timeout'
    if isinstance(error, OSError) and error.args == ('source budget exceeded',):
        return 'budget'
    if isinstance(error, ValueError):
        return 'invalid'
    return 'unavailable'


def article(raw):
    if len(raw) > HTML_LIMIT:
        raise OSError('source budget exceeded')
    doc = PaperHTML()
    doc.feed(raw.decode('utf8','replace'))
    text = doc.text()
    if len(text) < 1500 or '<article' not in raw[:500000].decode('utf8','ignore').lower():
        raise ValueError('全文不可用。')
    return text, doc.anchors


class Evidence:
    def __init__(self, policy, get=_get, sleep=time.sleep):
        self.get, self.sleep = get, sleep
        self.interval = policy['public_intervals_seconds']
        self.next_at, self.deferred = {}, set()

    def read(self, host, path, limit):
        if host in self.deferred:
            raise OSError()
        wait = self.next_at.get(host, 0)-time.monotonic()
        if wait>0:
            self.sleep(wait)
        try:
            return self.get(host, path, limit)
        except Backoff:
            self.deferred.add(host)
            raise
        finally:
            self.next_at[host] = time.monotonic()+max(self.interval.get(host,0.7),3.2 if host=='arxiv.org' else 0.5)

    def bibliography(self, rows, day):
        """Only exact arXiv DOI matches. Lack of coverage or a rate limit means unknown, never low quality."""
        ids = {daily._key('paper',r['url']):r for r in rows if r['kind']=='paper'}
        ids = {k:r for k,r in ids.items() if PAPER.fullmatch(k)}
        if not ids:
            return
        query = {'filter':'doi:'+'|'.join('10.48550/arxiv.'+k for k in ids),
                 'per_page':len(ids),'select':'doi,authorships'}
        def works(params):
            path = '/works?' + urlencode(params)
            return json.loads(self.read('api.openalex.org',path,1_500_000))['results']
        try:
            papers = works(query)
        except FAILURES:
            self.deferred.add('api.openalex.org')
            return
        for p in papers:
            try:
                n = p['doi'].lower().split('10.48550/arxiv.')[1]
                if n not in ids:
                    continue
                author = p['authorships'][0]
                uid = author['author']['id'].split('/')[-1]
                if not re.fullmatch(r'A\d+',uid):
                    continue
                before = works(dict(filter=f'author.id:{uid},to_publication_date:{day}',per_page=4,
                                    sort='cited_by_count:desc',select='title,publication_year'))
                ids[n]['previous_work'] = dict(
                    affiliations=[daily.plain(i['display_name'],100) for i in author['institutions'][:2]],
                    titles=[daily.plain(w['title'],160) for w in before if w['title'] != ids[n]['title']][:2])
            except FAILURES:
                continue

    def supplement(self, row):
        """Read both public README and root contents. Never execute a repository file."""
        key = daily._key(row['kind'],row['url'])
        if row['kind']=='github' and REPO.fullmatch(key) and key.split('/')[1] not in ('.','..'):
            prefix = '/repos/'+key
            host = 'api.github.com'
            if not row.get('text'):
                raw = self.read(host,prefix+'/readme',512000)
                row['text'] = as_text(raw.decode('utf-8','replace'), 24000)
            tree = json.loads(self.read(host,prefix+'/contents',750000))
            row['files'] = [daily.plain(f['name'],100)+('/' if f['type']=='dir' else '')
                            for f in tree[:70] if f['type'] in ('dir','file')]
            if not row['files'] or len(row['text'])<120:
                raise ValueError('缺少项目证据。')
            row['text'] += '\nRoot:\n'+'\n'.join(row['files'])
        elif row['kind']=='news' and technical(row):
            url = urlsplit(row['url'])
            if (not re.fullmatch(r'/[A-Za-z0-9/._~-]+',url.path) or url.path.startswith('//')
                    or {'.','..'}.intersection(url.path.split('/'))):
                raise ValueError()
            path = url.path
            if row.get('source') in RELEASES:
                publisher,kind = RELEASES[row['source']]
                prefix = '/datasets/' if kind=='datasets' else '/'
                name = path.removeprefix(prefix)
                if (url.hostname!='huggingface.co' or not path.startswith(prefix) or not REPO.fullmatch(name)
                        or not name.startswith(publisher+'/')):
                    raise ValueError('来源与发布账号不符。')
                path += '/raw/main/README.md'
            # Validate the official link above. The mirror is a transport, never a reader-facing origin.
            host = HF_MIRROR if url.hostname == 'huggingface.co' else url.hostname
            raw = self.read(host,path,2_500_000)
            row['text'] = as_text(raw.decode('utf-8','replace'),24000)
            if len(row['text'])<250:
                raise ValueError('资讯正文不可用。')
        else:
            raise ValueError()

    def fulltext(self,row):
        key = daily._key('paper',row['url'])
        if not PAPER.fullmatch(key):
            raise ValueError('未识别的论文。')
        version = re.search(r'v\d+$',urlsplit(row['url']).path)
        path = '/html/'+key+(version[0] if version else 'v1')
        text, anchors = article(self.read('arxiv.org',path,HTML_LIMIT))
        row['text'] = text
        row['official'] = author_code(text,anchors)
        sites = [u.rstrip('.,)') for u in PROJECT.findall(text[:16000]) if '.github.io/' in u]
        row['code_urls'] = code_urls(row['official'] + list(row.get('code_urls', [])) + sites)
