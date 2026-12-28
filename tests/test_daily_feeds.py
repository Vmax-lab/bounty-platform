"""Isolated RSS, mirror and search requests with a synthetic clock and no network."""
from datetime import datetime, timedelta
from email.utils import formatdate
import gzip
import json
from unittest import TestCase
from unittest.mock import Mock, patch

from bounty import daily, daily_run as run, daily_sources as source
from bounty.db import connect
from tests.test_daily import DAY, Fixture, paper
from tests.test_daily_sources import at


class Feeds(Fixture):
    def test_mirror_may_return_only_to_the_official_site_at_the_same_path_once(self):
        path = '/api/models?author=google'
        with patch.object(source.http.client, 'HTTPSConnection') as client:
            redirect = Mock(status=308)
            redirect.getheader.return_value = 'https://huggingface.co'+path
            ok = Mock(status=200)
            ok.getheader.side_effect = {}.get
            ok.read1.side_effect = [b'[]',b'']
            client.return_value.getresponse.side_effect = [redirect,ok]
            self.assertEqual(source.Collector(self.path)._read(source.HF_MIRROR,path),b'[]')
            self.assertEqual([c.args[0] for c in client.call_args_list],[source.HF_MIRROR,'huggingface.co'])
            self.assertEqual([c.args[1] for c in client.return_value.request.call_args_list],[path,path])
            client.return_value.getresponse.side_effect = None
            client.return_value.getresponse.return_value = redirect
            for location in ('https://other.invalid'+path,'https://huggingface.co'+path+'2',
                             'http://huggingface.co'+path):
                redirect.getheader.return_value = location
                with self.assertRaises(OSError):
                    source._get(source.HF_MIRROR,path,100)
            redirect.getheader.return_value = 'https://huggingface.co'+path
            with self.assertRaises(OSError):
                source._get('huggingface.co',path,100)
            self.assertEqual(client.call_count,6)

    def test_google_rss_uses_current_path(self):
        read = Mock(return_value=b'<rss/>')
        source.Collector(self.path, read).headlines('Google AI', at())
        read.assert_called_once_with('blog.google', '/innovation-and-ai/technology/ai/rss/', 4_000_000)

    def test_nvidia_research_rss_and_historical_article_links(self):
        link = 'https://research.nvidia.com/publication/demo'
        raw = f'<rss><item><title>Robot research</title><link>{link}</link><pubDate>{at()}</pubDate></item></rss>'
        read = Mock(return_value=raw.encode())
        rows = source.Collector(self.path, read).headlines('NVIDIA Research', at())
        read.assert_called_once_with('research.nvidia.com', '/rss.xml', 4_000_000)
        self.assertEqual([r['url'] for r in rows], [link])
        self.assertTrue(daily.public_url('https://blogs.nvidia.com/blog/old'))
        self.assertFalse(daily.public_url('https://other.nvidia.com/demo'))

    def test_hf_blog_reads_mirror_and_keeps_official_links(self):
        raw = f"""<rss><item><title>New AI model</title><link>https://hf-mirror.com/blog/demo</link>
            <pubDate>{at()}</pubDate></item></rss>"""
        read = Mock(return_value=raw.encode())
        rows = source.Collector(self.path, read).headlines('Hugging Face', at())
        read.assert_called_once_with('hf-mirror.com', '/blog/feed.xml', 4_000_000)
        self.assertEqual([r['url'] for r in rows], ['https://huggingface.co/blog/demo'])
        self.assertFalse(daily.public_url('https://hf-mirror.com/blog/demo'))
        read.return_value = b'Training a robot model. ' * 20
        with patch.object(source.Collector, '_read', read):
            source.Collector(self.path).evidence(rows[0])
        read.assert_called_with('hf-mirror.com', '/blog/demo', 2_500_000)

    def test_github_search_headers_and_exponential_delay_survive_restart(self):
        clock = [int(at().timestamp())]
        reset = {'X-RateLimit-Remaining': '0', 'X-RateLimit-Reset': str(clock[0]+100)}
        with patch.object(source.http.client, 'HTTPSConnection') as create, patch.object(source, 'time') as timer:
            timer.time.side_effect = timer.monotonic.side_effect = lambda: clock[0]
            reply = create.return_value.getresponse.return_value
            date = formatdate(clock[0] + 134, usegmt=True)
            cases = [(reset | {'Retry-After': '17'}, 17), (reset, 83), ({'Retry-After': date}, 34),
                     ({'X-RateLimit-Remaining': '4', 'X-RateLimit-Reset': 'invalid'}, 60),
                     ({}, 120), ({}, 240), (None, 0), ({}, 60)]
            for headers, expected in cases:
                collector = source.Collector(self.path)
                reply.status = 429 if headers == reset else 403 if headers is not None else 200
                reply.getheader.side_effect = (headers or {}).get
                if headers is None:
                    reply.read1.side_effect = [b'ok', b'']
                    self.assertEqual(collector._read('api.github.com', '/search/repositories'), b'ok')
                    clock[0] += 7
                    continue
                with self.assertRaises(source.Backoff) as limited:
                    collector._read('api.github.com', '/search/repositories')
                self.assertEqual(limited.exception.args[0], expected)
                clock[0] += expected

    def test_all_ten_topics_finish_before_opening_despite_mid_topic_limits(self):
        anchor = at()
        start = anchor - timedelta(minutes=45)
        clock = [start.timestamp()]
        feeds = {'feed/github/'+t:dict(day=DAY, state='new') for t in source.TOPICS}
        requests, completed, limited = [], set(), set()

        def response():
            path = requests[-1]
            reply = Mock()
            reply.getheader.side_effect = {}.get
            if len(completed) >= 4 and 'pushed' in path and path not in limited:
                limited.add(path)
                reply.status = 403
            else:
                self.assertNotIn(path, completed)
                completed.add(path)
                reply.status = 200
                reply.read1.side_effect = [b'{"items":[]}', b'']
            return reply

        with patch.object(source.http.client, 'HTTPSConnection') as create, patch.object(source, 'time') as timer:
            timer.time.side_effect = timer.monotonic.side_effect = lambda: clock[0]
            timer.sleep.side_effect = lambda n: clock.__setitem__(0, clock[0] + n)
            create.return_value.request.side_effect = lambda method, path, headers: requests.append(path)
            create.return_value.getresponse.side_effect = response
            collector = source.Collector(self.path)
            while clock[0] < anchor.timestamp() and not all(f['state']=='ready' for f in feeds.values()):
                now = datetime.fromtimestamp(clock[0], daily.BEIJING)
                if not run._collect(self.path, collector, now, anchor, feeds):
                    clock[0] += 10
        self.assertEqual((len(completed), len(limited)), (20, 8))
        self.assertTrue(all(f['state']=='ready' for f in feeds.values()))
        self.assertLess(clock[0], anchor.timestamp())


class HFPapers(Fixture):
    day = '2026-12-28'
    feed = 'feed/news/HF Papers'
    error = '✖ "date" must be less than or equal to "2026-12-27T00:00:00.000Z"\n  → at date'

    def reply(self, status, raw, **headers):
        reply = Mock(status=status)
        reply.getheader.side_effect = headers.get
        reply.read1.side_effect = [raw, b'']
        return reply

    def collect(self, now, *responses):
        feeds = {self.feed: run._sources(self.path, self.day, True)[self.feed]}
        with patch.object(source.http.client, 'HTTPSConnection') as http, patch.object(source.time, 'time', now.timestamp):
            http.return_value.getresponse.side_effect = responses
            run._collect(self.path, source.Collector(self.path), now, None, feeds)
        return feeds[self.feed], [call.args[0] for call in http.call_args_list]

    def test_only_the_official_strict_date_ceiling_suppresses_the_mirror(self):
        raw = json.dumps(dict(error=self.error)).encode()
        now = at(8, 28, self.day)
        feed, hosts = self.collect(now, self.reply(400, raw), self.reply(200, b'[]'))
        self.assertEqual(hosts, ['huggingface.co'])
        self.assertEqual((feed['state'], feed['after']), ('recheck', now.timestamp() + 600))
        run.publish_reviewed(self.path, self.day, now, at(9, 0, self.day), {self.feed:feed}, False, False)
        with connect(self.path) as db:
            self.assertEqual(db.execute('SELECT final_window,sources_ready FROM daily_issues').fetchone()[:], (1, 0))
        self.assertEqual(self.collect(now + timedelta(seconds=599))[1], [])
        feed, hosts = self.collect(now + timedelta(minutes=10), self.reply(200, b'[]'))
        self.assertEqual(hosts, ['huggingface.co'])
        self.assertEqual(feed['after'], at(8, 52, self.day).timestamp())

    def test_other_400s_still_use_the_mirror(self):
        raw = json.dumps(dict(error=self.error)).encode()
        cases = (b'bad request', b'{"error":null}', raw.replace(b'27T', b'28T'),
                 raw.replace(b'27T', b'29T'), raw.replace(b'12-27', b'02-30'),
                 raw.replace(b'00:00:00', b'01:00:00'), raw.replace(b'at date', b'at other'),
                 raw + b' '*5000, gzip.compress(raw + b' '*5000))
        for i, data in enumerate(cases):
            with self.subTest(i=i):
                encoding = 'gzip' if data.startswith(b'\x1f\x8b') else 'identity'
                now = at(8, 15, self.day) + timedelta(minutes=10*i)
                # The same date error from a mirror is not authoritative.
                feed, hosts = self.collect(now, self.reply(400, data, **{'Content-Encoding':encoding}),
                                           self.reply(400, raw))
                self.assertEqual(hosts, ['huggingface.co', source.HF_MIRROR])
                self.assertEqual(feed['state'], 'failed')
        feed, _ = self.collect(now + timedelta(minutes=10), self.reply(400, b'{}'), self.reply(200, b'[]'))
        self.assertEqual(feed['state'], 'ready')

    def test_rate_limit_keeps_the_host_cooldown(self):
        now = at(8, 28, self.day)
        feed, hosts = self.collect(now, self.reply(429, b'', **{'Retry-After':'1200'}))
        self.assertEqual((hosts, feed['state']), (['huggingface.co'], 'failed'))
        self.assertEqual(self.collect(now + timedelta(minutes=10))[1], [])

    def test_malformed_success_does_not_close_the_feed(self):
        for i, raw in enumerate((b'null', b'""', b'{}')):
            with self.subTest(raw=raw):
                feed, _ = self.collect(at(9, 10*i, self.day), self.reply(200, raw))
                self.assertEqual(feed['state'], 'failed')

    def test_unopened_survives_restart_and_mirror_empty_until_official_recovery(self):
        # collect() reloads the feed and starts a fresh collector for every tick.
        raw = json.dumps(dict(error=self.error)).encode()
        self.collect(at(8, 42, self.day), self.reply(400, raw))
        feed, hosts = self.collect(at(8, 52, self.day), self.reply(502, b''), self.reply(200, b'[]'))
        deadline = at(9, 0, self.day)
        channel = Mock(path=self.path, origin='https://example.org')
        channel.send.return_value = 'sent'

        def publish(when):
            channel.clock.return_value = int(when.timestamp()*1000)
            run.publish_reviewed(self.path, self.day, when, deadline, {self.feed:feed}, True, False)
            run.deliver(channel)

        publish(deadline)
        channel.send.assert_not_called()
        self.assertEqual(hosts, ['huggingface.co'])
        late = at(9, 2, self.day)
        row = dict(id='2612.00001', title='Demo', upvotes=12, publishedAt=deadline.isoformat())
        feed, hosts = self.collect(late, self.reply(200, json.dumps([dict(paper=row)]).encode()))
        self.assertEqual((hosts, feed['state']), (['huggingface.co'], 'ready'))
        with connect(self.path, write=True) as db:
            self.assertEqual(db.execute("UPDATE daily_items SET stage='selected',brief_state='ready',"
                                        "title_zh='补到的论文' WHERE stage='screen'").rowcount, 1)
        publish(late)
        publish(late + timedelta(minutes=10))
        channel.send.assert_called_once()
        self.assertIn('补到的论文', channel.send.call_args.args[0]['markdown']['text'])

    def test_broken_papers_are_not_a_confirmed_empty_or_filtered_list(self):
        raw = json.dumps(dict(error=self.error)).encode()
        self.collect(at(8, 40, self.day), self.reply(400, raw))
        self.collect(at(8, 50, self.day), self.reply(429, b'', **{'Retry-After':'600'}))
        now = at(9, 0, self.day)
        row = dict(id='2612.00001', title='Demo', publishedAt=now.isoformat(), upvotes=12)
        for missing in ('id', 'title', 'publishedAt'):
            with self.subTest(missing=missing):
                broken = {k:v for k,v in row.items() if k!=missing}
                raw = json.dumps([dict(paper={}), dict(paper=broken)]).encode()
                feed, _ = self.collect(now, self.reply(200, raw))
                self.assertEqual(feed['state'], 'failed')
            now += timedelta(minutes=10)
        # Good entries can proceed, but a broken neighbour cannot clear the refusal.
        raw = json.dumps([dict(paper=row), dict(paper={})]).encode()
        feed, _ = self.collect(now, self.reply(200, raw))
        self.assertEqual(feed['state'], 'failed')
        feed, hosts = self.collect(now + timedelta(minutes=10), TimeoutError(), self.reply(200, b'[]'))
        self.assertEqual((hosts, feed['state']), (['huggingface.co'], 'failed'))
        raw = json.dumps([dict(paper=dict(row, id='2612.00002', upvotes=1))]).encode()
        now += timedelta(minutes=20)
        feed, _ = self.collect(now, self.reply(200, raw))
        self.assertEqual(feed['state'], 'ready')
        with connect(self.path) as db:
            self.assertEqual([r[0] for r in db.execute("SELECT source_key FROM daily_items")], [row['id']])

    def test_unopened_at_deadline_allows_existing_copy_and_only_one_bulletin(self):
        now = at(8, 58, self.day)
        raw = gzip.compress(json.dumps(dict(error=self.error), ensure_ascii=False).encode())
        feed, hosts = self.collect(now, self.reply(400, raw, **{'Content-Encoding':'gzip'}), self.reply(200, b'[]'))
        deadline = at(9, 0, self.day)
        channel = Mock(path=self.path, origin='https://example.org')
        channel.send.return_value = 'sent'

        def publish(when):
            channel.clock.return_value = int(when.timestamp()*1000)
            run.publish_reviewed(self.path, self.day, when, deadline, {self.feed:feed}, True, False)
            run.deliver(channel)
            with connect(self.path) as db:
                return daily.issue(db, self.day)

        issue = publish(deadline)
        self.assertEqual(issue['state'], 'partial')
        self.assertIn('近期论文', issue['notice'])
        self.assertNotIn('项目或资讯', issue['notice'])
        channel.send.assert_not_called()
        with connect(self.path) as db:
            text = run._bulletin(db, self.day, channel.origin)['markdown']['text']
            self.assertNotIn('今天没有特别值得看的', text)
        daily.ingest(self.path, self.day, [paper(2)])
        with connect(self.path, write=True) as db:
            db.execute("UPDATE daily_items SET stage='selected',brief_state='ready',title_zh='演示论文'")
        publish(deadline + timedelta(minutes=1))
        channel.send.assert_called_once()
        self.assertIn('演示论文', channel.send.call_args.args[0]['markdown']['text'])
        late = now + timedelta(minutes=10)
        row = dict(id='2612.00001', title='Demo', upvotes=12, publishedAt=now.isoformat())
        feed, hosts = self.collect(late, self.reply(200, json.dumps([dict(paper=row)]).encode()))
        self.assertEqual((hosts, feed['state']), (['huggingface.co'], 'ready'))
        with connect(self.path, write=True) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM daily_items WHERE stage='screen'").fetchone()[0], 1)
            db.execute("UPDATE daily_items SET stage='selected',brief_state='ready'")
        latest = publish(late)
        self.assertEqual((latest['state'], latest['completed'], latest['published_at']), ('published', 2, issue['published_at']))
        channel.send.assert_called_once()


class SourceTiming(TestCase):
    def test_deepmind_gzip_is_bounded_and_verified_before_parsing(self):
        raw = b'<rss><channel>' + b' ' * 1000 + b'</channel></rss>'
        packed = gzip.compress(raw)
        with patch.object(source.http.client, 'HTTPSConnection') as create:
            reply = create.return_value.getresponse.return_value
            reply.status = 200
            reply.getheader.return_value = 'gzip'
            reply.read1.side_effect = [packed[:8], packed[8:], b'']
            self.assertEqual(source._get('deepmind.google', '/blog/rss.xml', len(raw)), raw)
            for bad in (gzip.compress(b' ' * 1_000_000), packed[:-3], packed+b'junk', b'not gzip'):
                reply.read1.side_effect = [bad, b'']
                with self.assertRaises(OSError):
                    source._get('deepmind.google', '/blog/rss.xml', len(raw))
            reply.getheader.return_value = 'br'
            with self.assertRaises(OSError):
                source._get('deepmind.google', '/blog/rss.xml', len(raw))
            self.assertEqual(create.return_value.close.call_count, 6)
