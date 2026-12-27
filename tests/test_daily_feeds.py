"""Isolated RSS, mirror and search requests with a synthetic clock and no network."""
from datetime import datetime, timedelta
from email.utils import formatdate
import gzip
from unittest import TestCase
from unittest.mock import Mock, patch

from bounty import daily, daily_run as run, daily_sources as source
from tests.test_daily import DAY, Fixture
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
