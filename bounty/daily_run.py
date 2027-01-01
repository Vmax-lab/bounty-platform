"""A single, serial reader in the existing worker, started on the first request after fork."""
from datetime import datetime, time as wall_time, timedelta
import json
import math
from pathlib import Path
import re
from http.client import HTTPException
from xml.etree.ElementTree import ParseError
import threading
import time
from zoneinfo import ZoneInfo

from . import config as site_config
from . import daily, daily_review, daily_work
from .daily_links import clean_text, site_origin
from .daily_sources import HF_PAPERS, HFDatePending, HFIncomplete
from .db import connect

FINAL_REVIEW_LEAD = timedelta(minutes=8)
RECENT_PAPER_FEEDS = {'feed/news/' + name for name in HF_PAPERS}


def settings(app):
    if app.testing:
        return dict(writer_token=app.config.get('DAILY_WRITER_TOKEN'),pages=True) if app.config.get('DAILY_ENABLED') is True else None
    if not app.config.get('CENTRAL_LOGIN'):
        return None
    try:
        data = site_config.read_private(Path(app.instance_path) / 'daily.json', 4096)
    except FileNotFoundError:
        return None
    except OSError as exc:
        app.logger.warning('早报配置读取失败（系统错误号 %s），请检查文件及读取权限。', exc.errno)
        return None
    except ValueError:
        app.logger.warning('早报配置须为权限 0600、最多 4096 字节的普通文件。')
        return None
    try:
        raw = json.loads(data)
    except (ValueError, RecursionError):
        app.logger.warning('早报配置无法解析，请检查 JSON 格式。')
        return None
    if not isinstance(raw, dict):
        app.logger.warning('早报配置须为 JSON 对象。')
        return None
    if raw.get('enabled') is False:
        return None
    trial = raw.get('rehearsal_day')
    days, token = raw.get('no_papers', []), raw.get('writer_token')
    if raw.get('enabled') is not True:
        app.logger.warning('早报配置的 enabled 须为布尔值。')
    elif trial is not None and not daily.valid_day(trial):
        app.logger.warning('早报配置的 rehearsal_day 须为有效日期。')
    elif not isinstance(days, list) or not all(daily.valid_day(day) for day in days):
        app.logger.warning('早报配置的 no_papers 须为日期列表。')
    elif not isinstance(token, str) or not re.fullmatch(r'[A-Za-z0-9_-]{32,256}', token):
        app.logger.warning('早报配置的 writer_token 缺失或格式有误。')
    else:
        return dict(no_papers=set(days), writer_token=token, pages=raw.get('pages') is True,
                    rehearsal_day=trial, library_user_id=raw.get('library_user_id'))
    return None


def install(app):
    config = settings(app)
    if config and not app.testing:
        trial = config.get('rehearsal_day')
        with connect(app.config['DATABASE'],write=True) as db:
            if trial:
                config['pages'] = False  # A pre-launch trial must not receive saves, discussions or detail requests.
                if db.execute("SELECT 1 FROM daily_issues WHERE rehearsal=0 OR day<>? LIMIT 1",(trial,)).fetchone():
                    app.logger.warning('演练仅允许在首次正式出刊前运行。')
                    config = None
                else:
                    db.execute("INSERT OR IGNORE INTO daily_issues(day,curated,rehearsal) VALUES(?,1,1)",(trial,))
            elif db.execute("SELECT 1 FROM daily_issues WHERE rehearsal=1 LIMIT 1").fetchone():
                app.logger.warning('请先处理演练刊，再开启正式早报。')
                config = None
        if config and config['pages']:
            available = set(app.jinja_env.list_templates())
            if not {'daily.html','daily_archive.html','daily_item.html'} <= available:
                app.logger.warning('早报模板尚未就绪，保留后台，关闭页面与群通知。')
                config['pages'] = False
    app.config['DAILY_ENABLED'] = bool(config and config['pages'])
    app.config['DAILY_REHEARSAL_DAY'] = config.get('rehearsal_day') if config else None
    channel = app.extensions.get('dingtalk')
    notify = bool(app.config['DAILY_ENABLED'] and not config.get('rehearsal_day') and channel and 'daily' in channel.enabled)
    if not app.testing:
        # Do not replay an earlier day or a queued bulletin from before notifications were disabled.
        with connect(app.config['DATABASE'], write=True) as db:
            db.execute("""UPDATE daily_issues SET push='off' WHERE push IN ('queued','waiting')
                          AND (day<>? OR NOT ? OR rehearsal=1)""",
                       (daily.today(), notify))
    if config is None:
        return
    app.extensions['daily_writer'] = config.pop('writer_token')
    if app.testing:
        return
    if notify:
        channel.daily = deliver
    started, lock = False, threading.Lock()
    wake = app.extensions['daily_wake'] = threading.Event()

    def run():
        from .daily_sources import Collector
        path = app.config['DATABASE']
        collector = Collector(path)
        while True:
            try:
                busy = step(path, collector, config, channel)
                if not config.get('rehearsal_day') and config.get('library_user_id'):
                    from .daily_library import flush
                    busy = flush(path,config['library_user_id']) or busy
            except Exception:
                app.logger.warning('早报暂时无法更新，稍后继续。')
                time.sleep(60)
            else:
                if not busy:
                    wake.wait(10)
                    wake.clear()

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
    from .daily_sources import ARXIV, GITHUB_FEEDS, NEWS
    names = [*(('paper', c) for c in (() if closed else ARXIV)),
             *(('github', t) for t in GITHUB_FEEDS), *(('news', n) for n in NEWS)]
    with connect(path) as db:
        saved = {name: json.loads(value) for name, value in db.execute(
            "SELECT name,value FROM daily_sources WHERE name LIKE 'feed/%'")}
    result = {}
    for kind, name in names:
        key = 'feed/' + kind + '/' + name
        last = saved.get(key, {})
        result[key] = last if last.get('day') == day else dict(day=day, state='new')
    return result


def _star_samples(db, day):
    # A repository can move between topics. Keep its latest sample across all searches.
    from .daily_sources import GITHUB_FEEDS
    samples = {}
    for name, raw in db.execute("SELECT name,value FROM daily_sources WHERE name LIKE 'stars/%'"):
        if name.removeprefix('stars/') not in GITHUB_FEEDS:
            continue
        for key, point in json.loads(raw).items():
            # The general page samples more than it selects. A later topic must
            # still compare an unselected project with the pre-scan observation.
            if (name == 'stars/all' and len(point) > 2
                    and datetime.fromtimestamp(point[0], daily.BEIJING).date().isoformat() == day):
                point = point[2]
                if point is None:
                    continue
            if key not in samples or point[0] > samples[key][0]:
                samples[key] = point[:2]
    return samples


def _collect(path, collector, at, anchor, feeds, *, rehearsal=False):
    from .daily_sources import RELEASES, Backoff, previous, record
    now = int(at.timestamp())
    for key, feed in feeds.items():
        if feed['state'] == 'ready' or feed.get('after', 0) > now:
            continue
        _, kind, name = key.split('/', 2)
        if kind == 'paper' and at < anchor - timedelta(minutes=2):
            continue
        if (kind == 'paper' and name != 'cs.RO' and feeds.get('feed/paper/cs.RO',{}).get('state') == 'waiting'
                and at < anchor + timedelta(minutes=2)):
            continue
        day, skip = feed['day'], feed.get('skip', 0)
        stars = catalogue = None
        delay = 600
        try:
            if kind == 'paper':
                rows, skip = collector.papers(name, day, skip)
            elif kind == 'github':
                with connect(path) as db:
                    before = _star_samples(db, day)
                    # Overlap must not replace a project's first growth note with a different sample.
                    known = {r[0] for r in db.execute(
                        "SELECT source_key FROM daily_items WHERE day=? AND kind='github'", (day,))}
                rows, stars = collector.projects(name, at, before)
                rows = [dict(r,topic=name) for r in rows if daily._key('github', r['url']) not in known]
            elif name in RELEASES:
                with connect(path) as db:
                    catalogue = previous(db,'cards/'+name)
                rows = collector.headlines(name,at,catalogue=catalogue)
            elif feed.get('hf_pending'):
                # A normal empty-list recheck can still use a mirror. An explicit
                # date refusal needs confirmation from the original source.
                rows = collector.headlines(name, at, pending_date=feed['hf_pending'])
                del feed['hf_pending']
            else:
                rows = collector.headlines(name, at)
            if rows and kind=='paper' and not rehearsal:
                with connect(path, write=True) as db:
                    closed = db.execute("SELECT 1 FROM daily_issues WHERE day=? AND state='published'",(day,)).fetchone()
                    if closed or feed.get('late') or (at.hour >= 12 and not feed.get('skip')):
                        # Do not split an already open listing at noon. A new one belongs to tomorrow.
                        feed['late'] = True
                        tomorrow = at + timedelta(days=1)
                        start = opening(tomorrow,{}) or tomorrow.replace(hour=9,minute=0,second=0,microsecond=0)
                        ids = daily.ingest(None,tomorrow.date().isoformat(),
                                           [dict(r,recent=True) for r in rows],connection=db)
                        due = int((start-timedelta(minutes=45)).timestamp())
                        db.executemany('UPDATE daily_items SET due=? WHERE id=?', [(due,n) for n in ids])
                    else:
                        daily.ingest(None, day, rows, connection=db)
            elif rows:
                daily.ingest(path, day, rows)
            state = 'waiting' if rows is None else 'paging' if skip else 'ready'
            feed['skip'] = skip
            if state == 'paging':
                delay = 0
            elif state == 'waiting' and at < anchor + timedelta(minutes=45):
                delay = 45
            elif not rehearsal and anchor is None and name == 'HF Papers' and not rows:
                # With no new listing, give today's empty paper feed one more
                # look before the final vote. Never re-fetch the historical days.
                review = at.replace(hour=9, minute=0, second=0, microsecond=0) - FINAL_REVIEW_LEAD
                if at < review:
                    state, delay = 'recheck', int(review.timestamp()) - now
        except HFDatePending as exc:
            # Revisit just this date on the normal retry clock. Other days and voting can proceed.
            feed['hf_pending'] = str(exc)
            state = 'recheck'
        except HFIncomplete as exc:
            if exc.rows:
                daily.ingest(path, day, exc.rows)
            state = 'failed'
        except Backoff as exc:
            state = 'failed'
            if kind == 'github':
                delay = max(1, math.ceil(exc.args[0]))
        except (OSError, ValueError, KeyError, TypeError, AttributeError, OverflowError,
                RecursionError, HTTPException, ParseError):
            state = 'failed'
        feed.update(state=state, after=now + delay)
        with connect(path, write=True) as db:
            record(db, key, feed)
            if catalogue is not None and state == 'ready' and not rehearsal:
                record(db,'cards/'+name,catalogue)
            if stars is not None and not rehearsal:
                if name == 'all':
                    # Recently updated projects may skip a day. Keep only the
                    # comparison window and never nest a third observation.
                    history = {k: p[:2] for k, p in previous(db, 'stars/all').items()
                               if 0 <= now - p[0] <= 14 * 86400}
                    history.update({k: [*p, before.get(k)] for k, p in stars.items()})
                    stars = history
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
        if db.execute("SELECT 1 FROM daily_issues WHERE day=? AND state='published'", (day,)).fetchone():
            return
    with connect(path, write=True) as db:
        db.execute('INSERT OR IGNORE INTO daily_issues(day) VALUES(?)', (day,))
        row = db.execute('SELECT * FROM daily_issues WHERE day=?', (day,)).fetchone()
        if row['state'] == 'published':
            return
        count, pending, failed, n_papers = db.execute("""SELECT count(*),sum(brief_state IN ('writing','queued')),
            sum(brief_state='failed'),sum(kind='paper') FROM daily_items WHERE day=?""", (day,)).fetchone()
        collected = all(s == 'ready' for s in papers)
        paper = ('ready' if n_papers else 'none') if collected else 'failed' if 'failed' in papers else 'waiting'
        cutoff = at.hour >= (9 if paper == 'none' else 11)
        available = count and count > pending + failed
        selected = row['selected']
        if not selected and available and not pending and (checked and collected or cutoff):
            selected = daily_work.schedule_features(db, day)
        sources_ready = checked and collected and other
        complete = bool(count and selected and sources_ready and not pending and not failed)
        # On a cold start after the deadline, probe all feeds before sending an empty digest.
        send = not row['published_at'] and ((cutoff and (checked or available)) or (paper == 'ready' and complete))
        notes = []
        if paper == 'failed':
            notes.append('部分论文来源暂时读不到，正在重试。')
        elif paper == 'waiting':
            notes.append('还在等今天的论文公告。')
        if not other:
            notes.append('项目或资讯还在收集。')
        if pending:
            notes.append('短评和摘要还在补。')
        elif available and not selected:
            notes.append('正在复评本期精选。')
        if failed:
            notes.append('部分短评和摘要未能写完。')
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


def _publication(feeds, at, trial, new_papers, held_over):
    """An older, dated listing is positive evidence of a wait, unlike a failed read."""
    noon = not trial and at.hour >= 12
    papers = {k.split('/',2)[2]:f['state'] for k,f in feeds.items()
              if k.startswith('feed/paper/') and not f.get('late')}
    waiting = 'waiting' in papers.values()
    failed = [name for name,state in papers.items() if state=='failed']
    notes = []
    # arXiv's feed rolls over at 13:00 in Beijing, so an edition usually runs on
    # papers held over from the day before. Those readers are not missing anything.
    if waiting and not noon and 'ready' in papers.values():
        notes.append('还在等部分分类的公告。')
    elif held_over:
        pass
    elif waiting and not noon:
        notes.append('arXiv 今天还没有发布新公告。')
    elif waiting and not new_papers:
        notes.append('arXiv 今天没有发布新公告。')
    if failed:
        notes.append('、'.join(failed)+' 暂时读不到。')
    if any(s in ('new','paging') for s in papers.values()) or (waiting and not noon):
        state = 'waiting'
    elif failed and len(failed)==len(papers):
        state = 'failed'
    else:
        state = 'ready' if papers and new_papers else 'none'
    # At noon one unavailable blog or search cannot keep a whole edition
    # open. A specifically pending HF date still needs its official reply.
    pending = set()
    for key, feed in feeds.items():
        if key.startswith('feed/paper/') or feed['state']=='ready':
            continue
        if noon and key not in RECENT_PAPER_FEEDS and feed['state']=='failed':
            prefix = key.rsplit('/',1)[0]+'/'
            if any(k.startswith(prefix) and f['state']=='ready' for k,f in feeds.items()):
                continue
        pending.add(key)
    if pending & RECENT_PAPER_FEEDS:
        notes.append('近期论文还在收集。')
    if pending - RECENT_PAPER_FEEDS:
        notes.append('部分项目或资讯来源还在收集。')
    return state, not pending and state in ('ready','none'), notes


def close_old(path, at, day=None, *, apply=True):
    """Close one past, public edition without touching its articles, accounting or push receipts."""
    today, now = at.date().isoformat(), int(at.timestamp())
    if day is not None and (not daily.valid_day(day) or day>=today):
        raise ValueError('只能收尾已经过去的正式期次。')
    query = """SELECT day FROM daily_issues d WHERE day<? AND (? IS NULL OR day=?)
        AND curated=1 AND rehearsal=0 AND state='partial' AND published_at IS NOT NULL
        AND NOT EXISTS(SELECT 1 FROM daily_items WHERE day=d.day AND brief_state='writing'
            AND due>? AND json_extract(assessment,'$.hold') IS NULL) ORDER BY day LIMIT 1"""
    args = (today,day,day,now)
    with connect(path) as db:
        if not db.execute(query,args).fetchone():
            return ''
    with connect(path, write=apply) as db:
        issue = db.execute(query,args).fetchone()
        if not issue:
            return ''
        date = issue['day']
        stats = daily_review.stats(db,date)
        if apply:
            daily_review.settle_candidates(db,date)
            db.execute("""UPDATE daily_items SET stage='failed',brief_state='failed',due=0,
                          assessment=CASE WHEN json_extract(assessment,'$.hold') IS NOT NULL
                            THEN json_set(assessment,'$.held_stage',stage) ELSE assessment END
                          WHERE day=? AND stage='edit'""",(date,))
            db.execute("""UPDATE daily_issues SET state='published',selected=1,notice='',
                paper_state=CASE WHEN paper_state='waiting' THEN 'none' ELSE paper_state END,
                push=CASE WHEN push IN ('waiting','queued') THEN 'off' ELSE push END WHERE day=?""",(date,))
        return (f"{date} {'已收尾' if apply else '预览'}，保留 {stats['accepted'] or 0} 篇简读，"
                f"已入选未写完 {(stats['failed'] or 0)+(stats['editing'] or 0)} 篇，不补发。")


def publish_reviewed(path, day, at, start, feeds, notify, trial):
    """Real feeds publish admitted items only. Late evidence may update a page, never re-arm the push."""
    checked = all(f['state']!='new' for f in feeds.values())
    with connect(path) as db:
        row = db.execute('SELECT * FROM daily_issues WHERE day=?',(day,)).fetchone()
        if row and row['state']=='published':
            return
        stats = daily_review.stats(db, day)
    paper_state, complete_sources, notes = _publication(feeds, at, trial, stats['new_papers'],
                                                         (stats['papers'] or 0)>(stats['new_papers'] or 0))
    early = row and bool(row['published_at'])
    done = complete_sources and daily_review.finished(stats)
    # No arXiv release on weekends. If a confirmed empty listing arrived in summer, wait for 09:00.
    cutoff = start+timedelta(minutes=40) if paper_state!='none' else at.replace(hour=9,minute=0,second=0,microsecond=0)
    ready = done and (at>=start if paper_state!='none' else at>=cutoff)
    send = not early and (ready or (at>=cutoff and checked))
    if trial:
        # A daytime rehearsal has no deadline. Never publish a partial intake just because it is past 09:00.
        grouped_trial = checked and all(f['state']!='paging' for f in feeds.values())
        send = not early and grouped_trial and not stats['pending']
    if stats['stopped']:
        notes.append('本期写作额度不足，已保留完成的简读。' if stats['accepted'] else '本期写作额度不足。')
    if stats['pending']:
        notes.append(daily_review.IN_PROGRESS)
    if stats['failed'] and stats['failed'] > stats['stopped']:
        notes.append('部分原文未取得或简读未通过核对。')
    state = ('published' if done else 'partial') if early or send else 'writing' if stats['n'] else 'waiting'
    notice = ''.join(notes)
    # The final vote waits for the whole intake, unless the deadline needs its last eight minutes.
    # A successful empty listing can be revisited without holding up votes on other stories.
    grouped = checked and all(f['state'] in ('ready','failed','recheck') for f in feeds.values())
    window = 2 if at>=cutoff-FINAL_REVIEW_LEAD else int(grouped)
    if trial:
        window = int(grouped_trial)
    values = (state,paper_state,notice,complete_sources,window)
    if row and not send and values==(row['state'],row['paper_state'],row['notice'],row['sources_ready'],row['final_window']):
        return
    with connect(path,write=True) as db:
        db.execute('INSERT OR IGNORE INTO daily_issues(day,curated,rehearsal) VALUES(?,1,?)',(day,bool(trial)))
        # A just-delivered brief can bring a new repository into this edition.
        if state == 'published':
            if not daily_review.finished(daily_review.stats(db,day)):
                return
            daily_review.settle_candidates(db, day)
        db.execute("""UPDATE daily_issues SET state=?,paper_state=?,notice=?,sources_ready=?,final_window=?,selected=?
                      WHERE day=? AND state<>'published'""",(*values,done,day))
        if send:
            # Publish progress on the web even during an outage. Only the first
            # notification can wait, and only if it was enabled at publication.
            push = 'queued' if complete_sources or stats['accepted'] or stats['held'] else 'waiting'
            db.execute("""UPDATE daily_issues SET published_at=?,push=CASE WHEN rehearsal=0 AND ? THEN ? ELSE 'off' END
                          WHERE day=? AND published_at IS NULL""",(at.isoformat(timespec='seconds'),notify,push,day))


def step(path, collector, config, channel, at=None):
    at = (at or datetime.now(daily.BEIJING)).astimezone(daily.BEIJING)
    trial = config.get('rehearsal_day')
    day = trial or at.date().isoformat()
    if trial:
        start = at-timedelta(minutes=5)
        closed = datetime.fromisoformat(trial).weekday()>=5 or trial in config.get('no_papers',())
        anchor = None if closed else start
    else:
        anchor = opening(at,config)
        start = anchor or at.replace(hour=9,minute=0,second=0,microsecond=0)
    if not trial and close_old(path,at):
        return True
    if at < start-timedelta(minutes=45):
        return daily_work.prepare_one(path,collector.read) or daily_review.prepare(path,collector)
    feeds = _sources(path,day,anchor is None)
    notify = bool(config.get('pages',True) and channel and 'daily' in channel.enabled and not trial)
    publish_reviewed(path,day,at,start,feeds,notify,trial)
    if daily_work.prepare_one(path,collector.read):
        return True
    if _collect(path,collector,at,anchor,feeds,rehearsal=bool(trial)):
        return True
    return daily_review.prepare(path,collector)


def _headline(raw, limit):
    from .dingtalk_tasks import _plain
    # Only our own delimiters are Markdown. Never turn an external title into a mention or a link.
    clean = re.sub(r'(?<=[一-鿿]),|,(?=[一-鿿])', '，', _plain(clean_text(raw)))
    clean = re.sub(r'(?i)\b[a-z0-9-]+(?:\.[a-z0-9-]+)*\.[a-z]{2,}(?:/\S*)?', '…', clean)
    clean = re.sub(r'[\[\]()<>!#*_~|\\\x60&:$]', lambda m: chr(ord(m[0])+0xfee0), clean)
    if len(clean) <= limit:
        return clean
    stop = max(clean.rfind(c, 0, limit) for c in '。！？')
    return clean[:stop+1] if stop >= 6 else clean[:limit-1]+'…'


def _bulletin(db, day, origin):
    site_origin(origin)
    issue = daily.issue(db, day)
    counts = issue['counts']
    when = datetime.fromisoformat(day)
    weekday = '一二三四五六日'[when.weekday()]
    heading = f'【結 YUI】实验室早报 · {when.month} 月 {when.day} 日 周{weekday}'
    parts = [heading]
    rows = [dict(r) for r in db.execute("""SELECT id,kind,title_zh,summary,featured FROM daily_items
        WHERE day=? AND brief_state='ready' AND stage IN ('selected','legacy')
        ORDER BY featured DESC,score DESC,review_order,id""", (day,))]
    selected = daily.picks(rows)
    if len(selected) < 5:
        selected += [row for row in rows if row not in selected][:5-len(selected)]
    for row in selected:
        title = _headline(row['title_zh'], 80)
        summary = _headline(row['summary'], 40)
        parts.append(f"[{title}]({origin}/daily/item/{row['id']})　{summary}")
    parts.append(f"论文 {counts['paper']} 篇 · GitHub {counts['github']} 个 · 资讯 {counts['news']} 条")
    notes = []
    if issue['paper_state'] == 'none':
        if rows and not counts['paper'] and issue['state'] == 'published':
            notes.append('今天没有新论文')
        elif not counts['paper']:
            notes.append('arXiv 今天没有新论文公告')
    elif issue['paper_state'] != 'ready':
        notes.append('论文还在补')
    if not rows:
        # Recheck the private queue at delivery. A zero visible count says nothing about review.
        stats = daily_review.stats(db,day)
        pending, failed, stopped = stats['pending'], stats['failed'], stats['stopped']
        held = daily.unfinished_notice(db, day)
        if pending:
            notes.append('部分简读还在审稿')
        if stopped:
            notes.append('部分简读已暂停')
        if failed and failed > stopped:
            notes.append('部分原文未取得或简读未通过核对')
        if held:
            notes.append(held)
        if not (held or pending or failed):
            if issue['state']=='published':
                notes.append('今天没有特别值得看的')
            elif issue['state']=='partial':
                notes.append('部分内容待补，请在网页查看进度')
    elif issue['state'] == 'partial':
        notes.append('部分内容待补，请在网页查看进度')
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
                AND rehearsal=0 AND due<=? AND (push='queued' OR (push='waiting' AND
                    (state='published' OR EXISTS (
                        SELECT 1 FROM daily_items i WHERE i.day=daily_issues.day AND
                        ((i.stage='selected' AND i.brief_state='ready') OR
                         (i.stage='edit' AND i.brief_state IN ('queued','writing') AND json_extract(i.assessment,'$.hold') IS NOT NULL))
                    ))))"""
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
