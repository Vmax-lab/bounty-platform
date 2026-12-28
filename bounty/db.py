import re
import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path

TASK_TABLE = '''CREATE TABLE IF NOT EXISTS tasks (
 id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT NOT NULL, description TEXT NOT NULL,
 category TEXT NOT NULL,
 importance TEXT NOT NULL CHECK(importance IN ('light','standard','major')),
 urgency TEXT NOT NULL CHECK(urgency IN ('normal','urgent')),
 deadline TEXT NOT NULL, requirements TEXT NOT NULL,
 owner_id INTEGER NOT NULL REFERENCES users(id),
 assignee_id INTEGER REFERENCES users(id),
 status TEXT NOT NULL DEFAULT 'open' CHECK(status IN ('open','active','review','done')),
 created_at TEXT NOT NULL
)'''
# 全新的库里先放的标签：一句说明让大家知道这个方向做什么；团队成员可以随时改、删、加
STARTER_TAGS = (('实验', '跑实验、调参、消融'), ('数据', '造数据、清洗、标注'), ('论文', '读论文、复现、组会分享'),
                ('代码', '写工具、修 bug、加测试'), ('讲解', '讲题、写题解、带新人'), ('杂务', '订场地、做海报、跑腿'))
SCHEMA = '''
CREATE TABLE IF NOT EXISTS users (
 id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE, password TEXT NOT NULL
);
''' + TASK_TABLE + ''';
CREATE TABLE IF NOT EXISTS events (
 id INTEGER PRIMARY KEY, task_id INTEGER NOT NULL REFERENCES tasks(id),
 user_id INTEGER NOT NULL REFERENCES users(id), kind TEXT NOT NULL,
 body TEXT NOT NULL, created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS dingtalk_events (
 task_id INTEGER NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
 kind TEXT NOT NULL, event_id INTEGER NOT NULL, actor INTEGER NOT NULL, recipients TEXT NOT NULL,
 state TEXT NOT NULL, created_at INTEGER NOT NULL, due INTEGER NOT NULL, attempts INTEGER NOT NULL DEFAULT 0,
 PRIMARY KEY(task_id,kind,event_id)
);
CREATE INDEX IF NOT EXISTS dingtalk_outbox ON dingtalk_events(due) WHERE state='queued';
CREATE TABLE IF NOT EXISTS dingtalk_pause (id INTEGER PRIMARY KEY, until_ms INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS daily_issues (
 day TEXT PRIMARY KEY, state TEXT NOT NULL DEFAULT 'waiting', paper_state TEXT NOT NULL DEFAULT 'waiting',
 notice TEXT NOT NULL DEFAULT '', published_at TEXT, selected INTEGER NOT NULL DEFAULT 0,
 sources_ready INTEGER NOT NULL DEFAULT 0,
 curated INTEGER NOT NULL DEFAULT 0, final_window INTEGER NOT NULL DEFAULT 0, rehearsal INTEGER NOT NULL DEFAULT 0,
 rank_state TEXT NOT NULL DEFAULT 'idle', rank_turn INTEGER NOT NULL DEFAULT 0,
 rank_tries INTEGER NOT NULL DEFAULT 0, rank_due INTEGER NOT NULL DEFAULT 0,
 push TEXT NOT NULL DEFAULT 'off', due INTEGER NOT NULL DEFAULT 0, attempts INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS daily_items (
 id INTEGER PRIMARY KEY AUTOINCREMENT, day TEXT NOT NULL REFERENCES daily_issues(day),
 kind TEXT NOT NULL, source_key TEXT NOT NULL, original_title TEXT NOT NULL, meta TEXT NOT NULL,
 abstract TEXT NOT NULL, abstract_zh TEXT NOT NULL DEFAULT '', material TEXT NOT NULL DEFAULT 'pending', body TEXT NOT NULL DEFAULT '',
 title_zh TEXT NOT NULL DEFAULT '', summary TEXT NOT NULL DEFAULT '', tags TEXT NOT NULL,
 score INTEGER, featured INTEGER NOT NULL DEFAULT 0, detail TEXT,
 stage TEXT NOT NULL DEFAULT 'legacy', grade TEXT NOT NULL DEFAULT '', review_order INTEGER NOT NULL DEFAULT 0,
 assessment TEXT NOT NULL DEFAULT '{}', brief_json TEXT, library_state TEXT NOT NULL DEFAULT '', library_due INTEGER NOT NULL DEFAULT 0,
 brief_state TEXT NOT NULL DEFAULT 'queued', detail_state TEXT NOT NULL DEFAULT 'idle',
 turn INTEGER NOT NULL DEFAULT 0, due INTEGER NOT NULL DEFAULT 0, tries INTEGER NOT NULL DEFAULT 0,
 on_demand INTEGER NOT NULL DEFAULT 0, budget TEXT NOT NULL DEFAULT '',
 requested_by INTEGER REFERENCES users(id) ON DELETE SET NULL, requested_day TEXT NOT NULL DEFAULT '',
 topic_id INTEGER REFERENCES topics(id), UNIQUE(day,kind,source_key)
);
CREATE INDEX IF NOT EXISTS daily_history ON daily_items(kind,source_key,day);
CREATE INDEX IF NOT EXISTS daily_pending ON daily_items(due,day)
 WHERE brief_state IN ('queued','writing') OR detail_state IN ('queued','fetching','writing');
CREATE TABLE IF NOT EXISTS daily_saves (
 user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE, item_id INTEGER NOT NULL REFERENCES daily_items(id),
 PRIMARY KEY(user_id,item_id)
);
CREATE TABLE IF NOT EXISTS daily_sources (name TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS honors (
 task_id INTEGER NOT NULL REFERENCES tasks(id),
 user_id INTEGER NOT NULL REFERENCES users(id),
 medal_key TEXT NOT NULL,
 awarded_at TEXT NOT NULL, seen_at TEXT,
 PRIMARY KEY(task_id,user_id)
);
CREATE INDEX IF NOT EXISTS honors_by_user ON honors(user_id);
CREATE TABLE IF NOT EXISTS deliveries (
 id INTEGER PRIMARY KEY,
 task_id INTEGER NOT NULL REFERENCES tasks(id),
 user_id INTEGER NOT NULL REFERENCES users(id),
 body TEXT NOT NULL,
 final INTEGER NOT NULL DEFAULT 0,
 via TEXT NOT NULL DEFAULT 'web' CHECK(via IN ('web','cli')),
 created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS deliveries_by_task ON deliveries(task_id);
CREATE TABLE IF NOT EXISTS delivery_people (
 delivery_id INTEGER NOT NULL REFERENCES deliveries(id),
 user_id INTEGER NOT NULL REFERENCES users(id),
 used INTEGER NOT NULL DEFAULT 0,
 seen INTEGER NOT NULL DEFAULT 0,
 medal_task INTEGER,
 medal_stage INTEGER,
 PRIMARY KEY(delivery_id,user_id)
);
CREATE INDEX IF NOT EXISTS delivery_people_by_user ON delivery_people(user_id);
CREATE TABLE IF NOT EXISTS docs (
 id INTEGER PRIMARY KEY AUTOINCREMENT,   -- 编号不重用：各处的文件和问答都按它认
 project TEXT,
 task_id INTEGER UNIQUE REFERENCES tasks(id),
 folder TEXT NOT NULL DEFAULT '',
 title TEXT NOT NULL,
 body TEXT NOT NULL,
 rev INTEGER NOT NULL DEFAULT 1,
 user_id INTEGER NOT NULL REFERENCES users(id),
 via TEXT NOT NULL DEFAULT 'web' CHECK(via IN ('web','cli')),
 created_at TEXT NOT NULL,
 updated_at TEXT NOT NULL,
 updated_by INTEGER NOT NULL REFERENCES users(id),
 daily_item_id INTEGER REFERENCES daily_items(id),
 shelved_at TEXT
);
CREATE TABLE IF NOT EXISTS doc_revs (
 doc_id INTEGER NOT NULL REFERENCES docs(id),
 rev INTEGER NOT NULL,
 title TEXT NOT NULL,
 body TEXT NOT NULL,
 user_id INTEGER NOT NULL REFERENCES users(id),
 via TEXT NOT NULL,
 created_at TEXT NOT NULL,
 PRIMARY KEY(doc_id,rev)
);
CREATE TABLE IF NOT EXISTS doc_people (   -- 只给主负责人的资料，另外点了谁
 doc_id INTEGER NOT NULL REFERENCES docs(id) ON DELETE CASCADE,
 user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
 PRIMARY KEY(doc_id,user_id)
);
CREATE TABLE IF NOT EXISTS doc_links (   -- 正文里链到的名字，找「提到它的」用
 doc_id INTEGER NOT NULL REFERENCES docs(id) ON DELETE CASCADE,
 name TEXT NOT NULL,
 PRIMARY KEY(doc_id,name)
);
CREATE INDEX IF NOT EXISTS doc_links_by_name ON doc_links(name);
CREATE TABLE IF NOT EXISTS doc_sources (   -- 图书管理员整理出来的那篇，来自哪份原文；谁能看跟着原文走
 doc_id INTEGER PRIMARY KEY REFERENCES docs(id) ON DELETE CASCADE,
 source_id INTEGER NOT NULL REFERENCES docs(id) ON DELETE CASCADE,
 name TEXT NOT NULL,  -- 整理时起的标题，人改了名也不变
 rev INTEGER NOT NULL DEFAULT 1,   -- 图书管理员写的是那篇的第几版；0 是不再归它管：有人改过，原文里又有了新的，另开了一篇
 draft TEXT NOT NULL DEFAULT ''    -- 重新整理时交来的新正文，交齐了才换上
);
CREATE INDEX IF NOT EXISTS doc_sources_by_source ON doc_sources(source_id,name);
CREATE TABLE IF NOT EXISTS doc_guides (   -- 原文的导读
 doc_id INTEGER PRIMARY KEY REFERENCES docs(id) ON DELETE CASCADE,
 rev INTEGER NOT NULL DEFAULT 0,           -- 按第几版写的；0 是还没写成过
 summary TEXT NOT NULL DEFAULT '',
 points TEXT NOT NULL DEFAULT '[]',
 left_out INTEGER NOT NULL DEFAULT 0,
 note TEXT NOT NULL DEFAULT '',            -- 没成的原因
 tries INTEGER NOT NULL DEFAULT 0,
 tried INTEGER NOT NULL DEFAULT 0,         -- tries 数的是第几版
 updated_at TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS recap_project_stories (   -- 学期绘卷：按项目增量缓存的图书管理员总结
 user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
 term TEXT NOT NULL,
 project TEXT NOT NULL,
 source_hash TEXT NOT NULL,
 is_private INTEGER NOT NULL DEFAULT 0,
 story_json TEXT NOT NULL,
 updated_at TEXT NOT NULL,
 PRIMARY KEY(user_id,term,project)
);
CREATE TABLE IF NOT EXISTS recap_stories (   -- 学期绘卷：整学期总览、节奏批注、定制印章与馆长来信
 user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
 term TEXT NOT NULL,
 style TEXT NOT NULL DEFAULT 'factual' CHECK(style IN ('factual','playful','briefing')),
 projects_hash TEXT NOT NULL DEFAULT '',
 status TEXT NOT NULL DEFAULT 'idle' CHECK(status IN ('idle','queued','running','ready','failed')),
 requested INTEGER NOT NULL DEFAULT 0,
 tries INTEGER NOT NULL DEFAULT 0,
 tried_hash TEXT NOT NULL DEFAULT '',
 leased_at TEXT,
 note TEXT NOT NULL DEFAULT '',
 story_json TEXT NOT NULL DEFAULT '',
 updated_at TEXT NOT NULL DEFAULT '',
 PRIMARY KEY(user_id,term,style)
);
CREATE TABLE IF NOT EXISTS leads (
 user_id INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS pieces (
 kind TEXT NOT NULL,
 ref_id INTEGER NOT NULL,
 part INTEGER NOT NULL,
 stamp TEXT NOT NULL,
 model TEXT NOT NULL,
 signs BLOB NOT NULL,
 vector BLOB NOT NULL,
 PRIMARY KEY(kind,ref_id,part)
);
CREATE TABLE IF NOT EXISTS alike (
 kind_a TEXT NOT NULL,
 id_a INTEGER NOT NULL,
 kind_b TEXT NOT NULL,
 id_b INTEGER NOT NULL,
 score REAL NOT NULL,
 PRIMARY KEY(kind_a,id_a,kind_b,id_b)
);
CREATE TABLE IF NOT EXISTS asks (
 id INTEGER PRIMARY KEY,
 user_id INTEGER NOT NULL REFERENCES users(id),
 thread_id INTEGER REFERENCES asks(id),
 project TEXT NOT NULL DEFAULT '',
 question TEXT NOT NULL,
 via TEXT NOT NULL DEFAULT 'web' CHECK(via IN ('web','cli')),
 created_at TEXT NOT NULL,
 taken_by INTEGER REFERENCES users(id),   -- 旧版用，现在不写
 taken_at TEXT,
 tries INTEGER NOT NULL DEFAULT 0,
 rounds INTEGER NOT NULL DEFAULT 0,
 trail TEXT NOT NULL DEFAULT '[]',
 answer TEXT NOT NULL DEFAULT '',
 sources TEXT NOT NULL DEFAULT '[]',
 model TEXT NOT NULL DEFAULT '',
 answered_at TEXT
);
CREATE TABLE IF NOT EXISTS jobs (   -- 交给图书管理员的活：只有交活的人看得到，做完清掉材料，结果留 7 天
 id INTEGER PRIMARY KEY AUTOINCREMENT,
 user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
 name TEXT NOT NULL DEFAULT '',
 wish TEXT NOT NULL,
 material TEXT NOT NULL DEFAULT '',
 schema TEXT NOT NULL DEFAULT '',
 think INTEGER NOT NULL DEFAULT 0,
 state TEXT NOT NULL DEFAULT 'waiting' CHECK(state IN ('waiting','done','failed')),
 tries INTEGER NOT NULL DEFAULT 0,
 note TEXT NOT NULL DEFAULT '',
 result TEXT NOT NULL DEFAULT '',
 model TEXT NOT NULL DEFAULT '',
 created_at TEXT NOT NULL,
 taken_at TEXT,
 done_at TEXT
);
CREATE INDEX IF NOT EXISTS jobs_by_state ON jobs(state,user_id);
CREATE TABLE IF NOT EXISTS featured_honors (
 user_id INTEGER NOT NULL REFERENCES users(id),
 slot INTEGER NOT NULL CHECK(slot BETWEEN 1 AND 3),
 medal_key TEXT NOT NULL,
 PRIMARY KEY(user_id,slot), UNIQUE(user_id,medal_key)
);
CREATE TABLE IF NOT EXISTS task_tags (
 task_id INTEGER NOT NULL REFERENCES tasks(id),
 tag TEXT NOT NULL,
 PRIMARY KEY(task_id,tag)
);
CREATE INDEX IF NOT EXISTS task_tags_by_tag ON task_tags(tag);
CREATE TABLE IF NOT EXISTS interests (
 user_id INTEGER NOT NULL REFERENCES users(id),
 tag TEXT NOT NULL,
 PRIMARY KEY(user_id,tag)
);
CREATE TABLE IF NOT EXISTS dismissals (
 user_id INTEGER NOT NULL REFERENCES users(id),
 task_id INTEGER NOT NULL REFERENCES tasks(id),
 created_at TEXT NOT NULL,
 PRIMARY KEY(user_id,task_id)
);
CREATE TABLE IF NOT EXISTS claps (
 task_id INTEGER NOT NULL REFERENCES tasks(id),
 user_id INTEGER NOT NULL REFERENCES users(id),
 created_at TEXT NOT NULL,
 PRIMARY KEY(task_id,user_id)
);
CREATE TABLE IF NOT EXISTS titles_seen (
 user_id INTEGER NOT NULL REFERENCES users(id),
 key TEXT NOT NULL,
 seen_at TEXT NOT NULL,
 PRIMARY KEY(user_id,key)
);
CREATE TABLE IF NOT EXISTS game_runs (
 id INTEGER PRIMARY KEY,
 user_id INTEGER NOT NULL REFERENCES users(id),
 game TEXT NOT NULL,
 mode TEXT NOT NULL DEFAULT 'normal',
 started_at TEXT NOT NULL,
 finished_at TEXT,
 score INTEGER,
 combo INTEGER
);
CREATE TABLE IF NOT EXISTS daily_lines (
 user_id INTEGER NOT NULL REFERENCES users(id),
 day TEXT NOT NULL,
 level INTEGER NOT NULL,
 solved_at TEXT NOT NULL,
 PRIMARY KEY(user_id,day,level)
);
CREATE TABLE IF NOT EXISTS builds (
 id INTEGER PRIMARY KEY,
 user_id INTEGER NOT NULL REFERENCES users(id),
 name TEXT NOT NULL,
 bg TEXT NOT NULL,
 parts TEXT NOT NULL,
 view INTEGER NOT NULL DEFAULT 0,
 shown INTEGER NOT NULL DEFAULT 0,
 created_at TEXT NOT NULL,
 updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS builds_by_user ON builds(user_id);
CREATE TABLE IF NOT EXISTS org_tags (
 name TEXT PRIMARY KEY,
 note TEXT NOT NULL DEFAULT '',
 position INTEGER NOT NULL DEFAULT 0,
 created_by INTEGER REFERENCES users(id),
 created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS task_members (
 task_id INTEGER NOT NULL REFERENCES tasks(id),
 user_id INTEGER NOT NULL REFERENCES users(id),
 joined_at TEXT NOT NULL,
 PRIMARY KEY(task_id,user_id)
);
CREATE INDEX IF NOT EXISTS task_members_by_user ON task_members(user_id);
CREATE TABLE IF NOT EXISTS task_viewers (
 task_id INTEGER NOT NULL REFERENCES tasks(id),
 user_id INTEGER NOT NULL REFERENCES users(id),
 PRIMARY KEY(task_id,user_id)
);
CREATE INDEX IF NOT EXISTS task_viewers_by_user ON task_viewers(user_id);
CREATE TABLE IF NOT EXISTS projects (   -- 有过大任务的项目：谁能看、谁能改；没有这一行就是所有人
 name TEXT PRIMARY KEY COLLATE NOCASE,
 private INTEGER NOT NULL DEFAULT 0,
 owner_id INTEGER REFERENCES users(id) ON DELETE SET NULL   -- 最早给它发大任务的人：和主负责人一样，能改谁能看
);
CREATE TABLE IF NOT EXISTS project_people (   -- 私密项目里有谁
 project TEXT NOT NULL COLLATE NOCASE REFERENCES projects(name) ON DELETE CASCADE,
 user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
 by_lead INTEGER NOT NULL DEFAULT 0,   -- 1：只因为是主负责人才在里面，不是主负责人了就不在了
 PRIMARY KEY(project,user_id)
);
CREATE TABLE IF NOT EXISTS lines_tally (
 user_id INTEGER NOT NULL REFERENCES users(id),
 term TEXT NOT NULL,
 solved INTEGER NOT NULL,
 PRIMARY KEY(user_id,term)
);
CREATE TABLE IF NOT EXISTS meta (
 key TEXT PRIMARY KEY,
 value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS lines_solved (
 user_id INTEGER NOT NULL REFERENCES users(id),
 level INTEGER NOT NULL,
 solved_at TEXT NOT NULL,
 PRIMARY KEY(user_id,level)
);
CREATE TABLE IF NOT EXISTS extensions (
 id INTEGER PRIMARY KEY,
 task_id INTEGER NOT NULL REFERENCES tasks(id),
 user_id INTEGER NOT NULL REFERENCES users(id),
 old_deadline TEXT NOT NULL,
 new_deadline TEXT NOT NULL,
 reason TEXT NOT NULL,
 status TEXT NOT NULL CHECK(status IN ('pending','approved','rejected','closed')),
 created_at TEXT NOT NULL,
 decided_by INTEGER REFERENCES users(id),
 decided_at TEXT
);
CREATE INDEX IF NOT EXISTS extensions_by_task ON extensions(task_id);
CREATE TABLE IF NOT EXISTS topics (
 id INTEGER PRIMARY KEY,
 title TEXT NOT NULL,
 user_id INTEGER NOT NULL REFERENCES users(id),
 task_id INTEGER REFERENCES tasks(id),
 created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS topics_by_task ON topics(task_id);
CREATE TABLE IF NOT EXISTS posts (
 id INTEGER PRIMARY KEY,
 topic_id INTEGER NOT NULL REFERENCES topics(id),
 user_id INTEGER NOT NULL REFERENCES users(id),
 body TEXT NOT NULL,
 via TEXT NOT NULL DEFAULT 'web' CHECK(via IN ('web','cli')),
 created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS posts_by_topic ON posts(topic_id);
CREATE TABLE IF NOT EXISTS post_mentions (
 post_id INTEGER NOT NULL REFERENCES posts(id),
 user_id INTEGER NOT NULL REFERENCES users(id),
 PRIMARY KEY(post_id,user_id)
);
CREATE INDEX IF NOT EXISTS post_mentions_by_user ON post_mentions(user_id);
CREATE TABLE IF NOT EXISTS topic_reads (
 user_id INTEGER NOT NULL REFERENCES users(id),
 topic_id INTEGER NOT NULL REFERENCES topics(id),
 post_id INTEGER NOT NULL,
 PRIMARY KEY(user_id,topic_id)
);
CREATE TABLE IF NOT EXISTS notes (
 id INTEGER PRIMARY KEY,
 user_id INTEGER NOT NULL REFERENCES users(id),
 kind TEXT NOT NULL DEFAULT 'progress' CHECK(kind IN ('progress','problem')),
 body TEXT NOT NULL,
 task_id INTEGER REFERENCES tasks(id),
 private INTEGER NOT NULL DEFAULT 0,
 spawned_task_id INTEGER REFERENCES tasks(id),
 solved_at TEXT,
 solved_by INTEGER REFERENCES users(id),
 solution TEXT,
 via TEXT NOT NULL DEFAULT 'web' CHECK(via IN ('web','cli')),
 tz TEXT,
 created_at TEXT NOT NULL,
 updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS notes_by_user ON notes(user_id,created_at);
CREATE INDEX IF NOT EXISTS notes_by_task ON notes(task_id);
CREATE TABLE IF NOT EXISTS note_mentions (
 note_id INTEGER NOT NULL REFERENCES notes(id),
 user_id INTEGER NOT NULL REFERENCES users(id),
 seen_at TEXT,
 PRIMARY KEY(note_id,user_id)
);
CREATE INDEX IF NOT EXISTS note_mentions_by_user ON note_mentions(user_id,seen_at);
CREATE TABLE IF NOT EXISTS todos (
 id INTEGER PRIMARY KEY,
 user_id INTEGER NOT NULL REFERENCES users(id),
 title TEXT NOT NULL,
 task_id INTEGER REFERENCES tasks(id),
 state TEXT NOT NULL DEFAULT 'todo' CHECK(state IN ('todo','doing','done','dropped')),
 private INTEGER NOT NULL DEFAULT 0,
 via TEXT NOT NULL DEFAULT 'web' CHECK(via IN ('web','cli')),
 created_at TEXT NOT NULL,
 updated_at TEXT NOT NULL,
 done_at TEXT
);
CREATE INDEX IF NOT EXISTS todos_by_user ON todos(user_id,state);
CREATE TABLE IF NOT EXISTS shame_pins (
 id INTEGER PRIMARY KEY,
 task_id INTEGER NOT NULL REFERENCES tasks(id),
 user_id INTEGER NOT NULL REFERENCES users(id),
 pinned_by INTEGER NOT NULL REFERENCES users(id),
 kind TEXT NOT NULL DEFAULT 'overdue' CHECK(kind IN ('overdue','rejected','other')),
 reason TEXT NOT NULL,
 status TEXT NOT NULL DEFAULT 'active' CHECK(status IN ('active','lifted')),
 lashes INTEGER NOT NULL DEFAULT 0,
 created_at TEXT NOT NULL,
 lifted_by INTEGER REFERENCES users(id),
 lifted_at TEXT,
 lift_note TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS shame_pins_by_task ON shame_pins(task_id,status);
CREATE INDEX IF NOT EXISTS shame_pins_by_user ON shame_pins(user_id,status);
CREATE TABLE IF NOT EXISTS attachments (
 id INTEGER PRIMARY KEY AUTOINCREMENT,   -- 编号不重用：机器上的文件按它认
 user_id INTEGER NOT NULL REFERENCES users(id),
 task_id INTEGER REFERENCES tasks(id) ON DELETE SET NULL,
 name TEXT NOT NULL,
 size INTEGER NOT NULL,
 got INTEGER NOT NULL DEFAULT 0,
 here INTEGER NOT NULL DEFAULT 0,
 sent_at TEXT,
 wanted_at TEXT,
 used_at TEXT,
 deleted_at TEXT,
 gone_at TEXT,
 filing TEXT NOT NULL DEFAULT '',
 note TEXT NOT NULL DEFAULT '',
 doc_id INTEGER REFERENCES docs(id) ON DELETE SET NULL,
 text TEXT NOT NULL DEFAULT '',
 tries INTEGER NOT NULL DEFAULT 0,
 taken_at TEXT,
 filing_turn TEXT,
 created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS attachments_by_task ON attachments(task_id);
CREATE INDEX IF NOT EXISTS attachments_by_doc ON attachments(doc_id);
'''



def roster(db, *, exclude=None):
    """Current members for new work. Historical lookups still use users by ID."""
    from flask import current_app, has_app_context
    directory = current_app.extensions.get('mission_roster') if has_app_context() else None
    people = directory(db) if directory else db.execute('SELECT id,name FROM users ORDER BY name,id')
    return [dict(person) for person in people if person['id'] != exclude]


@contextmanager
def connect(path, write=False):
    db = sqlite3.connect(path, timeout=10)
    db.row_factory = sqlite3.Row
    db.execute('PRAGMA foreign_keys = ON')
    try:
        if write:
            db.execute('BEGIN IMMEDIATE')
        yield db
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def initialize(path):
    with connect(path) as db:
        db.execute('PRAGMA journal_mode = WAL')
        columns = {row['name'] for row in db.execute('PRAGMA table_info(tasks)')}
        if 'reward' in columns:
            # Preserve the former monetary records in a one-time SQLite backup.
            backup = Path(str(path) + '.before-honors.bak')
            if not backup.exists():
                with closing(sqlite3.connect(backup)) as target:
                    db.backup(target)
            db.execute('PRAGMA foreign_keys = OFF')
            db.execute('BEGIN IMMEDIATE')
            db.execute(TASK_TABLE.replace('IF NOT EXISTS tasks', 'tasks_honors'))
            db.execute('''INSERT INTO tasks_honors
                (id,title,description,category,importance,urgency,deadline,requirements,
                 owner_id,assignee_id,status,created_at)
                SELECT id,title,description,category,'standard','normal',deadline,requirements,
                       owner_id,assignee_id,status,created_at FROM tasks''')
            db.execute('DROP TABLE tasks')
            db.execute('ALTER TABLE tasks_honors RENAME TO tasks')
            if db.execute('PRAGMA foreign_key_check').fetchone():
                raise RuntimeError('数据库迁移失败：存在无效归属。')
            db.commit()
            db.execute('PRAGMA foreign_keys = ON')
        tables = {row['name'] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        new_tag_table = 'org_tags' not in tables
        # 早期版本的「游戏券」账本：游戏角现在改成用勋章解锁，这张表只是从勋章推出来的，直接去掉
        db.execute('DROP TABLE IF EXISTS tickets')
        db.execute('DROP TABLE IF EXISTS daily_solved')   # 早期的每日一题，已经换成每天 6 关的 daily_lines
        if 'game_runs' in tables and 'mode' not in {row['name'] for row in db.execute('PRAGMA table_info(game_runs)')}:
            db.execute("ALTER TABLE game_runs ADD COLUMN mode TEXT NOT NULL DEFAULT 'normal'")
        db.executescript(SCHEMA)
        # Early pilot databases already have the four daily tables.
        for table, extra in (
            ('docs', {'daily_item_id': 'INTEGER REFERENCES daily_items(id)'}),
            ('daily_issues', {'final_window': 'INTEGER NOT NULL DEFAULT 0',
                              'curated': 'INTEGER NOT NULL DEFAULT 0', 'rehearsal': 'INTEGER NOT NULL DEFAULT 0',
                              'rank_state': "TEXT NOT NULL DEFAULT 'idle'", 'rank_turn': 'INTEGER NOT NULL DEFAULT 0',
                              'rank_tries': 'INTEGER NOT NULL DEFAULT 0', 'rank_due': 'INTEGER NOT NULL DEFAULT 0'}),
            ('daily_items', {'stage': "TEXT NOT NULL DEFAULT 'legacy'", 'grade': "TEXT NOT NULL DEFAULT ''",
                             'review_order': 'INTEGER NOT NULL DEFAULT 0', 'assessment': "TEXT NOT NULL DEFAULT '{}'",
                             'brief_json': 'TEXT', 'library_due': 'INTEGER NOT NULL DEFAULT 0', 'library_state': "TEXT NOT NULL DEFAULT ''",
                             'on_demand': 'INTEGER NOT NULL DEFAULT 0', 'budget': "TEXT NOT NULL DEFAULT ''",
                             'abstract_zh': "TEXT NOT NULL DEFAULT ''", 'requested_day': "TEXT NOT NULL DEFAULT ''",
                             'requested_by': 'INTEGER REFERENCES users(id) ON DELETE SET NULL'}),
        ):
            existing = {col['name'] for col in db.execute(f'PRAGMA table_info({table})')}
            for column, kind in extra.items():
                if column not in existing:
                    db.execute(f'ALTER TABLE {table} ADD COLUMN {column} {kind}')
        db.execute("CREATE UNIQUE INDEX IF NOT EXISTS daily_report ON docs(daily_item_id) WHERE daily_item_id IS NOT NULL")
        db.execute("CREATE INDEX IF NOT EXISTS daily_to_store ON daily_items(library_due) WHERE library_state='pending'")
        db.execute("CREATE INDEX IF NOT EXISTS daily_source_key ON daily_items(source_key,day)")
        db.execute("CREATE INDEX IF NOT EXISTS daily_stages ON daily_items(day,stage,kind,brief_state,due)")
        db.execute("""CREATE INDEX IF NOT EXISTS daily_material ON daily_items(day,due)
                      WHERE stage IN ('source','read')""")
        db.execute("""CREATE INDEX IF NOT EXISTS daily_active_requests ON daily_items(requested_by,requested_day)
                      WHERE detail_state IN ('queued','fetching','writing')""")
        db.execute("INSERT OR IGNORE INTO meta (key,value) VALUES ('site_id',lower(hex(randomblob(8))))")   # 存附件的机器凭它认这个库
        if 'seen_at' not in {row['name'] for row in db.execute('PRAGMA table_info(honors)')}:
            db.execute('ALTER TABLE honors ADD COLUMN seen_at TEXT')
        task_columns = {row['name'] for row in db.execute('PRAGMA table_info(tasks)')}
        if 'project' not in task_columns:
            db.execute('ALTER TABLE tasks ADD COLUMN project TEXT')
        if 'cold' not in task_columns:   # 等了好几天才有人接的任务，完成时多给经验
            db.execute('ALTER TABLE tasks ADD COLUMN cold INTEGER NOT NULL DEFAULT 0')
        if 'kind' not in task_columns:     # solo 小任务（一个人做）/ team 大任务（好几个人一起做）
            db.execute("ALTER TABLE tasks ADD COLUMN kind TEXT NOT NULL DEFAULT 'solo'")
        if 'team_size' not in task_columns:   # 大任务想要几个人；空 = 不限
            db.execute('ALTER TABLE tasks ADD COLUMN team_size INTEGER')
        if 'parent_id' not in task_columns:   # 从大任务里拆出来的分工：属于哪个大任务
            db.execute('ALTER TABLE tasks ADD COLUMN parent_id INTEGER REFERENCES tasks(id)')
        db.execute('CREATE INDEX IF NOT EXISTS tasks_by_parent ON tasks(parent_id)')
        if 'deleted_at' not in task_columns:   # 软删除时间戳：进入 7 天回收站，到期由定期清理彻底清除
            db.execute('ALTER TABLE tasks ADD COLUMN deleted_at TEXT')
        if 'deleted_by' not in task_columns:
            db.execute('ALTER TABLE tasks ADD COLUMN deleted_by INTEGER REFERENCES users(id)')
        if 'shelved_by' in task_columns:
            if 'archived_by' not in task_columns:
                db.execute('ALTER TABLE tasks RENAME COLUMN shelved_by TO archived_by')
            else:
                # 回退到上一版会补出旧列。只合入回退期间有操作的任务，其余保留原归档人。
                db.execute("""UPDATE tasks SET archived_by=shelved_by WHERE shelved_by IS NOT NULL
                              OR id IN (SELECT task_id FROM events WHERE kind='unshelve')""")
                db.execute('ALTER TABLE tasks DROP COLUMN shelved_by')
            db.execute("UPDATE events SET kind='archive',body='归档了任务。' WHERE kind='shelve'")
            db.execute("UPDATE events SET kind='unarchive',body='取消了任务归档。' WHERE kind='unshelve'")
        elif 'archived_by' not in task_columns:
            db.execute('ALTER TABLE tasks ADD COLUMN archived_by INTEGER REFERENCES users(id)')
        db.execute('CREATE INDEX IF NOT EXISTS tasks_by_deleted ON tasks(deleted_at)')
        db.execute('CREATE INDEX IF NOT EXISTS events_by_task ON events(task_id)')
        if 'closed' not in {row['name'] for row in db.execute('PRAGMA table_info(docs)')}:   # 1：只给主负责人、写它的人和点了名的人
            db.execute('ALTER TABLE docs ADD COLUMN closed INTEGER NOT NULL DEFAULT 0')
        for table in ('tasks', 'docs'):   # 1：谁能看是跟着私密项目定的；0：自己定的，项目改了也不动它
            if 'by_project' not in {row['name'] for row in db.execute(f'PRAGMA table_info({table})')}:
                db.execute(f'ALTER TABLE {table} ADD COLUMN by_project INTEGER NOT NULL DEFAULT 0')
        for table, column, kind in (('docs', 'made', 'INTEGER NOT NULL DEFAULT 0'),        # 1：图书管理员整理出来的，还没有人动过
                                    ('docs', 'tidy', "TEXT NOT NULL DEFAULT ''"),          # 要不要整理：'' 自动，ask 有人要，never 不整理
                                    ('attachments', 'filing_turn', 'TEXT'),                 # 可让路的本次领取；旧机器为空
                                    ('attachments', 'chars', 'INTEGER NOT NULL DEFAULT 0'),   # 抽出来的文字一共多少字
                                    ('attachments', 'wrote', 'INTEGER NOT NULL DEFAULT 0')):  # 资料库的原件：自动写的正文是那篇的第几版
            if column not in {row['name'] for row in db.execute(f'PRAGMA table_info({table})')}:
                db.execute(f'ALTER TABLE {table} ADD COLUMN {column} {kind}')
        # 挑哪份来整理只看这个索引，不读正文
        db.execute('CREATE INDEX IF NOT EXISTS docs_long ON docs(LENGTH(body),project,folder,rev,updated_at,tidy,shelved_at,task_id)')
        from .library import relink
        relink(db)
        # 退回 0.7.0 的时候有人改过、收起来过整理出来的几篇：旧代码不记这件事，升回来补上，以后就不碰它们了
        db.execute("""UPDATE docs SET made=0 WHERE made=1 AND EXISTS(SELECT 1 FROM doc_sources m JOIN docs b ON b.id=m.source_id LEFT JOIN doc_guides e ON e.doc_id=b.id
            WHERE m.doc_id=docs.id AND (m.rev NOT IN (0,docs.rev) OR docs.shelved_at>e.updated_at AND docs.created_at<=e.updated_at AND docs.shelved_at IS NOT b.shelved_at))""")
        if 'brief' not in task_columns:
            db.execute("ALTER TABLE tasks ADD COLUMN brief TEXT NOT NULL DEFAULT ''")
        if 'place' not in task_columns:
            db.execute("ALTER TABLE tasks ADD COLUMN place TEXT NOT NULL DEFAULT ''")
        if 'private' not in task_columns:   # 私密任务：只有发布者、选中的人（task_viewers）和在做的人看得到
            db.execute('ALTER TABLE tasks ADD COLUMN private INTEGER NOT NULL DEFAULT 0')
        if 'only_for' not in {row['name'] for row in db.execute('PRAGMA table_info(topics)')}:
            db.execute('ALTER TABLE topics ADD COLUMN only_for TEXT')
        if 'via' not in {row['name'] for row in db.execute('PRAGMA table_info(events)')}:
            db.execute("ALTER TABLE events ADD COLUMN via TEXT NOT NULL DEFAULT ''")
        if 'bonus' not in {row['name'] for row in db.execute('PRAGMA table_info(honors)')}:
            db.execute('ALTER TABLE honors ADD COLUMN bonus INTEGER NOT NULL DEFAULT 0')
        if {row['name']: row['pk'] for row in db.execute('PRAGMA table_info(honors)')}.get('user_id') == 0:
            _honors_per_person(db)
        if 'stage' not in {row['name'] for row in db.execute('PRAGMA table_info(honors)')}:
            _honors_by_stage(db)
        if 'deliveries' not in tables:   # 成果单独记一张表：以前提交过的也列进来，不补碎片
            db.execute('''INSERT INTO deliveries (task_id,user_id,body,final,created_at)
                SELECT task_id,user_id,body,1,created_at FROM events WHERE kind='submit' ORDER BY id''')
        if 'medal_task' not in {row['name'] for row in db.execute('PRAGMA table_info(delivery_people)')}:
            # 每块碎片记住拼进了哪一枚勋章，点开勋章就能查到是哪几笔
            from .stages import trace
            db.execute('ALTER TABLE delivery_people ADD COLUMN medal_task INTEGER')
            db.execute('ALTER TABLE delivery_people ADD COLUMN medal_stage INTEGER')
            trace(db)
        if 'purged' not in task_columns:   # 彻底删除后只剩一个标题，给拿过奖励的人留着
            db.execute('ALTER TABLE tasks ADD COLUMN purged INTEGER NOT NULL DEFAULT 0')
        if 'kind' not in {row['name'] for row in db.execute('PRAGMA table_info(deliveries)')}:
            # 成果表成了贡献账：写进展、拆分工、验收也记一笔，以前的从旧记录补上（只补碎片，勋章数不变）
            from .stages import backfill
            db.execute("ALTER TABLE deliveries ADD COLUMN kind TEXT NOT NULL DEFAULT 'result'")
            db.execute('ALTER TABLE deliveries ADD COLUMN event_id INTEGER')
            backfill(db)
        if 'note_id' not in {row['name'] for row in db.execute('PRAGMA table_info(deliveries)')}:   # 手帳里的进展也算贡献
            db.execute('ALTER TABLE deliveries ADD COLUMN note_id INTEGER')
        db.execute('CREATE UNIQUE INDEX IF NOT EXISTS deliveries_by_note ON deliveries(note_id) WHERE note_id IS NOT NULL')
        user_columns = {row['name'] for row in db.execute('PRAGMA table_info(users)')}
        if 'title_key' not in user_columns:
            db.execute('ALTER TABLE users ADD COLUMN title_key TEXT')
        if 'is_admin' in user_columns:
            db.execute('ALTER TABLE users DROP COLUMN is_admin')
        if 'play_seen' not in user_columns:   # 上次进游戏角时已经解锁了哪些：多出来的在导航上标「新」
            db.execute("ALTER TABLE users ADD COLUMN play_seen TEXT NOT NULL DEFAULT ''")
        if 'notes_seen_at' not in user_columns:
            # 老用户从现在开始收纸条，不把以前的鼓掌一股脑翻出来
            db.execute('ALTER TABLE users ADD COLUMN notes_seen_at TEXT')
            db.execute("UPDATE users SET notes_seen_at=strftime('%Y-%m-%dT%H:%M:%S+00:00','now')")
        if 'appreciations' in tables:
            # 旧版 v1.1.0 的「有帮助」标记：意思和鼓掌一样，升级时变成鼓掌（原表留着不动）
            db.execute('''INSERT OR IGNORE INTO claps (task_id,user_id,created_at)
                SELECT a.task_id,a.user_id,a.created_at FROM appreciations a JOIN tasks t ON t.id=a.task_id
                WHERE t.status='done' AND COALESCE(t.assignee_id,0)<>a.user_id
                  AND a.user_id NOT IN (SELECT user_id FROM task_members WHERE task_id=t.id)''')
        # Older tasks had one fixed category; it becomes their first tag so search and recommendations keep working.
        db.execute('INSERT OR IGNORE INTO task_tags (task_id,tag) SELECT id,category FROM tasks WHERE id NOT IN (SELECT task_id FROM task_tags)')
        if new_tag_table:
            # 团队标签表第一次出现：已经在用的标签都收进来；全新的库先放几个起步标签，团队成员之后随意改
            stamp = "strftime('%Y-%m-%dT%H:%M:%S+00:00','now')"
            db.execute(f'''INSERT OR IGNORE INTO org_tags (name,position,created_at)
                SELECT tag,ROW_NUMBER() OVER (ORDER BY COUNT(*) DESC,tag),{stamp} FROM
                (SELECT tag FROM task_tags UNION ALL SELECT tag FROM interests) GROUP BY tag''')
            if not db.execute('SELECT 1 FROM org_tags').fetchone():
                db.executemany(f'INSERT INTO org_tags (name,note,position,created_at) VALUES (?,?,?,{stamp})',
                               [(name, note, i) for i, (name, note) in enumerate(STARTER_TAGS, 1)])
        if 'big_tasks' in tables:
            _big_tasks_become_team_tasks(db)
        if 'view' not in {row['name'] for row in db.execute('PRAGMA table_info(builds)')}:
            # 积木从平面换成立体：旧作品换成立体零件，作品记下保存时的视角
            from .blocks import upgrade_flat
            db.execute('ALTER TABLE builds ADD COLUMN view INTEGER NOT NULL DEFAULT 0')
            upgrade_flat(db)
        # Also resumes safely if startup was interrupted after the table migration.
        db.execute('''INSERT OR IGNORE INTO honors (task_id,user_id,medal_key,awarded_at)
            SELECT t.id,t.assignee_id,t.importance || '-' || t.urgency,
                   COALESCE((SELECT MAX(created_at) FROM events WHERE task_id=t.id AND kind='accept'),t.created_at)
            FROM tasks t WHERE t.status='done' AND t.assignee_id IS NOT NULL''')
        # 放在最后：上面从旧记录补勋章、补鼓掌的几步还要用 assignee_id
        if db.execute('SELECT 1 FROM tasks WHERE assignee_id IS NOT NULL LIMIT 1').fetchone():
            # 小任务改成谁想做谁加入：以前的认领人搬进「一起做的人」（task_members），从认领或指定那一刻算加入；
            # 搬完清空 assignee_id，以后谁在做只看 task_members。认领、指定的动态和勋章都不动
            db.execute('''INSERT OR IGNORE INTO task_members (task_id,user_id,joined_at)
                SELECT t.id,t.assignee_id,COALESCE((SELECT MIN(e.created_at) FROM events e WHERE e.task_id=t.id
                    AND e.kind IN ('claim','assign')),t.created_at) FROM tasks t WHERE t.assignee_id IS NOT NULL''')
            db.execute('UPDATE tasks SET assignee_id=NULL WHERE assignee_id IS NOT NULL')
        for table in ('tasks', 'docs'):
            _never_reuse(db, table)
        from . import projects
        if 'projects' not in tables:
            projects.begin(db)
        projects.mend(db)


def _never_reuse(db, table):
    """编号不重用。机器和成员电脑上的文件、问答都按编号认；彻底删掉的编号再给了新的一篇，旧内容就会跑到它名下。
    SQLite 不能直接改，照原样另建一张再换过来；字段、编号和索引都不变。"""
    sql = db.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone()[0]
    if 'AUTOINCREMENT' in sql:
        return
    indexes = [row[0] for row in db.execute("SELECT sql FROM sqlite_master WHERE type='index' AND tbl_name=? AND sql IS NOT NULL", (table,))]
    made = re.sub(rf'\ACREATE TABLE "?{table}"?', f'CREATE TABLE {table}_kept', sql).replace('id INTEGER PRIMARY KEY', 'id INTEGER PRIMARY KEY AUTOINCREMENT', 1)
    db.commit()
    db.execute('PRAGMA foreign_keys = OFF')   # 别的表还指着它，换的时候先不查
    db.execute('BEGIN IMMEDIATE')
    db.execute(made)
    db.execute(f'INSERT INTO {table}_kept SELECT * FROM {table}')
    db.execute(f'DROP TABLE {table}')
    db.execute(f'ALTER TABLE {table}_kept RENAME TO {table}')
    for index in indexes:
        db.execute(index)
    db.commit()
    db.execute('PRAGMA foreign_keys = ON')


def _honors_per_person(db):
    """Older honors were keyed by task alone (one medal per task); a big task gives one to everyone who did it."""
    db.commit()
    db.execute('BEGIN IMMEDIATE')
    db.execute('''CREATE TABLE honors_people (
     task_id INTEGER NOT NULL REFERENCES tasks(id),
     user_id INTEGER NOT NULL REFERENCES users(id),
     medal_key TEXT NOT NULL,
     awarded_at TEXT NOT NULL, seen_at TEXT,
     bonus INTEGER NOT NULL DEFAULT 0,
     PRIMARY KEY(task_id,user_id)
    )''')
    db.execute('''INSERT INTO honors_people (task_id,user_id,medal_key,awarded_at,seen_at,bonus)
        SELECT task_id,user_id,medal_key,awarded_at,seen_at,bonus FROM honors''')
    db.execute('DROP TABLE honors')
    db.execute('ALTER TABLE honors_people RENAME TO honors')
    db.execute('CREATE INDEX IF NOT EXISTS honors_by_user ON honors(user_id)')
    db.commit()


def _honors_by_stage(db):
    """One person can now earn several medals on one task: stage 0 is the finished task, 1, 2 … are for every few
    stage results handed in along the way. Columns default so the previous version can still write to this table."""
    db.commit()
    db.execute('BEGIN IMMEDIATE')
    db.execute('''CREATE TABLE honors_stages (
     task_id INTEGER NOT NULL REFERENCES tasks(id),
     user_id INTEGER NOT NULL REFERENCES users(id),
     medal_key TEXT NOT NULL,
     awarded_at TEXT NOT NULL, seen_at TEXT,
     bonus INTEGER NOT NULL DEFAULT 0,
     stage INTEGER NOT NULL DEFAULT 0,
     PRIMARY KEY(task_id,user_id,stage)
    )''')
    db.execute('''INSERT INTO honors_stages (task_id,user_id,medal_key,awarded_at,seen_at,bonus)
        SELECT task_id,user_id,medal_key,awarded_at,seen_at,bonus FROM honors''')
    db.execute('DROP TABLE honors')
    db.execute('ALTER TABLE honors_stages RENAME TO honors')
    db.execute('CREATE INDEX IF NOT EXISTS honors_by_user ON honors(user_id)')
    db.commit()


def _big_tasks_become_team_tasks(db):
    """A short-lived version kept big tasks in their own tables, with shares pointing at them through tasks.big_id.
    Each one becomes a team task; its shares, members and talk move over, and a finished one's credits become medals
    (「线」 is worth the same 30 experience the credit gave)."""
    db.commit()
    db.execute('BEGIN IMMEDIATE')
    events = {'comment': 'comment', 'join': 'join', 'piece': 'split', 'close': 'accept'}
    for big in db.execute('SELECT * FROM big_tasks ORDER BY id').fetchall():
        tag = db.execute('''SELECT x.tag FROM task_tags x JOIN tasks t ON t.id=x.task_id WHERE t.big_id=?
            GROUP BY x.tag ORDER BY COUNT(*) DESC,x.tag LIMIT 1''', (big['id'],)).fetchone()
        tag = tag[0] if tag else (db.execute('SELECT name FROM org_tags ORDER BY position LIMIT 1').fetchone() or ['杂务'])[0]
        members = [row['user_id'] for row in db.execute('SELECT user_id FROM big_members WHERE big_id=? AND user_id<>?',
                                                        (big['id'], big['owner_id']))]
        status = 'done' if big['status'] == 'done' else 'active' if members else 'open'
        task_id = db.execute('''INSERT INTO tasks (title,description,category,project,importance,urgency,deadline,requirements,
                owner_id,status,created_at,kind) VALUES (?,?,?,?,'standard','normal',?,?,?,?,?,'team')''',
            (big['title'], big['goal'], tag, big['project'], big['deadline'], big['goal'], big['owner_id'], status,
             big['created_at'])).lastrowid
        db.execute('INSERT INTO task_tags (task_id,tag) VALUES (?,?)', (task_id, tag))
        db.execute('''INSERT INTO task_members (task_id,user_id,joined_at) SELECT ?,user_id,joined_at FROM big_members
            WHERE big_id=? AND user_id<>?''', (task_id, big['id'], big['owner_id']))
        db.execute('UPDATE tasks SET parent_id=? WHERE big_id=?', (task_id, big['id']))
        for event in db.execute('SELECT * FROM big_events WHERE big_id=? ORDER BY id', (big['id'],)).fetchall():
            if event['kind'] in events:
                db.execute('INSERT INTO events (task_id,user_id,kind,body,created_at) VALUES (?,?,?,?,?)',
                           (task_id, event['user_id'], events[event['kind']], event['body'], event['created_at']))
        db.execute('''INSERT OR IGNORE INTO honors (task_id,user_id,medal_key,awarded_at,seen_at,bonus)
            SELECT ?,user_id,'standard-normal',awarded_at,seen_at,0 FROM big_credits WHERE big_id=?''', (task_id, big['id']))
    db.execute('DROP INDEX IF EXISTS tasks_by_big')
    db.execute('ALTER TABLE tasks DROP COLUMN big_id')
    for table in ('big_credits', 'big_events', 'big_members', 'big_tasks'):
        db.execute(f'DROP TABLE {table}')
    db.commit()
