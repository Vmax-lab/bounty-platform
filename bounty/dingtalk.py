"""One signed, fixed-destination group robot. Only the outbound mention uses a clear number."""
import base64
import hashlib
import hmac
import http.client
import json
import os
import re
import stat
import time
from urllib.parse import urlencode, urlsplit

ROBOT = 'oapi.dingtalk.com'
KINDS = ('published', 'assigned', 'review', 'returned', 'daily')
MOBILE = re.compile(r'\+?[0-9]{6,15}')


def _private(path, limit):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as file:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o600:
            raise ValueError
        data = file.read(limit + 1)
        if len(data) > limit:
            raise ValueError
        return data


def configure(root, origin):
    """A missing or invalid config disables delivery. Never print config or upstream errors."""
    try:
        config = json.loads(_private(root / 'dingtalk.json', 4096))
        if not isinstance(config, dict) or config.get('origin') != origin:
            return frozenset(), None
        url = urlsplit(origin)
        if not url.hostname or not re.fullmatch(r'https://[a-z0-9.-]+(?::[0-9]+)?', origin) or url.port in (0, 443):
            return frozenset(), None
        token, secret, events = config['accessToken'], config['secret'], config['events']
        if not all(isinstance(v, str) and re.fullmatch(r'[a-zA-Z0-9_-]{32,128}', v) for v in (token, secret)):
            return frozenset(), None
        if not secret.startswith('SEC') or not isinstance(events, dict):
            return frozenset(), None
        enabled = frozenset(kind for kind in KINDS if events.get(kind) is True)
        return enabled, lambda message: _send(token, secret, message)
    except (OSError, ValueError, KeyError, RecursionError, AttributeError):
        return frozenset(), None


def _send(token, secret, message):
    try:
        stamp = str(time.time_ns() // 1_000_000)
        signature = hmac.new(secret.encode(), (stamp + '\n' + secret).encode(), hashlib.sha256).digest()
        path = '/robot/send?' + urlencode(dict(access_token=token, timestamp=stamp, sign=base64.b64encode(signature)))
        # No redirects, environment proxies or logging of the signed request.
        connection = http.client.HTTPSConnection(ROBOT, timeout=10)
        try:
            connection.request('POST', path, json.dumps(message, ensure_ascii=False).encode(),
                               {'Content-Type': 'application/json'})
            response = connection.getresponse()
            if response.status == 429:
                return 'limited'
            if 300 <= response.status < 400:
                return 'unknown'
            raw = response.read(32769)
            if len(raw) > 32768:
                return 'unknown'
            code = json.loads(raw)['errcode']
            if type(code) is not int:
                return 'unknown'
            if code:
                return 'limited' if code == 130101 else 'rejected'
            return 'sent' if 200 <= response.status < 300 else 'unknown'
        finally:
            connection.close()
    except Exception:
        return 'unknown'
