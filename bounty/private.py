"""私密任务：只有发布者、他选的人和在做的人看得到。别人的列表、搜索、数字、寄合、手帳、耻辱柱和命令行里都没有它，
直接打开编号也是「没找到」。

谁能看只认最上面那一层（tasks.private 和 task_viewers）：拆出来的分工跟着大任务走，参与了其中一份就看得到整个大任务。
读任务的 SQL 接上 see()；带任务编号的页面和接口由 install() 统一拦。经验、等级、勋章数照常算，它们不带任务名。

私密项目：大任务定了谁能看，整个项目跟着走。判断只有上面这一套：项目改的时候，把它的任务和资料都改成只给项目里的人
（by_project=1），新放进来的也照着填。所以能写进一个私密项目的，只能是已经在里面的人：写入前都要先过 enter()。"""
from flask import abort, g, request

from .db import connect, roster


def hidden(db, viewer):
    """这个人看不到的任务编号（回收站里的也算）。viewer 为空时，所有私密任务都看不到。"""
    return {row[0] for row in db.execute('''SELECT t.id FROM tasks t JOIN tasks r ON r.id=COALESCE(t.parent_id,t.id)
        WHERE r.private=1 AND r.id NOT IN (SELECT COALESCE(k.parent_id,k.id) FROM tasks k WHERE k.owner_id=:me
            OR k.id IN (SELECT task_id FROM task_viewers WHERE user_id=:me
                        UNION SELECT task_id FROM task_members WHERE user_id=:me))''', dict(me=viewer))}


def see(db, viewer, column='t.id'):
    """接在 WHERE 或 ON 里的条件：column 指的任务这个人看得到（没有关联任务时也成立）。"""
    return f"COALESCE({column},0) NOT IN ({','.join(str(task_id) for task_id in sorted(hidden(db, viewer)))})"


def can_see(db, viewer, task_id):
    return task_id not in hidden(db, viewer)


def root(db, task_id):
    return db.execute('SELECT r.* FROM tasks t JOIN tasks r ON r.id=COALESCE(t.parent_id,t.id) WHERE t.id=?', (task_id,)).fetchone()


def people(db, task_id):
    """私密任务谁看得到：发布者在最前。fixed 是发布者、在做的人和拆过分工的人，不能从名单里拿掉。公开任务返回 None。"""
    top = root(db, task_id)
    if not top or not top['private']:
        return None
    return [dict(row, fixed=bool(row['fixed'])) for row in db.execute('''SELECT u.id,u.name,
            (u.id IN (SELECT owner_id FROM tasks WHERE id=:id OR parent_id=:id) OR u.id IN (SELECT m.user_id FROM task_members m
                JOIN tasks t ON t.id=m.task_id WHERE t.id=:id OR t.parent_id=:id)) fixed
        FROM users u WHERE fixed OR u.id IN (SELECT user_id FROM task_viewers WHERE task_id=:id)
        ORDER BY u.id<>:owner,fixed DESC,u.name''', dict(id=top['id'], owner=top['owner_id']))]


def current_people(db, task_id):
    """当前可选名单。历史归属和权限迁移仍用 people，不删除被撤权者的记录。"""
    chosen = people(db, task_id)
    if chosen is None:
        return None
    current = {person['id']: person['name'] for person in roster(db)}
    return [dict(p, name=current[p['id']]) for p in chosen if p['id'] in current]


def choose(db, task_id, private, viewers=()):
    """定下一个任务（连同它的分工）谁能看。在做的人也记进名单，以后退出了还看得到。"""
    db.execute('UPDATE tasks SET private=?,by_project=0 WHERE id=? OR parent_id=?', (int(private), task_id, task_id))
    db.execute('DELETE FROM task_viewers WHERE task_id=?', (task_id,))
    if private:
        db.executemany('INSERT OR IGNORE INTO task_viewers (task_id,user_id) VALUES (?,?)', [(task_id, uid) for uid in viewers])
        db.execute('''INSERT OR IGNORE INTO task_viewers (task_id,user_id) SELECT ?,m.user_id FROM task_members m
            JOIN tasks t ON t.id=m.task_id WHERE t.id=? OR t.parent_id=?''', (task_id, task_id, task_id))


def folk(db, name):
    """私密项目里的人；不是私密项目就是 None。名字不分大小写。"""
    row = db.execute('SELECT name FROM projects WHERE name=? AND private=1', (name or '',)).fetchone()
    return row and {person[0] for person in db.execute('SELECT user_id FROM project_people WHERE project=?', (row['name'],))}


def enter(db, user_id, name):
    """要往这个项目里放东西：私密的只有里面的人能放。返回（项目名，里面的人或 None），名字照项目原来的写法。"""
    from .service import InvalidAction
    inside = folk(db, name)
    if inside is None:
        return name, None
    if user_id not in inside:
        raise InvalidAction(f'「{name}」这个项目名已经有人在用，没有开放给你。换一个名字，或者找主负责人把你加进去。')
    return db.execute('SELECT name FROM projects WHERE name=?', (name,)).fetchone()[0], inside


def outsiders(db, inside, people, name):
    """点到了项目外面的人：不替谁做主把 TA 加进来，说清先去哪儿加。"""
    from .service import InvalidAction
    names = [row['name'] for row in db.execute(f"SELECT id,name FROM users WHERE id IN ({','.join(map(str, map(int, people))) or 0}) ORDER BY name") if row['id'] not in inside]
    if names:
        raise InvalidAction(f"{'、'.join(names)} 还不在「{name}」里。这个项目是私密的，先在项目页把 TA 加进来；能加人的是{'、'.join(keepers(db, name))}。")


def keepers(db, name):
    """能改这个项目谁能看的人：主负责人和最早给它发大任务的人。"""
    ids = {row[0] for row in db.execute('SELECT user_id FROM leads UNION SELECT owner_id FROM projects WHERE name=?', (name,))}
    return [person['name'] for person in roster(db) if person['id'] in ids]


def follow(db, task_id, inside):
    """这个大任务或小任务（连同分工）跟着私密项目走。"""
    db.execute('UPDATE tasks SET private=1,by_project=1 WHERE id=? OR parent_id=?', (task_id, task_id))
    db.execute('DELETE FROM task_viewers WHERE task_id=?', (task_id,))
    db.executemany('INSERT INTO task_viewers (task_id,user_id) VALUES (?,?)', [(task_id, uid) for uid in sorted(inside)])


def follow_doc(db, doc_id, inside):
    """这篇资料跟着私密项目走。"""
    db.execute('UPDATE docs SET closed=1,by_project=1 WHERE id=?', (doc_id,))
    db.execute('DELETE FROM doc_people WHERE doc_id=?', (doc_id,))
    db.executemany('INSERT INTO doc_people (doc_id,user_id) VALUES (?,?)', [(doc_id, uid) for uid in sorted(inside)])


def install(app):
    """登在登录检查之后：看不到的任务和没有的任务，连同它下面的每个动作，回的都一样。"""
    @app.before_request
    def only_for_chosen():
        guard(app.config['DATABASE'])


def guard(path):
    task_id = (request.view_args or {}).get('task_id')
    if task_id is not None and g.get('user'):
        with connect(path) as db:
            if not can_see(db, g.user['id'], task_id) or not db.execute('SELECT 1 FROM tasks WHERE id=?', (task_id,)).fetchone():
                abort(404, description='任务不存在，或者没有开放给你。')
