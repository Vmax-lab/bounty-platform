import hashlib
import json
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path
from importlib.resources import files
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit

from flask import Flask
from requests import Timeout
from app import create_app
from bounty.central_auth import CentralAccounts


def directory(path):
    with sqlite3.connect(path) as db:
        db.executescript(files('team_accounts').joinpath('schema.sql').read_text())
        db.executescript('''CREATE TABLE identity_users(id TEXT PRIMARY KEY,provider_pk INTEGER,epoch TEXT);
        CREATE TABLE identity_access(user_id TEXT,app_id TEXT,allowed INTEGER,expires REAL);
        CREATE TABLE identity_session_scopes(token_hash TEXT PRIMARY KEY,app_id TEXT,epoch TEXT);
        CREATE TABLE web_logins(app_id TEXT NOT NULL CHECK(app_id IN ('www','amax','mission')),
         session_key TEXT NOT NULL,sid_hash TEXT NOT NULL,expires_at INTEGER,
         PRIMARY KEY(app_id,session_key),CHECK((app_id='www')=(expires_at IS NOT NULL)));
        CREATE TABLE ended_web_logins(sid_hash TEXT PRIMARY KEY NOT NULL,last_seen_at INTEGER NOT NULL);''')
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
    def token(self, sid='fixture-sid'):
        return self.accounts.oidc_login({'team_id':'member','portal_pk':10,'sid':sid,'auth_time':int(time.time())})[1]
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
        with self.assertRaises(Exception) as result:self.accounts.oidc_login({'team_id':'member','portal_pk':11,'sid':'fixture-sid','auth_time':int(time.time())})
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
        self.site()

    def site(self, **options):
        root = self.path.parent
        config = root / 'identity.json'
        config.write_text(json.dumps(dict(origin='http://localhost', issuer='https://auth.example.test',
                                          clientId='fixture', clientSecret='fixture',
                                          identityUrl='https://auth.example.test',
                                          portalOrigin='https://portal.example.test/', **options)))
        self.app = create_app(dict(TESTING=True, DATA_DIR=str(root / 'business'), SECRET_KEY='fixture',
                                   TEAM_ACCOUNTS_DATABASE=str(self.path), TEAM_IDENTITY_CONFIG=str(config)))
        self.client = self.app.test_client()
        self.client.environ_base['HTTP_ACCEPT'] = 'text/html,application/xhtml+xml,*/*;q=0.8'  # As a browser sends it.
        self.provider = self.app.extensions['authlib.integrations.flask_client'].central

    def login(self, sid='fixture-sid'):
        with patch.object(self.provider, 'authorize_redirect', return_value='provider') as start:
            self.client.get('/auth/login?resume=1')
            start.assert_called_once_with('http://localhost/auth/callback')
        with patch.object(self.provider, 'authorize_access_token',
                          return_value={'id_token': 'synthetic', 'userinfo': {'team_id': 'member', 'portal_pk': 10, 'sid': sid, 'auth_time': int(time.time())}}):
            return self.client.get('/auth/callback')

    def test_visitors_that_are_not_browsers_are_redirected_to_sign_in(self):
        # deploy/release.py asks for these pages the same way before it opens a new version.
        client = self.app.test_client()
        for path in ('/', '/tasks/1', '/honors'):
            with self.subTest(path=path):
                response = client.get(path)
                self.assertEqual((response.status_code, response.location), (302, '/auth/login'))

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
        # The shared script only remembers an explicit portal click on a business page.
        self.assertIn('data-return="remember"', page.text)
        self.assertNotIn('class="empty login-return"', page.text)
        self.assertNotIn('data-return="login"', page.text)
        self.assertIn('href="https://portal.example.test/?from=mission"', page.text)
        self.assertIn('J4RV1S 主站', page.text)
        self.assertIn('href="/"', page.text)
        # The transition page carries no read permission for the original task.
        self.assertEqual(self.client.get('/tasks/42').status_code, 404)

    def test_doors_only_for_someone_from_the_portal_home(self):
        # They stay shut over the sign-in pages in between; only the browser knows after the callback.
        page = self.client.get('/?from=home')
        self.assertIn('<div class="doors" aria-hidden="true">', page.text)
        self.assertNotIn('class="doors"', self.client.get('/').text)
        self.assertNotIn('doors-end', self.client.get('/').text)
        response = self.login()
        self.assertIn('<div class="doors" aria-hidden="true" hidden>', self.client.get(response.location).text)
        page = self.client.get('/?from=home').text
        self.assertLess(page.index('class="doors"'), page.index('style.css'), 'the doors show before any stylesheet has arrived')
        self.assertEqual(page.count('style.css'), 1)
        self.assertIn('<link rel="expect" href="#doors-end" blocking="render">', page, 'nothing is painted before the whole door is here')
        self.assertLess(page.index('class="doors"'), page.index('<i id="doors-end" hidden>'))
        for path in ('/', '/mine?from=home', '/?from=elsewhere'):
            self.assertNotIn('class="doors"', self.client.get(path).text, path)

    def test_no_return_for_direct_login_post_api_or_demo(self):
        with patch.object(self.provider, 'authorize_redirect', return_value='provider'):
            self.client.get('/auth/login?next=https://other.example.test')
        with patch.object(self.provider, 'authorize_access_token',
                          return_value={'id_token': 'synthetic', 'userinfo': {'team_id': 'member', 'portal_pk': 10, 'sid': 'direct-sid', 'auth_time': int(time.time())}}):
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

    def test_another_tab_cannot_cancel_return_or_reuse_a_finished_login(self):
        def start(path):
            response = self.client.get(path)
            return parse_qs(urlsplit(response.location).query)['state'][0]

        def finish(state):
            return self.client.get('/auth/callback', query_string={'state': state, 'code': 'fixture'})

        # Share a browser cookie but let Authlib issue and validate two different states.
        metadata = {'authorization_endpoint': 'https://auth.example.test/authorize'}
        grant = {'id_token': 'synthetic', 'userinfo': {'team_id': 'member', 'portal_pk': 10, 'sid': 'tab-sid', 'auth_time': int(time.time())}}
        with patch.object(self.provider, 'load_server_metadata', return_value=metadata), \
                patch.object(self.provider, 'parse_id_token', return_value=grant['userinfo']), \
                patch.object(self.provider, 'fetch_access_token', return_value=grant) as exchange:
            for second_path in ('/auth/login', '/auth/login?resume=1'):
                with self.subTest(second_path=second_path):
                    exchange.reset_mock()
                    first = start('/auth/login?resume=1')
                    second = start(second_path)
                    self.assertEqual(finish(first).location, '/auth/return')
                    expired = finish(second)
                    self.assertEqual(expired.status_code, 401)
                    self.assertEqual(exchange.call_count, 1)
                    self.assertIn('href="/auth/login?resume=1"', expired.text)
                    self.assertNotIn('login-return.js', expired.text)
                    self.assertEqual(finish(start('/auth/login?resume=1')).location, '/auth/return')
                    self.assertEqual(exchange.call_count, 2)

    def test_site_switcher_and_account_menu_keep_local_actions_and_do_not_guess_addresses(self):
        self.login()
        page = self.client.get('/mine').text
        self.assertIn('我的任务 · Mission</title>', page)
        # 左上角只有标志；三个站都在右上角头像里。
        left = page.split('class="top-in"', 1)[1].split('<nav class="nav"', 1)[0]
        self.assertIn('class="logo" href="/"', left)
        self.assertNotIn('portal.example.test', left)
        self.assertIn('aria-label="站点与账号，Alice，', page)
        menu = page.split('class="places"', 1)[1].split('</nav>', 1)[0]
        names = ['J4RV1S 主站', 'STARGATE', 'Mission']
        positions = [menu.index(name) for name in names]
        self.assertEqual(positions, sorted(positions))
        self.assertIn('aria-current="page" data-close', menu)
        self.assertIn('href="https://portal.example.test/?from=mission" referrerpolicy="no-referrer"', menu)
        self.assertEqual(menu.count('data-portal-return'), 1)
        self.assertIn('href="https://portal.example.test/account?from=mission#amax"', menu)
        account = page.split('class="me-menu"', 1)[1].split('</details>', 1)[0]
        self.assertIn('href="/honors"', account)
        self.assertEqual(account.count('data-portal-return'), 3)
        self.assertIn('href="https://portal.example.test/account?from=mission"', account)
        self.assertIn('href="https://portal.example.test/account?from=mission#network"', account)
        self.assertNotIn('/manage', account)
        for text in ('Alice', 'Mission', '账号与安全', '我的设备', '标签管理', '命令行与 AI',
                     'data-sound-toggle', 'data-motion-toggle', '只退出 Mission，其他网站已有的登录不受影响。'):
            self.assertIn(text, account)
        self.assertEqual(account.count('action="/logout"'), 1)

    def test_menu_uses_the_signed_in_login_name_only_if_the_display_name_is_missing(self):
        with sqlite3.connect(self.path) as db:
            db.execute("UPDATE accounts SET name=''")
        self.login()
        self.assertIn('aria-label="站点与账号，alice，', self.client.get('/mine').text)
        with sqlite3.connect(self.path) as db:
            db.execute("UPDATE accounts SET username=''")
        self.assertIn('aria-label="站点与账号，已登录成员，', self.client.get('/mine').text)

    def test_configured_compute_link_and_public_header(self):
        self.site(stargateOrigin='https://compute.example.test/')
        for path in ('/cli', '/auth/return', '/mine'):
            with self.subTest(path=path):
                page = self.client.get(path).text
                self.assertIn('回主站', page)
                self.assertIn('class="top-login"', page)
                for private in ('Alice', 'class="places"', 'me-menu', 'compute.example.test', '我的设备'):
                    self.assertNotIn(private, page)
        self.login()
        page = self.client.get('/mine').text
        self.assertIn('href="https://compute.example.test/"', page)
        self.assertNotIn('#amax', page)
        self.assertEqual(page.count('data-portal-return'), 2)
        self.assertNotIn('compute.example.test/?', page)

    def test_portal_resume_is_public_but_only_the_destination_grants_access(self):
        for logged_in in (False, True):
            if logged_in:
                self.login()
            with self.subTest(logged_in=logged_in):
                response = self.client.get('/resume?next=https://other.example.test&task=42')
                self.assertEqual(response.status_code, 200)
                self.assertTrue(response.cache_control.no_store)
                self.assertIn('data-return="resume"', response.text)
                self.assertIn('id="home" href="/"', response.text)
                for text in ('other.example.test', 'task=42', 'Alice', 'me-menu', '/auth/login'):
                    self.assertNotIn(text, response.text)
        self.assertEqual(self.client.get('/tasks/42').status_code, 404)
        with self.client.session_transaction() as state:
            csrf = state['csrf']
        self.assertEqual(self.client.post('/resume', data={'csrf': csrf}).status_code, 405)

    def test_portal_resume_after_revocation_does_not_skip_login(self):
        self.login()
        with sqlite3.connect(self.path) as db:
            db.execute('UPDATE identity_access SET allowed=0')
        self.assertIn('data-return="resume"', self.client.get('/resume').text)
        self.assertIn('data-return="login"', self.client.get('/mine').text)
        self.assertEqual(self.login().status_code, 403)
        self.assertEqual(self.client.get('/auth/return').status_code, 401)

    def logout(self):
        with self.client.session_transaction() as state:
            csrf = state['csrf']
        return self.client.post('/logout', data={'csrf': csrf})

    def test_logout_goes_directly_to_signed_out_without_restarting_login(self):
        self.login()
        accounts = self.app.extensions['team_accounts']
        browser = self.client.get_cookie('mission_session').value
        _, cli = accounts.cli_login('member')
        _, other = accounts.oidc_login({'team_id': 'member', 'portal_pk': 10, 'sid': 'other-browser-sid', 'auth_time': int(time.time())})
        response = self.logout()
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.location, '/signed-out')
        self.assertIsNone(self.client.get_cookie('mission_session'))
        self.assertIsNone(accounts.principal(browser))
        self.assertTrue(accounts.principal(cli))
        self.assertTrue(accounts.principal(other))
        for _ in range(2):
            page = self.client.get(response.location)
            self.assertEqual(page.status_code, 200)
            self.assertTrue(page.cache_control.no_store)
            for label in ('已退出 Mission', '其他网站已有的登录不受影响。', '重新登录', '回主站',
                          'href="/auth/login"', 'href="https://portal.example.test/"'):
                self.assertIn(label, page.text)
            for private in ('login-return.js', 'Alice', 'class="places"', 'alerts.js'):
                self.assertNotIn(private, page.text)
        self.assertEqual(self.client.get('/api/v1/me').status_code, 401)
        self.assertIn('login-return.js', self.client.get('/?cal=week').text)
        self.assertIn('login-return.js', self.client.get('/').text)
        self.login()
        self.assertEqual(self.client.get('/signed-out').location, '/')
        self.assertIn('class="me-menu"', self.client.get('/').text)

    def test_failed_logout_cannot_report_success(self):
        self.login()
        self.assertEqual(self.client.post('/logout', data={'csrf': 'wrong'}).status_code, 400)
        with patch.object(self.app.extensions['team_accounts'], 'web_logout', side_effect=sqlite3.OperationalError):
            failure = self.logout()
        self.assertEqual(failure.status_code, 503)
        self.assertIn('暂时无法退出，请稍后再试', failure.text)
        self.assertNotIn('已退出 Mission', failure.text)
        self.assertNotIn('data-retry-read', failure.text)
        self.assertIn('class="me-menu"', self.client.get('/').text)
        self.assertEqual(self.client.get('/signed-out').location, '/')
        self.assertEqual(self.client.get('/logout').status_code, 405)
        self.assertIn('login-return.js', self.app.test_client().get('/', headers={'Accept': 'text/html'}).text)

    def test_more_web_views_resume_but_files_and_machine_endpoints_do_not(self):
        for path in ('/tasks/archive?q=word', '/tasks/trash', '/tasks/7/edit', '/talk/4', '/talk/new?task=7',
                     '/notes/team', '/notes/u/3', '/notes/at', '/library/5?rev=2', '/library/asks/3',
                     '/shame', '/team/work/2?period=week', '/project?name=book', '/tags', '/honors', '/recap'):
            with self.subTest(path=path):
                self.assertIn('login-return.js', self.client.get(path).text)
        for path in ('/tasks/calendar', '/tasks/calendar/flow', '/tasks/calendar/people', '/shame', '/files/2/state'):
            with self.subTest(path=path):
                reply = self.client.get(path, headers={'Accept': 'application/json'})
                self.assertEqual(reply.status_code, 401)
                self.assertTrue(reply.is_json)
        for path in ('/files/2', '/library/asks/3/state'):
            self.assertEqual(self.client.get(path).location, '/auth/login')
        self.assertEqual(self.client.head('/mine').status_code, 302)

    def test_cli_returns_to_approval_and_never_issues_on_get_or_replays_an_expired_post(self):
        help_page = self.client.get('/cli')
        self.assertIn('href="/cli?login=1#login"', help_page.text)
        self.assertNotIn('login-return.js', help_page.text)
        with self.client.session_transaction() as state:
            csrf = state['csrf']
        sign_in = self.client.post('/cli', data={'csrf': csrf})
        self.assertEqual(sign_in.location, '/cli?login=1#login')
        self.assertIn('login-return.js', self.client.get(sign_in.location).text)
        with patch.dict(self.app.extensions['mission_cli_auth'], issue=Mock(return_value='synthetic')) as auth:
            self.assertEqual(self.login().location, '/auth/return')
            self.client.get('/auth/return')
            page = self.client.get('/cli')
            self.assertIn('生成一份命令行访问凭据', page.text)
            self.assertNotIn('textarea readonly', page.text)
            self.assertEqual(self.client.post('/cli', data={'csrf': csrf}).status_code, 400)
            auth['issue'].assert_not_called()
            with self.client.session_transaction() as state:
                token = state['csrf']
            self.assertIn('synthetic', self.client.post('/cli', data={'csrf': token}).text)
            auth['issue'].assert_called_once_with()

    def test_invalid_login_and_denied_grant_have_different_next_steps(self):
        missing = self.client.get('/auth/return')
        self.assertEqual(missing.status_code, 401)
        self.assertIn('重新登录', missing.text)
        self.assertNotIn('login-return.js', missing.text)
        invalid = self.client.get('/auth/callback?error=access_denied&error_description=internal-marker')
        self.assertEqual(invalid.status_code, 401)
        self.assertIn('重新登录', invalid.text)
        self.assertNotIn('internal-marker', invalid.text)
        with sqlite3.connect(self.path) as db:
            db.execute('UPDATE identity_access SET allowed=0')
        denied = self.login()
        self.assertEqual(denied.status_code, 403)
        self.assertIn('此账号暂不能使用 Mission', denied.text)
        self.assertIn('https://portal.example.test/account#mission', denied.text)
        self.assertNotIn('重新登录', denied.text)
        self.assertIsNone(self.client.get_cookie('mission_session'))

    def test_directory_offline_or_session_lost_during_calendar_navigation(self):
        self.login()
        calendar = self.client.get('/?cal=day&date=2026-12-20&who=1')
        self.assertIn('data-login=""', calendar.text)
        with patch.object(self.app.extensions['team_accounts'], 'path', str(self.path.with_name('offline.sqlite'))):
            self.assertEqual(self.client.get('/mine').status_code, 503)
            self.assertEqual(self.login().status_code, 503)
        self.client.delete_cookie('mission_session')
        response = self.client.get('/tasks/calendar?view=day&date=2026-12-21')
        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.json['error']['code'], 'unauthorized')
        self.assertIn('login-return.js', self.client.get('/?cal=day&date=2026-12-21&who=1').text)

    def test_unavailable_directory_and_provider_suggest_safe_retries(self):
        with patch.object(self.provider, 'authorize_access_token', side_effect=Timeout('internal-marker')):
            failure = self.client.get('/auth/callback?code=old-code')
        self.assertEqual(failure.status_code, 503)
        self.assertNotIn('internal-marker', failure.text)
        self.assertNotIn('old-code', failure.text)
        self.assertNotIn('data-retry-read', failure.text)
        self.assertIn('href="/auth/login"', failure.text)
        self.login()
        with sqlite3.connect(self.path) as db:
            db.execute("UPDATE account_metadata SET value='0' WHERE key='updated_at'")
        error = self.client.get('/library/4?rev=3')
        self.assertEqual(error.status_code, 503)
        self.assertIn('暂时无法确认账号状态', error.text)
        self.assertIn('重试', error.text)
        self.assertIn('data-retry-read', error.text)
        self.assertNotIn('login-return.js', error.text)
        api = self.client.get('/api/v1/me')
        self.assertEqual(api.status_code, 503)
        self.assertEqual(api.json['error']['code'], 'http_error')
        self.assertEqual(self.client.get('/healthz').status_code, 503)
        with self.client.session_transaction() as state:
            csrf = state['csrf']
        failed = self.client.post('/cli', data={'csrf': csrf})
        self.assertEqual(failed.status_code, 503)
        self.assertIn('href="/cli#login"', failed.text)
        self.assertNotIn('data-retry-read', failed.text)
        self.assertNotIn('textarea readonly', failed.text)


if __name__=='__main__':unittest.main()
