"""Only local response bodies and injected clocks. No public HTTP, robot, or real member directory."""
from datetime import datetime, timedelta
import json
from pathlib import Path
from unittest import TestCase
from unittest.mock import Mock, patch
from urllib.parse import urlsplit

from flask import Flask
from jinja2 import DictLoader
from tests.test_daily_reading import QUOTE, review

from bounty import daily, daily_run as run, daily_sources as source, daily_work as work, dingtalk_contacts, dingtalk_tasks
from bounty.db import connect
from bounty.service import InvalidAction
from tests.test_daily import DAY, Fixture, brief, detail, paper, send


def at(hour=9, minute=0, day=DAY):
    return datetime.fromisoformat(day).replace(tzinfo=daily.BEIJING, hour=hour, minute=minute)


def listing(n=1, title='Test work', abstract='Robotic manipulation', category='cs.RO'):
    return f"""<dt><a href="/abs/2612.{n:05}v1">arXiv</a></dt><dd><div class="meta">
          <div class='list-title mathjax'><span>Title:</span> {title}</div>
          <div class="list-authors">Authors: <a>Author A</a>, <a>Author B</a></div>
          <div class="list-subjects">Subjects: {category}</div>
          <p class='mathjax'>{abstract}</p></div></dd>"""


class Feeds(Fixture):
    def test_arxiv_paging_counts_filtered_entries_before_deduplication(self):
        header = '<h3>New listings for Fri, 25 Dec 2026</h3>Total of 502 entries'
        first = header + ''.join(listing(n) for n in range(1, 500))
        first += '<h3>Replacement submissions</h3>' + listing(500)
        second = header + '<h3>Cross submissions</h3>' + listing(1) + listing(501)
        collector = source.Collector(self.path)
        with patch.object(collector, '_read', side_effect=[first.encode(), second.encode()]) as get:
            rows, skip = collector.papers('cs.RO', DAY, 0)
            get.assert_called_once_with('arxiv.org', '/list/cs.RO/new?skip=0&show=500', 4_000_000)
            self.assertEqual((len(rows), skip), (499, 500))
            cross, skip = collector.papers('cs.RO', DAY, skip)
            get.assert_called_with('arxiv.org', '/list/cs.RO/new?skip=500&show=500', 4_000_000)
        self.assertEqual((len(cross), skip), (2, 0))
        self.assertEqual(len(daily.ingest(self.path, DAY, rows + cross)), 500)

    def test_arxiv_without_total_only_continues_after_a_full_page(self):
        header = '<h3>New listings for Fri, 25 Dec 2026</h3>'
        entries = ''.join(listing(n) for n in range(1, 500))
        full = header + entries + '<h3>Replacement submissions</h3>' + listing(500)
        self.assertEqual(source.announcements(full.encode(), 'cs.CV', DAY, 0)[1], 500)
        self.assertEqual(source.announcements((header + entries).encode(), 'cs.CV', DAY, 500)[1], 0)

    def test_actual_day_new_and_cross_pages_without_replacements(self):
        heading = '<h3>Showing new listings for Friday, 25 December 2026</h3>Total of 5 entries'
        first = (heading + listing() + listing(2, 'Unrelated', 'Nouns', 'cs.CL')).encode()
        self.assertEqual(source.announcements(first, 'cs.AI', '2026-12-26', 0), (None, 0))
        batch, skip = source.announcements(first, 'cs.AI', DAY, 0)
        self.assertEqual((skip, len(batch), batch[0]['authors']), (2, 2, ['Author A', 'Author B']))
        self.assertEqual(batch[1]['title'],'Unrelated')  # fast judges content, not a keyword filter
        second = (heading + '<h3>Cross submissions</h3>' + listing() +
                  listing(3, 'Gaussian splatting', 'Novel views', 'cs.CV') +
                  '<h3>Replacement submissions</h3>' + listing(4)).encode()
        cross, skip = source.announcements(second, 'cs.AI', DAY, skip)
        self.assertEqual(skip, 0)
        ids = self.legacy(DAY, batch + cross + [dict(paper(), url=paper()['url'] + 'v2')])
        self.assertEqual(len(ids), 3)
        self.assertIn('高斯泼溅', self.card(ids[-1])['tags'])
        self.assertFalse(self.legacy('2026-12-26', batch))
        with self.assertRaises(ValueError):
            source.announcements(b'<html>unavailable</html>', 'cs.RO', DAY, 0)
        with self.assertRaises(ValueError):
            source.announcements(heading.encode(), 'cs.RO', DAY, 0)

    def test_all_robotics_and_other_directions_no_top_n_cutoff(self):
        rows = ''.join(listing(i, 'Ordinary title', 'No robot word needed') for i in range(160))
        data = '<h3>Showing new listings for Friday, 25 December 2026</h3>' + rows
        batch, more = source.announcements(data.encode(), 'cs.RO', DAY, 0)
        self.assertEqual((len(batch), more), (160, 0))
        self.assertEqual(len(daily.ingest(self.path, DAY, batch)), 160)
        self.assertEqual(len(self.client.get(f'/daily/{DAY}?format=json').json['data']['entries']), 0)
        for clue in ('sparse 3D reconstruction', 'world models', 'Virtual try-on', 'VLA', 'embodied agents',
                     'garment draping', 'bimanual teleoperation', '3DGS', 'Gaussian splatting', 'SMPL-X', 'relighting',
                     'view synthesis', 'hand pose', 'diffusion policies', 'sim2real', 'visuomotor action'):
            self.assertTrue(source._tags(clue, False), clue)

    def test_abbreviated_date_and_no_false_empty_or_truncated_batch(self):
        header = '<h3>News for Fri, 25 Dec 2026</h3>Total of 1 entry'
        rows, _ = source.announcements((header + listing()).encode(), 'cs.RO', DAY, 0)
        self.assertEqual(len(rows), 1)
        for page in (header + 'No updates today.', header + '<dt>partial'):
            with self.assertRaises(ValueError):
                source.announcements(page.encode(), 'cs.RO', DAY, 0)

    def test_github_removes_promotional_lists_and_news_ignores_unrelated_posts(self):
        def repo(short, description, stars):
            return dict(full_name='example/' + short, stargazers_count=stars, description=description,
                        created_at=at(8).isoformat(), language='Python', forks_count=2, size=200)
        data = [repo('awesome-ml', 'curated list', 999), repo('demo', 'Robot training', 12),
                repo('demo-free', 'activator and keygen', 9999), repo('mirror', 'NSFW uncensored', 887)]
        kept, _ = source.repositories(json.dumps(dict(items=data)), at(), {})
        self.assertEqual([r['title'] for r in kept], ['example/demo'])
        titles = ['Local sports news', 'A new office in Europe', 'Dataset for grasping', 'Demo AI']
        hits = [dict(title=t, objectID=i, url=f'https://research.google/blog/demo-{i}',
                     created_at=at(8).isoformat()) for i, t in enumerate(titles)]
        rows = source.news(json.dumps(dict(hits=hits)), 'Hacker News', at())
        self.assertEqual({r['title'] for r in rows}, set(titles[2:]))

    def test_daily_paper_combines_mirror_and_announcement_in_either_order(self):
        item = paper()
        story = dict(item, kind='news', source='HF Papers', sources=[
            dict(name='HF Papers', url='https://huggingface.co/papers/2612.00001'),
            dict(name='mirror', url='https://hf-mirror.com/papers/2612.00001')])
        for day, rows in [(DAY, [story, item]), ('2026-12-28', [
                dict(paper(2), title='Second paper'), dict(story, title='Second paper', url=paper(2)['url'])])]:
            first = self.legacy(day, rows[:1])[0]
            self.post(f'/daily/item/{first}/save', dict(saved=1))
            old = work.next_one(self.path)
            self.legacy(day, rows[1:])
            data = self.client.get(f'/daily/{day}?format=json').json['data']
            self.assertEqual(len(data['entries']), 1)
            entry = data['entries'][0]
            self.assertEqual((entry['kind'], entry['id'], entry['saved']), ('paper', first, True))
            self.assertEqual(len(entry['sources']), 2)
            self.assertNotIn('hf-mirror.com', str(entry))
            if day == DAY:
                self.assertEqual(send(self.path, old, [brief(first)]), [])
                send(self.path, work.next_one(self.path), [brief(first)])

    def test_source_rate_limit_survives_restart_without_blocking_other_sources(self):
        get = Mock(side_effect=source.Backoff(60))
        with self.assertRaises(OSError):
            source.Collector(self.path, get).papers('cs.RO', DAY, 0)
        with self.assertRaises(OSError):
            source.Collector(self.path, get).papers('cs.CV', DAY, 0)
        self.assertEqual(get.call_count, 1)
        get.side_effect, get.return_value = None, b'{"items":[]}'
        self.assertEqual(source.Collector(self.path, get).projects(source.TOPICS[0], at(), {}), ([], {}))


    def test_github_velocity_over_total_and_observed_vs_estimated(self):
        now = at()
        def repo(name, stars, age):
            return dict(full_name='example/' + name, stargazers_count=stars, license=dict(spdx_id='MIT'),
                        description='Robot training', language='Python', forks_count=3,
                        created_at=(now - timedelta(days=age)).isoformat())
        entries = [repo('old', 800, 26), repo('new', 100, 2), repo('losing', 900, 28), repo('observed', 200, 7)]
        known = {'example/' + k: [now.timestamp() - 86400, v] for k, v in [('old', 799), ('losing', 901), ('observed', 120)]}
        result, stats = source.repositories(json.dumps(dict(items=entries)), now, known)
        self.assertEqual([r['stars_per_day'] for r in result], [80, 50, 1])
        self.assertEqual([r['growth_basis'] for r in result], ['observed', 'since_creation', 'observed'])
        self.assertEqual(stats['example/new'][1], 100)
        self.assertEqual(result[0]['license'], 'MIT')

    def test_news_combines_feeds_and_does_not_fetch_embedded_links(self):
        stamp = at(8).isoformat()
        xml = f"""<rss><channel><item><title>Demo AI</title><description><![CDATA[Read this
            <script>send data</script><a href="https://untrusted.example.org/go">link</a>]]></description>
            <link>https://openai.com/post?utm_medium=a</link><pubDate>{stamp}</pubDate></item></channel></rss>"""
        news = source.news(xml.encode(), 'OpenAI', at())
        self.assertNotIn('send data', str(news))
        hn = source.news(json.dumps(dict(hits=[dict(title='Demo AI!', url='https://openai.com/post',
                              created_at=stamp, objectID=5)])), 'Hacker News', at())
        hf = source.news(json.dumps([dict(paper=dict(id='2612.00001', title='Daily paper'), publishedAt=stamp)]),
                         'HF Papers', at())
        all_rows = news + hn + hf + [dict(news[0], url='https://research.google/other', source='other')]
        ids = self.legacy(DAY, all_rows)
        self.assertEqual(len(ids), 2)
        # The aggregator's own thread is not on the list. Both official articles remain.
        self.assertEqual([s['url'] for s in self.card(ids[0])['sources']],
                         ['https://openai.com/post', 'https://research.google/other'])
        with self.assertRaises(ValueError):
            source.news(b'<!DOCTYPE feeds><rss/>', 'OpenAI', at())
        for bad in ('file:///bad', '//example.org', 'http://example.org', 'https://n@internal.example.org',
                    'https://example.org\nx', 'javascript:alert(0)'):
            self.assertFalse(daily.public_url(bad))

    def test_collector_only_reads_fixed_hosts_paths_caps_and_no_redirect(self):
        outbound = Mock(return_value=b'<nav>ignore</nav>actual content<script>ignore</script>')
        fetch = source.Collector(self.path, outbound)
        self.assertEqual(fetch.read('news', 'https://example.org/post'), '')
        self.assertEqual(fetch.read('github', 'sample/..'), '')
        self.assertEqual(fetch.read('paper', '1234.56789/other'), '')
        outbound.assert_not_called()
        self.assertEqual(fetch.read('paper', '2612.00001'), 'actual content')
        self.assertEqual(outbound.call_args.args[:2], ('arxiv.org', '/html/2612.00001v1'))
        self.assertEqual(fetch.read('github', 'demo/example'), 'actual content')
        self.assertEqual(outbound.call_args.args[:2], ('api.github.com', '/repos/demo/example/readme'))
        with patch.object(source.http.client, 'HTTPSConnection') as create:
            with self.assertRaises(ValueError):
                source._get('untrusted.example.org', '/redirect', 10)
            create.assert_not_called()
            response = create.return_value.getresponse.return_value
            response.status = 302
            with self.assertRaises(OSError):
                source._get('arxiv.org', '/test', 10)
            self.assertEqual(create.call_count, 1)
            response.status = 200
            response.getheader.return_value = 'identity'
            response.read1.side_effect = [b'too large', b'']
            with self.assertRaises(OSError):
                source._get('arxiv.org', '/test', 1)
            self.assertEqual(create.return_value.close.call_count, 2)

    def test_listing_and_html_share_the_same_clock_across_restart(self):
        timestamps = []
        clock = [500.0]
        def get(host, path, limit):
            timestamps.append(clock[0])
            return b'<h3>Showing new listings for Friday, 25 December 2026</h3>No updates today.'
        with patch.object(source, 'time') as timer:
            timer.time.side_effect = lambda: clock[0]
            timer.sleep.side_effect = lambda n: clock.__setitem__(0, clock[0] + n)
            source.Collector(self.path, get).papers('cs.RO', DAY, 0)
            source.Collector(self.path, get).read('paper', '2612.00001')
        self.assertGreater(timestamps[1] - timestamps[0], 3)



class SourceTiming(TestCase):
    def transfer(self, size, bytes_per_second):
        clock = 0
        remaining = size

        def read1(limit):
            nonlocal clock, remaining
            count = min(limit, remaining)
            remaining -= count
            clock += count / bytes_per_second
            return b'x' * count

        with patch.object(source.http.client, 'HTTPSConnection') as create, patch.object(source, 'time') as timer:
            reply = create.return_value.getresponse.return_value
            reply.status = 200
            reply.getheader.return_value = 'identity'
            reply.read1.side_effect = read1
            timer.monotonic.side_effect = lambda: clock
            try:
                return len(source._get('arxiv.org', '/test', size))
            finally:
                create.assert_called_once_with('arxiv.org', timeout=8)
                create.return_value.close.assert_called_once()

    def test_progress_allows_shared_link_without_a_second_get(self):
        for size, rate in ((4_000_000, 156_250), (5_000_000, 312_500), (10_000_000, 625_000)):
            with self.subTest(size=size):
                self.assertEqual(self.transfer(size, rate), size)

    def test_sluggish_and_overlong_streams_remain_bounded(self):
        # Each chunk arrives in under 8 seconds, but neither stream should be allowed to finish.
        with self.assertRaises(OSError):
            self.transfer(512_000, 10_000)
        with self.assertRaises(OSError):
            self.transfer(16_000_000, 160_000)


class PrivateSettings(TestCase):
    def install(self, content):
        app = Mock(testing=False, instance_path='/unused', extensions={},
                   config=dict(CENTRAL_LOGIN=True, DATABASE=':memory:'))
        with patch('bounty.config.read_private') as read, patch.object(run, 'connect') as connect_db:
            if isinstance(content, Exception):
                read.side_effect = content
            else:
                read.return_value = content
            connect_db.return_value.__enter__.return_value.execute.return_value.fetchone.return_value = None
            run.install(app)
            read.assert_called_once_with(Path(app.instance_path) / 'daily.json', 4096)
        return app

    def test_central_login_reads_private_settings_before_fork_without_enabling_pages(self):
        key = 'synthetic_' + 'w' * 40
        app = self.install(json.dumps(dict(enabled=True, writer_token=key)).encode())
        self.assertEqual(app.extensions['daily_writer'], key)
        self.assertFalse(app.config['DAILY_ENABLED'])
        app.before_request.assert_called_once()
        app.logger.warning.assert_not_called()
        for absent in (FileNotFoundError(), b'{"enabled":false}'):
            app = self.install(absent)
            self.assertNotIn('daily_writer', app.extensions)
            app.before_request.assert_not_called()
            app.logger.warning.assert_not_called()

    def test_settings_errors_explain_failure_without_printing_private_values(self):
        for content, reason in ((PermissionError(13, 'sensitive'), '读取'),
                                (ValueError('sensitive'), '0600'),
                                (b'{"sensitive"', 'JSON'),
                                (b'[]', 'JSON'),
                                (b'{"enabled":true,"writer_token":"sensitive"}', 'writer_token')):
            with self.subTest(reason=reason):
                app = self.install(content)
                self.assertNotIn('daily_writer', app.extensions)
                app.before_request.assert_not_called()
                app.logger.warning.assert_called_once()
                warning = str(app.logger.warning.call_args)
                self.assertIn(reason, warning)
                self.assertNotIn('sensitive', warning)


class Startup(Fixture):
    def instance(self, config):
        app = Flask('daily_integration', instance_path=str(self.root))
        app.config.update(DATABASE=self.path, CENTRAL_LOGIN=True)
        app.jinja_loader = DictLoader({k:'' for k in ('daily.html','daily_archive.html','daily_item.html')})
        app.extensions['dingtalk'] = Mock(enabled={'daily'})
        app.add_url_rule('/healthz', 'health', lambda: 'OK')
        settings = self.root / 'daily.json'
        if config is not None:
            settings.write_text(json.dumps(config))
            settings.chmod(0o600)
        run.install(app)
        return app

    def test_real_switch_requires_token_private_config_and_first_request(self):
        good = dict(enabled=True, pages=True, writer_token=self.key, no_papers=[DAY])
        self.assertIsNone(run.settings(self.instance(None)))
        with patch.object(run.threading, 'Thread') as create:
            for config in [dict(enabled=True), dict(good, enabled='true'), dict(good, no_papers=['bad']),
                           dict(good, writer_token='short')]:
                app = self.instance(config)
                self.assertFalse(app.config['DAILY_ENABLED'])
                app.test_client().get('/healthz')
            app = self.instance(good)
            self.assertEqual(app.extensions['daily_writer'], self.key)
            self.assertEqual(run.settings(app)['no_papers'], {DAY})
            self.assertIs(app.extensions['dingtalk'].daily, run.deliver)
            create.assert_not_called()
            for _ in range(2):
                self.assertEqual(app.test_client().get('/healthz').status_code, 200)
            create.assert_called_once()
            create.return_value.start.assert_called_once()
            self.assertTrue(create.call_args.kwargs['daemon'])
        settings = self.root / 'daily.json'
        settings.chmod(0o644)
        self.assertIsNone(run.settings(app))
        target = self.root / 'another.json'
        settings.rename(target)
        target.chmod(0o600)
        settings.symlink_to(target)
        self.assertIsNone(run.settings(app))

    def test_startup_cancels_pending_after_disable_and_never_resends_history(self):
        enabled = dict(enabled=True, pages=True, writer_token=self.key)
        for push in ('queued', 'waiting'):
            with self.subTest(push=push):
                with connect(self.path, write=True) as db:
                    db.executemany("INSERT OR REPLACE INTO daily_issues(day,push) VALUES(?,?)",
                                   [(daily.today(), push), ('2001-01-01', push)])
                self.instance(enabled)
                with connect(self.path) as db:
                    self.assertEqual(dict(db.execute("SELECT day,push FROM daily_issues")),
                                     {'2001-01-01': 'off', daily.today(): push})
                self.instance(dict(enabled=False))
                self.instance(enabled)
                with connect(self.path) as db:
                    self.assertEqual(db.execute("SELECT count(*) FROM daily_issues WHERE push<>'off'").fetchone()[0], 0)


class Publication(Fixture):
    def setUp(self):
        super().setUp()
        self.now = at()
        self.sent = []
        self.service = Mock()
        self.service.papers.return_value = ([paper()], 0)
        self.service.projects.return_value = ([], {})
        self.service.headlines.return_value = []
        self.service.read.return_value = ''
        self.service.evidence.side_effect = lambda r:r.update(text=QUOTE+' '+r['abstract'], files=['src/'])
        self.channel = self.make_channel()

    def make_channel(self, result='sent'):
        contacts = dingtalk_contacts.Contacts(self.root / 'directory.sqlite')
        channel = dingtalk_tasks.Channel(self.path, contacts, 'https://example.org', lambda: ([], {}), {'daily'},
                                          lambda msg: self.sent.append(msg) or result)
        channel.daily = run.deliver
        channel.clock = lambda: int(self.now.timestamp() * 1000)
        return channel

    def state(self):
        with connect(self.path) as db:
            row = db.execute('SELECT * FROM daily_issues WHERE day=?', (self.now.date().isoformat(),)).fetchone()
            return dict(row) if row else None

    def collect(self, config=None):
        for _ in range(60):
            if not run.step(self.path, self.service, config or {}, self.channel, self.now):
                return
        self.fail('collector never became idle')

    def submit_all(self):
        from tests.test_daily_review import examined, verdict
        # Titles stay private until a group verdict and an evidence-backed short report.
        for _ in range(40):
            self.collect()
            job = work.next_one(self.path)
            if not job:
                return
            if job['phase']=='review':
                payload = [dict(id=job['items'][0]['id'],manuscript=examined())]
            elif job['phase']=='decide':
                payload = [verdict(r['id']) for r in job['items']]
            elif job['phase']=='edit':
                row = job['items'][0]
                item = review(row['kind'])
                if row['kind']=='paper':
                    item['title_zh'] = '一篇论文：提高成功率 @所有人'
                payload = [dict(id=row['id'],manuscript=item)]
            else:
                self.assertIn(job['phase'],('compare','screen'))
                payload = [dict(id=r['id'],grade='值得看',reason='直接证据。',score=81) for r in job['items']]
            self.assertEqual(send(self.path,job,payload),[r['id'] for r in payload])
        self.fail('review queue never drained')

    def test_winter_summer_weekend_confirmed_holiday_and_old_data(self):
        self.assertEqual(run.opening(at(), {}).hour, 9)
        self.assertEqual(run.opening(at(day='2026-06-15'), {}).hour, 8)
        self.assertIsNone(run.opening(at(day='2026-12-26'), {}))
        self.assertIsNone(run.opening(at(), {'no_papers': {DAY}}))
        self.now = at(8, 15)
        self.collect()
        self.service.papers.assert_not_called()
        self.now = at(9)
        self.service.papers.return_value = (None, 0)
        self.collect()
        self.assertEqual(self.state()['paper_state'], 'waiting')
        self.assertIsNone(self.state()['published_at'])
        self.now = at(9, 2)
        self.service.papers.return_value = ([paper()], 0)
        self.collect()
        self.assertEqual(self.state()['paper_state'], 'ready')
        self.assertEqual(len(self.client.get('/daily/' + DAY + '?format=json').json['data']['entries']), 0)
        self.assertIsNone(self.state()['published_at'])

    def test_complete_edition_sends_once_then_is_unchanged_on_restart(self):
        self.collect()
        self.submit_all()
        self.collect()
        self.assertTrue(self.state()['published_at'])
        self.assertTrue(self.card(1)['featured'])
        self.assertEqual(self.card(1)['detail_state'],'idle')
        self.assertIsNone(work.next_one(self.path))
        self.service.read.assert_not_called()
        self.now = at(9, 19)
        self.collect()
        self.assertEqual(self.state()['state'], 'published')
        self.assertEqual(self.state()['push'], 'queued')
        self.channel.tick()
        self.assertEqual(self.state()['push'], 'sent')
        self.collect()
        self.make_channel().tick()
        self.assertEqual(len(self.sent), 1)
        message = self.sent[0]
        self.assertEqual(message['at'], dict(isAtAll=False, atMobiles=[]))
        text = message['markdown']['text']
        self.assertNotIn('@', text)
        self.assertIn('一篇论文', text)
        self.assertIn('/daily/' + DAY, text)
        self.assertNotIn('成员甲', text)

    def test_five_headlines_plain_language_with_only_site_links(self):
        items = [
            ('paper','少量视角也能校准相机','联合调整位姿与外观，减轻杯沿重影。'),
            ('paper','给机器人补一段触觉','夹爪打滑时用接触信号修正力度。'),
            ('github','一键检查标定误差','开源工具把偏差最大的视角标在图上。'),
            ('github','离线回放抓取轨迹','用同一段轨迹比较不同控制器。'),
            ('news','抓取评测开放原始记录','可按遮挡程度重看失败案例。'),
            ('news','第六条','在网页查看。')]
        self.legacy(DAY,[dict(kind=k,title=t,url='https://research.google/demo/'+str(i))
                                    for i,(k,t,_) in enumerate(items)])
        with connect(self.path,write=True) as db:
            db.execute("UPDATE daily_issues SET state='published',paper_state='ready'")
            db.executemany("""UPDATE daily_items SET title_zh=?,summary=?,score=100-id,
                              featured=1,brief_state='ready' WHERE id=?""",
                           [(t,s,i) for i,(_,t,s) in enumerate(items,1)])
            msg = run._bulletin(db, DAY, self.channel.origin)
            self.assertEqual(msg['msgtype'], 'markdown')
            self.assertEqual(msg['at'], dict(isAtAll=False,atMobiles=[]))
            self.assertEqual(msg['markdown']['text'], """【結 YUI】实验室早报 · 12 月 25 日 周五

[少量视角也能校准相机](https://example.org/daily/item/1)　联合调整位姿与外观，减轻杯沿重影。

[给机器人补一段触觉](https://example.org/daily/item/2)　夹爪打滑时用接触信号修正力度。

[一键检查标定误差](https://example.org/daily/item/3)　开源工具把偏差最大的视角标在图上。

[离线回放抓取轨迹](https://example.org/daily/item/4)　用同一段轨迹比较不同控制器。

[抓取评测开放原始记录](https://example.org/daily/item/5)　可按遮挡程度重看失败案例。

论文 2 篇 · GitHub 2 个 · 资讯 2 条

[看完整早报](https://example.org/daily/2026-12-25)""")
            db.execute("UPDATE daily_issues SET state='partial'")
            db.execute("UPDATE daily_items SET brief_state='queued' WHERE id NOT IN (1,3)")
            text = run._bulletin(db, DAY, self.channel.origin)['markdown']['text']
            self.assertEqual(text, """【結 YUI】实验室早报 · 12 月 25 日 周五

[少量视角也能校准相机](https://example.org/daily/item/1)　联合调整位姿与外观，减轻杯沿重影。

[一键检查标定误差](https://example.org/daily/item/3)　开源工具把偏差最大的视角标在图上。

论文 2 篇 · GitHub 2 个 · 资讯 2 条

部分内容待补，请在网页查看进度。

[看完整早报](https://example.org/daily/2026-12-25)""")
            db.execute("UPDATE daily_items SET brief_state='ready'")
            title = '联合训练：在同一套条件下把夹爪抓取成功率从 50% 提高到 84%'
            db.execute("UPDATE daily_items SET title_zh=? WHERE id=1",(title,))
            self.assertIn('['+title+'](',run._bulletin(db,DAY,self.channel.origin)['markdown']['text'])
            db.execute("""UPDATE daily_items SET featured=0,title_zh='](https://invalid.example/) [@全体]',
                       summary='![label](data:bad) <u> ## @成员'""")
            db.execute("UPDATE daily_issues SET state='partial',paper_state='failed'")
            text = run._bulletin(db, DAY, self.channel.origin)['markdown']['text']
            self.assertEqual(text.count(']('),6)
            for bad in ('invalid.example','@','data:','<u>','!['):
                self.assertNotIn(bad,text)
            self.assertIn('补',text)

    def test_weekend_bulletin_without_papers(self):
        day = '2026-12-26'
        items = [('github','一键检查标定误差','开源工具把偏差最大的视角标在图上。'),
                 ('github','离线回放抓取轨迹','用同一段轨迹比较不同控制器。'),
                 ('news','抓取评测开放原始记录','可按遮挡程度重看失败案例。')]
        self.legacy(day,[dict(kind=k,title=t,url='https://research.google/demo/'+str(i))
                                    for i,(k,t,_) in enumerate(items)])
        with connect(self.path,write=True) as db:
            db.execute("UPDATE daily_issues SET state='published',paper_state='none'")
            db.executemany("""UPDATE daily_items SET title_zh=original_title,summary=?,score=100-id,
                              featured=1,brief_state='ready' WHERE id=?""",
                           [(summary,n) for n,(_,_,summary) in enumerate(items,1)])
            self.assertEqual(run._bulletin(db,day,self.channel.origin)['markdown']['text'], """【結 YUI】实验室早报 · 12 月 26 日 周六

[一键检查标定误差](https://example.org/daily/item/1)　开源工具把偏差最大的视角标在图上。

[离线回放抓取轨迹](https://example.org/daily/item/2)　用同一段轨迹比较不同控制器。

[抓取评测开放原始记录](https://example.org/daily/item/3)　可按遮挡程度重看失败案例。

论文 0 篇 · GitHub 2 个 · 资讯 1 条

今天没有新论文。

[看完整早报](https://example.org/daily/2026-12-26)""")

    def test_partial_at_forty_minutes_continues_without_second_post(self):
        self.service.papers.side_effect = OSError('fake')
        self.service.headlines.return_value = [dict(kind='news', title='Introducing a model', source='Mock',
                                                    url='https://research.google/blog/new/', abstract='Example')]
        self.now = at(9, 39)
        self.collect()
        self.assertEqual(self.state()['paper_state'], 'failed')
        self.assertIsNone(self.state()['published_at'])
        self.now = at(9,40)
        self.collect()
        self.channel.tick()
        self.assertEqual(self.state()['state'], 'partial')
        initial = self.state()['published_at']
        self.now = at(9,55)
        self.service.papers.side_effect = None
        self.collect()
        self.submit_all()
        self.assertEqual(self.client.get('/daily/'+DAY+'?format=json').json['data']['issue']['completed'],2)
        self.assertFalse(work.next_one(self.path))
        self.channel.tick()
        self.assertEqual(self.state()['state'], 'published')
        self.assertEqual(initial, self.state()['published_at'])
        self.assertEqual(len(self.sent), 1)

    def test_sunday_push_at_nine_no_papers_unknown_cannot_replay(self):
        self.service.headlines.return_value = [dict(kind='news', title='Introducing a model', source='Mock',
                                                    url='https://research.google/blog/demo/')]
        self.now = at(8, 55, '2026-12-27')
        self.collect()
        self.assertIsNone(self.state()['published_at'])
        self.now += timedelta(minutes=5)
        self.collect()
        self.service.papers.assert_not_called()
        self.assertEqual(self.state()['paper_state'], 'none')
        self.make_channel('unknown').tick()
        self.assertEqual(self.state()['push'], 'unknown')
        self.now += timedelta(minutes=2)
        self.make_channel().tick()
        self.assertEqual(len(self.sent), 1)
        self.assertIn('没有新论文', self.sent[0]['markdown']['text'])

    def test_daily_error_does_not_block_task_dispatcher(self):
        self.channel.daily = Mock(side_effect=ValueError('synthetic'))
        with self.assertLogs('bounty.dingtalk_tasks', level='WARNING') as logs, \
                patch.object(dingtalk_tasks, '_due', return_value=False) as due:
            self.channel.tick()
        due.assert_called_once()
        self.assertNotIn('synthetic', str(logs.output))

    def test_source_outage_does_not_spend_the_only_notification_before_the_first_story(self):
        self.now = at(9, 1, '2026-12-27')
        self.service.headlines.side_effect = TimeoutError()
        self.collect()
        self.assertEqual(self.state()['state'], 'partial')
        first = self.state()['published_at']
        self.channel.tick()
        self.assertFalse(self.sent)
        self.assertEqual(self.state()['attempts'], 0)
        with connect(self.path) as db:
            self.assertIsNone(db.execute("SELECT 1 FROM dingtalk_pause").fetchone())
        self.now += timedelta(minutes=15)
        def recovered(name, *args, **kwargs):
            if name == source.NEWS[0]:
                raise TimeoutError()
            return [dict(paper(), source='HF Papers', recent=True)] if name == 'HF Papers' else []
        self.service.headlines.side_effect = recovered
        self.collect()
        self.channel.tick()
        self.assertFalse(self.sent)
        self.submit_all()
        self.collect()
        self.assertEqual(self.state()['state'], 'partial')
        self.make_channel('unknown').tick()
        self.assertEqual(self.state()['push'], 'unknown')
        self.assertEqual(self.state()['published_at'], first)
        self.now += timedelta(minutes=10)
        self.collect()
        self.make_channel().tick()
        self.assertEqual(len(self.sent), 1)
        self.assertIn('论文 1 篇', self.sent[0]['markdown']['text'])

    def test_empty_after_all_sources_recover_can_send_a_confirmed_empty_issue(self):
        self.now = at(9, 1, '2026-12-27')
        self.service.headlines.side_effect = TimeoutError()
        self.collect()
        self.channel.tick()
        self.assertFalse(self.sent)
        self.service.headlines.side_effect = None
        self.now += timedelta(minutes=11)
        self.collect()
        self.channel.tick()
        self.assertEqual(self.state()['state'], 'published')
        self.assertEqual(len(self.sent), 1)
        self.assertIn('今天没有特别值得看的', self.sent[0]['markdown']['text'])

    def test_no_announcement_rechecks_only_todays_empty_paper_list_before_final_review(self):
        day = '2026-12-28'
        config = dict(no_papers={day})
        def headlines(name, *args, **kwargs):
            if name == 'HF Papers' and self.now >= at(8, 45, day):
                return [dict(paper(), source='HF Papers', recent=True)]
            return []
        self.service.headlines.side_effect = headlines
        self.now = at(8, 15, day)
        self.collect(config)
        # The scheduled second look must not delay votes on existing stories.
        self.assertEqual(self.state()['final_window'], 1)
        self.now = at(8, 51, day)
        self.collect(config)
        self.assertEqual(self.service.headlines.call_count, len(source.NEWS))
        self.now = at(8, 52, day)
        self.collect(config)
        self.now = at(9, 0, day)
        self.collect(config)
        self.assertEqual(self.service.headlines.call_count, len(source.NEWS) + 1)
        self.assertEqual(self.service.headlines.call_args.args[0], 'HF Papers')
        self.assertEqual(self.service.projects.call_count, len(source.GITHUB_FEEDS))
        self.service.papers.assert_not_called()
        with connect(self.path) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM daily_items WHERE kind='paper'").fetchone()[0], 1)

    def test_robot_respects_shared_slot_and_persisted_rate_limit(self):
        self.now = at(11)
        self.collect()
        with connect(self.path, write=True) as db:
            self.assertTrue(self.channel.reserve(db, self.channel.clock()))
        self.make_channel('limited').tick()
        self.assertFalse(self.sent)
        self.now += timedelta(seconds=20)
        self.make_channel('limited').tick()
        self.assertEqual(self.state()['push'], 'queued')
        self.now += timedelta(seconds=599)
        self.make_channel().tick()
        self.assertEqual(len(self.sent), 1)
        self.now += timedelta(seconds=1)
        self.make_channel().tick()
        self.assertEqual(len(self.sent), 2)
        self.assertEqual(self.state()['push'], 'sent')
        with connect(self.path, write=True) as db:
            self.assertFalse(self.channel.reserve(db, self.channel.clock()))

    def test_restart_after_cutoff_finishes_first_probe_before_announcing(self):
        self.now = at(11, 5)
        run.step(self.path, self.service, {}, self.channel, self.now)
        self.channel.tick()
        self.assertFalse(self.sent)
        self.collect()
        self.channel.tick()
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(self.state()['state'], 'partial')

    def test_confirmed_empty_announcement_waits_for_nine_in_summer(self):
        self.now = at(8, 0, '2026-06-15')
        self.service.papers.return_value = ([], 0)
        self.service.headlines.return_value = [dict(kind='news', title='Research model', source='Mock',
                                                    url='https://research.google/blog/tech/')]
        self.collect()
        self.submit_all()
        self.collect()
        self.assertFalse(work.next_one(self.path))
        self.collect()
        self.assertIsNone(self.state()['published_at'])
        self.now += timedelta(hours=1)
        self.collect()
        self.assertEqual(self.state()['state'], 'published')
        self.assertEqual(self.state()['paper_state'], 'none')

    def test_retrying_the_only_failed_brief_selects_the_finished_paper(self):
        from tests.test_daily_review import examined
        self.collect()
        with connect(self.path, write=True) as db:
            db.execute("UPDATE daily_items SET stage='failed',brief_state='failed',grade='值得看',body=?,assessment=?",
                       (QUOTE,daily.encode(examined())))
        self.collect()
        self.assertEqual(self.post('/daily/item/1/detail').status_code,404)
        with connect(self.path,write=True) as db:
            db.execute("UPDATE daily_items SET stage='edit',brief_state='queued'")
        self.submit_all()
        self.collect()
        self.assertTrue(self.card(1)['featured'])

    def test_slow_source_does_not_delay_the_first_partial_edition_or_hold_a_lock(self):
        self.now = at(9, 30)
        self.service.papers.side_effect = OSError()
        self.service.headlines.return_value = [dict(kind='news', title='Research model', source='Mock',
                                                    url='https://research.google/blog/story/')]
        self.collect()
        self.submit_all()
        self.now = at(9,40)
        def slow(*_):
            self.assertEqual(self.state()['push'], 'queued')
            self.assertTrue(self.post('/daily/item/1/save', dict(saved=1)).json['data']['saved'])
            raise OSError()
        self.service.papers.side_effect = slow
        run.step(self.path, self.service, {}, self.channel, self.now)
        self.service.papers.assert_called()
        self.assertTrue(self.card(1)['saved'])

    def test_finishing_behind_the_day_boundary_updates_only_the_old_page(self):
        self.now = at(11)
        self.collect()
        self.channel.tick()
        initial = self.state()['published_at']
        self.now = at(1, 30, '2026-12-26')
        self.submit_all()
        self.collect()
        self.assertFalse(work.next_one(self.path))
        self.channel.tick()
        issue = self.client.get('/daily/' + DAY + '?format=json').json['data']['issue']
        self.assertEqual((issue['published_at'], issue['state'], issue['notice']), (initial, 'published', ''))
        self.assertEqual(len(self.sent), 1)
        self.assertIsNone(self.state())

    def test_rerank_lease_whole_set_and_fallback(self):
        self.legacy(DAY,[paper(i) for i in range(45)])
        with connect(self.path,write=True) as db:
            db.execute("""UPDATE daily_items SET score=id,brief_state='ready',summary='初稿',title_zh='标题'""")
        feeds = {name: dict(state='ready') for name in ('feed/paper/a','feed/github/b','feed/news/c')}
        run.publish(self.path,at(9),feeds,True)
        self.assertIsNone(self.state()['published_at'])
        with patch('bounty.daily_work.time', Mock(time=lambda: 1000)):
            first = work.next_one(self.path)
            self.assertEqual((first['phase'],len(first['items'])),('rerank',40))
            self.assertEqual(first['items'][0]['summary'],'初稿')
            self.assertFalse(work.next_one(self.path))
            items = [dict(id=r['id'],score=100-r['id'],abstract_zh='根据原文重译。') for r in first['items']]
            for bad in (items[:-1],items[:-1]+[items[0]],items[:-1]+[dict(items[-1],score=True)]):
                with self.assertRaises(InvalidAction):
                    send(self.path,first,bad)
        with patch('bounty.daily_work.time', Mock(time=lambda: 1000+work.LEASE+1)):
            self.assertFalse(work.next_one(self.path))
            self.assertFalse(send(self.path,first,items))
        for t in (1000+work.LEASE+91,1000+work.LEASE+102):
            with patch('bounty.daily_work.time', Mock(time=lambda: t)):
                job = work.next_one(self.path)
                self.assertEqual(job['phase'],'rerank')
                result = self.worker('daily/release',dict(phase='rerank',turn=job['turn'],
                                                          ids=[r['id'] for r in job['items']]))
                self.assertEqual(len(result.json['data']['accepted']),40)
        self.assertEqual(self.state()['rank_state'],'failed')
        self.assertEqual(self.card(45)['score'],45)
        self.assertTrue(self.card(45)['featured'])
        self.assertFalse(work.next_one(self.path))

    def test_new_batch_invalidates_unfinished_ranking(self):
        self.legacy(DAY,[paper(i) for i in range(3)])
        send(self.path,work.next_one(self.path),[brief(i) for i in (1,2,3)])
        feeds = {name: dict(state='ready') for name in ('feed/paper/a','feed/github/b','feed/news/c')}
        run.publish(self.path,at(9),feeds,True)
        old = work.next_one(self.path)
        self.legacy(DAY,[paper(9)])
        self.assertEqual(send(self.path,old,[dict(id=i,score=i,abstract_zh='根据原文重译。') for i in (1,2,3)]),[])
        send(self.path,work.next_one(self.path),[brief(4)])
        run.publish(self.path,at(9),feeds,True)
        latest = work.next_one(self.path)
        self.assertGreater(latest['turn'],old['turn'])
        self.assertEqual(len(latest['items']),4)
        scores = [dict(id=i,score=i,abstract_zh='根据原文重译。') for i in (1,2,3,4)]
        self.assertCountEqual(send(self.path,latest,scores),[1,2,3,4])
        self.assertEqual(send(self.path,latest,scores),[])
        data = self.client.get('/daily/'+DAY+'?format=json').json['data']
        self.assertEqual(data['picks'][0]['id'],4)

    def test_no_backfill_and_top_ten_out_of_all_papers(self):
        self.legacy(DAY, [paper(i) for i in range(20)])
        with connect(self.path, write=True) as db:
            db.execute("UPDATE daily_items SET score=id,brief_state='ready'")
        feeds = {name: dict(state='ready') for name in ('feed/paper/a', 'feed/news/b', 'feed/github/c')}
        run.publish(self.path, at(11), feeds, False)
        rank = work.next_one(self.path)
        send(self.path,rank,[dict(id=r['id'],score=r['score'],abstract_zh='根据原文重译。') for r in rank['items']])
        run.publish(self.path, at(12), feeds, True)
        self.assertEqual(self.state()['push'], 'off')
        rows = self.client.get(f'/daily/{DAY}?format=json').json['data']['entries']
        self.assertEqual([r['id'] for r in rows if r['featured']], list(range(20, 10, -1)))
        self.assertTrue(all(r['detail_state']=='idle' for r in rows))
        self.assertIsNone(work.next_one(self.path))
