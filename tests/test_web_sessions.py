"""Single-browser web login association and joint sign-out tests for Mission."""
import hashlib
import json
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
from datetime import datetime, timedelta, timezone
from importlib.resources import files
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from app import create_app
from bounty.central_auth import CentralAccounts

WEB_SCHEMA = '''
CREATE TABLE IF NOT EXISTS web_logins (
 app_id TEXT NOT NULL CHECK(app_id IN ('www','amax','mission')),
 session_key TEXT NOT NULL, sid_hash TEXT NOT NULL,
 expires_at INTEGER, PRIMARY KEY(app_id,session_key),
 CHECK((app_id='www')=(expires_at IS NOT NULL)));
CREATE INDEX IF NOT EXISTS web_logins_sid ON web_logins(sid_hash);
CREATE TABLE IF NOT EXISTS ended_web_logins (
 sid_hash TEXT PRIMARY KEY NOT NULL, last_seen_at INTEGER NOT NULL);
CREATE INDEX IF NOT EXISTS ended_web_logins_age ON ended_web_logins(last_seen_at);
'''


def digest(value):
    return hashlib.sha256(value.encode('utf-8')).hexdigest()


def make_shared_db(path, *, with_web_tables=True):
    with sqlite3.connect(path) as db:
        db.executescript(files('team_accounts').joinpath('schema.sql').read_text())
        db.executescript('''
            CREATE TABLE identity_users(id TEXT PRIMARY KEY,provider_pk INTEGER,epoch TEXT);
            CREATE TABLE identity_access(user_id TEXT,app_id TEXT,allowed INTEGER,expires REAL);
            CREATE TABLE identity_session_scopes(token_hash TEXT PRIMARY KEY,app_id TEXT,epoch TEXT);
        ''')
        if with_web_tables:
            db.executescript(WEB_SCHEMA)
        db.execute("INSERT INTO account_metadata VALUES('authority','authentik')")
        db.execute("INSERT INTO account_metadata VALUES('initialized','fixture')")
        db.execute("INSERT INTO account_metadata VALUES('updated_at',?)", (str(time.time() * 1000),))
        db.execute("INSERT INTO accounts VALUES('member','alice','Alice','member',1,X'',X'',0)")
        db.execute("INSERT INTO accounts VALUES('other','bob','Bob','member',1,X'',X'',0)")
        db.execute("INSERT INTO identity_users VALUES('member',10,'first')")
        db.execute("INSERT INTO identity_users VALUES('other',20,'first')")
        for uid in ('member', 'other'):
            for app_id in ('amax', 'mission'):
                db.execute("INSERT INTO identity_access VALUES(?,?,1,NULL)", (uid, app_id))


_DEFAULT = object()


class MissionWebSessionsTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.path = self.root / 'identity.sqlite'
        make_shared_db(self.path, with_web_tables=True)
        self.build_site()

    def build_site(self, **options):
        config = self.root / 'identity.json'
        config.write_text(json.dumps(dict(
            origin='http://localhost',
            issuer='https://auth.example.test/application/o/mission/',
            clientId='mission-client',
            clientSecret='fixture-secret',
            portalOrigin='https://portal.example.test/',
            **options,
        )))
        self.app = create_app(dict(
            TESTING=True,
            DATA_DIR=str(self.root / 'business'),
            SECRET_KEY='fixture-secret-key',
            TEAM_ACCOUNTS_DATABASE=str(self.path),
            TEAM_IDENTITY_CONFIG=str(config),
        ))
        self.client = self.app.test_client()
        self.provider = self.app.extensions['authlib.integrations.flask_client'].central
        self.accounts = self.app.extensions['team_accounts']

    def rows(self, sql, params=()):
        with sqlite3.connect(self.path) as db:
            return db.execute(sql, params).fetchall()

    def callback(self, *, client=None, sid='sid-browser-a', auth_time=_DEFAULT, team_id='member',
                 portal_pk=10, id_token='synthetic-id-token', resume=False):
        client = client or self.client
        if auth_time is _DEFAULT:
            auth_time = int(time.time())
        if resume:
            with patch.object(self.provider, 'authorize_redirect', return_value='provider'):
                client.get('/auth/login?resume=1')
        userinfo = {'team_id': team_id, 'portal_pk': portal_pk}
        if sid is not None:
            userinfo['sid'] = sid
        if auth_time is not None:
            userinfo['auth_time'] = auth_time
        token = {'userinfo': userinfo}
        if id_token is not None:
            token['id_token'] = id_token
        with patch.object(self.provider, 'authorize_access_token', return_value=token), \
                patch.object(self.provider, 'authorize_redirect', return_value='retry-redirect') as retry_mock:
            resp = client.get('/auth/callback')
            return resp, retry_mock

    def post_logout(self, client=None, **extra):
        client = client or self.client
        with client.session_transaction() as state:
            csrf = state.get('csrf', '')
        return client.post('/logout', data={'csrf': csrf, **extra})

    def seed_peer_sessions(self, sid='sid-browser-a', *, uid='member'):
        now = int(time.time() * 1000)
        sh = digest(sid)
        amax_tok = digest('amax-tok-' + sid)
        amax_key = digest(amax_tok)
        www_key = digest('www-' + sid)
        with sqlite3.connect(self.path) as db:
            db.execute("INSERT INTO login_sessions_v2 VALUES(?,?,?,?,?,?,?)",
                       (amax_key, uid, 'alice' if uid == 'member' else 'bob', 'member', now, now, now + 86400_000))
            db.execute("INSERT INTO identity_session_scopes VALUES(?,?,?)", (amax_key, 'amax', 'first'))
            db.execute("INSERT INTO web_logins VALUES('amax',?,?,NULL)", (amax_key, sh))
            db.execute("INSERT INTO web_logins VALUES('www',?,?,?)", (www_key, sh, now + 86400_000))
        return amax_key, www_key

    def test_web_login_links_sid_and_cli_login_never_links(self):
        resp, _ = self.callback(sid='sid-web-only')
        self.assertEqual(resp.status_code, 302)
        cookie_tok = self.client.get_cookie('mission_session').value
        cookie_key = digest(cookie_tok)
        self.assertEqual(
            self.rows("SELECT app_id, session_key, sid_hash, expires_at FROM web_logins"),
            [('mission', cookie_key, digest('sid-web-only'), None)],
        )
        # CLI login shares _mission_session internally, but must NEVER enter web_logins.
        with self.app.test_request_context():
            _, cli_tok = self.accounts.cli_login('member')
        self.assertEqual(self.rows("SELECT count(*) FROM web_logins")[0][0], 1)
        self.assertEqual(self.rows("SELECT count(*) FROM web_logins WHERE session_key=?", (digest(cli_tok),))[0][0], 0)

    def test_missing_claims_or_missing_tables_refuse_without_unlinked_fallback(self):
        for bad in (
            dict(id_token=None),
            dict(sid=None),
            dict(sid=''),
            dict(sid='   '),
            dict(sid='bad\nsid'),
            dict(auth_time=None),
            dict(auth_time=True),
            dict(auth_time=0),
            dict(auth_time=-5),
            dict(auth_time='12345'),
            dict(auth_time=12345.5),
        ):
            with self.subTest(bad=bad):
                c = self.app.test_client()
                resp, _ = self.callback(client=c, **bad)
                self.assertEqual(resp.status_code, 403)
                self.assertIsNone(c.get_cookie('mission_session'))
        self.assertEqual(self.rows("SELECT count(*) FROM login_sessions_v2")[0][0], 0)
        self.assertEqual(self.rows("SELECT count(*) FROM web_logins")[0][0], 0)

        # Drop web_logins / ended_web_logins: must return 503, never create tables, never issue session.
        for drop in ('web_logins', 'ended_web_logins'):
            with self.subTest(missing_table=drop):
                missing_db = self.root / f'missing-{drop}.sqlite'
                make_shared_db(missing_db, with_web_tables=True)
                with sqlite3.connect(missing_db) as db:
                    db.execute(f'DROP TABLE {drop}')
                self.path = missing_db
                self.build_site(one_sign_out=True)
                resp, _ = self.callback()
                self.assertEqual(resp.status_code, 503)
                self.assertIn('暂时无法确认账号状态', resp.text)
                self.assertIsNone(self.client.get_cookie('mission_session'))
                self.assertEqual(self.rows("SELECT count(*) FROM login_sessions_v2")[0][0], 0)
                self.assertEqual(self.rows("SELECT count(*) FROM identity_session_scopes")[0][0], 0)
                self.assertEqual(self.rows("SELECT name FROM sqlite_master WHERE name=?", (drop,)), [])

    def test_switch_accepts_only_bool_true_and_controls_menu_and_logout_behavior(self):
        for flag in (None, False, 'true', 1, 'yes'):
            with self.subTest(one_sign_out=flag):
                opts = {} if flag is None else {'one_sign_out': flag}
                self.build_site(**opts)
                c = self.app.test_client()
                amax_key, www_key = self.seed_peer_sessions(sid=f'sid-off-{flag}')
                resp, _ = self.callback(client=c, sid=f'sid-off-{flag}')
                self.assertEqual(resp.status_code, 302)
                page = c.get('/mine').text
                self.assertIn('只退出 STARMAP，其他网站已有的登录不受影响。', page)
                self.assertNotIn('STARBASE、STARGATE 和 STARMAP 会一起退出。', page)
                out = self.post_logout(c)
                self.assertEqual(out.status_code, 302)
                self.assertEqual(out.location, '/signed-out')
                self.assertIsNone(c.get_cookie('mission_session'))
                # Peers and ended_web_logins stay untouched when switch is off.
                self.assertEqual(self.rows("SELECT count(*) FROM ended_web_logins")[0][0], 0)
                self.assertEqual(self.rows("SELECT count(*) FROM login_sessions_v2 WHERE token_hash=?", (amax_key,))[0][0], 1)
                self.assertEqual(self.rows("SELECT count(*) FROM web_logins WHERE app_id='www' AND session_key=?", (www_key,))[0][0], 1)
                with sqlite3.connect(self.path) as db:
                    db.execute("DELETE FROM login_sessions_v2")
                    db.execute("DELETE FROM identity_session_scopes")
                    db.execute("DELETE FROM web_logins")

        # Now enable boolean True: linked web session shows joint wording and revokes all three sites.
        self.build_site(one_sign_out=True)
        amax_a, www_a = self.seed_peer_sessions(sid='sid-browser-a')
        amax_b, www_b = self.seed_peer_sessions(sid='sid-browser-b')
        browser_a, browser_b = self.app.test_client(), self.app.test_client()
        self.callback(client=browser_a, sid='sid-browser-a')
        self.callback(client=browser_b, sid='sid-browser-b')
        with self.app.test_request_context():
            _, cli_tok = self.accounts.cli_login('member')
        tok_a = browser_a.get_cookie('mission_session').value
        tok_b = browser_b.get_cookie('mission_session').value

        page = browser_a.get('/mine').text
        self.assertIn('退出登录', page)
        self.assertIn('STARBASE、STARGATE 和 STARMAP 会一起退出。其他设备、命令行和正在跑的任务不受影响。', page)
        self.assertNotIn('sid-browser-a', page)
        self.assertNotIn(digest('sid-browser-a'), page)

        # Client-supplied sid/redirect fields are ignored.
        out = self.post_logout(browser_a, sid='sid-browser-b', post_logout_redirect_uri='https://evil.example/')
        self.assertEqual(out.status_code, 302)
        target = urlsplit(out.location)
        self.assertEqual((target.scheme, target.netloc, target.path),
                         ('https', 'auth.example.test', '/application/o/mission/end-session/'))
        self.assertEqual(parse_qs(target.query), {'client_id': ['mission-client']})
        self.assertNotIn('id_token_hint', out.location)
        self.assertNotIn('post_logout_redirect_uri', out.location)
        self.assertNotIn('sid-browser-a', out.location)
        self.assertNotIn(digest('sid-browser-a'), out.location)
        self.assertIsNone(browser_a.get_cookie('mission_session'))

        # Browser A revoked across W/A/M; Browser B and CLI completely unaffected.
        self.assertIsNone(self.accounts.principal(tok_a))
        self.assertEqual(self.rows("SELECT count(*) FROM login_sessions_v2 WHERE token_hash=?", (amax_a,))[0][0], 0)
        self.assertEqual(self.rows("SELECT count(*) FROM identity_session_scopes WHERE token_hash=?", (amax_a,))[0][0], 0)
        self.assertEqual(self.rows("SELECT count(*) FROM web_logins WHERE sid_hash=?", (digest('sid-browser-a'),))[0][0], 0)
        self.assertEqual(self.rows("SELECT count(*) FROM ended_web_logins WHERE sid_hash=?", (digest('sid-browser-a'),))[0][0], 1)

        self.assertIsNotNone(self.accounts.principal(tok_b))
        self.assertIsNotNone(self.accounts.principal(cli_tok))
        self.assertEqual(self.rows("SELECT count(*) FROM login_sessions_v2 WHERE token_hash=?", (amax_b,))[0][0], 1)
        self.assertEqual(self.rows("SELECT count(*) FROM web_logins WHERE app_id='www' AND session_key=?", (www_b,))[0][0], 1)

    def test_unlinked_old_session_stays_local_even_when_switch_enabled(self):
        self.build_site(one_sign_out=True)
        # Issue an unlinked legacy browser token directly via _mission_session (no web_logins row).
        with self.app.test_request_context():
            with self.accounts.connection(write=True) as db:
                user = db.execute("SELECT * FROM accounts WHERE id='member'").fetchone()
                identity = self.accounts.access(db, 'member')
                _, legacy_tok = self.accounts._mission_session(db, user, identity)
        c = self.app.test_client()
        c.set_cookie('mission_session', legacy_tok)
        page = c.get('/mine').text
        self.assertIn('只退出 STARMAP，其他网站已有的登录不受影响。', page)
        self.assertNotIn('STARBASE、STARGATE 和 STARMAP 会一起退出。', page)
        out = self.post_logout(c)
        self.assertEqual(out.status_code, 302)
        self.assertEqual(out.location, '/signed-out')
        self.assertIsNone(self.accounts.principal(legacy_tok))
        self.assertEqual(self.rows("SELECT count(*) FROM ended_web_logins")[0][0], 0)

    def test_ended_sid_and_aged_auth_time_retry_once_preserving_resume_and_commit_bump(self):
        self.build_site(one_sign_out=True)
        ended_sh = digest('sid-ended')
        old_stamp = int(time.time() * 1000) - 5000
        with sqlite3.connect(self.path) as db:
            db.execute("INSERT INTO ended_web_logins VALUES(?,?)", (ended_sh, old_stamp))

        # 1st hit: bumps and COMMITS last_seen_at, retries once with prompt=login, keeps resume=True.
        resp1, retry1 = self.callback(sid='sid-ended', resume=True)
        self.assertEqual(resp1.text, 'retry-redirect')
        retry1.assert_called_once_with('http://localhost/auth/callback', prompt='login')
        bumped1 = self.rows("SELECT last_seen_at FROM ended_web_logins WHERE sid_hash=?", (ended_sh,))[0][0]
        self.assertGreater(bumped1, old_stamp)
        self.assertIsNone(self.client.get_cookie('mission_session'))
        self.assertEqual(self.rows("SELECT count(*) FROM login_sessions_v2")[0][0], 0)

        # If the retried login comes back with a fresh sid, it completes and preserves /auth/return!
        ok_resp, _ = self.callback(sid='sid-fresh-after-retry', resume=False)
        self.assertEqual(ok_resp.status_code, 302)
        self.assertEqual(ok_resp.location, '/auth/return')
        self.assertIsNotNone(self.client.get_cookie('mission_session'))

        # 2nd failure on retry must stop with 401 failure page (no loop) and still bump last_seen_at.
        c2 = self.app.test_client()
        r1, retry_a = self.callback(client=c2, sid='sid-ended', resume=True)
        self.assertEqual(r1.text, 'retry-redirect')
        retry_a.assert_called_once_with('http://localhost/auth/callback', prompt='login')
        time.sleep(0.01)
        r2, retry_b = self.callback(client=c2, sid='sid-ended', resume=False)
        self.assertEqual(r2.status_code, 401)
        retry_b.assert_not_called()
        self.assertIn('href="/auth/login?resume=1"', r2.text)
        bumped2 = self.rows("SELECT last_seen_at FROM ended_web_logins WHERE sid_hash=?", (ended_sh,))[0][0]
        self.assertGreater(bumped2, bumped1)

        # Auth time boundaries: >=30d old or >60s future rejected; 29d and +50s allowed.
        now_s = int(time.time())
        for label, at, allowed in (
            ('29d', now_s - 29 * 86400, True),
            ('30d', now_s - 30 * 86400 - 1, False),
            ('+50s', now_s + 50, True),
            ('+70s', now_s + 70, False),
        ):
            with self.subTest(label=label):
                c = self.app.test_client()
                r, retry = self.callback(client=c, sid=f'sid-age-{label}', auth_time=at)
                if allowed:
                    self.assertEqual(r.status_code, 302)
                    retry.assert_not_called()
                else:
                    self.assertEqual(r.text, 'retry-redirect')
                    retry.assert_called_once_with('http://localhost/auth/callback', prompt='login')
                    self.assertIsNone(c.get_cookie('mission_session'))

    def test_duplicate_callback_reuses_same_key_without_extending_and_rejects_mismatch(self):
        self.build_site(one_sign_out=True)
        self.callback(sid='sid-dup')
        tok1 = self.client.get_cookie('mission_session').value
        key1 = digest(tok1)
        exp1 = self.rows("SELECT expires_at FROM login_sessions_v2 WHERE token_hash=?", (key1,))[0][0]
        # Shrink expires_at to confirm duplicate callback does not extend it.
        smaller = exp1 - 10_000
        with sqlite3.connect(self.path) as db:
            db.execute("UPDATE login_sessions_v2 SET expires_at=? WHERE token_hash=?", (smaller, key1))

        resp, retry = self.callback(sid='sid-dup')
        self.assertEqual(resp.status_code, 302)
        retry.assert_not_called()
        self.assertEqual(self.client.get_cookie('mission_session').value, tok1)
        self.assertEqual(self.rows("SELECT count(*) FROM login_sessions_v2")[0][0], 1)
        self.assertEqual(self.rows("SELECT count(*) FROM web_logins")[0][0], 1)
        self.assertEqual(self.rows("SELECT expires_at FROM login_sessions_v2 WHERE token_hash=?", (key1,))[0][0], smaller)

        # Same sid but mismatched member or epoch -> refuse reuse, trigger prompt=login retry.
        resp_mismatch, retry_m = self.callback(sid='sid-dup', team_id='other', portal_pk=20)
        self.assertEqual(resp_mismatch.text, 'retry-redirect')
        retry_m.assert_called_once_with('http://localhost/auth/callback', prompt='login')
        self.assertEqual(self.client.get_cookie('mission_session').value, tok1)

    def test_switching_to_different_sid_retires_old_sid_only_when_switch_enabled(self):
        # Switch OFF: retires only Mission row, leaves peers for old sid alive.
        self.build_site(one_sign_out=False)
        amax_old, www_old = self.seed_peer_sessions(sid='sid-old-off')
        self.callback(sid='sid-old-off')
        tok_old = self.client.get_cookie('mission_session').value
        self.callback(sid='sid-new-off', team_id='other', portal_pk=20)
        tok_new = self.client.get_cookie('mission_session').value
        self.assertNotEqual(tok_old, tok_new)
        self.assertIsNone(self.accounts.principal(tok_old))
        self.assertEqual(self.accounts.principal(tok_new)['id'], 'other')
        self.assertEqual(self.rows("SELECT count(*) FROM ended_web_logins")[0][0], 0)
        self.assertEqual(self.rows("SELECT count(*) FROM login_sessions_v2 WHERE token_hash=?", (amax_old,))[0][0], 1)
        self.assertEqual(self.rows("SELECT count(*) FROM web_logins WHERE app_id='www' AND session_key=?", (www_old,))[0][0], 1)

        # Switch ON: ends old sid across all sites in the same transaction.
        self.build_site(one_sign_out=True)
        c = self.app.test_client()
        amax_old2, www_old2 = self.seed_peer_sessions(sid='sid-old-on')
        self.callback(client=c, sid='sid-old-on')
        tok_old2 = c.get_cookie('mission_session').value
        self.callback(client=c, sid='sid-new-on', team_id='other', portal_pk=20)
        tok_new2 = c.get_cookie('mission_session').value
        self.assertIsNone(self.accounts.principal(tok_old2))
        self.assertEqual(self.accounts.principal(tok_new2)['id'], 'other')
        self.assertEqual(self.rows("SELECT count(*) FROM ended_web_logins WHERE sid_hash=?", (digest('sid-old-on'),))[0][0], 1)
        self.assertEqual(self.rows("SELECT count(*) FROM login_sessions_v2 WHERE token_hash=?", (amax_old2,))[0][0], 0)
        self.assertEqual(self.rows("SELECT count(*) FROM web_logins WHERE app_id='www' AND session_key=?", (www_old2,))[0][0], 0)

    def test_write_failure_rolls_back_completely_and_keeps_cookie(self):
        self.build_site(one_sign_out=True)
        amax_key, www_key = self.seed_peer_sessions(sid='sid-rollback')
        self.callback(sid='sid-rollback')
        tok = self.client.get_cookie('mission_session').value

        # Trigger aborts mid-end_login on the final DELETE FROM web_logins -> ALL 4 statements must roll back!
        with sqlite3.connect(self.path) as db:
            db.execute("""CREATE TRIGGER fail_web_delete BEFORE DELETE ON web_logins
                          BEGIN SELECT RAISE(ABORT, 'simulated disk failure'); END""")
        try:
            failure = self.post_logout()
        finally:
            with sqlite3.connect(self.path) as db:
                db.execute("DROP TRIGGER IF EXISTS fail_web_delete")
        self.assertEqual(failure.status_code, 503)
        self.assertIn('暂时无法退出，请稍后再试', failure.text)
        self.assertNotIn('已退出', failure.text)
        self.assertEqual(self.client.get_cookie('mission_session').value, tok)
        self.assertIsNotNone(self.accounts.principal(tok))
        self.assertEqual(self.rows("SELECT count(*) FROM ended_web_logins")[0][0], 0)
        self.assertEqual(self.rows("SELECT count(*) FROM login_sessions_v2 WHERE token_hash=?", (amax_key,))[0][0], 1)
        self.assertEqual(self.rows("SELECT count(*) FROM web_logins WHERE app_id='www' AND session_key=?", (www_key,))[0][0], 1)

        # Trigger aborts on INSERT INTO web_logins during login -> login_sessions_v2 & scope roll back cleanly!
        c2 = self.app.test_client()
        before_sessions = self.rows("SELECT count(*) FROM login_sessions_v2")[0][0]
        with sqlite3.connect(self.path) as db:
            db.execute("""CREATE TRIGGER fail_web_insert BEFORE INSERT ON web_logins
                          BEGIN SELECT RAISE(ABORT, 'simulated disk failure'); END""")
        try:
            fail_login, _ = self.callback(client=c2, sid='sid-insert-fail')
        finally:
            with sqlite3.connect(self.path) as db:
                db.execute("DROP TRIGGER IF EXISTS fail_web_insert")
        self.assertEqual(fail_login.status_code, 503)
        self.assertIsNone(c2.get_cookie('mission_session'))
        self.assertEqual(self.rows("SELECT count(*) FROM login_sessions_v2")[0][0], before_sessions)

    def test_concurrent_renewal_and_logout_never_leave_half_revoked_state(self):
        self.build_site(one_sign_out=True)
        for order in ('renew_first', 'logout_first'):
            with self.subTest(order=order):
                c = self.app.test_client()
                self.callback(client=c, sid=f'sid-race-{order}')
                tok = c.get_cookie('mission_session').value
                key = digest(tok)
                now = int(time.time() * 1000)
                # Force principal() into the sliding-renewal UPDATE branch.
                with sqlite3.connect(self.path) as db:
                    db.execute("UPDATE login_sessions_v2 SET touched_at=?, expires_at=? WHERE token_hash=?",
                               (now - 7200_000, now + 60_000, key))

                started = threading.Event()
                release = threading.Event()
                results = {}

                def run_second():
                    started.wait(timeout=5)
                    with self.app.test_request_context():
                        if order == 'renew_first':
                            results['logout'] = self.accounts.web_logout(tok, together=True)
                        else:
                            results['principal'] = self.accounts.principal(tok)

                # Hold a real BEGIN IMMEDIATE lock on connection 1, start connection 2 so it blocks on the lock,
                # then finish connection 1's operation and commit.
                t = threading.Thread(target=run_second)
                t.start()
                try:
                    with self.accounts.connection(write=True) as db:
                        if order == 'renew_first':
                            db.execute("UPDATE login_sessions_v2 SET touched_at=?, expires_at=? WHERE token_hash=?",
                                       (now, now + 86400_000, key))
                        else:
                            from bounty.central_auth import _end_web_login
                            _end_web_login(db, digest(f'sid-race-{order}'), now)
                        started.set()
                        time.sleep(0.05)
                finally:
                    started.set()
                    t.join(timeout=5)
                self.assertFalse(t.is_alive())
                if order == 'renew_first':
                    self.assertTrue(results['logout'])
                else:
                    self.assertIsNone(results['principal'])
                # Either order ends completely revoked: token invalid, web_logins gone, ended marker present.
                with self.app.test_request_context():
                    self.assertIsNone(self.accounts.principal(tok))
                self.assertEqual(self.rows("SELECT count(*) FROM web_logins WHERE sid_hash=?", (digest(f'sid-race-{order}'),))[0][0], 0)
                self.assertEqual(self.rows("SELECT count(*) FROM ended_web_logins WHERE sid_hash=?", (digest(f'sid-race-{order}'),))[0][0], 1)

    def test_concurrent_late_callback_and_logout_never_leave_half_revoked_state(self):
        self.build_site(one_sign_out=True)
        for order in ('logout_first', 'callback_first'):
            with self.subTest(order=order):
                sid = f'sid-late-{order}'
                sh = digest(sid)
                c1, c2 = self.app.test_client(), self.app.test_client()
                self.callback(client=c1, sid=sid)
                tok1 = c1.get_cookie('mission_session').value
                now_s = int(time.time())
                started = threading.Event()
                results = {}

                def run_second():
                    started.wait(timeout=5)
                    with self.app.test_request_context():
                        if order == 'logout_first':
                            results['issued'] = self.accounts.oidc_login(
                                {'team_id': 'member', 'portal_pk': 10, 'sid': sid, 'auth_time': now_s},
                                together=True,
                            )
                        else:
                            results['logout'] = self.accounts.web_logout(tok1, together=True)

                t = threading.Thread(target=run_second)
                t.start()
                try:
                    with self.accounts.connection(write=True) as db:
                        if order == 'logout_first':
                            from bounty.central_auth import _end_web_login
                            _end_web_login(db, sh, int(time.time() * 1000))
                        else:
                            user = db.execute("SELECT * FROM accounts WHERE id='member'").fetchone()
                            identity = self.accounts.access(db, 'member')
                            _, extra_tok = self.accounts._mission_session(db, user, identity)
                            db.execute("INSERT INTO web_logins VALUES('mission',?,?,NULL)",
                                       (digest(extra_tok), sh))
                        started.set()
                        time.sleep(0.05)
                finally:
                    started.set()
                    t.join(timeout=5)
                self.assertFalse(t.is_alive())
                if order == 'logout_first':
                    self.assertIsNone(results['issued'])
                else:
                    self.assertTrue(results['logout'])
                self.assertEqual(self.rows("SELECT count(*) FROM web_logins WHERE sid_hash=?", (sh,))[0][0], 0)
                self.assertEqual(self.rows("SELECT count(*) FROM ended_web_logins WHERE sid_hash=?", (sh,))[0][0], 1)
                with self.app.test_request_context():
                    self.assertIsNone(self.accounts.principal(tok1))

    def test_joint_logout_keeps_active_tasks_and_independent_team_mode_unaffected(self):
        self.build_site(one_sign_out=True)
        self.callback(sid='sid-task-keep')
        with self.app.test_request_context():
            _, cli_tok = self.accounts.cli_login('member')
        headers = {'Authorization': 'Bearer ' + cli_tok}
        created = self.client.post('/api/v1/tasks', headers=headers, json=dict(
            title='持续运行中的任务', requirements='退出登录不能取消进行中任务', tags=['实验'],
            deadline=(datetime.now(timezone.utc) + timedelta(days=3)).isoformat(),
        ))
        self.assertEqual(created.status_code, 201)
        tid = created.json['data']['id']
        with self.client.session_transaction() as state:
            csrf = state['csrf']
        claimed = self.client.post(f'/tasks/{tid}/claim', data={'csrf': csrf})
        self.assertEqual(claimed.status_code, 302)

        out = self.post_logout()
        self.assertEqual(out.status_code, 302)
        self.assertIn('/end-session/?client_id=mission-client', out.location)

        # CLI token and active task both remain completely intact after browser joint logout.
        api_task = self.client.get(f'/api/v1/tasks/{tid}', headers=headers)
        self.assertEqual(api_task.status_code, 200)
        self.assertEqual(api_task.json['data']['status'], 'active')
        c2 = self.app.test_client()
        self.callback(client=c2, sid='sid-task-fresh')
        page = c2.get(f'/tasks/{tid}').text
        self.assertIn('持续运行中的任务', page)
        self.assertIn('进行中', page)

        # Independent TeamAccounts site (without central auth or web_logins) keeps local behavior.
        indep = self.root / 'indep'
        indep.mkdir()
        team_db = indep / 'team.sqlite'
        with sqlite3.connect(team_db) as db:
            db.executescript(files('team_accounts').joinpath('schema.sql').read_text())
            db.execute("INSERT INTO account_metadata VALUES('initialized','local')")
            db.execute("INSERT INTO account_invites VALUES('member',?,1,0,NULL,'2026-01-01',NULL)", (digest('team-code'),))
        local_app = create_app(dict(
            TESTING=True, DATA_DIR=str(indep / 'business'), SECRET_KEY='local-secret',
            TEAM_ACCOUNTS_DATABASE=str(team_db), TEAM_SESSION_COOKIE_SECURE=False,
        ))
        lc = local_app.test_client()
        lc.get('/auth/register')
        with lc.session_transaction() as state:
            lcsrf = state['csrf']
        reg = lc.post('/auth/register', data={
            'csrf': lcsrf, 'name': 'localuser', 'password': 'password123', 'invite': 'team-code',
        })
        self.assertEqual(reg.status_code, 302)
        mine = lc.get('/mine').text
        self.assertNotIn('STARBASE、STARGATE 和 STARMAP 会一起退出。', mine)
        with lc.session_transaction() as state:
            lcsrf = state['csrf']
        self.assertEqual(lc.post('/logout', data={'csrf': lcsrf}).status_code, 302)

    def test_expired_or_revoked_cookie_cannot_end_another_sid_and_missing_table_blocks_logout(self):
        self.build_site(one_sign_out=True)
        amax_key, www_key = self.seed_peer_sessions(sid='sid-stale-epoch')
        self.callback(sid='sid-stale-epoch')
        tok = self.client.get_cookie('mission_session').value
        # Change Alice's epoch so her Mission cookie is already invalidated.
        with sqlite3.connect(self.path) as db:
            db.execute("UPDATE identity_users SET epoch='rotated' WHERE id='member'")

        # Logout with an already-invalid cookie must NOT end the sid or hit end-session.
        out = self.post_logout()
        self.assertEqual(out.status_code, 302)
        self.assertEqual(out.location, '/signed-out')
        self.assertEqual(self.rows("SELECT count(*) FROM ended_web_logins")[0][0], 0)
        self.assertEqual(self.rows("SELECT count(*) FROM login_sessions_v2 WHERE token_hash=?", (amax_key,))[0][0], 1)

        # Missing web_logins table during logout must return 503 and preserve cookie.
        with sqlite3.connect(self.path) as db:
            db.execute("UPDATE identity_users SET epoch='first' WHERE id='member'")
        c2 = self.app.test_client()
        self.callback(client=c2, sid='sid-drop-logout')
        tok2 = c2.get_cookie('mission_session').value
        with sqlite3.connect(self.path) as db:
            db.execute("DROP TABLE web_logins")
        fail_mine = c2.get('/mine')
        self.assertEqual(fail_mine.status_code, 503)
        self.assertIn('暂时无法确认账号状态', fail_mine.text)
        fail_out = self.post_logout(c2)
        self.assertEqual(fail_out.status_code, 503)
        self.assertIn('暂时无法退出，请稍后再试', fail_out.text)
        self.assertEqual(c2.get_cookie('mission_session').value, tok2)


if __name__ == '__main__':
    unittest.main()
