"""按意思找：不同的人写同一件事，用词不一样、也没有互相链接，照样找得到。

- 每段文字的向量由有模型的那台机器算：它来取还没算的段落，交回结果（index），每一维一个 -127 到 127 的整数。本站不连模型。
- 一行算一段，不带标题：一段里混着几件事，意思就被搅平了；随手起的标题会让不相干的看着像。
- 找的时候分两步：先只比每一维的正负号，数有几位不同，几万段也很快；再拿挑出来的几十段用整数细比。
- 算好一份就找出和它内容相近的几份记下来（alike）：两段话互相都是对方最像的那一段才算。只当线索，不一定有关。
- 只用来找，不改任何内容。没有这样的机器时，照旧按字搜。正文变了，旧的编码就不再用，等重新算。
- 传进来的 items 是大家都能看的内容（librarian.holdings），私密的、收起来的不在里面，所以也找不出来。"""
import base64
import binascii
import heapq
import math
import re
from array import array
from operator import mul

from .db import connect
from .service import InvalidAction

SIZE, SHORT, PARTS = 200, 12, 400   # 一段最多多少字、少于多少字就并到下一段、一份最多几段
BATCH, ROUGH = 64, 60               # 一次取几段去算；先按正负号挑多少段出来细比
ALIKE, KEEP, OWN = .6, 3, 80        # 多像才记成相近、每份最多连几份、找相近时最多看自己的几段
COPIES = 3                          # 几乎一样的段落别处还有这么多，就是套的格式，不拿来连


def cut(item):
    """一行一段；太短的并到下一段，太长的在句末切开，空行和小标题处断开。"""
    pieces, now = [], ''
    for line in item['text'].splitlines():
        line = line.strip()
        if not re.search(r'\w', line):   # 空行和表格的分隔线
            if len(now) >= SHORT:
                pieces, now = [*pieces, now], ''
            continue
        for part in re.findall(rf'.{{1,{SIZE}}}(?:[。！？；.!?;]|$)|.{{1,{SIZE}}}', line) if len(line) > SIZE else [line]:
            if now and (len(now) >= SHORT or len(now) + len(part) > SIZE or line.startswith('#')):
                pieces, now = [*pieces, now], ''
            now += ('\n' if now else '') + part
    return [piece for piece in [*pieces, now] if piece][:PARTS] or [item['name']]


def stamp(item):
    return f"{item['at']}/{len(item['name'])}/{len(item['text'])}"


def decode(codes):
    try:
        found = [base64.b64decode(code, validate=True) for code in codes]
    except (TypeError, ValueError, binascii.Error):
        raise InvalidAction('编码不是合法的 base64。')
    if any(not 128 <= len(code) <= 1024 for code in found):
        raise InvalidAction('编码要有 128 到 1024 维。')
    return [array('b', code) for code in found]


def signs(vector):
    return int(''.join('1' if x > 0 else '0' for x in vector), 2)


def _cosine(one, two):
    size = math.sqrt(sum(map(mul, one, one)) * sum(map(mul, two, two)))
    return sum(map(mul, one, two)) / size if size and len(one) == len(two) else 0.0


def using(db):
    """现在用的是哪个向量模型；没有就是空的。"""
    row = db.execute("SELECT value FROM meta WHERE key='index_model'").fetchone()
    return row[0] if row else ''


def _codes(db, items):
    """{哪份: [(第几段, 正负号)]}，只要和现在的正文对得上的。"""
    fresh, found = {item['ref']: stamp(item) for item in items}, {}
    for row in db.execute('SELECT kind,ref_id,part,stamp,signs FROM pieces WHERE model=? ORDER BY part', (using(db),)):
        if fresh.get((row['kind'], row['ref_id'])) == row['stamp']:
            found.setdefault((row['kind'], row['ref_id']), []).append((row['part'], int.from_bytes(row['signs'], 'big')))
    return found


def _vectors(db, keys):
    """{(哪份, 第几段): 整数向量}"""
    found = {}
    for (kind, number), part in keys:
        row = db.execute('SELECT vector FROM pieces WHERE kind=? AND ref_id=? AND part=?', (kind, number, part)).fetchone()
        if row:
            found[(kind, number), part] = array('b', row[0])
    return found


# ---------------- 找 ----------------
def closest(db, items, meaning):
    """按意思排：[(多像, 哪份, 哪一段)]，每份取最像的那一段。meaning 是 {model, codes}，模型对不上就当没有。"""
    if not isinstance(meaning, dict) or meaning.get('model') != using(db) or not isinstance(meaning.get('codes'), list):
        return []
    every, best = [(code, (ref, part)) for ref, parts in _codes(db, items).items() for part, code in parts], {}
    for query in decode(meaning['codes'][:4]):
        mark = signs(query)
        near = heapq.nsmallest(ROUGH, (((mark ^ code).bit_count(), key) for code, key in every))
        for (ref, part), vector in _vectors(db, [key for _, key in near]).items():
            score = _cosine(query, vector)
            if score > best.get(ref, (0, 0))[0]:
                best[ref] = (score, part)
    at = {item['ref']: item for item in items}
    return sorted(((score, at[ref], part) for ref, (score, part) in best.items()), key=lambda row: (-row[0], row[1]['ref']))


def alike(db, items, ref):
    """和这一份内容相近的：[哪份]，最像的在前。"""
    at = {item['ref']: item for item in items}
    rows = db.execute('''SELECT kind_b kind,id_b id,score FROM alike WHERE kind_a=:k AND id_a=:i
        UNION SELECT kind_a,id_a,score FROM alike WHERE kind_b=:k AND id_b=:i ORDER BY score DESC''', dict(k=ref[0], i=ref[1]))
    return [at[row['kind'], row['id']] for row in rows if (row['kind'], row['id']) in at][:KEEP]


def pairs(db, items):
    """所有连上的两份，给「哪些项目有关」用。"""
    at = {item['ref']: item for item in items}
    for row in db.execute('SELECT * FROM alike ORDER BY score DESC'):
        one, two = at.get((row['kind_a'], row['id_a'])), at.get((row['kind_b'], row['id_b']))
        if one and two:
            yield one, two


# ---------------- 算 ----------------
def _join(db, at, codes, ref):
    """一份算齐了，找和它内容相近的：[(另一份, 多像)]。两段互相都是对方最像的才算；同名的不算，多半是各项目套的同一个格式。"""
    every = [(code, (other, part)) for other, parts in codes.items() for part, code in parts]

    def nearest(key, code):
        """别的份里最像这一段的：(多像, 哪一段)。"""
        near = heapq.nsmallest(8, (((code ^ other).bit_count(), where) for other, where in every if where[0] != key[0]))
        if len(near) < 2 or sum(gap < 40 for gap, _ in near) >= COPIES:
            return 0, None
        vectors = _vectors(db, [key, *(where for _, where in near)])
        own = vectors.pop(key)
        return max((_cosine(own, vector), where) for where, vector in vectors.items())
    sign, found, mine = {key: code for code, key in every}, {}, codes[ref]
    for part, code in mine[::max(len(mine) // OWN, 1)]:
        score, where = nearest((ref, part), code)
        if score >= ALIKE and at[where[0]]['name'] != at[ref]['name'] and nearest(where, sign[where])[1] == (ref, part):
            found[where[0]] = max(found.get(where[0], 0), score)
    return heapq.nlargest(KEEP, found.items(), key=lambda row: row[1])


def index(path, holdings, model, done=()):
    """收下算好的，再给下一批：{pieces: [{kind,id,part,stamp,text}], left: 还剩几段}。换了模型就全部重算。"""
    model = str(model or '').strip()[:80]
    if not model:
        raise InvalidAction('要写明用的是哪个向量模型。')
    if not isinstance(done, (list, tuple)) or len(done) > BATCH * 2 or not all(isinstance(one, dict) for one in done):
        raise InvalidAction('done 的格式不对。')
    codes = decode([one.get('code') for one in done])
    touched = set()
    with connect(path) as db:
        items, changed = holdings(db), using(db) != model
    at = {item['ref']: item for item in items}
    cuts = {item['ref']: cut(item) for item in items}
    if done or changed:
        with connect(path, write=True) as db:
            if changed:
                db.execute('DELETE FROM pieces')
                db.execute('DELETE FROM alike')
                db.execute("INSERT INTO meta (key,value) VALUES ('index_model',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (model,))
            for one, code in zip(done, codes):
                ref, part = (one.get('kind'), one.get('id')), one.get('part')
                if ref in at and one.get('stamp') == stamp(at[ref]) and part in range(len(cuts[ref])):   # 算的时候正文又变了就不收
                    db.execute('DELETE FROM pieces WHERE kind=? AND ref_id=? AND stamp<>?', (*ref, one['stamp']))
                    db.execute('INSERT OR REPLACE INTO pieces (kind,ref_id,part,stamp,model,signs,vector) VALUES (?,?,?,?,?,?,?)',
                               (*ref, part, one['stamp'], model, signs(code).to_bytes(128, 'big'), code.tobytes()))
                    touched.add(ref)
    with connect(path) as db:   # 比对要一会儿，放在写锁外面
        ready = _codes(db, items)
        joined = {ref: _join(db, at, ready, ref) for ref in touched if len(ready.get(ref, ())) == len(cuts[ref])}
        have = {ref: {part for part, _ in parts} for ref, parts in ready.items()}
        gone = [row for row in db.execute('SELECT DISTINCT kind,ref_id FROM pieces') if (row['kind'], row['ref_id']) not in at]
    if gone or joined:
        with connect(path, write=True) as db:
            for ref, others in joined.items():
                db.execute('DELETE FROM alike WHERE (kind_a=? AND id_a=?) OR (kind_b=? AND id_b=?)', (*ref, *ref))
                db.executemany('INSERT OR REPLACE INTO alike (kind_a,id_a,kind_b,id_b,score) VALUES (?,?,?,?,?)',
                               [(*min(ref, other), *max(ref, other), score) for other, score in others])
            for kind, number in gone:
                db.execute('DELETE FROM pieces WHERE kind=? AND ref_id=?', (kind, number))
                db.execute('DELETE FROM alike WHERE (kind_a=? AND id_a=?) OR (kind_b=? AND id_b=?)', (kind, number) * 2)
    missing = [(ref, part) for ref, texts in cuts.items() for part in range(len(texts)) if part not in have.get(ref, ())]
    return dict(left=len(missing), pieces=[dict(kind=ref[0], id=ref[1], part=part, stamp=stamp(at[ref]), text=cuts[ref][part])
                                           for ref, part in missing[:BATCH]])
