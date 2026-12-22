"""Mission OIDC client. Identity and grants belong to the independent directory."""
import hashlib
import json
import math
from pathlib import Path
import secrets
import sqlite3
import time
from urllib.parse import urlencode
from authlib.integrations.base_client import OAuthError
from authlib.integrations.flask_client import OAuth
from joserfc.errors import JoseError
from requests import RequestException
from flask import abort, g, redirect, render_template, request, session, url_for
from team_accounts import TeamAccounts, AccountError, COOKIE_SECONDS, IDLE_MS, TOUCH_MS
from .db import connect


# Only HTML views can resume. Downloads, polling, API calls and writes keep their own responses.
_READ_PAGES = {
    'index', 'project', 'mine', 'new_task', 'detail', 'team_tags', 'honors', 'big_list', 'recap_page',
    'play', 'play_blocks', 'play_lines', 'play_daily', 'play_random', 'play_stamp',
    'archive.board', 'archive.trash', 'stages.edit', 'work.board', 'work.person', 'shame.board',
    'talk.board', 'talk.new', 'talk.thread', 'notes.mine', 'notes.person', 'notes.everyone', 'notes.at_me',
    'notes.go', 'library.board', 'library.show', 'library.new', 'library.edit', 'library.share',
    'library.leads', 'library.question',
}


# One rule for login and current membership. A local profile may outlive either.
_GRANTED = """FROM accounts a
    JOIN identity_users i ON i.id=a.id
    JOIN identity_access g ON g.user_id=a.id AND g.app_id='mission'
    WHERE a.enabled=1 AND g.allowed=1 AND (g.expires IS NULL OR g.expires>?)"""
_PROFILE = """INSERT INTO users(name,password,identity_id) VALUES(?,'!',?)
    ON CONFLICT(identity_id) DO UPDATE SET name=excluded.name WHERE users.name<>excluded.name"""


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

    def roster(self, db):
        """Provision only current members. Never relink by name or delete historical owners."""
        with self.connection() as directory:
            directory.execute('BEGIN')
            self.check_fresh(directory)
            granted = dict(directory.execute('SELECT a.id,a.name ' + _GRANTED, (time.time(),)))
        existing = dict(db.execute('SELECT identity_id,name FROM users WHERE identity_id IS NOT NULL'))
        changes = [(name, key) for key, name in granted.items() if existing.get(key) != name]
        if changes:
            db.executemany(_PROFILE, changes)
        return [dict(id=row['id'], name=row['name']) for row in
                db.execute('SELECT id,name,identity_id FROM users ORDER BY name,id')
                if row['identity_id'] in granted]

    def oidc_login(self, claims):
        with self.connection(write=True) as db:
            user = db.execute('SELECT * FROM accounts WHERE id=?', (claims.get('team_id'),)).fetchone()
            identity = self.access(db, user['id']) if user else None
            if not user or not user['enabled'] or not identity or identity['provider_pk'] != claims.get('portal_pk'):
                abort(403, description='你暂时没有任务平台的使用权限，请在统一门户查看。')
            return self._mission_session(db, user, identity)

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

    def principal(self, token):
        if not isinstance(token, str) or len(token) != 64 or any(c not in '0123456789abcdef' for c in token):
            return None
        key, now = hashlib.sha256(token.encode()).hexdigest(), int(time.time()*1000)
        with self.connection(write=True) as db:
            login = db.execute('SELECT * FROM login_sessions_v2 WHERE token_hash=?', (key,)).fetchone()
            if not login or login['expires_at'] <= now:
                return None
            scope = db.execute('SELECT * FROM identity_session_scopes WHERE token_hash=?', (key,)).fetchone()
            identity = self.access(db, login['user_id'])
            user = db.execute('SELECT * FROM accounts WHERE id=?', (login['user_id'],)).fetchone()
            if not scope or scope['app_id'] != 'mission' or not identity or scope['epoch'] != identity['epoch'] or not user or not user['enabled']:
                return None
            if now-login['touched_at'] >= TOUCH_MS:
                db.execute('UPDATE login_sessions_v2 SET touched_at=?,expires_at=? WHERE token_hash=?', (now, now+IDLE_MS, key))
            return self.public(user)


def install(app, accounts_path, config_path):
    from .team_auth import _profiles
    config = json.loads(Path(config_path).read_text())
    origin, issuer = config['origin'].rstrip('/'), config['issuer'].rstrip('/')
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
    oauth = OAuth(app)
    client = oauth.register('central', client_id=config['clientId'], client_secret=config['clientSecret'],
        server_metadata_url=issuer+'/.well-known/openid-configuration',
        client_kwargs={'scope': 'openid profile portal', 'code_challenge_method': 'S256'})

    def profile(identity):
        with connect(app.config['DATABASE'], write=True) as db:
            db.execute(_PROFILE, (identity['name'], identity['id']))
            return db.execute('SELECT id,name FROM users WHERE identity_id=?', (identity['id'],)).fetchone()

    def cli_principal(token):
        identity = accounts.principal(token)
        return profile(identity) if identity else None

    app.extensions['mission_cli_auth'] = dict(
        issue=lambda: accounts.cli_login(g.identity['id'])[1],
        authenticate=cli_principal, revoke=accounts.logout)

    @app.before_request
    def central_user():
        session.pop('user_id', None)
        g.identity = g.user = None
        if request.endpoint != 'static' and request.path not in ('/auth/callback', '/auth/login', '/auth/register', '/resume', '/healthz'):
            try:
                g.identity = accounts.principal(request.cookies.get(cookie))
            except sqlite3.OperationalError:
                if request.blueprint == 'mission_api':
                    raise
                abort(503)
            g.user = profile(g.identity) if g.identity else None
            # Keep the original GET in the address bar until its fragment can be saved.
            if not g.user and request.method == 'GET' and request.accept_mimetypes.best != 'application/json' and not request.is_json:
                # The registered logout return is /. Consume the hint only on that
                # visit, then give refresh its own public URL without restarting SSO.
                if request.endpoint == 'index' and not request.args and session.pop('after_logout', False):
                    return redirect(url_for('signed_out'))
                cli = request.endpoint == 'mission_cli.access' and request.args.get('login') == '1'
                if cli or request.endpoint in _READ_PAGES:
                    return render_template('login_return.html', action='login')

    @app.errorhandler(401)
    @app.errorhandler(403)
    @app.errorhandler(503)
    def account_error(error):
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
        try:
            identity, local_token = accounts.oidc_login(token.get('userinfo') or {})
        except sqlite3.OperationalError:
            abort(503)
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
            accounts.logout(request.cookies.get(cookie))
        except sqlite3.OperationalError:
            abort(503)
        session.clear()
        session['after_logout'] = True
        response = redirect(config['identityUrl'].rstrip('/')+'/application/o/mission/end-session/?'+urlencode({
            'client_id': config['clientId'], 'post_logout_redirect_uri': origin+'/'}))
        response.delete_cookie(cookie, path='/', secure=secure, httponly=True, samesite='Lax')
        return response

    app.view_functions['auth'] = auth
    app.view_functions['logout'] = logout
