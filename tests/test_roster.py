"""Only granted identities belong on the wall or in new assignments."""
from datetime import datetime, timedelta, timezone
from importlib.resources import files
import json
from pathlib import Path
import re
import sqlite3
import tempfile
import time
import unittest

from app import create_app
from bounty import library, notes, private
from bounty.db import connect
from bounty.service import act
from bounty.team_auth import _profiles
from bounty.teams import split_many


class RosterTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.accounts = root / 'identity.sqlite'
        with sqlite3.connect(self.accounts) as db:
            db.executescript(files('team_accounts').joinpath('schema.sql').read_text())
            db.executescript('''CREATE TABLE identity_users(id TEXT PRIMARY KEY,provider_pk INTEGER,epoch TEXT);
                CREATE TABLE identity_access(user_id TEXT,app_id TEXT,allowed INTEGER,expires REAL);
                CREATE TABLE identity_session_scopes(token_hash TEXT PRIMARY KEY,app_id TEXT,epoch TEXT);
                CREATE TABLE web_logins(app_id TEXT NOT NULL CHECK(app_id IN ('www','amax','mission')),
                 session_key TEXT NOT NULL,sid_hash TEXT NOT NULL,expires_at INTEGER,
                 PRIMARY KEY(app_id,session_key),CHECK((app_id='www')=(expires_at IS NOT NULL)));
                CREATE TABLE ended_web_logins(sid_hash TEXT PRIMARY KEY NOT NULL,last_seen_at INTEGER NOT NULL);''')
            db.executemany('INSERT INTO account_metadata VALUES (?,?)',
                           [('authority', 'authentik'), ('initialized', 'fixture'), ('updated_at', str(time.time()*1000))])
            for pk, key in enumerate(('owner', 'new', 'twin', 'expired', 'disabled', 'denied', 'other', 'orphan')):
                db.execute("INSERT INTO accounts VALUES(?,?,?,'member',?,X'',X'',0)",
                           (key, 'login-' + key, '同名' if key in ('new', 'twin') else key, int(key != 'disabled')))
                if key != 'orphan':
                    db.execute("INSERT INTO identity_users VALUES(?,?,'epoch')", (key, pk))
                db.execute('INSERT INTO identity_access VALUES(?,?,?,?)',
                           (key, 'other' if key == 'other' else 'mission', int(key != 'denied'),
                            1 if key == 'expired' else time.time() + 3600))
        config = root / 'oidc.json'
        config.write_text(json.dumps(dict(origin='http://localhost', issuer='https://auth.example.test',
                                          clientId='fixture', clientSecret='fixture')))
        self.app = create_app(dict(TESTING=True, DATA_DIR=str(root / 'business'), SECRET_KEY='fixture',
                                   TEAM_ACCOUNTS_DATABASE=str(self.accounts), TEAM_IDENTITY_CONFIG=str(config)))
        self.path = self.app.config['DATABASE']
        with connect(self.path, write=True) as db:
            db.executemany("INSERT INTO users(name,password,identity_id) VALUES(?,'!',?)",
                           [('旧档案', None), ('已移除', 'removed'), ('旧显示名', 'twin'), ('已撤权', 'denied')])
        self.client = self.app.test_client()
        self.browser = self.app.test_client()
        with self.app.test_request_context():
            provider = self.app.extensions['team_accounts']
            self.headers = {'Authorization': 'Bearer ' + provider.cli_login('owner')[1]}
            self.browser.set_cookie('mission_session', provider.oidc_login({'team_id': 'owner', 'portal_pk': 0, 'sid': 'roster-sid', 'auth_time': int(time.time())})[1])

    def members(self):
        result = self.client.get('/api/v1/members', headers=self.headers)
        self.assertEqual(result.status_code, 200)
        return result.json['data']

    def remove_accounts(self, *keys):
        with sqlite3.connect(self.accounts) as db:
            for key in keys:
                db.execute('DELETE FROM identity_access WHERE user_id=?', (key,))
                db.execute('DELETE FROM identity_users WHERE id=?', (key,))
                db.execute('DELETE FROM accounts WHERE id=?', (key,))

    def profiles(self):
        with connect(self.path) as db:
            return dict(db.execute('SELECT identity_id,id FROM users'))

    def test_work_lists_only_current_ids_but_keeps_individual_history(self):
        task, (new, twin) = self.handed_in('new', 'twin')
        for n in range(5):
            act(self.path, task, new, 'comment', f'进展 {n}', via='cli')
        self.remove_accounts('orphan', 'new')
        page = self.browser.get('/team/work?period=all')
        self.assertEqual(page.status_code, 200)
        for name in ('旧档案', '已移除', '已撤权'):
            self.assertNotIn(name, page.text)
        data = self.client.get('/api/v1/work?period=all', headers=self.headers).json['data']
        self.assertEqual(data['people'], [])
        self.assertEqual({p['id'] for p in data['idle']}, {twin, self.owner(task)})
        history = self.client.get(f'/api/v1/work?period=all&user_id={new}', headers=self.headers).json['data']
        self.assertEqual(history['person'], dict(id=new, name='同名'))
        self.assertEqual((history['entries_total'], len(history['medals'])), (5, 1))
        self.assertIn('进展 0', self.browser.get(f'/team/work/{new}?period=all').text)

    def test_former_teammates_are_not_listed_on_calendar_or_in_notes(self):
        task, (new, twin) = self.handed_in('new', 'twin')
        notes.write(self.path, new, '之前的进展')
        self.remove_accounts('orphan', 'new')
        data = self.browser.get('/tasks/calendar/people').json['data']
        self.assertEqual({p['id'] for p in data['people'] + data['rest']}, {twin, self.owner(task)})
        self.assertEqual(data['spare'], [])
        with self.app.app_context(), connect(self.path) as db:
            for crew_only in (False, True):
                cards = notes.team(db, self.owner(task), timezone.utc, crew_only)
                self.assertEqual(cards['crew_size'], 1)
                self.assertEqual([p['id'] for p in cards['people'] + cards['quiet']], [twin])
        self.assertEqual(self.profiles()['new'], new)

    def test_calendar_shows_unfinished_work_with_only_former_members_as_spare(self):
        self.members()
        uid = self.profiles()['new']
        active = self.assign(uid).json['data']['id']
        review = self.assign(uid).json['data']['id']
        act(self.path, review, uid, 'submit', '已整理')
        self.remove_accounts('orphan', 'new', 'twin')
        data = self.browser.get('/tasks/calendar/people').json['data']
        self.assertEqual([(t['id'], t['status']) for t in data['spare']], [(active, 'active'), (review, 'review')])
        self.assertEqual(data['people'], [])
        self.assertNotIn('同名', str(data))

    def test_calendar_keeps_shared_work_only_under_current_members(self):
        task, (new, twin) = self.handed_in('new', 'twin')
        self.remove_accounts('orphan', 'new')
        data = self.browser.get('/tasks/calendar/people').json['data']
        self.assertEqual({p['id']: [t['id'] for t in p['tasks']] for p in data['people']},
                         {self.owner(task): [task], twin: [task]})
        self.assertNotIn(new, [p['id'] for p in data['rest']])
        self.assertEqual(data['spare'], [])

    def test_only_unreferenced_deleted_profiles_are_pruned(self):
        self.remove_accounts('orphan')
        self.members()
        before = self.profiles()
        self.assertNotIn('removed', before)
        self.assertIn(None, before)
        self.assertEqual(before['denied'], 4)
        with connect(self.path, write=True) as db:
            db.executemany("INSERT INTO users(name,identity_id) VALUES('同名',?)",
                           [('disabled',), ('expired',), ('other',), ('',), ('unused',)])
        highest = self.profiles()['unused']
        self.remove_accounts('new')
        self.members()
        after = self.profiles()
        self.assertEqual(set(after), {None, '', 'denied', 'owner', 'twin', 'disabled', 'expired', 'other'})
        self.assertEqual(after['twin'], before['twin'])
        self.allow('denied', 1)
        self.assertIn(dict(id=4, name='denied'), self.members())
        with connect(self.path, write=True) as db:
            uid = db.execute("INSERT INTO users(name,identity_id) VALUES('同名','later')").lastrowid
            self.assertGreater(uid, highest)

    def test_existing_profile_database_upgrades_once_without_recycling_ids(self):
        path = self.accounts.with_name('upgrade.sqlite')
        with connect(path) as db:
            db.executescript("""CREATE TABLE users(id INTEGER PRIMARY KEY, name TEXT NOT NULL, identity_id TEXT UNIQUE);
                CREATE TABLE leads(user_id INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE);
                INSERT INTO users VALUES(8,'同名','kept'),(9,'同名','gone');
                INSERT INTO leads VALUES(8);""")
        _profiles(path)
        with connect(path) as db:
            db.execute('DELETE FROM users WHERE id=9')
        _profiles(path)
        with connect(path) as db:
            self.assertEqual(db.execute('SELECT identity_id FROM leads JOIN users ON id=user_id').fetchone()[0], 'kept')
            self.assertGreater(db.execute("INSERT INTO users(name,identity_id) VALUES('同名','later')").lastrowid, 9)
            self.assertFalse(db.execute('PRAGMA foreign_key_check').fetchall())

    def test_mentions_follows_roles_and_notification_references_survive(self):
        self.remove_accounts('orphan')
        task, _ = self.handed_in('new')
        owner = self.owner(task)
        with connect(self.path, write=True) as db:
            for key in ('mentioned', 'following', 'lead', 'manager', 'actor', 'recipient', 'reader', 'unused'):
                db.execute("INSERT INTO users(name,identity_id) VALUES(?,?)", (key, key))
            ids = dict(db.execute('SELECT identity_id,id FROM users'))
            db.execute("INSERT INTO topics(id,title,user_id,created_at,only_for) VALUES(1,'讨论',?,'',?)",
                       (owner, f",{ids['reader']},"))
            db.execute("INSERT INTO posts(id,topic_id,user_id,body,created_at) VALUES(1,1,?,'文字','')", (owner,))
            db.execute('INSERT INTO post_mentions VALUES(1,?)', (ids['mentioned'],))
            db.execute("INSERT INTO interests VALUES(?,'实验')", (ids['following'],))
            db.execute('INSERT INTO leads VALUES(?)', (ids['lead'],))
            db.execute("INSERT INTO projects(name,owner_id) VALUES('项目',?)", (ids['manager'],))
            db.execute("""INSERT INTO dingtalk_events(task_id,kind,event_id,actor,recipients,state,created_at,due)
                          VALUES(?,'assigned',1,?,?,'queued',0,0)""", (task, ids['actor'], json.dumps([ids['recipient']])))
        self.members()
        del ids['unused']
        self.assertEqual(self.profiles(), ids)
        self.assertEqual(self.client.get('/api/v1/leads', headers=self.headers).json['data']['leads'], [])
        with self.app.app_context(), connect(self.path) as db:
            self.assertEqual(private.keepers(db, '项目'), [])
            self.assertEqual(db.execute('SELECT user_id FROM leads').fetchone()[0], ids['lead'])
            self.assertEqual(db.execute("SELECT owner_id FROM projects WHERE name='项目'").fetchone()[0], ids['manager'])
            self.assertFalse(db.execute('PRAGMA foreign_key_check').fetchall())

    def test_document_visibility_list_omits_removed_readers_without_changing_permissions(self):
        self.members()
        ids = self.profiles()
        doc = library.save(self.path, ids['owner'], '正文', '资料', '项目', closed=True, people=[ids['new']])
        self.remove_accounts('orphan', 'new')
        with self.app.app_context(), connect(self.path) as db:
            row = db.execute('SELECT * FROM docs WHERE id=?', (doc,)).fetchone()
            self.assertEqual(library.who(db, row)['text'], '主负责人')
            self.assertEqual(db.execute('SELECT user_id FROM doc_people WHERE doc_id=?', (doc,)).fetchone()[0], ids['new'])

    def test_incomplete_empty_stale_and_unavailable_directory_never_prune(self):
        self.members()  # 有账号缺身份映射，不能判定已删除。
        before = self.profiles()
        self.assertIn('removed', before)
        self.remove_accounts('orphan')
        directory = self.app.extensions['team_accounts']
        with sqlite3.connect(self.accounts) as db:
            db.execute("UPDATE account_metadata SET value='0' WHERE key='updated_at'")
        self.assertEqual(self.browser.get('/team/work').status_code, 503)
        self.assertEqual(self.profiles(), before)
        with sqlite3.connect(self.accounts) as db:
            db.execute("UPDATE account_metadata SET value=? WHERE key='updated_at'", (str(time.time()*1000),))
            db.execute('DELETE FROM identity_access')
        with connect(self.path) as db:
            self.assertEqual(directory.roster(db), [])
        self.assertEqual(self.profiles(), before)
        with sqlite3.connect(self.accounts) as db:
            db.execute('DELETE FROM identity_users')
            db.execute('DELETE FROM accounts')
        with connect(self.path) as db:
            self.assertEqual(directory.roster(db), [])
        self.assertEqual(self.profiles(), before)
        with sqlite3.connect(self.accounts) as db:
            db.execute('DROP TABLE identity_users')
        with connect(self.path) as db, self.assertRaises(sqlite3.OperationalError):
            directory.roster(db)
        self.assertEqual(self.profiles(), before)

    def assign(self, uid):
        return self.client.post('/api/v1/tasks', headers=self.headers, json=dict(
            title='整理报告', requirements='报告', tags=['实验'], members=[uid],
            deadline=(datetime.now(timezone.utc) + timedelta(days=2)).isoformat()))

    def test_wall_and_selection_before_first_visit(self):
        wall = self.browser.get('/honors')
        self.assertEqual(wall.status_code, 200)
        section = wall.text.split('id="team-title"')[1].split('</section>')[0]
        self.assertIn('3 人', section)
        form = self.browser.get('/tasks/new').text
        for name in ('旧档案', '已移除', '旧显示名', '已撤权', 'expired', 'disabled', 'orphan', 'login-new'):
            self.assertNotIn(name, section)
            self.assertNotIn(name, form)
        rows = self.members()
        self.assertEqual(rows, self.members())
        self.assertTrue(all(set(row) == {'id', 'name'} for row in rows))
        twins = [r['id'] for r in rows if r['name'] == '同名']
        self.assertEqual(len(rows), 3)
        self.assertEqual(len(set(twins)), 2)
        self.assertIn(3, twins)
        for uid in twins:
            self.assertIn(f'name="members" value="{uid}"', form)
        self.assertIn('同名', section)
        with connect(self.path) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM users').fetchone()[0], 6)

    def test_revoke_preserves_history_and_regrant_reuses_id(self):
        uid = next(r['id'] for r in self.members() if r['name'] == '同名' and r['id'] != 3)
        task = self.assign(uid)
        self.assertEqual(task.status_code, 201)
        tid = task.json['data']['id']
        with sqlite3.connect(self.accounts) as db:
            db.execute("UPDATE identity_access SET allowed=0 WHERE user_id='new'")
        for stale in (uid, 1, 2, 4):
            self.assertEqual(self.assign(stale).status_code, 400)
        self.assertNotIn(uid, [r['id'] for r in self.members()])
        detail = self.client.get(f'/api/v1/tasks/{tid}', headers=self.headers).json['data']
        self.assertIn(uid, [r['id'] for r in detail['members']])
        with sqlite3.connect(self.accounts) as db:
            db.execute("UPDATE accounts SET name='新名字' WHERE id='new'")
            db.execute("UPDATE identity_access SET allowed=1 WHERE user_id='new'")
        self.assertIn(dict(id=uid, name='新名字'), self.members())
        self.assertIn('新名字', self.browser.get('/honors').text)
        with connect(self.path) as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM tasks').fetchone()[0], 1)
            self.assertEqual(db.execute('SELECT COUNT(*) FROM users').fetchone()[0], 6)

    def test_private_project_revoke_edit_and_regrant(self):
        uid = next(r['id'] for r in self.members() if r['name'] == '同名' and r['id'] != 3)
        body = dict(title='区域资料整理', requirements='报告', tags=['实验'], kind='team',
                    project='区域资料', private=True, viewers=[uid],
                    deadline=(datetime.now(timezone.utc) + timedelta(days=2)).isoformat())
        made = self.client.post('/api/v1/tasks', headers=self.headers, json=body)
        self.assertEqual(made.status_code, 201, made.text)
        tid = made.json['data']['id']
        def ids():
            res = self.client.get('/api/v1/project?name=区域资料&brief=1', headers=self.headers)
            self.assertEqual(res.status_code, 200, res.text)
            return {row['id'] for row in res.json['data']['project']['people']}
        self.assertIn(uid, ids())
        with sqlite3.connect(self.accounts) as db:
            db.execute("UPDATE identity_access SET allowed=0 WHERE user_id='new'")
        self.assertNotIn(uid, ids())
        self.assertNotIn(f'name="viewers" value="{uid}"', self.browser.get('/project?name=区域资料').text)
        self.assertEqual(self.client.post('/api/v1/project', headers=self.headers, json=dict(
            name='区域资料', private=True, viewers=[uid])).status_code, 400)
        self.assertEqual(self.client.patch(f'/api/v1/tasks/{tid}', headers=self.headers, json=dict(
            title='改过的标题', private=True)).status_code, 200)
        with sqlite3.connect(self.accounts) as db:
            db.execute("UPDATE identity_access SET allowed=1 WHERE user_id='new'")
        self.assertIn(uid, ids())

    def allow(self, key, allowed):
        with sqlite3.connect(self.accounts) as db:
            db.execute('UPDATE identity_access SET allowed=? WHERE user_id=?', (allowed, key))

    def handed_in(self, *keys, **options):
        """发布者自己也做的一件任务，别人交了全部成果，等验收。"""
        people = {row['id']: row['name'] for row in self.members()}
        with connect(self.path) as db:
            ids = [db.execute('SELECT id FROM users WHERE identity_id=?', (key,)).fetchone()[0] for key in keys]
        self.assertTrue(set(ids) <= set(people))
        made = self.client.post('/api/v1/tasks', headers=self.headers, json=dict(
            title='整理报告', requirements='报告', tags=['实验'], members=ids, join_self=True,
            deadline=(datetime.now(timezone.utc) + timedelta(days=2)).isoformat(), **options))
        self.assertEqual(made.status_code, 201, made.text)
        return made.json['data']['id'], ids

    def post(self, path, **form):
        with self.browser.session_transaction() as session:
            form['csrf'] = session['csrf']
        return self.browser.post(path, data=form, follow_redirects=True)

    def test_revoked_members_are_not_offered_credit(self):
        task, (new, twin) = self.handed_in('new', 'twin')
        page = f'/tasks/{task}'
        self.assertIn(f'name="people" value="{new}"', self.browser.get(page).text)
        self.allow('new', 0)
        html = self.browser.get(page).text
        self.assertNotIn(f'name="people" value="{new}"', html)
        self.assertIn(f'name="people" value="{twin}"', html)
        act(self.path, task, twin, 'submit', '做好了')
        html = self.browser.get(page).text
        self.assertNotIn(f'name="credit" value="{new}"', html)
        self.assertIn(f'name="credit" value="{twin}"', html)
        self.assertIn('已经离队', html)
        self.post(page + '/accept', credit_form='1', credit=re.findall(r'name="credit" value="(\d+)"', html))
        with connect(self.path) as db:
            self.assertEqual(db.execute('SELECT status FROM tasks WHERE id=?', (task,)).fetchone()[0], 'done')
            self.assertEqual(db.execute('SELECT COUNT(*) FROM honors WHERE task_id=? AND user_id=?', (task, new)).fetchone()[0], 0)
            self.assertEqual(db.execute('SELECT COUNT(*) FROM task_members WHERE task_id=? AND user_id=?', (task, new)).fetchone()[0], 1)

    def test_accepting_still_works_when_everyone_else_has_left(self):
        task, (new,) = self.handed_in('new')
        act(self.path, task, new, 'submit', '做好了')
        self.allow('new', 0)
        html = self.browser.get(f'/tasks/{task}').text
        self.assertIn(f'/tasks/{task}/accept', html)
        self.assertNotIn('name="credit_form"', html)
        self.post(f'/tasks/{task}/accept')
        with connect(self.path) as db:
            self.assertEqual(db.execute('SELECT status FROM tasks WHERE id=?', (task,)).fetchone()[0], 'done')
            self.assertEqual(db.execute('SELECT COUNT(*) FROM honors WHERE task_id=? AND user_id=?', (task, new)).fetchone()[0], 1)

    def test_closing_a_phase_offers_current_members_only(self):
        task, (new, twin) = self.handed_in('new', 'twin', kind='team')
        piece, = split_many(self.path, task, self.owner(task), ['抄数'], dict(tag='实验', kind='light-normal', place='desk'))
        act(self.path, piece, twin, 'join')
        act(self.path, piece, twin, 'submit', '抄好了')
        act(self.path, piece, self.owner(task), 'accept', '好')
        self.allow('new', 0)
        html = self.browser.get(f'/tasks/{task}').text
        self.assertNotIn(f'name="credit" value="{new}"', html)
        self.assertIn(f'name="credit" value="{twin}"', html)

    def owner(self, task):
        with connect(self.path) as db:
            return db.execute('SELECT owner_id FROM tasks WHERE id=?', (task,)).fetchone()[0]

    def test_stale_directory_never_falls_back_to_old_names(self):
        self.members()
        with sqlite3.connect(self.accounts) as db:
            db.execute("UPDATE account_metadata SET value='0' WHERE key='updated_at'")
        self.assertEqual(self.client.get('/api/v1/members', headers=self.headers).status_code, 503)
        self.assertEqual(self.browser.get('/honors').status_code, 503)
