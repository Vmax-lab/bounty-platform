"""Only the mini parses a public arXiv PDF, and only when the HTML article returned 404."""
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time

from bounty.daily_sources import _get
from bounty.daily_text import pdf_prose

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


def read(row, get=_get, extract=parse):
    global next_read
    match = re.fullmatch(r'https://arxiv\.org/abs/(\d{4}\.\d{4,5})(v\d+)?',row['url'])
    if not match or row['kind']!='paper':
        raise ValueError('PDF 只接受 arXiv 论文。')
    path = '/pdf/'+match[1]+(match[2] or 'v1')
    with lock:
        wait = next_read-time.monotonic()
        if wait>0:
            time.sleep(wait)
        next_read = time.monotonic()+3.3
        raw = get('arxiv.org',path,MAX_FILE)
    return dict(id=row['id'],text=extract(raw))
