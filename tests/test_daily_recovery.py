"""Exercise the unpaid recovery path and edition state without a writer, network or files."""
from datetime import datetime
import gzip
import json
import sqlite3
from unittest import TestCase
from unittest.mock import Mock, patch

from bounty import daily, daily_review, daily_run, daily_sources, daily_work, db
from bounty.service import InvalidAction
from daily_writer import pdf as mini

DAY = '2026-12-27'
URL = 'https://arxiv.org/abs/2612.00001v3'
PROSE = 'We measured the precision of the robot for a range of joint angles. ' * 40
HTML = ('<article><h2>Methods</h2><script>hidden</script><p>'+PROSE+'</p></article>').encode()


class Desk(TestCase):
    def setUp(self):
        self.db = sqlite3.connect(':memory:')
        self.addCleanup(self.db.close)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(db.SCHEMA)
        for module in (daily_review, daily_run, daily_sources, daily_work):
            self.replace(module, 'connect', lambda path, write=False: self.db)
        self.replace(mini, 'next_read', 0)
        self.replace(mini, 'time', Mock(monotonic=Mock(return_value=100)))
        with self.db:
            daily.ingest(None, DAY, [dict(kind='paper', title='Test', source='arXiv', url=URL,
                                         recent=True)], connection=self.db)
            self.db.execute("UPDATE daily_items SET stage='read'")

    def replace(self, module, name, value):
        patcher = patch.object(module, name, value)
        patcher.start()
        self.addCleanup(patcher.stop)

    def row(self):
        return self.db.execute('SELECT * FROM daily_items WHERE id=1').fetchone()

    def info(self):
        return json.loads(self.row()['assessment'])

    def prepare(self, error):
        get = Mock(side_effect=error)
        self.assertTrue(daily_review.prepare(None, daily_sources.Collector(None, get)))
        get.assert_called_once_with('arxiv.org', '/html/2612.00001v3', 5_000_000)

    def recover(self):
        self.prepare(TimeoutError('private diagnostics'))
        self.assertEqual(self.row()['stage'], 'pdf')
        job = daily_work.next_one(None)
        self.assertEqual(job['phase'], 'pdf')
        self.assertNotIn(job['phase'], daily_review.PAID)
        self.assertNotIn('source_digest', job)
        self.assertEqual(job['items'], [dict(id=1, kind='paper', html_url=URL)])
        self.assertNotIn('private', self.row()['assessment'])
        return job

    def send(self, job, result):
        data = dict(phase=job['phase'], turn=job['turn'], items=[result])
        return daily_work.finish(None, data)['accepted']


class Recovery(Desk):
    def test_html_preserves_version_and_never_replays_a_screen_or_converts_to_pdf(self):
        job = self.recover()
        get, extract = Mock(return_value=HTML), Mock()
        result = mini.read(job['items'][0], get, extract)
        get.assert_called_once_with('arxiv.org', '/html/2612.00001v3', 5_000_000)
        extract.assert_not_called()
        self.assertEqual(self.send(job, result), [1])
        self.assertEqual(self.send(job, result), [])
        check = daily_work.next_one(None)
        self.assertEqual(check['phase'], 'review')
        self.assertIn('## Methods', check['items'][0]['text'])
        self.assertNotIn('hidden', check['items'][0]['text'])
        self.assertNotIn('coverage', check['items'][0])
        self.assertFalse(self.info().get('pdf'))

    def test_only_mini_404_queues_the_existing_pdf_lease(self):
        job = self.recover()
        get = Mock(side_effect=[daily_sources.MissingHTML(), b'%PDF-'])
        self.assertEqual(self.send(job, mini.read(job['items'][0], get)), [1])
        self.assertEqual(get.call_count, 1)
        pdf = daily_work.next_one(None)
        self.assertEqual(pdf['items'], [dict(id=1, kind='paper', url=URL)])
        self.assertEqual(pdf['phase'], 'pdf')
        self.assertEqual(self.send(job, dict(id=1, text=PROSE, html_status='ok')), [])
        result = mini.read(pdf['items'][0], get, lambda raw: PROSE)
        self.assertEqual(get.call_args.args, ('arxiv.org', '/pdf/2612.00001v3', mini.MAX_FILE))
        mini.time.sleep.assert_called_once()
        self.assertEqual(self.send(pdf, result), [1])
        self.assertIn('PDF', daily_work.next_one(None)['items'][0]['coverage'])

    def test_socket_timeout_during_a_body_read_uses_the_original_default_version(self):
        with self.db:
            self.db.execute("UPDATE daily_items SET meta=json_set(meta,'$.url',?)", (URL[:-2],))
        with patch.object(daily_sources.http.client, 'HTTPSConnection') as client:
            response = client.return_value.getresponse.return_value
            response.status = 200
            response.getheader.return_value = 'identity'
            response.read1.side_effect = [HTML, TimeoutError('private diagnostic')]
            self.assertTrue(daily_review.prepare(None, daily_sources.Collector(None)))
            self.assertEqual(client.return_value.request.call_args.args[:2], ('GET', '/html/2612.00001v1'))
            client.return_value.close.assert_called_once()
        self.assertEqual(self.row()['body'], '')
        get = Mock(return_value=HTML)
        job = daily_work.next_one(None)
        self.assertEqual(self.send(job, mini.read(job['items'][0], get)), [1])
        get.assert_called_once_with('arxiv.org', '/html/2612.00001v1', 5_000_000)
        self.assertEqual(self.info()['mini_html'], 'ok')

    def test_wire_and_inflated_limits_still_exclude_mini(self):
        large = b'x' * 5_000_001
        for encoding, payload in (('identity', large), ('gzip', gzip.compress(large))):
            with self.subTest(encoding=encoding), patch.object(daily_sources.http.client, 'HTTPSConnection') as client:
                with self.db:
                    self.db.execute('UPDATE daily_items SET tries=0,due=0')
                    self.db.execute('DELETE FROM daily_sources')
                response = client.return_value.getresponse.return_value
                response.status = 200
                response.getheader.return_value = encoding
                response.read1.side_effect = [payload, b'']
                self.assertTrue(daily_review.prepare(None, daily_sources.Collector(None)))
                self.assertEqual(self.row()['stage'], 'read')
                self.assertEqual(self.info()['html_status'], 'budget')
                self.assertIsNone(daily_work.next_one(None))

    def test_slow_stream_is_a_timeout_and_retry_can_recover_same_version_figures(self):
        clock = Mock()
        clock.time.return_value = 100
        clock.monotonic.side_effect = [0,6,12,19.65]
        with patch.object(daily_sources,'time',clock), patch.object(daily_sources.http.client,'HTTPSConnection') as client:
            response = client.return_value.getresponse.return_value
            response.status = 200
            response.getheader.return_value = 'identity'
            response.read1.side_effect = [b'x'*65536]*3+[b'']
            self.assertTrue(daily_review.prepare(None,daily_sources.Collector(None)))
        self.assertEqual(self.info()['html_status'],'timeout')
        job = daily_work.next_one(None)
        self.assertEqual(job['phase'],'pdf')
        figure = (b'<figure id="S1.F2"><img src="2612.00001v3/x.png">'
                  b'<figcaption>Figure 2: Shared results.</figcaption></figure>')
        result = mini.read(job['items'][0],Mock(return_value=HTML+figure))
        self.assertEqual(result['figures'][0]['source'],'https://arxiv.org/html/2612.00001v3#S1.F2')
        result['figures'].append(dict(result['figures'][0],image='https://arxiv.org/html/2612.00001v1/x.png'))
        self.assertEqual(self.send(job,result),[1])
        self.assertEqual(self.info()['figures'],result['figures'][:1])
        self.assertEqual(daily_work.next_one(None)['phase'],'review')

    def test_lost_mini_reply_cannot_reuse_old_turn_or_change_a_held_paid_job(self):
        with self.db:
            daily.ingest(None, DAY, [dict(kind='paper', title='Other', source='arXiv',
                                         url='https://arxiv.org/abs/2612.00002')], connection=self.db)
            self.db.execute("""UPDATE daily_items SET stage='screen',brief_state='writing',turn=9,
                               due=4102444800,assessment='{"hold":2}' WHERE id=2""")
        job = self.recover()
        result = mini.read(job['items'][0], Mock(return_value=HTML))
        with self.db:
            self.db.execute('UPDATE daily_items SET due=0 WHERE id=1')
        self.assertIsNone(daily_work.next_one(None))
        self.assertGreater(self.row()['due'], 0)
        with self.db:
            self.db.execute('UPDATE daily_items SET due=0 WHERE id=1')
        again = daily_work.next_one(None)
        self.assertEqual((again['phase'], again['items']), ('pdf', job['items']))
        self.assertEqual(self.send(job, result), [])
        self.assertEqual(self.send(again, result), [1])
        self.assertEqual(self.db.execute("""SELECT stage,brief_state,turn,json_extract(assessment,'$.hold')
                                           FROM daily_items WHERE id=2""").fetchone()[:], ('screen', 'writing', 9, 2))

    def test_mini_timeout_is_terminal_and_redacted(self):
        job = self.recover()
        get = Mock(side_effect=TimeoutError('private diagnostic'))
        self.assertEqual(self.send(job, mini.read(job['items'][0], get)), [1])
        self.assertEqual((self.row()['stage'], self.row()['brief_state']), ('failed', 'failed'))
        self.assertIn('超时', self.info()['reason'])
        self.assertNotIn('private', self.row()['assessment'])
        self.assertIsNone(daily_work.next_one(None))
        self.assertFalse(daily_review.prepare(None, Mock()))
        self.assertEqual(get.call_count, 1)

    def test_mini_refuses_other_hosts_body_types_and_unrecognized_status(self):
        job = self.recover()
        item = job['items'][0]
        for url in (URL.replace('arxiv.org', 'example.org'), URL+'?extra', URL+'/other', URL.replace('https:', 'http:')):
            get = Mock()
            with self.assertRaises(ValueError):
                mini.read(dict(item, html_url=url), get)
            get.assert_not_called()
        for error in (OSError('private'), OSError('source budget exceeded'), daily_sources.Backoff(300),
                      b'not an article' * 150, b'<article>short</article>'):
            get = Mock(side_effect=[error])
            result = mini.read(item, get)
            self.assertEqual(get.call_count, 1)
            self.assertNotIn('private', str(result))
            self.assertNotIn(result['html_status'], ('ok', 'missing'))
        for value in (dict(id=1, text=PROSE), dict(id=1, html_status='unknown'),
                      dict(id=1, html_status='ok', text='x'*90001)):
            with self.assertRaises(InvalidAction):
                self.send(job, value)
        self.assertEqual(self.row()['stage'], 'pdf')

    def test_html_excerpt_fits_existing_private_post_including_escaping(self):
        job = self.recover()
        raw = ('<article><p>' + ('字""""\\\\' * 45000) + '</p></article>').encode()
        result = mini.read(job['items'][0], Mock(return_value=raw))
        self.assertLessEqual(len(result['text'].encode()), 90000)
        data = dict(phase='pdf', turn=job['turn'], items=[result])
        self.assertLess(len(daily.encode(data).encode()), 128*1024)
        self.assertEqual(self.send(job, result), [1])
        self.assertEqual(self.row()['stage'], 'review')

    def test_limit_and_invalid_html_stay_on_original_bounded_path(self):
        for error, cause in ((daily_sources.Backoff(300), 'limited'), (OSError('source budget exceeded'), 'budget'),
                             (ValueError('private'), 'invalid'), (OSError('private'), 'unavailable')):
            with self.subTest(cause=cause):
                with self.db:
                    self.db.execute("UPDATE daily_items SET stage='read',brief_state='queued',tries=0,due=0")
                    self.db.execute('DELETE FROM daily_sources')
                self.prepare(error)
                self.assertEqual((self.row()['stage'], self.row()['tries']), ('read', 1))
                self.assertFalse(daily_review.prepare(None, Mock()))
                with self.db:
                    self.db.execute('UPDATE daily_items SET due=0')
                    self.db.execute('DELETE FROM daily_sources')
                self.prepare(error)
                self.assertEqual(self.row()['stage'], 'failed')
                self.assertEqual(self.info()['html_status'], cause)
                self.assertNotIn('private', self.row()['assessment'])
                self.assertIsNone(daily_work.next_one(None))

    def test_pdf_only_lease_cannot_take_html(self):
        self.prepare(daily_sources.MissingHTML())
        job = daily_work.next_one(None)
        with self.assertRaises(InvalidAction):
            self.send(job, dict(id=1, html_status='ok', text=PROSE))


class Edition(Desk):
    def publish(self):
        at = datetime(2026, 12, 27, 9, 0, tzinfo=daily.BEIJING)
        daily_run.publish_reviewed(None, DAY, at, at, {'feed/news/test': dict(state='ready')}, True, False)
        return daily_run._bulletin(self.db, DAY, 'https://example.org')['markdown']['text']

    def test_admitted_budget_only_is_not_a_failed_source_or_a_rejection(self):
        for scope in ('issue','key'):
            with self.subTest(scope=scope), self.db:
                self.db.execute("UPDATE daily_items SET stage='failed',brief_state='failed',grade='值得看',budget=?", (scope,))
                text = self.publish()
                issue = daily.issue(self.db, DAY)
                self.assertEqual(issue['state'], 'partial')
                self.assertIn('写作额度不足', issue['notice'])
                self.assertNotIn('已保留完成', issue['notice'])
                self.assertIn('暂停', text)
                for hidden in ('额度', '账', '美元', 'issue', 'key'):
                    self.assertNotIn(hidden, text)
                for wrong in ('未取得', '未通过核对', '没有特别值得看的'):
                    self.assertNotIn(wrong, issue['notice'] + text)

    def test_mixed_budget_and_source_failures_keep_both_explanations(self):
        with self.db:
            daily.ingest(None, DAY, [dict(kind='paper', title='Other', source='arXiv',
                                         url='https://arxiv.org/abs/2612.00002')], connection=self.db)
            self.db.execute("UPDATE daily_items SET stage='failed',brief_state='failed',grade='值得看'")
            self.db.execute("UPDATE daily_items SET budget='issue' WHERE id=1")
        text = self.publish()
        issue = daily.issue(self.db, DAY)
        self.assertIn('写作额度不足', issue['notice'])
        self.assertIn('未取得', issue['notice'])
        self.assertIn('暂停', text)
        self.assertIn('未取得', text)
        self.assertNotIn('额度', text)

    def test_no_announcement_is_distinct_from_unfinished_or_failed_material(self):
        text = self.publish()
        self.assertIn('审稿', text)
        self.assertNotIn('今天没有特别值得看的', text)
        self.assertEqual(daily.issue(self.db, DAY)['state'], 'partial')
        with self.db:
            self.db.execute("UPDATE daily_items SET stage='failed',brief_state='failed',grade='值得看'")
            self.db.execute("UPDATE daily_issues SET push='sent'")
        text = self.publish()
        self.assertIn('未取得', text)
        self.assertNotIn('今天没有特别值得看的', text)
        self.assertEqual(self.db.execute('SELECT push FROM daily_issues').fetchone()[0], 'sent')
        self.assertIn('未取得', daily.issue(self.db, DAY)['notice'])

    def test_historical_published_flag_cannot_override_visible_work_in_progress(self):
        with self.db:
            self.db.execute("UPDATE daily_issues SET state='published',paper_state='none'")
            self.db.execute("UPDATE daily_items SET stage='failed',brief_state='failed',grade='值得看'")
        text = self.publish()
        self.assertNotIn('没有特别值得看的', text)
        self.assertIn('未取得', text)
        self.assertNotIn('2612.', text)

    def test_a_ready_item_can_still_publish_with_an_unrelated_hold(self):
        with self.db:
            self.db.execute("""UPDATE daily_items SET stage='edit',brief_state='writing',
                             assessment=json_set(assessment,'$.hold',1)""")
            daily.ingest(None, DAY, [dict(kind='paper', title='Other', source='arXiv',
                                         url='https://arxiv.org/abs/2612.00002')], connection=self.db)
            self.db.execute("UPDATE daily_items SET stage='selected',title_zh='已完成',brief_state='ready' WHERE id=2")
        text = self.publish()
        self.assertIn('已完成', text)
        self.assertNotIn('没有特别值得看的', text)
        issue = daily.issue(self.db, DAY)
        self.assertEqual((issue['state'], issue['completed'], issue['notice']), ('partial', 1, '1 篇还没定稿。'))

    def test_held_empty_page_stays_partial_until_a_real_decision(self):
        with self.db:
            self.db.execute("""UPDATE daily_items SET stage='edit',brief_state='writing',
                             assessment=json_set(assessment,'$.hold',41)""")
        text = self.publish()
        self.assertIn('1 篇还没定稿。', text)
        for hidden in ('41', 'edit', '核账', '没有特别值得看的'):
            self.assertNotIn(hidden, text)
        with self.db:
            daily_review.select(self.db, DAY)
        self.assertEqual(daily.issue(self.db, DAY)['state'], 'partial')
        with self.db:
            self.db.execute("UPDATE daily_items SET stage='rejected',brief_state='rejected',assessment='{}'")
            daily_review.select(self.db, DAY)
        self.assertEqual(daily.issue(self.db, DAY)['state'], 'published')
        self.assertIn('今天没有特别值得看的', self.publish())
