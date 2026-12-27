"""图书管理员：内置在资料页里的问答助手。查和写都在有模型的那台机器上（mission_librarian.py、mission_find.py），这里只管排队和谁能看。

- 机器来取问题（next_ask），带走提问的人能进哪些房间（vault.rooms）；边查边记进度和用到了哪几份（step），最后交回答（answer）。
  机器主动来，本站不连它；钥匙只认这台机器，不是哪个成员。
- 用到哪几份以机器报的为准，但只用来记录和核对，不会因此多给谁看。交回答时有一份提问的人已经看不到了，就作废重排。
- 出处只认用到过的；对不上的当场标出来。一个问题最多记 ROUNDS 轮，几分钟没动静就重新排上，最多试 TRIES 次。
- 谁能看问答：提问的人总能看；别人要等答完，还要看得到这一串里用到过的每一份和问的那个项目（私密项目要是里面的人），不然就当没有这一问。
- 接着问时，前几问用到的也算这一问用到的：回答里可能把它们又说了一遍。"""
import json
import re
import secrets
from datetime import datetime, timedelta, timezone

from itsdangerous import BadData, URLSafeSerializer

from . import library, private, vault
from .db import connect
from .service import InvalidAction, now

ASK_LIMIT, ANSWER_LIMIT = 1000, 10000
ROUNDS, STEPS = 10, 20      # 一个问题最多记几轮，一轮最多几样
LEASE, TRIES = 10, 3        # 取走后几分钟没动静就放回去，最多试几次
EARLIER = 4                 # 接着问时带上前几问
KINDS = {'资料': 'doc', '任务': 'task', '手帳': 'note', '寄合': 'talk'}
LABELS = {kind: label for label, kind in KINDS.items()}
KIND = r'资料|任务|手帳|手帐|寄合'
NUMBER = r'\s*(?:[#＃]\s*)?(\d+)'   # 先读完整数字，超过九位也要标错，不能漏过或截短。
EACH = re.compile(rf'(?:\s*({KIND}))?{NUMBER}')
CITED = re.compile(rf'[\[［【]\s*((?:{KIND}){NUMBER}(?:\s*[,，、;；和]{EACH.pattern})*)\s*[\]］】]')   # 也认 [资料 7, 8]
KEY = 'librarian.'   # 钥匙的开头
OLD = '这台机器上的 mission 太旧，请先更新：运行 mission update，再重新启动图书管理员。'


def ago(minutes):
    return (datetime.now(timezone.utc) - timedelta(minutes=minutes)).isoformat(timespec='seconds')


def label(ref):
    return f'{LABELS[ref[0]]} {ref[1]}'


# ---------------- 钥匙：图书管理员是网站自带的，不是哪个成员，凭它取问题、交回答、取库里的内容，别的都碰不到 ----------------
def new_key(path, secret):
    """换一把，旧的马上失效。库里只记编号，光有库做不出钥匙。"""
    number = secrets.token_urlsafe(16)
    with connect(path, write=True) as db:
        db.execute("INSERT INTO meta (key,value) VALUES ('librarian_key',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (number,))
    return KEY + URLSafeSerializer(secret, salt='mission-librarian').dumps(number)


def holds_key(path, secret, token):
    if not token.startswith(KEY):
        return False
    try:
        number = URLSafeSerializer(secret, salt='mission-librarian').loads(token[len(KEY):])
    except BadData:
        return False
    with connect(path) as db:
        row = db.execute("SELECT value FROM meta WHERE key='librarian_key'").fetchone()
    return bool(row) and number == row[0]


# ---------------- 谁能看 ----------------
SELECT = '''SELECT a.*,u.name user_name FROM asks a JOIN users u ON u.id=a.user_id'''


def _used(row):
    """这一问用到过的每一份，标没标出来都算。"""
    return {tuple(ref) for step in json.loads(row['trail']) for ref in step['refs']} | {tuple(ref) for ref in json.loads(row['sources'])}


def _open(db, viewer, rows):
    """这些问答里，用到的内容和问的项目 TA 都看得到的：{编号}。用到的有一份已经没有了，不知道原来给谁看，就当看不到。"""
    used = {row['id']: _used(row) for row in rows}
    seen = vault.seen(db, viewer, set().union(*used.values()))
    names = {row['project'] for row in rows} - {''}
    known = {''} | (names & library.projects(db, viewer) if names else names)
    known -= {name for name in known if (inside := private.folk(db, name)) is not None and viewer not in inside}     # 只被单独选进一个任务的人，不算项目里的
    return {row['id'] for row in rows if row['project'] in known and used[row['id']] <= seen}


def _threads(db, viewer, tops):
    """{最早那一问的编号: [TA 看得到的几问]}。自己问的总在；别人的要答完了（没答完还不知道会用到什么），并且整串都看得到。"""
    groups = {}
    for row in db.execute(f"{SELECT} WHERE COALESCE(a.thread_id,a.id) IN ({','.join('?' * len(tops))}) ORDER BY a.id", tops):
        group = groups.setdefault(row['thread_id'] or row['id'], [])
        if row['answered_at'] or row['user_id'] == viewer:
            group.append(row)
    clear = _open(db, viewer, [row for rows in groups.values() for row in rows])
    return {top: rows if all(row['id'] in clear for row in rows) else [row for row in rows if row['user_id'] == viewer] for top, rows in groups.items()}


def _state(row):
    return ('done' if row['answered_at'] else 'doing' if row['taken_at'] and row['taken_at'] > ago(LEASE) else 'failed' if row['tries'] >= TRIES else 'waiting')


def _ready(db, rows, viewer):
    """给页面和接口用：状态、是不是只有部分人看得到、查过什么、出处（只列 TA 现在看得到的）。"""
    everyone = _open(db, None, rows)
    refs = {row['id']: [tuple(ref) for ref in json.loads(row['sources'])] for row in rows}
    names = vault.names(db, vault.seen(db, viewer, set().union(*refs.values())))
    return [dict(row, state=_state(row), closed=row['id'] not in everyone, trail=[step['say'] for step in json.loads(row['trail']) if step['say']],
                 sources=[dict(kind=ref[0], id=ref[1], label=label(ref), name=names[ref]) for ref in refs[row['id']] if ref in names]) for row in rows]


def thread(db, ask_id, viewer):
    """一串问答，早的在前；这一问 TA 看不到就是空的。"""
    row = db.execute('SELECT COALESCE(thread_id,id) FROM asks WHERE id=?', (ask_id,)).fetchone()
    rows = _threads(db, viewer, [row[0]])[row[0]] if row else []
    return _ready(db, rows, viewer) if any(row['id'] == ask_id for row in rows) else []


def one(db, ask_id, viewer):
    return next((row for row in thread(db, ask_id, viewer) if row['id'] == ask_id), None)


def recent(db, viewer, limit=20):
    """最近问过的，一串算一个，写 TA 看得到的最早那一问。"""
    found, at = [], 0
    while len(found) < limit:
        tops = [row[0] for row in db.execute('SELECT COALESCE(thread_id,id) top FROM asks GROUP BY top ORDER BY MAX(id) DESC LIMIT ? OFFSET ?', (limit * 2, at))]
        if not tops:
            break
        at += len(tops)
        shown = _threads(db, viewer, tops)
        found += [shown[top] for top in tops if shown[top]]
    found = found[:limit]
    return [dict(row, more=len(rows) - 1) for row, rows in zip(_ready(db, [rows[0] for rows in found], viewer), found)]


def let_go(db, refs):
    """这几份原来全员都能看，现在彻底删掉了：用到过它们的问答还给大家看，不再算用到它们。别的没有了的，问答只给提问的人看。"""
    refs = set(refs)
    for row in db.execute('SELECT id,trail,sources FROM asks').fetchall() if refs else ():
        if refs & _used(row):
            left = lambda found: [ref for ref in found if tuple(ref) not in refs]
            db.execute('UPDATE asks SET trail=?,sources=? WHERE id=?', (json.dumps([dict(step, refs=left(step['refs'])) for step in json.loads(row['trail'])], ensure_ascii=False),
                       json.dumps(left(json.loads(row['sources']))), row['id']))


def beyond_leads(db, ask_id):
    """这一问用到的，有没有主负责人本来看不到的（多半是私密任务里的）。"""
    refs = _used(db.execute('SELECT trail,sources FROM asks WHERE id=?', (ask_id,)).fetchone())
    return any(not refs <= vault.seen(db, lead['id'], refs) for lead in library.leads(db))


# ---------------- 排队、取走、记进度、交回来 ----------------
def ask(path, user_id, question, project='', via='web', after=None):
    """提一个问题；after 是接着哪一问，同一串的都记在最早那一问下面。"""
    question = library._text(question, '问题', ASK_LIMIT)
    library.check_secrets(question)
    with connect(path, write=True) as db:
        waiting = db.execute('SELECT COUNT(*) FROM asks WHERE user_id=? AND answered_at IS NULL AND tries<?', (user_id, TRIES)).fetchone()[0]
        if waiting >= 10:
            raise InvalidAction('你已经有 10 个问题在排队，等答完几个再问。')
        before = one(db, after, user_id) if after else None
        if after and not before:
            raise InvalidAction('没有那个问题，重新问一个吧。')
        return db.execute('INSERT INTO asks (user_id,thread_id,project,question,via,created_at) VALUES (?,?,?,?,?,?)',
                          (user_id, (before['thread_id'] or before['id']) if before else None, before['project'] if before else (project or '').strip()[:60],
                           question, via, now())).lastrowid


def online(db):
    """图书管理员几分钟内来过没有。"""
    row = db.execute("SELECT value FROM meta WHERE key='librarian_at'").fetchone()
    return bool(row and row[0] > ago(3))


def _here(db):
    db.execute("INSERT INTO meta (key,value) VALUES ('librarian_at',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (now(),))


STATUS = re.compile(r'进度|项目现状|进展|做到哪|完成了没|已(?:经)?(?:做|实现|采用|完成|用)|'
                    r'谁负责|上线|落地了|任务状态|截止|验收|(?:项目|团队|我们|课题).{0,18}(?:现在|用了|用的|采用|用什么|目前|现状|做了)|'
                    r'\b(?:status|progress|deadline|deployed|shipped)\b', re.I)
READING_REQUEST = re.compile(r'论文|文献|简读|精读|早报|arxiv', re.I)
RESEARCH = re.compile(r'论文|文献|简读|精读|早报|相关工作|这篇|数据集|算法|基线|训练方法|方法|对比实验|'
                      r'\b(?:arxiv|papers?|methods?|algorithms?|baselines?|related work|datasets?)\b', re.I)


def _readings(row):
    """按提问者的原话决定，工具改写的查询不能把进度问题改成查论文。"""
    question = row['question']
    if STATUS.search(question):
        return False
    if row['project'] and row['project'] != library.DAILY_SHELF:
        return bool(READING_REQUEST.search(question))
    return row['project'] == library.DAILY_SHELF or bool(RESEARCH.search(question))


def _reports(db, refs):
    docs = [n for kind,n in refs if kind=='doc']
    found = set()
    for i in range(0,len(docs),500):
        part = docs[i:i+500]
        found.update(('doc',r[0]) for r in db.execute(
            f"SELECT id FROM docs WHERE daily_item_id IS NOT NULL AND id IN ({','.join('?'*len(part))})",part))
    return found


def _before(db, row):
    """同一串里前几问，只带提问的人在网页上也看得到、用到的内容现在也都看得到的：([{question, answer}], 它们用到过的全部)。"""
    top = row['thread_id']
    rows = [old for old in _threads(db, row['user_id'], [top])[top] if old['id'] < row['id'] and old['answered_at']] if top else []
    clear = _open(db, row['user_id'], rows)
    rows = [old for old in rows if old['id'] in clear][-EARLIER:]
    if rows and not _readings(row):
        reports = _reports(db, set().union(*map(_used, rows)))
        rows = [old for old in rows if not (_used(old) & reports)]
    refs = set().union(*map(_used, rows))
    return [dict(question=old['question'], answer=old['answer']) for old in rows], vault.seen(db, row['user_id'], refs)


def _last_poll(db, poll):
    """只有一台常驻机器。只记上次实际领走的题号和轮次，不保存问题或上下文。"""
    if poll is not None:
        saved = db.execute("SELECT value FROM meta WHERE key='librarian_poll'").fetchone()
        if saved:
            key, number, turn = json.loads(saved[0])
            if key == poll:
                return number, turn


def next_ask(path, on_claim=None, poll=None):
    """取走排在最前的一个问题；没有就返回 None。平时只读，一分钟记一次「来过」。"""
    if poll is not None and not re.fullmatch('[0-9a-f]{32}', poll):
        raise InvalidAction('poll 需要是 32 位小写十六进制编号。')
    waiting = 'answered_at IS NULL AND tries<? AND (taken_at IS NULL OR taken_at<=?)'
    with connect(path) as db:
        seen = db.execute("SELECT value FROM meta WHERE key='librarian_at'").fetchone()
        if seen and seen[0] > ago(1) and not _last_poll(db, poll) and not db.execute(
                f'SELECT 1 FROM asks WHERE {waiting} LIMIT 1', (TRIES, ago(LEASE))).fetchone():
            return None
    with connect(path, write=True) as db:
        _here(db)
        repeat = _last_poll(db, poll)
        if repeat:
            row = db.execute('''SELECT * FROM asks WHERE id=? AND tries=? AND answered_at IS NULL
                                AND rounds=0 AND taken_at>?''', (*repeat, ago(LEASE))).fetchone()
            if row and any(not step.get('context') for step in json.loads(row['trail'])):
                return None
        else:
            row = db.execute(f'SELECT * FROM asks WHERE {waiting} ORDER BY id LIMIT 1', (TRIES, ago(LEASE))).fetchone()
        if not row:
            return None
        # 即使是补拿，也按此刻的权限取上下文，保留原始租期和尝试次数。
        before, refs = _before(db, row)
        history = [dict(say='', refs=sorted(refs), context=True)] if refs else []
        turn = row['tries'] if repeat else row['tries'] + 1
        db.execute('UPDATE asks SET taken_at=?,tries=?,rounds=0,trail=? WHERE id=?',
                   (row['taken_at'] if repeat else now(), turn, json.dumps(history), row['id']))
        if poll and not repeat:
            db.execute("INSERT OR REPLACE INTO meta (key,value) VALUES ('librarian_poll',?)", (json.dumps([poll, row['id'], turn]),))
        rooms = vault.rooms(db, row['user_id'])
        if on_claim:
            on_claim(db)  # 领题和让出后台这一步一起生效。断线不会卡在两次请求中间。
    return dict(id=row['id'], turn=turn, question=row['question'], project=row['project'], rooms=rooms, before=before, today=now()[:10], readings=_readings(row))


def _taken(db, ask_id, turn=None):
    """取走了还没答完的。turn 是第几次取走的：放久了又给了别人，前一个就不能再往里写。"""
    row = db.execute('SELECT * FROM asks WHERE id=?', (ask_id,)).fetchone()
    if not row or not row['taken_at']:
        raise InvalidAction('要先取走这个问题，才能接着做。')
    if row['answered_at']:
        raise InvalidAction('这个问题已经答过了。')
    if turn not in (None, row['tries']):
        raise InvalidAction('这个问题放得太久，已经重新给出去了，这次的不算。')
    return row


def step(path, ask_id, did, turn=None):
    """记下查了什么、用到了哪几份；返回还能不能再查。say 是空的只记用到了什么，不算一轮。"""
    if not isinstance(did, list) or not 0 < len(did) <= STEPS or not all(isinstance(item, dict) and isinstance(item.get('say', ''), str) for item in did):
        raise InvalidAction(f'did 要写成 [{{say, refs}}, …]，一次最多 {STEPS} 样。')
    # 目录、筛选提示和附件名也影响谁能看回答。旧机器只报 refs，仍按原来的出处处理。
    trail = []
    for item in did:
        refs = vault.tidy(item.get('refs', []), 1000)
        context = item.get('context') is True
        trail.append(dict(say=' '.join(item.get('say', '').split())[:200], context=context,
                          refs=refs if context else [ref for ref in refs if ref[0] in LABELS]))
    with connect(path, write=True) as db:
        row = _taken(db, ask_id, turn)
        _here(db)
        rounds = row['rounds'] + any(item['say'] for item in trail)
        db.execute('UPDATE asks SET taken_at=?,rounds=?,trail=? WHERE id=?', (now(), rounds, json.dumps(json.loads(row['trail']) + trail, ensure_ascii=False), ask_id))
        return dict(more=rounds < ROUNDS)


def release(path, ask_id, turn=None):
    """模型出错了：放回去马上重排，不用等到时限。"""
    with connect(path, write=True) as db:
        _taken(db, ask_id, turn)
        db.execute('UPDATE asks SET taken_at=NULL WHERE id=?', (ask_id,))


def answer(path, ask_id, text, model='', turn=None):
    """交回答。用到的有一份提问的人现在看不到了，这次就作废、重新排上；出处只认用到过的，别的写成「出处对不上」。"""
    text = library._text(text, '回答', ANSWER_LIMIT)
    with connect(path, write=True) as db:
        row = _taken(db, ask_id, turn)
        _here(db)
        refs = _used(row)
        if not refs <= vault.seen(db, row['user_id'], refs):
            db.execute("UPDATE asks SET taken_at=NULL,rounds=0,trail='[]' WHERE id=?", (ask_id,))
            return dict(id=ask_id, answered=False, again=True)
        # 上文和提示只参与权限复查。后来真正读到同一份时，本轮仍可引用它。
        citable = {tuple(ref) for step in json.loads(row['trail']) if not step.get('context') for ref in step['refs']}
        reports = _reports(db, refs)
        if reports and not _readings(row):
            # Older workers can return unlabelled suggestions from a previous mirror. Do not pass such an answer off as project evidence.
            text, citable = '没有能核对的项目资料，我无法确认。论文解读不代表项目现状。', set()
        used = []

        def check(found):
            shown, kind = [], ''
            for part in EACH.finditer(found[1]):
                kind = (part[1] or kind).replace('帐', '帳')
                ref = (KINDS[kind], int(part[2])) if len(part[2]) <= 9 else None
                if ref in citable:
                    used.append(ref)
                    note = f'（论文解读，{library.DAILY_LABEL}，不代表项目现状）' if ref in reports else ''
                    shown.append(f'[{label(ref)}]'+note)
                else:
                    shown.append('（出处对不上）')
            return ''.join(dict.fromkeys(shown))
        text, cited = CITED.subn(check, text)
        if not cited and citable & reports:
            text = '未标明论文解读的出处，我无法确认。'
        if cited and not used:   # 所有出处都对不上，不能留下像是已证实的结论。
            partial = '这次只查了全员能看的内容。'
            text = '没有能核对的出处，我无法确认。（出处对不上）' + ('\n\n' + partial if text.endswith(partial) else '')
        db.execute('UPDATE asks SET answer=?,sources=?,model=?,answered_at=? WHERE id=?',
                   (text[:ANSWER_LIMIT], json.dumps(list(dict.fromkeys(used))), str(model)[:80], now(), ask_id))
        return dict(id=ask_id, answered=True)
