"""A single, serial reader in the existing worker, started on the first request after fork."""
from datetime import datetime, time as wall_time, timedelta
import json
from pathlib import Path
import re
from http.client import HTTPException
from xml.etree.ElementTree import ParseError
import threading
import time
from zoneinfo import ZoneInfo

from . import daily, daily_work, dingtalk
from .db import connect


def settings(app):
    if app.testing:
        return dict(writer_token=app.config.get('DAILY_WRITER_TOKEN')) if app.config.get('DAILY_ENABLED') is True else None
    if not app.config.get('CENTRAL_LOGIN'):
        return None
    try:
        raw = json.loads(dingtalk._private(Path(app.instance_path) / 'daily.json', 4096))
        days, token = raw.get('no_papers', []), raw.get('writer_token')
        if (raw.get('enabled') is True and isinstance(days, list) and all(daily.valid_day(day) for day in days)
                and isinstance(token, str) and re.fullmatch(r'[A-Za-z0-9_-]{32,256}', token)):
            return dict(no_papers=set(days), writer_token=token)
    except (ValueError, OSError, AttributeError, RecursionError):
        pass
    return None


def install(app):
    config = settings(app)
    app.config['DAILY_ENABLED'] = config is not None
    channel = app.extensions.get('dingtalk')
    notify = bool(config and channel and 'daily' in channel.enabled)
    if not app.testing:
        # Do not replay an earlier day or a queued bulletin from before notifications were disabled.
        with connect(app.config['DATABASE'], write=True) as db:
            db.execute("UPDATE daily_issues SET push='off' WHERE push='queued' AND (day<>? OR NOT ?)",
                       (daily.today(), notify))
    if config is None:
        return
    app.extensions['daily_writer'] = config.pop('writer_token')
    if app.testing:
        return
    if notify:
        channel.daily = deliver
    started, lock = False, threading.Lock()

    def run():
        from .daily_sources import Collector
        path = app.config['DATABASE']
        collector = Collector(path)
        while True:
            try:
                busy = step(path, collector, config, channel)
            except Exception:
                app.logger.warning('早报暂时无法更新，稍后继续。')
                time.sleep(60)
            else:
                if not busy:
                    time.sleep(10)

    @app.before_request
    def start_after_fork():
        nonlocal started
        if not started:
            with lock:
                if not started:
                    try:
                        threading.Thread(target=run, daemon=True, name='mission-daily').start()
                        started = True
                    except RuntimeError:
                        app.logger.warning('早报后台未能启动。')


def opening(at, config):
    day = at.date()
    if day.weekday() >= 5 or day.isoformat() in config.get('no_papers', ()):
        return None
    # This is only the polling window. The date on the listing is the release signal.
    try:
        eastern = ZoneInfo('America/New_York')
    except KeyError:  # A slim image without tzdata can just begin polling at the earlier hour.
        return datetime.combine(day, wall_time(8), daily.BEIJING)
    return datetime.combine(day - timedelta(days=1), wall_time(20), eastern).astimezone(daily.BEIJING)


def _sources(path, day, closed):
    from .daily_sources import ARXIV, TOPICS, NEWS
    names = [*(('paper', c) for c in (() if closed else ARXIV)),
             *(('github', t) for t in TOPICS), *(('news', n) for n in NEWS)]
    with connect(path) as db:
        saved = {name: json.loads(value) for name, value in db.execute(
            "SELECT name,value FROM daily_sources WHERE name LIKE 'feed/%'")}
    result = {}
    for kind, name in names:
        key = 'feed/' + kind + '/' + name
        last = saved.get(key, {})
        result[key] = last if last.get('day') == day else dict(day=day, state='new')
    return result


def _collect(path, collector, at, anchor, feeds):
    from .daily_sources import previous, record
    now = int(at.timestamp())
    for key, feed in feeds.items():
        if feed['state'] == 'ready' or feed.get('after', 0) > now:
            continue
        _, kind, name = key.split('/', 2)
        if kind == 'paper' and at < anchor - timedelta(minutes=2):
            continue
        if (kind == 'paper' and name != 'cs.RO' and feeds['feed/paper/cs.RO']['state'] == 'waiting'
                and at < anchor + timedelta(minutes=2)):
            continue
        day, skip = feed['day'], feed.get('skip', 0)
        stars = None
        try:
            if kind == 'paper':
                rows, skip = collector.papers(name, day, skip)
            elif kind == 'github':
                with connect(path) as db:
                    before = previous(db, 'stars/' + name)
                rows, stars = collector.projects(name, at, before)
            else:
                rows = collector.headlines(name, at)
            if rows:
                daily.ingest(path, day, rows)
            state = 'waiting' if rows is None else 'paging' if skip else 'ready'
            feed['skip'] = skip
        except (OSError, ValueError, KeyError, TypeError, AttributeError, OverflowError,
                RecursionError, HTTPException, ParseError):
            state = 'failed'
        # A stale listing is not a holiday. Retry the source without blocking the others.
        delay = 0 if state == 'paging' else 45 if state == 'waiting' and at < anchor + timedelta(minutes=45) else 600
        feed.update(state=state, after=now + delay)
        with connect(path, write=True) as db:
            record(db, key, feed)
            if stars is not None:
                record(db, 'stars/' + name, stars)
        return True
    return False


def publish(path, at, feeds, notify):
    """One publication per Beijing day. A delayed source can still complete a partial edition."""
    day = at.date().isoformat()
    papers = [feed['state'] for key, feed in feeds.items() if key.startswith('feed/paper/')]
    checked = all(feed['state'] != 'new' for feed in feeds.values())
    other = all(any(f['state'] == 'ready' for key, f in feeds.items() if key.startswith('feed/' + kind + '/'))
                for kind in ('github', 'news'))
    with connect(path) as db:
        if db.execute("SELECT 1 FROM daily_issues WHERE day=? AND state='published' AND selected=1", (day,)).fetchone():
            return
    with connect(path, write=True) as db:
        db.execute('INSERT OR IGNORE INTO daily_issues(day) VALUES(?)', (day,))
        row = db.execute('SELECT * FROM daily_issues WHERE day=?', (day,)).fetchone()
        count, pending, failed, n_papers = db.execute("""SELECT count(*),sum(brief_state IN ('writing','queued')),
            sum(brief_state='failed'),sum(kind='paper') FROM daily_items WHERE day=?""", (day,)).fetchone()
        collected = all(s == 'ready' for s in papers)
        paper = ('ready' if n_papers else 'none') if collected else 'failed' if 'failed' in papers else 'waiting'
        cutoff = at.hour >= (9 if paper == 'none' else 11)
        available = count and count > pending + failed
        selected = row['selected']
        if not selected and available and not pending and (checked and collected or cutoff):
            selected = daily_work.schedule_features(db, day)
        missing = db.execute("""SELECT 1 FROM daily_items WHERE day=? AND featured=1 AND detail_state<>'ready'
                                LIMIT 1""", (day,)).fetchone()
        sources_ready = checked and collected and other
        complete = bool(count and selected and sources_ready and not pending and not failed and not missing)
        # On a cold start after the deadline, probe all feeds before sending an empty digest.
        send = not row['published_at'] and ((cutoff and (checked or available)) or (paper == 'ready' and complete))
        notes = []
        if paper == 'failed':
            notes.append('部分论文来源暂时读不到，正在重试。')
        elif paper == 'waiting':
            notes.append('还在等今天的论文公告。')
        if not other:
            notes.append('项目或资讯还在收集。')
        if pending or missing:
            notes.append('短评或重点详解还在补。')
        elif available and not selected:
            notes.append('正在复评本期精选。')
        if failed:
            notes.append('部分短评未能写完，点开条目可以重试。')
        if not count and checked:
            notes.append('暂时没有可展示的条目。')
        if row['published_at'] or send:
            state = 'published' if complete else 'partial'
        else:
            state = 'writing' if count else 'waiting'
        values = (state, paper, ''.join(notes), sources_ready)
        if values != (row['state'], row['paper_state'], row['notice'], row['sources_ready']):
            db.execute('UPDATE daily_issues SET state=?,paper_state=?,notice=?,sources_ready=? WHERE day=?',
                       (*values, day))
        if send:
            db.execute('UPDATE daily_issues SET published_at=?,push=? WHERE day=? AND published_at IS NULL',
                       (at.isoformat(timespec='seconds'), 'queued' if notify else 'off', day))


def step(path, collector, config, channel, at=None):
    at = (at or datetime.now(daily.BEIJING)).astimezone(daily.BEIJING)
    anchor = opening(at, config)
    start = anchor or at.replace(hour=9, minute=0, second=0)
    if at < start - timedelta(minutes=45):
        return daily_work.prepare_one(path, collector.read)
    feeds = _sources(path, at.date().isoformat(), anchor is None)
    # Evaluate deadlines before a possibly slow feed retry. Each successful step loops immediately.
    publish(path, at, feeds, bool(channel and 'daily' in channel.enabled))
    progress = _collect(path, collector, at, anchor, feeds)
    return daily_work.prepare_one(path, collector.read) or progress


def _headline(raw, limit):
    from .dingtalk_tasks import _plain
    # Only our own delimiters are Markdown. Never turn an external title into a mention or a link.
    clean = re.sub(r'(?<=[一-鿿]),|,(?=[一-鿿])', '，', _plain(raw))
    clean = re.sub(r'(?i)\b[a-z0-9-]+(?:\.[a-z0-9-]+)*\.[a-z]{2,}(?:/\S*)?', '…', clean)
    clean = re.sub(r'[\[\]()<>!#*_~|\\\x60&:$]', lambda m: chr(ord(m[0])+0xfee0), clean)
    if len(clean) <= limit:
        return clean
    stop = max(clean.rfind(c, 0, limit) for c in '。！？')
    return clean[:stop+1] if stop >= 6 else clean[:limit-1]+'…'


def _bulletin(db, day, origin):
    issue = daily.issue(db, day)
    counts = issue['counts']
    heading = f'【結 YUI】实验室早报 · {day}'
    parts = [heading]
    rows = [dict(r) for r in db.execute("""SELECT id,kind,title_zh,summary,featured FROM daily_items
        WHERE day=? AND brief_state='ready' ORDER BY featured DESC,score DESC,id""", (day,))]
    selected = daily.picks(rows)
    if len(selected) < 5:
        selected += [row for row in rows if row not in selected][:5-len(selected)]
    for row in selected:
        title = _headline(row['title_zh'], 24)
        summary = _headline(row['summary'], 38)
        parts.append(f"[{title}]({origin}/daily/item/{row['id']})　{summary}")
    parts.append(f"论文 {counts['paper']} 篇 · GitHub {counts['github']} 个 · 资讯 {counts['news']} 条")
    notes = []
    if issue['paper_state'] == 'none':
        notes.append('今天没有新论文')
    elif issue['paper_state'] != 'ready':
        notes.append('论文还在补')
    if issue['state'] == 'partial':
        notes.append('部分内容待补，请在网页查看进度')
    when = datetime.fromisoformat(day)
    if when.weekday() == 6 and db.execute("""SELECT 1 FROM daily_items WHERE kind='paper'
            AND day>=? AND day<? AND brief_state='ready' LIMIT 1""",
            ((when.date() - timedelta(days=6)).isoformat(), day)).fetchone():
        notes.append('本期含一周论文回顾')
    if notes:
        parts.append('，'.join(notes)+'。')
    parts.append(f'[看完整早报]({origin}/daily/{day})')
    return dict(msgtype='markdown', markdown=dict(title=heading, text='\n\n'.join(parts)),
                at=dict(isAtAll=False, atMobiles=[]))


def deliver(channel):
    """Use the existing serial robot dispatcher, pause and transport. No membership lookup or mentions."""
    now = channel.clock()
    day = datetime.fromtimestamp(now / 1000, daily.BEIJING).date().isoformat()
    wanted = """SELECT attempts FROM daily_issues WHERE day=? AND published_at IS NOT NULL
                AND push='queued' AND due<=?"""
    with connect(channel.path) as db:
        if not db.execute(wanted, (day, now)).fetchone():
            return False
    with connect(channel.path, write=True) as db:
        row = db.execute(wanted, (day, now)).fetchone()
        if not row or not channel.reserve(db, now):
            return False
        message = _bulletin(db, day, channel.origin)
        db.execute("UPDATE daily_issues SET push='unknown',attempts=attempts+1 WHERE day=?", (day,))
    result = channel.send(message)
    if result in ('sent', 'limited', 'rejected'):
        now = channel.clock()
        with connect(channel.path, write=True) as db:
            if result == 'limited':
                channel.pause(db, now)
            state = 'sent' if result == 'sent' else 'failed' if row['attempts'] >= 2 else 'queued'
            db.execute("UPDATE daily_issues SET push=?,due=? WHERE day=? AND push='unknown'",
                       (state, now + 30_000 * 2**row['attempts'], day))
    return True
