"""Mission OIDC client. Identity and grants belong to the independent directory."""
import hashlib
import json
import math
from pathlib import Path
import secrets
import sqlite3
import time
from urllib.parse import urlencode, urlsplit
from authlib.integrations.base_client import OAuthError
from authlib.integrations.flask_client import OAuth
from joserfc.errors import JoseError
from requests import RequestException
from flask import abort, g, redirect, render_template, request, session, url_for
from team_accounts import TeamAccounts, AccountError, COOKIE_SECONDS, IDLE_MS, TOUCH_MS
from .config import task_admin
from .db import connect


# Only HTML views can resume. Downloads, polling, API calls and writes keep their own responses.
_READ_PAGES = {
    'index', 'project', 'mine', 'new_task', 'detail', 'team_tags', 'honors', 'big_list', 'recap_page',
    'play', 'play_blocks', 'play_lines', 'play_daily', 'play_random', 'play_stamp',
    'archive.board', 'archive.trash', 'stages.edit', 'work.board', 'work.person', 'shame.board',
    'talk.board', 'talk.new', 'talk.thread', 'notes.mine', 'notes.person', 'notes.everyone', 'notes.at_me',
    'notes.go', 'library.board', 'library.show', 'library.new', 'library.edit', 'library.share',
    'library.leads', 'library.question',
    'daily.today', 'daily.issue', 'daily.item', 'daily.archive',
}


# One rule for login and current membership. A local profile may outlive either.
_GRANTED = """FROM accounts a
    JOIN identity_users i ON i.id=a.id
    JOIN identity_access g ON g.user_id=a.id AND g.app_id='mission'
    WHERE a.enabled=1 AND g.allowed=1 AND (g.expires IS NULL OR g.expires>?)"""
_PROFILE = """INSERT INTO users(name,password,identity_id) VALUES(?,'!',?)
    ON CONFLICT(identity_id) DO UPDATE SET name=excluded.name WHERE users.name<>excluded.name"""
_WEB_LIFETIME_MS = 30 * 86400 * 1000
_WEB_CLOCK_SKEW_MS = 60 * 1000


def _digest(value):
    return hashlib.sha256(value.encode('utf-8')).hexdigest()


def _prune_profiles(db, removed):
    """Keep every business reference, including cascading and nullable foreign keys."""
    def quote(name):
        return '"' + name.replace('"', '""') + '"'

    refs = db.execute('''SELECT s.name, f."from" FROM sqlite_master s, pragma_foreign_key_list(s.name) f
                         WHERE s.type='table' AND f."table"='users' ''')
    checks = [f'NOT EXISTS (SELECT 1 FROM {quote(table)} r WHERE r.{quote(column)}=users.id)'
              for table, column in refs]
    # Archived discussion readers and notification IDs are stored without foreign keys.
    checks.extend(["NOT EXISTS (SELECT 1 FROM topics WHERE instr(only_for, ','||users.id||','))",
                   """NOT EXISTS (SELECT 1 FROM dingtalk_events e WHERE e.actor=users.id OR
                        CASE WHEN json_valid(e.recipients) THEN
                            EXISTS (SELECT 1 FROM json_each(e.recipients) WHERE value=users.id)
                        ELSE 1 END)"""])
    where = ' WHERE identity_id=? AND ' + ' AND '.join(checks)
    for key in removed:
        # Most remaining profiles have history. Avoid a write lock on ordinary views,
        # and recheck references in the DELETE in case another writer has added one.
        if db.execute('SELECT 1 FROM users' + where, (key,)).fetchone():
            db.execute('DELETE FROM users' + where, (key,))


def _token_hash(token):
    if not isinstance(token, str) or len(token) != 64 or any(c not in '0123456789abcdef' for c in token):
        return None
    return hashlib.sha256(token.encode()).hexdigest()


def _valid_sid_and_auth_time(claims):
    sid, auth_time = claims.get('sid'), claims.get('auth_time')
    if (not isinstance(sid, str) or not sid.strip() or not sid.isprintable()
            or type(auth_time) is not int or auth_time <= 0):
        return None
    return _digest(sid), auth_time


def _can_issue_web(db, sid_hash, auth_time, now):
    # Check inside the same write transaction that installs the new login.
    # Returning False commits the bumped last_seen_at without issuing a login.
    if db.execute('UPDATE ended_web_logins SET last_seen_at=max(last_seen_at,?) WHERE sid_hash=?',
                  (now, sid_hash)).rowcount:
        return False
    return -_WEB_CLOCK_SKEW_MS <= now - auth_time * 1000 < _WEB_LIFETIME_MS


def _end_web_login(db, sid_hash, now):
    """Caller holds BEGIN IMMEDIATE and resolved sid_hash from its own active web login."""
    db.execute('''INSERT INTO ended_web_logins VALUES(?,?)
                  ON CONFLICT(sid_hash) DO UPDATE SET last_seen_at=max(last_seen_at,excluded.last_seen_at)''',
               (sid_hash, now))
    db.execute('''DELETE FROM login_sessions_v2 WHERE token_hash IN (
                  SELECT w.session_key FROM web_logins w JOIN identity_session_scopes s
                    ON s.token_hash=w.session_key AND s.app_id=w.app_id
                  WHERE w.sid_hash=? AND w.app_id IN ('amax','mission'))''', (sid_hash,))
    db.execute('''DELETE FROM identity_session_scopes WHERE (app_id,token_hash) IN (
                  SELECT app_id,session_key FROM web_logins
                  WHERE sid_hash=? AND app_id IN ('amax','mission'))''', (sid_hash,))
    db.execute('DELETE FROM web_logins WHERE sid_hash=?', (sid_hash,))


class CentralAccounts(TeamAccounts):
    def __init__(self, path):
        super().__init__(path)
        with self.connection() as db:
            source = db.execute("SELECT value FROM account_metadata WHERE key='authority'").fetchone()
            if not source or source[0] != 'authentik':
                raise RuntimeError('请先配置统一身份服务的账号视图。')

    @staticmethod
    def check_fresh(db):
        now = time.time()
        updated = db.execute("SELECT value FROM account_metadata WHERE key='updated_at'").fetchone()
        try:
            age = now*1000-float(updated[0]) if updated else math.inf
        except (ValueError, TypeError):
            age = math.inf
        if not math.isfinite(age) or age < -5000 or age > 60000:
            abort(503, description='账号服务暂时无法连接，请稍后重试。')

    @staticmethod
    def access(db, user_id):
        CentralAccounts.check_fresh(db)
        return db.execute('SELECT i.* ' + _GRANTED + ' AND a.id=?', (time.time(), user_id)).fetchone()

    def notice_members(self):
        """Only the fresh directory can authorize a mention. Do not provision local profiles here."""
        with self.connection() as directory:
            directory.execute('BEGIN')
            self.check_fresh(directory)
            granted = directory.execute('SELECT a.id,a.name,a.username ' + _GRANTED, (time.time(),)).fetchall()
            # A Mission grant can expire while the same account still uses STARGATE.
            return granted, dict(directory.execute('SELECT id,enabled FROM accounts'))

    def roster(self, db):
        """Provision only current members. Never relink by name or delete historical owners."""
        existing = dict(db.execute("SELECT identity_id,name FROM users WHERE trim(identity_id)<>''"))
        removed = set()
        with self.connection() as directory:
            directory.execute('BEGIN')
            self.check_fresh(directory)
            granted = dict(directory.execute('SELECT a.id,a.name ' + _GRANTED, (time.time(),)))
            if granted and existing.keys() - granted.keys():
                # A missing Mission grant alone never means the global account is gone.
                accounts = {row[0] for row in directory.execute('SELECT id FROM accounts')}
                identities = {row[0] for row in directory.execute('SELECT id FROM identity_users')}
                if accounts == identities and all(accounts):
                    removed = existing.keys() - accounts
        changes = [(name, key) for key, name in granted.items() if existing.get(key) != name]
        if changes:
            db.executemany(_PROFILE, changes)
        if removed:
            _prune_profiles(db, removed)
        return [dict(id=row['id'], name=row['name']) for row in
                db.execute('SELECT id,name,identity_id FROM users ORDER BY name,id')
                if row['identity_id'] in granted]

    def oidc_login(self, claims, *, previous=None, together=False):
        parsed = _valid_sid_and_auth_time(claims or {})
        if not parsed:
            abort(403, description='你暂时没有任务平台的使用权限，请在统一门户查看。')
        sid_hash, auth_time = parsed
        prev_key = _token_hash(previous)
        with self.connection(write=True) as db:
            user = db.execute('SELECT * FROM accounts WHERE id=?', (claims.get('team_id'),)).fetchone()
            identity = self.access(db, user['id']) if user else None
            if not user or not user['enabled'] or not identity or identity['provider_pk'] != claims.get('portal_pk'):
                abort(403, description='你暂时没有任务平台的使用权限，请在统一门户查看。')
            now = int(time.time() * 1000)
            if not _can_issue_web(db, sid_hash, auth_time, now):
                return None
            if prev_key:
                old = db.execute('''SELECT l.user_id, l.expires_at, s.epoch, w.sid_hash
                    FROM login_sessions_v2 l
                    JOIN identity_session_scopes s ON s.token_hash=l.token_hash AND s.app_id='mission'
                    LEFT JOIN web_logins w ON w.app_id='mission' AND w.session_key=l.token_hash
                    WHERE l.token_hash=? AND l.expires_at>?''', (prev_key, now)).fetchone()
                if old:
                    if old['sid_hash'] == sid_hash:
                        # Duplicate callback for the same SSO session: keep the existing key
                        # without extending expiry so an in-flight sign-out still finds it.
                        if old['user_id'] != user['id'] or old['epoch'] != identity['epoch']:
                            return None
                        return self.public(user), previous
                    old_valid = False
                    if old['sid_hash'] and together:
                        if old['user_id'] == user['id']:
                            old_valid = old['epoch'] == identity['epoch']
                        else:
                            old_user = db.execute('SELECT enabled FROM accounts WHERE id=?', (old['user_id'],)).fetchone()
                            old_identity = self.access(db, old['user_id']) if old_user and old_user['enabled'] else None
                            old_valid = bool(old_identity and old['epoch'] == old_identity['epoch'])
                    if old['sid_hash'] and together and old_valid:
                        _end_web_login(db, old['sid_hash'], now)
                    else:
                        db.execute('DELETE FROM login_sessions_v2 WHERE token_hash=?', (prev_key,))
                        db.execute("DELETE FROM identity_session_scopes WHERE app_id='mission' AND token_hash=?", (prev_key,))
                        if old['sid_hash']:
                            db.execute("DELETE FROM web_logins WHERE app_id='mission' AND session_key=?", (prev_key,))
            pub, token = self._mission_session(db, user, identity)
            db.execute("INSERT INTO web_logins VALUES('mission',?,?,NULL)", (_token_hash(token), sid_hash))
            return pub, token

    def _mission_session(self, db, user, identity):
        token = self.issue(db, user)
        db.execute('INSERT INTO identity_session_scopes VALUES(?,?,?)',
                   (hashlib.sha256(token.encode()).hexdigest(), 'mission', identity['epoch']))
        return self.public(user), token

    def cli_login(self, user_id):
        """A separately revocable session, issued only after authenticated browser approval."""
        with self.connection(write=True) as db:
            user = db.execute('SELECT * FROM accounts WHERE id=?', (user_id,)).fetchone()
            identity = self.access(db, user_id)
            if not user or not user['enabled'] or not identity:
                abort(403, description='你暂时没有任务平台的使用权限。')
            return self._mission_session(db, user, identity)

    def web_principal(self, token, *, check_link=False):
        key = _token_hash(token)
        if not key:
            return None, False
        now = int(time.time() * 1000)
        with self.connection(write=True) as db:
            login = db.execute('SELECT * FROM login_sessions_v2 WHERE token_hash=?', (key,)).fetchone()
            if not login or login['expires_at'] <= now:
                return None, False
            scope = db.execute('SELECT * FROM identity_session_scopes WHERE token_hash=?', (key,)).fetchone()
            identity = self.access(db, login['user_id'])
            user = db.execute('SELECT * FROM accounts WHERE id=?', (login['user_id'],)).fetchone()
            if not scope or scope['app_id'] != 'mission' or not identity or scope['epoch'] != identity['epoch'] or not user or not user['enabled']:
                return None, False
            if now - login['touched_at'] >= TOUCH_MS:
                db.execute('UPDATE login_sessions_v2 SET touched_at=?,expires_at=? WHERE token_hash=?', (now, now + IDLE_MS, key))
            linked = False
            if check_link:
                linked = db.execute('''SELECT 1 FROM web_logins w
                    WHERE w.app_id='mission' AND w.session_key=?
                      AND NOT EXISTS (SELECT 1 FROM ended_web_logins e WHERE e.sid_hash=w.sid_hash)''',
                    (key,)).fetchone() is not None
            return self.public(user), linked

    def principal(self, token):
        return self.web_principal(token, check_link=False)[0]

    def web_logout(self, token, *, together=False):
        """Revoke this browser's Mission login; end the shared SSO login only when linked and enabled."""
        key = _token_hash(token)
        if not key:
            return False
        now = int(time.time() * 1000)
        with self.connection(write=True) as db:
            row = db.execute('''SELECT l.user_id, l.expires_at, s.epoch, w.sid_hash
                FROM login_sessions_v2 l
                JOIN identity_session_scopes s ON s.token_hash=l.token_hash AND s.app_id='mission'
                LEFT JOIN web_logins w ON w.app_id='mission' AND w.session_key=l.token_hash
                WHERE l.token_hash=?''', (key,)).fetchone()
            if not row:
                return False
            if together and row['sid_hash'] and row['expires_at'] > now:
                identity = self.access(db, row['user_id'])
                user = db.execute('SELECT * FROM accounts WHERE id=?', (row['user_id'],)).fetchone()
                ended = db.execute('SELECT 1 FROM ended_web_logins WHERE sid_hash=?', (row['sid_hash'],)).fetchone()
                if user and user['enabled'] and identity and row['epoch'] == identity['epoch'] and not ended:
                    _end_web_login(db, row['sid_hash'], now)
                    return True
            db.execute('DELETE FROM login_sessions_v2 WHERE token_hash=?', (key,))
            db.execute("DELETE FROM identity_session_scopes WHERE app_id='mission' AND token_hash=?", (key,))
            db.execute("DELETE FROM web_logins WHERE app_id='mission' AND session_key=?", (key,))
            return False


def install(app, accounts_path, config_path):
    from .team_auth import _profiles
    config = json.loads(Path(config_path).read_text())
    origin, issuer = config['origin'].rstrip('/'), config['issuer'].rstrip('/')
    one_sign_out = config.get('one_sign_out') is True
    portal = config.get('portalOrigin', '').rstrip('/')
    stargate = (config.get('stargateOrigin') or '').rstrip('/')
    app.jinja_env.globals.update(portal_home=portal + '/' if portal else None,
                                stargate_home=stargate + '/' if stargate else None)
    secure = origin.startswith('https:')
    cookie = '__Host-mission_session' if secure else 'mission_session'
    app.config.update(TEAM_AUTH=True, CENTRAL_LOGIN=True, SESSION_COOKIE_NAME='__Host-mission_state' if secure else 'mission_state',
                      SESSION_COOKIE_SECURE=secure, SESSION_COOKIE_DOMAIN=None, SESSION_COOKIE_SAMESITE='Lax')
    accounts = CentralAccounts(config.get('projectionDatabase') or accounts_path)
    app.extensions['team_accounts'] = accounts
    app.extensions['mission_roster'] = accounts.roster
    _profiles(app.config['DATABASE'])
    from . import dingtalk_contacts, dingtalk_tasks
    contacts = app.extensions['ding_contacts'] = dingtalk_contacts.Contacts(accounts.path)
    try:
        contacts.migrate(app.config['DATABASE'], Path(app.instance_path))
    except dingtalk_contacts.UNAVAILABLE:
        app.logger.warning('钉钉联系方式暂时无法迁移，已保留原记录。')
    if not app.testing:
        dingtalk_tasks.install(app, origin, accounts.notice_members)
    oauth = OAuth(app)
    client = oauth.register('central', client_id=config['clientId'], client_secret=config['clientSecret'],
        server_metadata_url=issuer+'/.well-known/openid-configuration',
        client_kwargs={'scope': 'openid profile portal', 'code_challenge_method': 'S256'})

    def profile(identity):
        with connect(app.config['DATABASE'], write=True) as db:
            db.execute(_PROFILE, (identity['name'], identity['id']))
            user = db.execute('SELECT id,name FROM users WHERE identity_id=?', (identity['id'],)).fetchone()
        # 只绑定刚通过统一账号和应用授权检查的人。命令行会覆盖同一请求里的网页身份。
        g.task_admin_id = user['id'] if task_admin(Path(app.instance_path), identity['id']) else None
        return user

    def cli_principal(token):
        identity = accounts.principal(token)
        return profile(identity) if identity else None

    app.extensions['mission_cli_auth'] = dict(
        issue=lambda: accounts.cli_login(g.identity['id'])[1],
        authenticate=cli_principal, revoke=accounts.logout)

    def end_session_url():
        endpoint = (client.server_metadata or {}).get('end_session_endpoint')
        if not endpoint:
            if '/application/o/' in urlsplit(issuer).path:
                endpoint = issuer + '/end-session/'
            else:
                endpoint = (config.get('identityUrl') or issuer).rstrip('/') + '/application/o/mission/end-session/'
        return endpoint + ('&' if '?' in endpoint else '?') + urlencode({'client_id': config['clientId']})

    @app.before_request
    def central_user():
        session.pop('user_id', None)
        g.identity = g.user = None
        g.logout_together = False
        if request.blueprint == 'daily' and not app.config['DAILY_ENABLED']:
            abort(404)
        if request.endpoint != 'static' and request.path not in ('/auth/callback', '/auth/login', '/auth/register', '/resume', '/healthz', '/logout'):
            try:
                g.identity, is_linked = accounts.web_principal(request.cookies.get(cookie), check_link=one_sign_out)
            except sqlite3.Error:
                if request.blueprint == 'mission_api':
                    raise
                abort(503)
            g.user = profile(g.identity) if g.identity else None
            g.logout_together = bool(g.user and one_sign_out and is_linked)
            # Keep the original GET in the address bar until its fragment can be saved.
            # Only a browser has one to save. Anything else gets the plain redirect to sign-in.
            if not g.user and request.method == 'GET' and 'text/html' in request.accept_mimetypes and request.accept_mimetypes.best != 'application/json' and not request.is_json:
                cli = request.endpoint == 'mission_cli.access' and request.args.get('login') == '1'
                if cli or request.endpoint in _READ_PAGES:
                    return render_template('login_return.html', action='login')

    @app.errorhandler(401)
    @app.errorhandler(403)
    @app.errorhandler(503)
    def account_error(error):
        if error.code == 503 and request.endpoint in ('my_dingtalk', 'mission_api.my_dingtalk'):
            from .api import failure
            return failure('temporarily_unavailable', '暂时无法确认账号状态，请稍后重试。', 503)
        if request.blueprint == 'mission_api':
            from .api import http_error
            return http_error(error)
        if request.accept_mimetypes.best == 'application/json' or request.is_json:
            return error
        if request.endpoint in ('auth', 'identity_callback', 'login_return'):
            # Never retry a callback with its old authorization code.
            # A completed sign-in in another tab may already have cleared this session.
            resume = session.get('resume') or request.endpoint == 'login_return' or error.code == 401
            retry = url_for('auth', mode='login', resume=1 if resume else None)
        elif request.endpoint == 'mission_cli.access':
            retry = url_for('mission_cli.access', _anchor='login')
        elif request.endpoint == 'logout':
            retry = url_for('index')
        elif request.endpoint in _READ_PAGES:
            retry = '' if request.method == 'GET' else url_for('index')
        else:
            return error
        return render_template('error.html', error=error, retry_url=retry), error.code

    def auth(mode):
        if mode == 'register':
            return redirect(config['portalOrigin'].rstrip('/')+'/register')
        if mode != 'login':
            abort(404)
        session.pop('login_retry', None)
        # A direct sign-in in a second tab must not clear a pending return.
        # Each tab still reads only its own target, falling back to Discover.
        if request.args.get('resume') == '1':
            session['resume'] = True
        try:
            return client.authorize_redirect(origin+'/auth/callback')
        except RequestException:
            abort(503)

    @app.get('/auth/callback')
    def identity_callback():
        try:
            token = client.authorize_access_token()
        except RequestException:
            abort(503)
        except OAuthError as error:
            abort(503 if error.error in ('server_error', 'temporarily_unavailable') else 401)
        except JoseError:
            abort(401)
        claims = token.get('userinfo') or {}
        if not token.get('id_token') or not _valid_sid_and_auth_time(claims):
            abort(403, description='你暂时没有任务平台的使用权限，请在统一门户查看。')
        try:
            issued = accounts.oidc_login(claims, previous=request.cookies.get(cookie), together=one_sign_out)
        except sqlite3.Error:
            abort(503)
        if issued is None:
            if session.pop('login_retry', False):
                abort(401)
            session['login_retry'] = True
            try:
                return client.authorize_redirect(origin+'/auth/callback', prompt='login')
            except RequestException:
                abort(503)
        identity, local_token = issued
        profile(identity)
        destination = 'login_return' if session.get('resume') else 'index'
        session.clear()
        session['csrf'] = secrets.token_hex(24)
        response = redirect(url_for(destination))
        response.set_cookie(cookie, local_token, max_age=COOKIE_SECONDS, secure=secure, httponly=True, samesite='Lax', path='/')
        return response

    @app.get('/auth/return')
    def login_return():
        # If the browser did not accept the cookie, don't automatically start another login.
        if not g.user:
            abort(401)
        return render_template('login_return.html', action='finish')

    @app.get('/resume')
    def portal_resume():
        # Restore the reading URL before asking for login, even after a password change.
        # The destination checks the current user's access as usual.
        return render_template('login_return.html', action='resume')

    @app.get('/signed-out')
    def signed_out():
        if g.user:
            return redirect(url_for('index'))
        return render_template('signed_out.html')

    def logout():
        try:
            ended_together = accounts.web_logout(request.cookies.get(cookie), together=one_sign_out)
        except sqlite3.Error:
            abort(503)
        session.clear()
        response = redirect(end_session_url() if ended_together else url_for('signed_out'))
        response.delete_cookie(cookie, path='/', secure=secure, httponly=True, samesite='Lax')
        return response

    app.view_functions['auth'] = auth
    app.view_functions['logout'] = logout
