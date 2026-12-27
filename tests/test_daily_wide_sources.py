"""Public source selection only. In-memory SQLite, a fake clock and synthetic HTTP bodies."""
from datetime import datetime, timedelta
import json
import sqlite3
from unittest import TestCase
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit

from bounty import daily, daily_review, daily_run, daily_sources as sources, db
from bounty.daily_evidence import technical

NOW = datetime(2026, 12, 27, 9, tzinfo=daily.BEIJING)
DAY = NOW.date().isoformat()
STAMP = (NOW - timedelta(hours=1)).isoformat()


def repo(short, stars=30, age=2, **fields):
    return dict(dict(full_name='sample/' + short, description='A tracker for composing music.',
                     language='Rust', forks_count=5, stargazers_count=stars,
                     created_at=(NOW - timedelta(days=age)).isoformat()), **fields)


def page(*items):
    return json.dumps(dict(items=items)).encode()


class WideSources(TestCase):
    def setUp(self):
        self.db = sqlite3.connect(':memory:')
        self.db.row_factory = sqlite3.Row
        self.addCleanup(self.db.close)
        self.db.executescript(db.SCHEMA)
        for module in (daily, daily_run, sources):
            change = patch.object(module, 'connect', lambda path, write=False: self.db)
            change.start()
            self.addCleanup(change.stop)
        self.now = NOW
        clock = patch.object(sources, 'time')
        timer = clock.start()
        self.addCleanup(clock.stop)
        timer.time.side_effect = lambda: self.now.timestamp()
        timer.sleep.side_effect = self.wait

    def wait(self, seconds):
        self.assertTrue(0 < seconds <= 7)
        self.now += timedelta(seconds=max(seconds, 0.000001))

    def test_two_unrestricted_searches_keep_topic_pacing_and_resume_second_half(self):
        feeds = daily_run._sources(None, DAY, True)
        self.assertEqual([k for k in feeds if k.startswith('feed/github/')],
                         ['feed/github/all', *('feed/github/' + t for t in sources.TOPICS)])
        requests = []

        def get(host, path, limit):
            self.assertEqual((host, urlsplit(path).path), ('api.github.com', '/search/repositories'))
            requests.append((self.now, parse_qs(urlsplit(path).query)))
            if len(requests) == 2:
                raise sources.Backoff(60)
            return page() if 'pushed:' in requests[-1][1]['q'][0] else page(repo('Music'))

        collector = sources.Collector(None, get)
        wide = {'feed/github/all': feeds['feed/github/all']}
        self.assertTrue(daily_run._collect(None, collector, self.now, None, wide))
        self.assertFalse(daily_run._collect(None, collector, self.now, None, wide))
        self.assertFalse(sources.previous(self.db, 'stars/all'))
        self.now += timedelta(seconds=60)
        self.assertTrue(daily_run._collect(None, collector, self.now, None, wide))
        self.assertEqual(len(requests), 3)
        self.assertGreaterEqual((requests[1][0] - requests[0][0]).total_seconds(), 6.2)
        self.assertEqual(requests[1][1], requests[2][1])
        for _, params in requests:
            self.assertNotIn('topic:', params['q'][0])
            self.assertEqual(params['per_page'], ['100'])
        self.assertIn('created:>=', requests[0][1]['q'][0])
        self.assertIn('pushed:>=', requests[1][1]['q'][0])
        self.assertEqual(sources.previous(self.db, 'stars/all')['sample/music'][1], 30)
        self.assertEqual(wide['feed/github/all']['state'], 'ready')

    def test_overlapping_searches_keep_one_source_and_its_original_measurement(self):
        seed = {'sample/music': [NOW.timestamp() - 43200, 23]}
        with self.db:
            sources.record(self.db, 'stars/all', seed)
        get = Mock(side_effect=[page(repo('Music')), page(), page(repo('music', 150)), page()])
        collector = sources.Collector(None, get)
        feeds = daily_run._sources(None, DAY, True)
        for _ in range(2):
            self.assertTrue(daily_run._collect(None, collector, self.now, None, feeds, rehearsal=True))
        row, = self.db.execute('SELECT * FROM daily_items').fetchall()
        item = daily_review.inputs(row)
        self.assertEqual((row['stage'], item['stars'], item['growth_basis'], item['stars_per_day']),
                         ('source', 30, 'observed', 14))
        self.assertIn('43200 秒', item['comment'])
        self.assertIn('净增 7 星', item['comment'])
        self.assertEqual(sources.previous(self.db, 'stars/all'), seed)
        self.assertFalse(sources.previous(self.db, 'stars/' + sources.TOPICS[0]))

    def test_new_estimates_old_measurements_and_spam_filters(self):
        new = page(repo('synth'), repo('awesome-notes'), repo('private', private=True),
                   repo('hidden', visibility='internal'), repo('mirror', mirror_url='external'),
                   repo('stub', size=0), repo('fork', fork=True), repo('old-code', archived=True))
        old = page(repo('game', 510, 120), repo('huge', 50000, 400), repo('flat', 500, 90),
                   repo('lost', 99, 100), repo('stale', 9000, 300), repo('short', 9000, 100))
        history = {'sample/' + key: [NOW.timestamp() - seconds, count] for key, seconds, count in (
            ('game', 172800, 500), ('flat', 86400, 500), ('lost', 86400, 100),
            ('stale', 15*86400, 80), ('short', 100, 80))}
        rows, observations = sources.Collector(None, Mock(side_effect=[new, old])).projects('all', NOW, history)
        self.assertEqual([(r['title'], r['growth_basis'], r['stars_per_day']) for r in rows],
                         [('sample/synth', 'since_creation', 15), ('sample/game', 'observed', 5)])
        self.assertIn('创建以来', rows[0]['comment'])
        self.assertNotIn('净增', rows[0]['comment'])
        self.assertIn('净增 10 星', rows[1]['comment'])
        self.assertNotIn('今日', str(rows))
        self.assertEqual(observations['sample/huge'][1], 50000)
        self.assertFalse({'sample/private', 'sample/hidden', 'sample/mirror'} & observations.keys())

    def test_first_wide_search_uses_topic_history_instead_of_lifetime_popularity(self):
        with self.db:
            sources.record(self.db, 'stars/robotics', {'sample/music': [NOW.timestamp() - 86400, 999],
                                                       'sample/audio': [NOW.timestamp() - 86400, 500]})
            sources.record(self.db, 'stars/unregistered', {'sample/music': [NOW.timestamp() - 3600, 0]})
        get = Mock(side_effect=[page(repo('Music', 1000)), page(repo('Audio', 510, 100))])
        collector = sources.Collector(None, get)
        feeds = daily_run._sources(None, DAY, True)
        self.assertTrue(daily_run._collect(None, collector, NOW, None, feeds))
        self.assertNotIn('topic:', parse_qs(urlsplit(get.call_args_list[0].args[1]).query)['q'][0])
        rows = [daily_review.inputs(r) for r in self.db.execute('SELECT * FROM daily_items')]
        self.assertEqual([(r['title'], r['growth_basis'], r['stars_per_day']) for r in rows],
                         [('sample/Audio', 'observed', 10)])

    def test_topic_does_not_relabel_an_already_observed_slow_project_as_new(self):
        with self.db:
            sources.record(self.db, 'stars/all', {'sample/music': [NOW.timestamp() - 86400, 999]})
        get = Mock(side_effect=[page(repo('Music', 1000)), page()] * 2)
        collector = sources.Collector(None, get)
        feeds = daily_run._sources(None, DAY, True)
        for _ in range(2):
            self.assertTrue(daily_run._collect(None, collector, self.now, None, feeds))
        self.assertEqual(self.db.execute('SELECT count(*) FROM daily_items').fetchone()[0], 0)

    def test_official_atom_and_rss_links_content_and_dates_reach_material_queue_once(self):
        atom = f"""<feed xmlns="http://www.w3.org/2005/Atom">
          <entry><title>Training a new model</title><updated>{STAMP}</updated>
            <link rel="self" href="https://openai.com/feed/unit.xml"/>
            <link rel="alternate" type="text/html" href="https://openai.com/news/unit?utm_source=test"/>
          </entry><entry><title>Smaller engines</title><published>{STAMP}</published>
            <link href="https://openai.com/news/engine"/><content>AI inference results</content>
          </entry></feed>"""
        rss = f"""<rss xmlns:dc="http://purl.org/dc/elements/1.1/"
                      xmlns:content="http://purl.org/rss/1.0/modules/content/"><channel>
          <item><title>Training a new model</title><dc:date>{STAMP}</dc:date>
            <link>https://openai.com/news/unit</link></item>
          <item><title>Field trials</title><dc:date>{STAMP}</dc:date>
            <content:encoded><![CDATA[<p>AI robot benchmark</p>]]></content:encoded>
            <link>/news/field</link></item>
          </channel></rss>"""
        rows = sources.news(atom.encode(), 'OpenAI', NOW) + sources.news(rss.encode(), 'OpenAI', NOW)
        self.assertEqual([r['url'].split('/')[-1] for r in rows], ['unit', 'engine', 'unit', 'field'])
        self.assertTrue(all(technical(r) for r in rows))
        self.assertEqual(len(daily.ingest(None, DAY, rows)), 3)
        count, = self.db.execute("SELECT count(*) FROM daily_items WHERE kind='news' AND stage='source'").fetchone()
        self.assertEqual(count, 3)

    def test_official_source_does_not_authorize_unrelated_links_or_stale_posts(self):
        stale = (NOW - timedelta(days=4)).isoformat()
        for target, stamp, title in (
            ('https://github.com/sample/tool', STAMP, 'Model weights'),
            ('https://outside.example/news', STAMP, 'Model weights'),
            ('//outside.example/news', STAMP, 'AI research'),
            ('https://research.google/blog/story', STAMP, 'AI training dataset'),
            ('https://openai.com/news/old', stale, 'Model weights'),
            ('https://openai.com/news/deal', STAMP, 'AI fundraising for robot research')):
            doc = f'<rss><item><title>{title}</title><link>{target}</link><pubDate>{stamp}</pubDate></item></rss>'
            self.assertEqual(sources.news(doc.encode(), 'OpenAI', NOW), [], target)
        fetch = Mock()
        with self.assertRaises(ValueError):
            sources.Collector(None, fetch).headlines('Hacker News', NOW)
        fetch.assert_not_called()

    def test_model_evaluation_is_not_company_valuation(self):
        for title, kept in [('AI model evaluation', True), ('AI model evaluation benchmark', True),
                            ('AI startup valuation', False), ('AI startup valuations', False)]:
            xml = (f'<rss><item><title>{title}</title><link>https://openai.com/news/check</link>'
                   f'<pubDate>{STAMP}</pubDate></item></rss>')
            self.assertEqual(bool(sources.news(xml.encode(), 'OpenAI', NOW)), kept, title)

    def test_early_upload_needs_new_public_visibility_not_an_invented_release_date(self):
        name = 'baai-brain models'
        old = dict(id='baai-brain/old',createdAt=(NOW-timedelta(days=8)).isoformat())
        unseen = dict(old,id='baai-brain/new')
        stale = dict(old,id='baai-brain/stale',createdAt=(NOW-timedelta(days=20)).isoformat())
        catalogue = {}
        self.assertFalse(sources.releases(json.dumps([old]), name, NOW, catalogue))
        raw = json.dumps([old, unseen, stale, dict(old,id='baai-brain/hidden',private=True)])
        self.assertFalse(sources.releases(raw,name,NOW+timedelta(hours=80),catalogue.copy()))
        rows = sources.releases(raw,name,NOW+timedelta(days=1),catalogue.copy())
        self.assertEqual([r['url'] for r in rows],['https://huggingface.co/baai-brain/new'])
        self.assertIsNone(rows[0]['published_at'])
        self.assertIn('不代表刚刚发布',rows[0]['signals'])
        sources.releases(json.dumps([old,unseen]),name,NOW+timedelta(days=1),catalogue)
        self.assertFalse(sources.releases(raw,name,NOW+timedelta(days=2),catalogue))
        sources.releases(json.dumps([old]*32),name,NOW+timedelta(days=2),catalogue)
        self.assertFalse(sources.releases(raw,name,NOW+timedelta(days=3),catalogue))

    def test_model_only_accounts_use_official_cards_but_not_a_release_date(self):
        for owner in ('inclusionAI', 'baai-brain'):
            with self.subTest(owner=owner):
                feed = owner + ' models'
                self.assertIn('feed/news/' + feed, daily_run._sources(None, DAY, True))
                self.assertNotIn(owner + ' datasets', sources.NEWS)
                item = dict(id=owner + '/music', author=owner, createdAt=STAMP)
                data = [item, dict(item, private=True), dict(item, disabled=True),
                        dict(item, author='unrelated'), dict(item, id=owner + '-copy/music'),
                        dict(item, id='other/music'), dict(item, id=owner + '/..'),
                        dict(item, createdAt=(NOW - timedelta(days=4)).isoformat())]
                fetch = Mock(side_effect=[json.dumps(data).encode(), b'Public model card. ' * 20])
                collector = sources.Collector(None, fetch)
                row, = collector.headlines(feed, NOW)
                first = fetch.call_args.args
                self.assertEqual((first[0], urlsplit(first[1]).path), (sources.HF_MIRROR, '/api/models'))
                self.assertEqual(parse_qs(urlsplit(first[1]).query)['author'], [owner])
                self.assertEqual(row['url'], 'https://huggingface.co/'+item['id'])
                self.assertIsNone(row.get('published_at'))
                self.assertNotIn('release', row['title'].lower())
                self.assertNotIn('发布', ''.join(row['tags']))
                daily.ingest(None, DAY, [row])
                saved = self.db.execute("SELECT * FROM daily_items WHERE source_key=?", (row['url'],)).fetchone()
                row = daily_review.inputs(saved)
                self.assertIsNone(row['published_at'])
                collector.evidence(row)
                self.assertEqual(fetch.call_args.args[:2], (sources.HF_MIRROR, '/'+item['id']+'/raw/main/README.md'))
                self.assertIn('Public model card', row['text'])
                for url in ('https://huggingface.co/other/music', 'https://other.example/' + item['id']):
                    with self.assertRaises(ValueError):
                        collector.evidence(dict(row, url=url))
                with self.assertRaises(ValueError):
                    collector.headlines(owner + ' datasets', NOW)
                self.assertEqual(fetch.call_count, 2)

    def test_wide_growth_is_ranked_after_sampling_and_capped_per_lane(self):
        new = [repo(f'new{i}', 900-i) for i in range(98)]
        new += [repo('timed', 34), repo('TIMED', 34)]
        old = [repo(f'large{i}', 90000-i, 130) for i in range(97)]
        old += [repo('small', 60, 130), repo('SMALL', 60, 130), new[0]]
        yesterday = NOW.timestamp() - 86400
        history = {f'sample/large{i}': [yesterday, 89990-i] for i in range(97)}
        history['sample/small'] = [yesterday, 10]
        history['sample/timed'] = [yesterday, 28]
        fetch = Mock(side_effect=[page(*new), page(*old)])
        selected, seen = sources.Collector(None, fetch).projects('all', NOW, history)
        self.assertEqual(fetch.call_count, 2)
        queries = [parse_qs(urlsplit(args.args[1]).query) for args in fetch.call_args_list]
        self.assertEqual([q['sort'] for q in queries], [['stars'], ['updated']])
        self.assertEqual(len(seen), 197)
        titles = [r['title'].lower() for r in selected]
        self.assertEqual(len(titles), 16)
        self.assertEqual(len(set(titles)), 16)
        self.assertEqual(titles[0], 'sample/timed')
        self.assertEqual(titles[8], 'sample/small')
        self.assertEqual(sum(t.startswith('sample/large') for t in titles), 7)
        self.assertEqual(sum(t.startswith('sample/new') for t in titles), 7)
        self.assertEqual(selected[8]['stars_per_day'], 50)
        self.assertTrue(all(r['growth_basis'] == 'observed' for r in selected[8:]))

    def test_unseen_old_projects_wait_for_another_day_even_after_a_gap(self):
        with self.db:
            sources.record(self.db, 'stars/all', {'sample/expired': [NOW.timestamp() - 15*86400, 5]})
        for days, stars in [(0, 50), (1, None), (2, 66)]:
            self.now = NOW + timedelta(days=days)
            day = self.now.date().isoformat()
            old = page() if stars is None else page(repo('instrument', stars, 120))
            fetch = Mock(side_effect=[page(), old])
            feeds = daily_run._sources(None, day, True)
            self.assertTrue(daily_run._collect(None, sources.Collector(None, fetch), self.now, None, feeds))
            self.assertEqual(fetch.call_count, 2)
            if days < 2:
                self.assertEqual(self.db.execute('SELECT count(*) FROM daily_items').fetchone()[0], 0)
                stored = sources.previous(self.db, 'stars/all')
                self.assertEqual(set(stored), {'sample/instrument'})
                self.assertEqual(stored['sample/instrument'][1], 50)
        row, = self.db.execute('SELECT * FROM daily_items').fetchall()
        item = daily_review.inputs(row)
        self.assertEqual((item['growth_basis'], item['stars_per_day']), ('observed', 8))
        self.assertIn('净增 16 星', item['comment'])
        self.assertIn('172800 秒', item['comment'])

    def test_a_wide_sample_outside_the_eight_does_not_hide_a_topic_candidate(self):
        page_one = [repo(f'music{i}', 40-i) for i in range(10)]
        fetch = Mock(side_effect=[page(*page_one), page(), page(page_one[0], page_one[-1]), page()])
        for count in (8, 9):
            feeds = daily_run._sources(None, DAY, True)
            collector = sources.Collector(None, fetch)
            self.assertTrue(daily_run._collect(None, collector, self.now, None, feeds))
            keys = {r[0] for r in self.db.execute("SELECT source_key FROM daily_items")}
            self.assertEqual(len(keys), count)
        self.assertIn('sample/music9', keys)
        self.assertEqual(self.db.execute('SELECT count(*) FROM daily_items').fetchone()[0], 9)
