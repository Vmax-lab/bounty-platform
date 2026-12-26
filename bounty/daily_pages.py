"""Member pages only. The independent writer has separate endpoints in bounty.api."""
from flask import Blueprint, abort, g, jsonify, redirect, render_template, request, url_for

from markupsafe import Markup

from . import daily, daily_work, talk
from .daily_math import mathml
from .daily_paper import BASIS, valid_link
from .db import connect


def wants_json():
    return request.args.get('format') == 'json' or request.accept_mimetypes.best == 'application/json'


def reply(data, template):
    if wants_json():
        return jsonify(ok=True, data=data)
    return render_template(template, daily=data)


def install(app):
    from . import daily_run
    daily_run.install(app)
    app.jinja_env.globals['daily_enabled'] = app.config['DAILY_ENABLED']
    path = app.config['DATABASE']
    page = Blueprint('daily', __name__, url_prefix='/daily')

    app.jinja_env.globals.update(daily_basis=BASIS, daily_reference=valid_link)

    @app.template_filter('daily_formula')
    def formula(value, block=False):
        try:
            return Markup(mathml(value,'block' if block else 'inline'))
        except ValueError:
            return value

    @app.template_global()
    def daily_teaser():
        if not app.config['DAILY_ENABLED'] or not g.get('user'):
            return None
        if 'daily_teaser' not in g:
            try:
                with connect(path) as db:
                    g.daily_teaser = daily.teaser(db)
            except Exception:
                # An optional headline must not take unrelated pages down.
                g.daily_teaser = None
        return g.daily_teaser

    @page.before_request
    def member():
        if not app.config['DAILY_ENABLED']:
            abort(404)
        if not g.get('user'):
            if wants_json() or request.endpoint == 'daily.status':
                return jsonify(ok=False, error=dict(code='unauthorized', message='请先登录。')), 401
            return redirect(url_for('auth', mode='login'))
        if (request.view_args or {}).get('item_id', 0) >= 2**63:
            abort(404)

    def find(db, item_id):
        return daily.entry(db, g.user['id'], item_id) or abort(404)

    def changed(item_id, data):
        if wants_json():
            return jsonify(ok=True, data=data)
        return redirect(url_for('daily.item', item_id=item_id), code=303)

    @page.get('')
    def today():
        return issue(app.config.get('DAILY_DEMO_DAY') or app.config.get('DAILY_REHEARSAL_DAY') or daily.today())

    @page.get('/<day>')
    def issue(day):
        if not daily.valid_day(day):
            abort(404)
        with connect(path) as db:
            db.execute('BEGIN')
            data = daily.edition(db, g.user['id'], day)
        if not data:
            abort(404)
        return reply(data, 'daily.html')

    @page.get('/archive')
    def archive():
        args = request.args
        kind, saved = args.get('kind', ''), args.get('saved', '0')
        n = args.get('page', '1')
        if ((kind and kind not in daily.KINDS) or saved not in ('0', '1')
                or not n.isascii() or not n.isdigit() or len(n) > 8 or int(n) < 1):
            abort(400)
        with connect(path) as db:
            data = daily.archive(db, g.user['id'], args.get('q', '').strip()[:100], kind,
                                 args.get('tag', '').strip()[:20], saved == '1', int(n))
        return reply(data, 'daily_archive.html')

    @page.get('/item/<int:item_id>')
    def item(item_id):
        with connect(path) as db:
            row = find(db, item_id)
            data = dict(entry=row, issue=daily.issue(db, row['day']))
        return reply(data, 'daily_item.html')

    @page.get('/item/<int:item_id>/status')
    def status(item_id):
        with connect(path) as db:
            return jsonify(ok=True, data=dict(entry=find(db, item_id)))

    @page.post('/item/<int:item_id>/detail')
    def request_detail(item_id):
        with connect(path, write=True) as db:
            accepted = daily_work.request_detail(db, find(db, item_id), g.user['id'])
            row = find(db, item_id)
        if accepted and 'daily_wake' in app.extensions:
            app.extensions['daily_wake'].set()
        return changed(item_id, dict(entry=row))

    @page.post('/item/<int:item_id>/save')
    def save(item_id):
        form = request.get_json() if request.is_json else request.form
        value = form.get('saved') if hasattr(form, 'get') else None
        if str(value) not in ('0', '1'):
            abort(400)
        saved = str(value) == '1'
        with connect(path, write=True) as db:
            find(db, item_id)
            sql = ('INSERT OR IGNORE INTO daily_saves(user_id,item_id) VALUES(?,?)' if saved
                   else 'DELETE FROM daily_saves WHERE user_id=? AND item_id=?')
            db.execute(sql, (g.user['id'], item_id))
        return changed(item_id, dict(id=item_id, saved=saved))

    @page.get('/item/<int:item_id>/task')
    def task(item_id):
        with connect(path) as db:
            row = find(db, item_id)
        source = url_for('daily.item', item_id=item_id)
        return redirect(url_for('new_task', title=('读完并评估 ' + row['title'])[:120],
                                description=f"{row['summary']}\n早报 {source}\n原文 {row['url']}",
                                requirements='写下关键结论、适用条件和建议的下一步。'))

    @page.post('/item/<int:item_id>/talk')
    def discuss(item_id):
        with connect(path, write=True) as db:
            row = find(db, item_id)
            target = row['talk_url']
            if not target:
                # Only a controlled local reference goes into the post, never a scraped @ mention.
                title = '早报讨论 · ' + row['title'][:100]
                body = '一起看看这条早报 ' + url_for('daily.item', item_id=item_id)
                number, _ = talk.open_topic(db, g.user['id'], title, body)
                db.execute('UPDATE daily_items SET topic_id=? WHERE id=?', (number, item_id))
                target = url_for('talk.thread', topic_id=number)
        if wants_json():
            return jsonify(ok=True, data=dict(url=target))
        return redirect(target, code=303)

    app.register_blueprint(page)
