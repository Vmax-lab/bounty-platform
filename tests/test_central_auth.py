import hashlib
import json
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path
from importlib.resources import files
from unittest.mock import patch

from flask import Flask
from app import create_app
from bounty.central_auth import CentralAccounts


def directory(path):
    with sqlite3.connect(path) as db:
        db.executescript(files('team_accounts').joinpath('schema.sql').read_text())
        db.executescript('''CREATE TABLE identity_users(id TEXT PRIMARY KEY,provider_pk INTEGER,epoch TEXT);
        CREATE TABLE identity_access(user_id TEXT,app_id TEXT,allowed INTEGER,expires REAL);
        CREATE TABLE identity_session_scopes(token_hash TEXT PRIMARY KEY,app_id TEXT,epoch TEXT);''')
        db.execute("INSERT INTO account_metadata VALUES('authority','authentik')")
        db.execute("INSERT INTO account_metadata VALUES('initialized','fixture')")
        db.execute("INSERT INTO account_metadata VALUES('updated_at',?)",(str(time.time()*1000),))
        db.execute("INSERT INTO accounts VALUES('member','alice','Alice','member',1,X'',X'',0)")
        db.execute("INSERT INTO identity_users VALUES('member',10,'first')")
        db.execute("INSERT INTO identity_access VALUES('member','mission',1,NULL)")


class CentralIdentityTest(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.path=Path(self.temp.name)/'accounts.sqlite'
        directory(self.path)
        self.accounts=CentralAccounts(self.path);self.app=Flask(__name__)
        self.context=self.app.test_request_context();self.context.push()
    def tearDown(self):self.context.pop();self.temp.cleanup()
    def execute(self,query,*params):
        with sqlite3.connect(self.path) as db:db.execute(query,params)
    def token(self):return self.accounts.oidc_login({'team_id':'member','portal_pk':10})[1]
    def test_application_scope_password_epoch_and_revocation(self):
        token=self.token();self.assertEqual(self.accounts.principal(token)['id'],'member')
        self.execute("UPDATE identity_session_scopes SET app_id='amax'");self.assertIsNone(self.accounts.principal(token))
        self.execute("UPDATE identity_session_scopes SET app_id='mission'")
        self.execute("UPDATE identity_users SET epoch='second'");self.assertIsNone(self.accounts.principal(token))
        token=self.token();self.execute('UPDATE identity_access SET allowed=0');self.assertIsNone(self.accounts.principal(token))
    def test_disabled_expired_and_missing_directory_are_rejected(self):
        token=self.token();self.execute('UPDATE accounts SET enabled=0');self.assertIsNone(self.accounts.principal(token))
        self.execute('UPDATE accounts SET enabled=1');self.execute('UPDATE identity_access SET expires=1');self.assertIsNone(self.accounts.principal(token))
        for value in ['0','NaN',str((time.time()+100)*1000)]:
            self.execute("UPDATE account_metadata SET value=? WHERE key='updated_at'",value)
            with self.assertRaises(Exception) as result:self.accounts.principal(token)
            self.assertEqual(result.exception.code,503)
    def test_unverified_provider_identity_cannot_create_a_session(self):
        with self.assertRaises(Exception) as result:self.accounts.oidc_login({'team_id':'member','portal_pk':11})
        self.assertEqual(result.exception.code,403)

    def test_cli_session_is_independent_and_obeys_identity_revocation(self):
        browser = self.token()
        _, cli = self.accounts.cli_login('member')
        self.assertNotEqual(browser, cli)
        self.assertEqual(self.accounts.principal(cli)['id'], 'member')
        self.accounts.logout(cli)
        self.assertIsNone(self.accounts.principal(cli))
        self.assertEqual(self.accounts.principal(browser)['id'], 'member')
        _, cli = self.accounts.cli_login('member')
        self.execute("UPDATE identity_users SET epoch='password-changed'")
        self.assertIsNone(self.accounts.principal(cli))
        self.execute('UPDATE identity_access SET allowed=0')
        with self.assertRaises(Exception) as result:
            self.accounts.cli_login('member')
        self.assertEqual(result.exception.code, 403)


class LoginReturnTest(unittest.TestCase):
    """本地目录、模拟统一登录。仍走实际的应用授权、会话与业务页。"""
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.path = root / 'identity.sqlite'
        directory(self.path)
        config = root / 'identity.json'
        config.write_text(json.dumps(dict(origin='http://localhost', issuer='https://auth.example.test',
                                          clientId='fixture', clientSecret='fixture',
                                          portalOrigin='https://portal.example.test/')))
        self.app = create_app(dict(TESTING=True, DATA_DIR=str(root / 'business'), SECRET_KEY='fixture',
                                   TEAM_ACCOUNTS_DATABASE=str(self.path), TEAM_IDENTITY_CONFIG=str(config)))
        self.client = self.app.test_client()
        self.provider = self.app.extensions['authlib.integrations.flask_client'].central

    def login(self):
        with patch.object(self.provider, 'authorize_redirect', return_value='provider') as start:
            self.client.get('/auth/login?resume=1')
            start.assert_called_once_with('http://localhost/auth/callback')
        with patch.object(self.provider, 'authorize_access_token',
                          return_value={'userinfo': {'team_id': 'member', 'portal_pk': 10}}):
            return self.client.get('/auth/callback')

    def test_protected_pages_keep_the_browser_at_the_original_url_until_login(self):
        for path in ('/tasks/42?view=talk', '/?status=open&cal=month&who=7', '/mine?view=wrap'):
            with self.subTest(path=path):
                response = self.client.get(path)
                self.assertEqual(response.status_code, 200)
                self.assertIn('login-return.js', response.text)
                self.assertIn('href="/auth/login"', response.text)
                self.assertNotIn('Alice', response.text)
                self.assertEqual(response.cache_control.no_store, True)
                self.assertIn('no-referrer', response.text)

    def test_return_after_grant_and_portal_link(self):
        response = self.login()
        self.assertEqual(response.location, '/auth/return')
        self.assertIn('login-return.js', self.client.get(response.location).text)
        page = self.client.get('/mine')
        self.assertEqual(page.status_code, 200)
        self.assertNotIn('login-return.js', page.text)
        self.assertIn('href="https://portal.example.test/"', page.text)
        self.assertIn('回主站', page.text)
        self.assertIn('href="/"', page.text)
        # The transition page carries no read permission for the original task.
        self.assertEqual(self.client.get('/tasks/42').status_code, 404)

    def test_no_return_for_direct_login_post_api_or_demo(self):
        with patch.object(self.provider, 'authorize_redirect', return_value='provider'):
            self.client.get('/auth/login?next=https://other.example.test')
        with patch.object(self.provider, 'authorize_access_token',
                          return_value={'userinfo': {'team_id': 'member', 'portal_pk': 10}}):
            self.assertEqual(self.client.get('/auth/callback').location, '/')
        visitor = self.app.test_client()
        visitor.get('/mine')
        with visitor.session_transaction() as state:
            csrf = state['csrf']
        self.assertEqual(visitor.post('/tasks/new', data={'csrf': csrf}).location, '/auth/login')
        self.assertEqual(visitor.get('/api/v1/me').status_code, 401)
        self.assertTrue(visitor.get('/api/v1/me').is_json)
        with tempfile.TemporaryDirectory() as tmp:
            demo = create_app(dict(TESTING=True, DATA_DIR=tmp, SECRET_KEY='fixture')).test_client()
            self.assertEqual(demo.get('/mine').location, '/auth/login')
            self.assertNotIn('回主站', demo.get('/auth/login').text)


if __name__=='__main__':unittest.main()
