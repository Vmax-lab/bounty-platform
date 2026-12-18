"""私密任务：只有发布者、他选的人和在做的人看得到。别人的列表、搜索、数字、寄合、手帳、耻辱柱和命令行里都没有它，
直接打开编号也是「没找到」。

谁能看只认最上面那一层（tasks.private 和 task_viewers）：拆出来的分工跟着大任务走，参与了其中一份就看得到整个大任务。
读任务的 SQL 接上 see()；带任务编号的页面和接口由 install() 统一拦。经验、等级、勋章数照常算，它们不带任务名。"""
from flask import abort, g, request

from .db import connect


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


def choose(db, task_id, private, viewers=()):
    """定下一个任务（连同它的分工）谁能看。在做的人也记进名单，以后退出了还看得到。"""
    db.execute('UPDATE tasks SET private=? WHERE id=? OR parent_id=?', (int(private), task_id, task_id))
    db.execute('DELETE FROM task_viewers WHERE task_id=?', (task_id,))
    if private:
        db.executemany('INSERT OR IGNORE INTO task_viewers (task_id,user_id) VALUES (?,?)', [(task_id, uid) for uid in viewers])
        db.execute('''INSERT OR IGNORE INTO task_viewers (task_id,user_id) SELECT ?,m.user_id FROM task_members m
            JOIN tasks t ON t.id=m.task_id WHERE t.id=? OR t.parent_id=?''', (task_id, task_id, task_id))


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
