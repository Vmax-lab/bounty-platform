"""Official API only. Durable local reservations are made before sending any request."""
from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_CEILING
from email.utils import parsedate_to_datetime
import http.client
import json
import math
import os
from pathlib import Path
import re
import sqlite3
import stat
import sys
import time

PRICES = Path(__file__).parent / 'scripts' / 'daily-prices.json'
CST = timezone(timedelta(hours=8))
NANO = 10**9
CEILINGS = dict(day=10, key=5, issue=4, demand=6, paper=1, trial=5)


class Budget(Exception):
    """No request was sent. Never compensate by silently switching to a cheaper model."""


class NoRoom(Budget):
    """The call alone fits, but would consume money needed by earlier reviews."""


EDIT_INPUT = 32768
EDIT_OUTPUT = 4200


class PaidStep(Exception):
    """Only a verified replay or an operator decision can unblock this paid call."""


def for_reply(budget, folder, name):
    """Bind the charge to a reply slot within one immutable input, independent of install path."""
    if 'checkpoints' not in budget:
        return budget
    result = budget.copy()
    result['step'] = result.pop('checkpoints').track(folder / name)
    return result


class Unavailable(Exception):
    """Sanitized error only. No server body, request, credential or vendor message."""


def private_json(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as f:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                or stat.S_IMODE(info.st_mode) != 0o600 or info.st_size > 65536):
            raise ValueError()
        return json.loads(f.read(65537))


def encode(payload):
    return json.dumps(payload, ensure_ascii=False, separators=(',', ':'), allow_nan=False).encode()


def openai(key, path, body):
    connection = http.client.HTTPSConnection('api.openai.com', timeout=600)
    try:
        connection.request('POST', '/v1' + path, encode(body),
                           {'Authorization': 'Bearer ' + key, 'Content-Type': 'application/json'})
        response = connection.getresponse()
        raw = response.read(2097153)
        if len(raw) > 2097152:
            raise Unavailable('响应过大。')
        headers = {k.lower(): v for k, v in response.getheaders()}
        return response.status, headers, json.loads(raw)
    finally:
        connection.close()


def retry_after(headers):
    value = headers.get('retry-after', '')
    try:
        if value:
            seconds = float(value) if re.fullmatch(r'\d+(\.\d+)?', value) else (
                parsedate_to_datetime(value).timestamp() - time.time())
            return max(1, math.ceil(seconds))
    except (ValueError, TypeError, OverflowError):
        pass
    factors = {'ms': .001, 's': 1, 'm': 60, 'h': 3600}
    waits = [sum(float(n)*factors[unit] for n, unit in re.findall(r'(\d+(?:\.\d+)?)(ms|[smh])', v))
             for k, v in headers.items() if k.startswith('x-ratelimit-reset-')]
    return math.ceil(max(waits, default=0)) or 60


def day():
    return datetime.now(CST).date().isoformat()


def amount(usd):
    value = Decimal(str(usd))
    if not value.is_finite() or not 0 <= value <= 100000:
        raise ValueError()
    return int((NANO * value).to_integral_value(rounding=ROUND_CEILING))


def price(config, model, inputs, cached, outputs, searches):
    rates = config['per_million_usd'][model]
    long = inputs > config['long_input']
    i = Decimal(str(config['long_input_rate'])) if long else 1
    o = Decimal(str(config['long_output_rate'])) if long else 1
    return amount((i * ((inputs-cached) * Decimal(str(rates['input'])) +
                        cached * Decimal(str(rates['cached']))) +
                   o * outputs * Decimal(str(rates['output']))) / 1000000 +
                  searches * Decimal(str(config['web_search_usd'])))


def usable_result(reply, search, body):
    """Check the provider envelope before a writer can cache it as a draft."""
    if search:
        output = reply.get('output')
        return (isinstance(output, list) and all(isinstance(r, dict) for r in output)
                and any(r.get('type') == 'web_search_call' and r.get('status') == 'completed' for r in output))
    try:
        choice = reply['choices'][0]
        message = choice['message']
        if (choice.get('finish_reason') != 'stop' or message.get('refusal')
                or message.get('tool_calls') or message.get('function_call')):
            return False
        from mission_daily_schema import complete
        draft = json.loads(message['content'])
        spec = body.get('response_format', {}).get('json_schema', {})
        if spec.get('name') in ('screen','compare'):
            # A saved list, including an empty one, has a known complement.
            # Validate individual votes in compare() so one bad ID cannot park a whole batch.
            return isinstance(draft,dict) and isinstance(draft.get('items'),list)
        schema = spec.get('schema')
        return isinstance(draft, dict) and bool(draft) and (not schema or complete(draft, schema))
    except (ValueError, TypeError, IndexError, KeyError, AttributeError, RecursionError):
        return False


def tokens(reply, search):
    data = reply.get('usage') or {}
    key = 'input_tokens' if search else 'prompt_tokens'
    i, o = data.get(key), data.get('output_tokens' if search else 'completion_tokens')
    cached = (data.get(key+'_details') or {}).get('cached_tokens', 0)
    if any(type(n) is not int or n < 0 for n in (i, o, cached)) or not i or cached > i:
        return None
    calls = sum(x.get('type') == 'web_search_call' for x in reply.get('output', []))
    return i, cached, o, calls


class Gate:
    """Workers share disabled keys, provider backoff and per-edition edit locks."""
    def __init__(self):
        self.blocked = set()
        self.resume = 0
        self.edits = {}


class Pool:
    @property
    def resume(self):
        return self.gate.resume

    def __init__(self, path, prices=PRICES, transport=openai, sleep=time.sleep, gate=None):
        path = Path(path)
        cfg = private_json(path)
        if cfg['base_url'].rstrip('/') not in ('https://api.openai.com', 'https://api.openai.com/v1'):
            raise ValueError()
        self.rates = json.loads(Path(prices).read_text(encoding='utf8'))
        self.models = {t: cfg['models'][t] for t in ('fast','standard','pro')}
        if any(m not in self.rates['per_million_usd'] for m in self.models.values()):
            raise ValueError()
        # Older price files only specified separate credentials. Never infer a daily
        # allowance from the number or names of the credentials currently configured.
        limits = {'day': CEILINGS['day'], **self.rates['limits_usd']}
        self.limits = {k: min(amount(limits[k]), amount(v)) for k,v in CEILINGS.items()}
        self.keys, names, secrets = [], set(), set()
        for member in cfg['keys']:
            name, key = member['name'], member['key']
            if (not re.fullmatch('[a-zA-Z0-9_.-]{1,48}', name) or name.lower().startswith('sk-')
                    or not key.isascii() or re.search(r'[\s\x00-\x1f\x7f]', key) or not key
                    or name in names or key in secrets or name == key):
                raise ValueError()
            names.add(name)
            secrets.add(key)
            cap = self.limits['key']
            if 'daily_usd' in member:
                cap = min(cap, amount(member['daily_usd']))
            self.keys.append((name, key, cap))
        if not self.keys or names & secrets:
            raise ValueError()
        self.transport, self.sleep = transport, sleep
        self.bill = []
        self.gate = gate or Gate()
        self.blocked = self.gate.blocked
        ledger = path.with_name('daily-usage.sqlite3')
        fd = os.open(ledger, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o600 or info.st_uid != os.getuid():
                raise ValueError()
        finally:
            os.close(fd)
        self.db = sqlite3.connect(ledger, timeout=10)
        self.db.executescript("""
        CREATE TABLE IF NOT EXISTS calls(
            id INTEGER PRIMARY KEY, day TEXT, alias TEXT, issue TEXT, demand TEXT, paper TEXT,
            model TEXT, cost INTEGER, inputs INTEGER, cached INTEGER, outputs INTEGER, searches INTEGER);
        CREATE TABLE IF NOT EXISTS warnings(scope TEXT, bucket TEXT, PRIMARY KEY(scope,bucket));
        CREATE TABLE IF NOT EXISTS paid_steps(step TEXT PRIMARY KEY, call_id INTEGER UNIQUE NOT NULL);
        """)

    def close(self):
        self.db.close()

    def _bucket(self, field, value):
        if field == 'issue' and value == 'trial':
            # Include the original pilot, whose ledger entry predates --trial. Never reset its spend.
            where, params, cap = "(issue='trial' OR issue LIKE 'sample/%')", (), self.limits['trial']
        else:
            where, params, cap = field+'=?', (value,), self.limits[field]
        used = self.db.execute('SELECT COALESCE(SUM(cost),0) FROM calls WHERE '+where, params).fetchone()[0]
        return used, cap

    def _balances(self, today, buckets):
        for field, bucket in buckets.items():
            if bucket:
                used, cap = self._bucket(field, bucket)
                yield cap-used, 'trial' if field == 'issue' and bucket == 'trial' else field
        if buckets['issue'].startswith('sample/'):
            used, cap = self._bucket('issue', 'trial')
            yield cap-used, 'trial'
        # The wire protocol reports exhausted channel capacity as 'key'.
        used, cap = self._bucket('day', today)
        yield cap-used, 'key'

    def _draft_balances(self, today, tier='pro'):
        """Available channels for one model tier."""
        used = dict(self.db.execute('SELECT alias,SUM(cost) FROM calls WHERE day=? GROUP BY alias', (today,)))
        return {name: cap-used.get(name,0) for name,_,cap in self.keys
                if (today,name,self.models[tier]) not in self.blocked}

    def balance(self, *, issue, demand=False, paper=''):
        """Return the tightest balance and the scope to report if the draft cannot fit."""
        today = day()
        buckets = {'issue': '' if demand else issue, 'demand': today if demand else '', 'paper': paper}
        balance = min(self._balances(today,buckets), key=lambda pair: pair[0])
        if paper:
            room = max(self._draft_balances(today).values(), default=0)
            if room < balance[0]:
                return room, 'key'
        return balance

    def remaining(self, **scope):
        return self.balance(**scope)[0]

    def check_step(self, step):
        if step:
            record = self.db.execute('SELECT call_id FROM paid_steps WHERE step=?', (step,)).fetchone()
            if record:
                raise PaidStep(record[0])

    def _paper_floor(self, prompt='', context=None):
        # Include the known draft prefix and one mandatory search. The returned
        # citations and final text size are unknown. Only the search is reserved.
        from mission_daily_paper import _request
        cfg = self.rates['paper']
        output = min(8000, cfg['max_completion_tokens'])
        draft = _request(prompt,dict(context or {},text=''),dict(cfg,max_completion_tokens=output))
        model = self.models['pro']
        size = len(encode(dict(draft,model=model,store=False))) + 1536
        return price(self.rates,model,size,0,output,1)

    def finish_room(self, pending, voting=None):
        """Price a grounded draft and its correction, plus up to three full ballots."""
        if not pending:
            return 0
        model = self.models['standard']
        drafts = 2*pending*price(self.rates,model,EDIT_INPUT,0,EDIT_OUTPUT,0)
        # The ballot contains bounded title, reasons and quotes, never article text.
        voting = pending if voting is None else voting
        votes = 3*price(self.rates,model,8192+5120*voting,0,1200+175*voting,0) if voting else 0
        return drafts+votes

    def _reserve(self, name, cap, model, cost, issue, demand, paper, step='', minimum=0, keep=0):
        # A crash leaves the full reservation charged, never an unaccounted request.
        with self.db as db:
            db.execute('BEGIN IMMEDIATE')
            # Waiting for the writer lock can cross Beijing midnight.
            today = day()
            if demand and demand is not True and demand != today:
                raise Budget('demand')
            buckets = {'issue': '' if demand else issue, 'demand': today if demand else '', 'paper': paper}
            self.check_step(step)
            for available, scope in self._balances(today,buckets):
                if max(cost,minimum) > available:
                    raise Budget(scope)
                if cost+keep > available:
                    raise NoRoom(scope)
            if keep and cost+keep > sum(max(0,v) for v in self._draft_balances(today,'standard').values()):
                raise NoRoom('key')
            if minimum:
                # Search and draft can use different channels. Never buy a search
                # if even the cheapest draft is already impossible under the lock.
                fee = amount(self.rates['web_search_usd'])
                if not any(room >= (minimum if alias == name else minimum-fee)
                           for alias,room in self._draft_balances(today).items()):
                    return None
            used = db.execute('SELECT COALESCE(SUM(cost),0) FROM calls WHERE day=? AND alias=?',
                              (today, name)).fetchone()[0]
            if used + cost > cap:
                return None
            row = db.execute('INSERT INTO calls(day,alias,issue,demand,paper,model,cost) VALUES(?,?,?,?,?,?,?)',
                             (today, name, *buckets.values(), model, cost)).lastrowid
            if step:
                db.execute('INSERT INTO paid_steps(step,call_id) VALUES(?,?)', (step, row))
        return row, buckets, today, name, cap

    def _settle(self, hold, model, reserved, usage, rejected=False, unanswered=False):
        row, buckets, today, name, cap = hold
        cost = price(self.rates, model, *usage) if usage else reserved
        with self.db as db:
            # Transport failures and explicit server errors keep the full reservation.
            # A completed response, even with missing usage, must not be bought again.
            if rejected or unanswered:
                db.execute('DELETE FROM paid_steps WHERE call_id=?', (row,))
            if rejected:
                db.execute('DELETE FROM calls WHERE id=?', (row,))
                return
            db.execute('UPDATE calls SET cost=?,inputs=?,cached=?,outputs=?,searches=? WHERE id=?',
                       (cost, *(usage or (None,)*4), row))
            for field, bucket in {**buckets, 'day': today, 'key': today + '/' + name}.items():
                if not bucket:
                    continue
                if field == 'key':
                    used = db.execute('SELECT SUM(cost) FROM calls WHERE day=? AND alias=?', (today, name)).fetchone()[0]
                    limit = cap
                else:
                    used, limit = self._bucket(field, bucket)
                if (used >= self.rates['warn_fraction'] * limit and
                        db.execute('INSERT OR IGNORE INTO warnings VALUES(?,?)', (field, bucket)).rowcount):
                    print('早报预算提醒，已达预警线。', field, file=sys.stderr)
        self.bill.append(dict(model=model, estimated=not usage, usd=cost/NANO,
                              **dict(zip(('input','cached','output','searches'), usage or (None,)*4))))

    def call(self, tier, payload, *, issue, demand=False, paper='', before_charge=None, step='', draft_prefix=None):
        if not issue:
            raise ValueError()
        model = self.models[tier]
        body = dict(payload, model=model, store=False)
        search = 'tools' in body
        path = '/responses' if search else '/chat/completions'
        # UTF-8 bytes bound uncached text tokens. Include framing plus hosted search's 128k window.
        maximum = len(encode(body)) + 1024 + (131072 if search else 0)
        output = body['max_output_tokens' if search else 'max_completion_tokens']
        if maximum > self.rates['long_input'] or (search and not 1 <= body['max_tool_calls'] <= self.rates['paper']['search_max_calls']):
            raise ValueError()
        cost = price(self.rates, model, maximum, 0, output, body.get('max_tool_calls', 0))
        minimum = self._paper_floor(**(draft_prefix or {})) if search and paper else 0
        if self.resume > time.monotonic():
            raise Unavailable('限流等待中。')
        exhausted = False
        channels = self.keys
        if minimum:
            # If search has to keep its full prepayment, protect the only viable
            # draft channel by trying the other channels first.
            floor = minimum - amount(self.rates['web_search_usd'])
            viable = [k for k,v in self._draft_balances(day()).items() if v >= floor]
            if len(viable) == 1:
                channels = sorted(channels,key=lambda entry: entry[0] == viable[0])
        for name, key, cap in channels:
            if (day(), name, model) in self.blocked:
                continue
            for attempt in range(2):
                # Recheck the lease and its outstanding work on a key change or after a wait.
                keep = before_charge() if before_charge is not None else 0
                if maximum<=EDIT_INPUT and Path(step).name.startswith('edit-'):
                    # Spend the reserved compact draft even if older work predates the allowance.
                    keep = 0
                hold = self._reserve(name, cap, model, cost, issue, demand, paper, step, minimum, keep or 0)
                if not hold:
                    exhausted = True
                    break
                rejected, usage, usable, metered = False, None, False, False
                try:
                    status, headers, response = self.transport(key, path, body)
                    if not isinstance(response, dict):
                        raise Unavailable('接口响应不完整。')
                    metered = isinstance(response.get('usage'), dict) and bool(response['usage'])
                    usable = status == 200 and usable_result(response, search, body)
                    rejected = status in (400, 401, 403, 404, 422, 429) and not metered
                    if metered:
                        usage = tokens(response, search)
                finally:
                    self._settle(hold, model, cost, usage, rejected, unanswered=not (metered or usable))
                if step and not usable:
                    if metered:
                        self.check_step(step)
                    if not rejected:
                        raise Unavailable('接口没有返回可用的稿件。')
                if status == 200:
                    return response
                error = response.get('error')
                code = error.get('code') if isinstance(error, dict) else None
                if status in (401, 403) or (status == 429 and code == 'insufficient_quota'):
                    self.blocked.add((day(), name, model))
                    break
                if status == 429:
                    delay = retry_after(headers)
                    resume = time.monotonic() + delay
                    self.gate.resume = max(resume,self.gate.resume)
                    if attempt or delay > 120:
                        raise Unavailable('限流，已按响应时间暂停。')
                    self.sleep(delay)
                    if self.gate.resume > resume:
                        raise Unavailable('限流等待中。')
                    self.gate.resume = 0
                    continue
                raise Unavailable(f'模型接口返回 HTTP {int(status)}。')
        if exhausted:
            raise Budget('key')
        raise Unavailable('没有可用的写作凭据。')
