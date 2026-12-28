"""交给图书管理员的活：别的项目、别的 AI 交来说明和材料，有模型的那台机器空下来时一件件做（机器端在 mission_job.py）。

- 只有交活的人看得到，主负责人也不例外。做完、没做成就清掉材料，结果留 KEEP 天。
- 机器来取时，没做完就总给同一件，所以有人提问时停下不用还，回头重做。几个人都交了，就轮着做。"""
import json

from . import library
from .db import connect
from .librarian import ago
from .service import InvalidAction, now

WISH, RESULT, SHAPE = 4000, 30000, 8000   # 说明、结果、格式各最多多少字；材料和资料的正文一样
WAITING, TRIES = 100, 2                   # 一个人最多排几件，一件最多试几次
KEEP = 7
COLUMNS = 'id,name,wish,state,note,model,created_at,taken_at,done_at'


def _shape(schema):
    if schema is None:
        return ''
    if not isinstance(schema, dict) or schema.get('type') != 'object' or not isinstance(schema.get('properties'), dict) or not schema['properties']:
        raise InvalidAction('schema 要是 JSON Schema，最外层写 {"type": "object", "properties": {…}}。')
    if not isinstance(schema.get('required', []), list) or not all(isinstance(one, dict) for one in schema['properties'].values()):
        raise InvalidAction('schema 的 required 要是列表，properties 里每一项要是对象。')
    text = json.dumps(schema, ensure_ascii=False)
    if len(text) > SHAPE:
        raise InvalidAction(f'schema 不能超过 {SHAPE} 字。')
    return text


def send(path, user_id, wish, material='', name='', schema=None, think=False):
    wish, shape = library._text(wish, '说明', WISH), _shape(schema)
    material = library._text(material, '材料', library.BODY_LIMIT) if material.strip() else ''
    library.check_secrets(wish, '说明里')
    library.check_secrets(material)
    with connect(path, write=True) as db:
        if db.execute("SELECT COUNT(*) FROM jobs WHERE user_id=? AND state='waiting'", (user_id,)).fetchone()[0] >= WAITING:
            raise InvalidAction(f'你已经有 {WAITING} 件活在排队，等做完一些再交。')
        return db.execute('INSERT INTO jobs (user_id,name,wish,material,schema,think,created_at) VALUES (?,?,?,?,?,?,?)',
                          (user_id, ' '.join(name.split())[:120], wish, material, shape, int(think), now())).lastrowid


def _shown(row):
    item = dict(row)
    taken = item.pop('taken_at')
    if item['state'] == 'waiting' and taken and taken > ago(10):
        item['state'] = 'doing'
    return item


def listing(db, user_id, ids=None, limit=20):
    """自己交的，新的在前，不带结果。"""
    some = f" AND id IN ({','.join('?' * len(ids))})" if ids else ''
    rows = db.execute(f'SELECT {COLUMNS} FROM jobs WHERE user_id=?{some} ORDER BY id DESC LIMIT ?', (user_id, *(ids or ()), limit))
    return [_shown(row) for row in rows]


def one(db, job_id, user_id):
    row = db.execute(f'SELECT {COLUMNS},result,schema FROM jobs WHERE id=? AND user_id=?', (job_id, user_id)).fetchone()
    if not row:
        return None
    item = _shown(row)
    shaped = item.pop('schema')
    if item['state'] != 'done':
        item['result'] = None
    elif shaped:
        item['result'] = json.loads(item['result'])
    return item


def drop(path, user_id, job_id):
    with connect(path, write=True) as db:
        if not db.execute('DELETE FROM jobs WHERE id=? AND user_id=?', (job_id, user_id)).rowcount:
            raise InvalidAction('没有这件活，或者结果已经过期清掉了。')


def able(db):
    """机器最近一天来取过活没有。旧的机器端只答题，不会来取。"""
    row = db.execute("SELECT value FROM meta WHERE key='jobs_at'").fetchone()
    return bool(row and row[0] > ago(24 * 60))


# ---------------- 机器用的 ----------------
def next_job(path):
    """最久没轮到的人先做，同一个人按交来的先后。没有活时平时只读。"""
    with connect(path) as db:
        seen = db.execute("SELECT value FROM meta WHERE key='jobs_at'").fetchone()
        if seen and seen[0] > ago(60) and not db.execute("SELECT 1 FROM jobs WHERE state='waiting' LIMIT 1").fetchone():
            return None
    with connect(path, write=True) as db:
        db.execute("INSERT INTO meta (key,value) VALUES ('jobs_at',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (now(),))
        row = db.execute('''SELECT * FROM jobs j WHERE state='waiting' ORDER BY
                            (SELECT COALESCE(MAX(done_at),'') FROM jobs d WHERE d.user_id=j.user_id),id LIMIT 1''').fetchone()
        if not row:
            return None
        db.execute('UPDATE jobs SET taken_at=? WHERE id=?', (now(), row['id']))
    return dict(id=row['id'], name=row['name'], wish=row['wish'], material=row['material'], think=bool(row['think']),
                schema=json.loads(row['schema']) if row['schema'] else None)


def _open(db, job_id):
    row = db.execute("SELECT * FROM jobs WHERE id=? AND state='waiting'", (job_id,)).fetchone()
    if not row:
        raise InvalidAction('这件活已经撤回或者做完了。')
    return row


def done(path, job_id, result, model=''):
    result = library._text(result, '结果', RESULT)
    with connect(path, write=True) as db:
        if _open(db, job_id)['schema']:
            try:
                fits = isinstance(json.loads(result), dict)
            except ValueError:
                fits = False
            if not fits:
                raise InvalidAction('这件活要交 JSON 对象。')
        db.execute("UPDATE jobs SET state='done',result=?,note='',model=?,done_at=?,material='' WHERE id=?", (result, str(model)[:80], now(), job_id))


def release(path, job_id, why=''):
    """这次没做成。试满次数就停下，把原因告诉交活的人。"""
    with connect(path, write=True) as db:
        tries = _open(db, job_id)['tries'] + 1
        db.execute('UPDATE jobs SET tries=?,note=?,taken_at=NULL WHERE id=?', (tries, ' '.join(why.split())[:200], job_id))
        if tries >= TRIES:
            db.execute("UPDATE jobs SET state='failed',done_at=?,material='' WHERE id=?", (now(), job_id))
        return tries < TRIES
