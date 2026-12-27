-- SQLite schema; see bounty/db.py for migrations.
-- Columns that bounty/db.py adds to older databases on startup:
--   tasks.project TEXT, tasks.cold INTEGER NOT NULL DEFAULT 0, tasks.kind TEXT NOT NULL DEFAULT 'solo',
--   tasks.team_size INTEGER, tasks.parent_id INTEGER REFERENCES tasks(id) (plus the index tasks_by_parent ON tasks(parent_id))
--   tasks.brief TEXT NOT NULL DEFAULT '' (one plain sentence for people), tasks.place TEXT NOT NULL DEFAULT '' ('', 'onsite' or 'desk')
--   tasks.private INTEGER NOT NULL DEFAULT 0 (1: only the publisher, the people in task_viewers and whoever is doing it can see it; shares copy the big task)
--   topics.only_for TEXT (member ids like ',1,2,' who could see its private task when that was purged; empty: everyone)
--   events.via TEXT NOT NULL DEFAULT '' ('web' or 'cli' for comments, 'admin' for task administration on behalf of others)
--   tasks.deleted_at TEXT, tasks.deleted_by INTEGER REFERENCES users(id) (plus the index tasks_by_deleted ON tasks(deleted_at))
--   tasks.archived_by INTEGER REFERENCES users(id) (manual display choice on a root task)
--   tasks.by_project, docs.by_project INTEGER NOT NULL DEFAULT 0 (1: private/closed and the people are filled in from the private project it belongs to)
--   docs.closed INTEGER NOT NULL DEFAULT 0 (1: only the people in leads, its author and the people in doc_people can see it)
--   docs.made INTEGER NOT NULL DEFAULT 0 (1: written by the librarian out of doc_sources.source_id and not touched by anyone since)
--   docs.tidy TEXT NOT NULL DEFAULT '' ('': automatic, 'ask': someone asked for it, 'never': leave it alone)
--   the index docs_long ON docs(LENGTH(body),project,folder,rev,updated_at,tidy,shelved_at,task_id)
--   attachments.chars INTEGER NOT NULL DEFAULT 0 (length of the extracted text)
--   attachments.wrote INTEGER NOT NULL DEFAULT 0 (library originals: the doc revision whose body was filled in automatically; -1: filled in next to someone's own words; 0: nowhere to put it)
--   tasks.id and docs.id become AUTOINCREMENT (the table is rebuilt once; ids, columns and indexes stay the same)
--   the index events_by_task ON events(task_id)
--   honors.bonus INTEGER NOT NULL DEFAULT 0
--   honors.stage INTEGER NOT NULL DEFAULT 0 (0: the finished-task medal, 1+: medals for stage results; the primary key becomes task_id,user_id,stage)
--   users.title_key TEXT, users.notes_seen_at TEXT, users.play_seen TEXT NOT NULL DEFAULT ''
--   team_auth.py gives shared account profiles a unique identity_id and makes users.id AUTOINCREMENT
--   game_runs.mode TEXT NOT NULL DEFAULT 'normal'
--   builds.view INTEGER NOT NULL DEFAULT 0 (older flat builds are converted to stacked parts at the same time)

CREATE TABLE IF NOT EXISTS users (
 id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE, password TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS tasks (
 id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT NOT NULL, description TEXT NOT NULL,
 category TEXT NOT NULL,
 importance TEXT NOT NULL CHECK(importance IN ('light','standard','major')),
 urgency TEXT NOT NULL CHECK(urgency IN ('normal','urgent')),
 deadline TEXT NOT NULL, requirements TEXT NOT NULL,
 owner_id INTEGER NOT NULL REFERENCES users(id),
 assignee_id INTEGER REFERENCES users(id),
 status TEXT NOT NULL DEFAULT 'open' CHECK(status IN ('open','active','review','done')),
 created_at TEXT NOT NULL
);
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
 rank_state TEXT NOT NULL DEFAULT 'idle', rank_turn INTEGER NOT NULL DEFAULT 0,
 rank_tries INTEGER NOT NULL DEFAULT 0, rank_due INTEGER NOT NULL DEFAULT 0,
 push TEXT NOT NULL DEFAULT 'off', due INTEGER NOT NULL DEFAULT 0, attempts INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS daily_items (
 id INTEGER PRIMARY KEY AUTOINCREMENT, day TEXT NOT NULL REFERENCES daily_issues(day),
 kind TEXT NOT NULL, source_key TEXT NOT NULL, original_title TEXT NOT NULL, meta TEXT NOT NULL,
 abstract TEXT NOT NULL, material TEXT NOT NULL DEFAULT 'pending', body TEXT NOT NULL DEFAULT '',
 title_zh TEXT NOT NULL DEFAULT '', summary TEXT NOT NULL DEFAULT '', tags TEXT NOT NULL,
 score INTEGER, featured INTEGER NOT NULL DEFAULT 0, detail TEXT,
 brief_state TEXT NOT NULL DEFAULT 'queued', detail_state TEXT NOT NULL DEFAULT 'idle',
 turn INTEGER NOT NULL DEFAULT 0, due INTEGER NOT NULL DEFAULT 0, tries INTEGER NOT NULL DEFAULT 0,
 on_demand INTEGER NOT NULL DEFAULT 0, budget TEXT NOT NULL DEFAULT '',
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
