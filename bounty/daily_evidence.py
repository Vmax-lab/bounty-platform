"""Bounded public evidence for screening and full-text review. No model-generated destinations."""
from http.client import HTTPException
import json
import re
import time
from urllib.parse import urlencode, urlsplit

from . import daily
from .daily_sources import BLOGS, PAPER, REPO, Backoff, _get, as_text
from .daily_text import extract

NEWS_HOSTS = {h for h,_ in BLOGS.values()} | {'blogs.nvidia.com', 'research.google', 'huggingface.co'}
FAILURES = (OSError, HTTPException, ValueError, KeyError, IndexError, TypeError, AttributeError, RecursionError)
PROJECT = re.compile(r'https://(?:github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+|[A-Za-z0-9-]+\.github\.io/[\w./-]*)')


def technical(item):
    if item['kind']!='news':
        return True
    host = urlsplit(item['url']).hostname
    title = item['title']
    if host not in NEWS_HOSTS or re.search(r'politic|lobby|election|washington|policy update|quarterly|'
                                          r'funding|fundrais|office in|year in review|partnership|ceo\b|'
                                          r'copyright|regulation|acquisition|融资|政治|人事', title, re.I):
        return False
    return bool(re.search(r'research|model|dataset|bench|inference|transformer|introducing|reasoning|robot|'
                          r'diffusion|machine learning|weights|training|\bai\b|GPT-|gemini|learning|worlds|'
                          r'simulation|multimodal|embedding|safety cases|vision|数据集|模型|开源', title+' '+item['abstract'], re.I))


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
            raw = self.read(url.hostname,url.path,2_500_000)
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
        raw = self.read('arxiv.org',path,5_000_000)
        text = extract(raw)
        if len(text) < 1500 or '<article' not in raw[:500000].decode('utf8','ignore').lower():
            raise ValueError('全文不可用。')
        row['text'] = text
        urls = list(row.get('code_urls',[]))
        for u in PROJECT.findall(text[:16000]):
            u = u.rstrip('.,)')
            if u not in urls:
                urls.append(u)
        row['code_urls'] = urls[:4]
