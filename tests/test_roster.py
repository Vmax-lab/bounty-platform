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
from bounty.db import connect
from bounty.service import act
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
