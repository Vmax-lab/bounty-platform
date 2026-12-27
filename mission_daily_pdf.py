"""Unpaid arXiv recovery. Only an explicit HTML 404 authorizes the existing PDF job."""
import os
import shutil
import subprocess
import tempfile
import threading
import time

from bounty.daily import encode
from bounty.daily_evidence import FAILURES, HTML_LIMIT, MINI_TEXT_LIMIT, article, html_failure, paper_version
from bounty.daily_sources import MissingHTML, _get
from bounty.daily_text import excerpt, pdf_prose

MAX_FILE = 24 * 1024 * 1024
MAX_OUTPUT = 512 * 1024
lock = threading.Lock()
next_read = 0.0


def parse(raw, seconds=20):
    executable = shutil.which('pdftotext')
    if not executable or not raw.startswith(b'%PDF-') or len(raw)>MAX_FILE:
        return ''
    with tempfile.TemporaryFile() as data:
        data.write(raw)
        data.seek(0)
        # No shell, no article-provided filename, no external viewer or inherited credentials.
        with subprocess.Popen([executable,'-q','-f','1','-l','100','-enc','UTF-8','-nopgbrk','-','-'],
                              env={'PATH':os.defpath,'LANG':'C'},stdin=data,
                              stdout=subprocess.PIPE,stderr=subprocess.DEVNULL) as process:
            timer = threading.Timer(seconds,process.kill)
            timer.daemon = True
            timer.start()
            try:
                body = process.stdout.read(MAX_OUTPUT+1)
                if len(body)>MAX_OUTPUT:
                    process.kill()
                    return ''
                if process.wait()!=0:
                    return ''
            finally:
                timer.cancel()
    return pdf_prose(body.decode('utf8','replace'))


def _fetch(get, path, limit):
    global next_read
    with lock:
        wait = next_read-time.monotonic()
        if wait>0:
            time.sleep(wait)
        next_read = time.monotonic()+3.3
        return get('arxiv.org', path, limit)


def read(row, get=_get, extract=parse):
    retry = 'html_url' in row
    version = paper_version(row['html_url'] if retry else row['url'])
    if not version or row['kind'] != 'paper':
        raise ValueError('只能取回 arXiv 论文。')
    if not retry:
        raw = _fetch(get, '/pdf/'+version, MAX_FILE)
        return dict(id=row['id'], text=extract(raw))

    try:
        raw = _fetch(get, '/html/'+version, HTML_LIMIT)
        text, _, figures = article(raw, row['html_url'])
    except MissingHTML:
        # Commit this observation first. A failed PDF transfer must not replay HTML.
        return dict(id=row['id'], html_status='missing')
    except FAILURES as exc:
        return dict(id=row['id'], html_status=html_failure(exc))
    # Leave room for JSON escaping and the lease envelope in the 128 KiB POST.
    limit = MINI_TEXT_LIMIT
    body = excerpt(text, limit)
    while len(encode(body).encode()) > 120_000:
        limit //= 2
        body = excerpt(text, limit)
    result = dict(id=row['id'], html_status='ok', text=body)
    if figures and len(encode(dict(result,figures=figures)).encode()) <= 127_000:
        result['figures'] = figures
    return result
