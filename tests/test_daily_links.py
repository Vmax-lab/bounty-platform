"""One display policy for live items and records written before that policy existed."""
import json
import unittest
from unittest.mock import Mock, patch

from bounty import daily, daily_digest, daily_library, daily_paper, daily_run, daily_sources, library, richtext, vault
from bounty.db import connect
from tests import test_api_cli
from tests.test_daily import DAY, Fixture, detail, paper
from tests.test_daily_review import article
from tests.test_daily_sources import at

ORIGINAL = paper()['url']
PAGE = 'https://sample.github.io/project/'
OUTSIDE = 'https://author.example.org/project'
CODE = 'https://github.com/example/demo'


class Sites(unittest.TestCase):
    def test_exact_hosts_blog_registry_pages_and_references(self):
        for host in ('arxiv.org', 'github.com', 'sample.github.io', 'huggingface.co',
                     *(site for site, _ in daily_sources.BLOGS.values())):
            url = 'https://' + host + '/demo'
            with self.subTest(host=host):
                self.assertEqual(daily.public_url(url), url)
                self.assertTrue(daily_paper.valid_link(url))
                self.assertEqual(daily_paper.reference(dict(title='Example', url=url))['url'], url)
        self.assertEqual(daily.public_url('https://GitHub.com/example/demo?utm_source=a&view=test#frag'),
                         CODE + '?view=test')

    def test_deny_other_hosts_credentials_ports_and_invalid_labels_at_every_entry(self):
        for bad in (OUTSIDE, 'https://github.io.example.com/x', 'https://evilgithub.com/x',
                    'https://github.io/x', 'https://othergithub.io/x', 'https://a..github.io/',
                    'https://-team.github.io/', 'https://github.com./x', 'https://openai.com.example.org',
                    'https://api.github.com/', 'https://news.openai.com', 'http://arxiv.org/abs/0000.00001',
                    'https://u@github.com/x', 'https://u:p@arxiv.org/x', 'https://@github.com/x',
                    'https://github.com:443/x', 'https://arxiv.org:/x', 'https://sample.github.io:8080/',
                    'https://192.0.2.1/x', 'https://[2001:db8::1]/x', 'https://a.github.io\\@github.com',
                    '//github.com/x', 'https://github.com\n/x', 'https://openreview.net/forum'):
            with self.subTest(url=bad):
                self.assertEqual(daily.public_url(bad), '')
                self.assertFalse(daily_paper.valid_link(bad))
                with self.assertRaises(ValueError):
                    daily_paper.reference(dict(title='Old result', url=bad))
                self.assertFalse(daily.sources(dict(url=bad)))
                self.assertNotIn(bad, str(daily_digest.links(dict(kind='news', url=bad))))

    def test_author_page_is_display_only_and_not_used_as_a_feed(self):
        with patch.object(daily_sources.http.client, 'HTTPSConnection') as outbound:
            for page in (OUTSIDE, PAGE):
                hit = dict(paper=dict(id='2612.00001', title='Daily paper', projectPage=page,
                                      githubRepo=CODE), publishedAt=at().isoformat())
                row, = daily_sources.news(json.dumps([hit]), 'HF Papers', at())
                self.assertEqual(row['url'], ORIGINAL)
                self.assertEqual(row['code_urls'], [CODE, PAGE] if page == PAGE else [CODE])
            outbound.assert_not_called()


class ReadingLinks(Fixture):
    def test_unlisted_homepage_retains_screening_signal_without_fetching_or_storing_address(self):
        hit = dict(paper=dict(id='2612.00001', title='Daily paper', projectPage=OUTSIDE),
                   publishedAt=at().isoformat())
        fetch = Mock(return_value=json.dumps([hit]).encode())
        collector = daily_sources.Collector(self.path, fetch)
        row, = collector.headlines('HF Papers', at())
        self.assertEqual(row['url'], ORIGINAL)
        self.assertEqual(row['code_urls'], [])
        self.assertNotIn(OUTSIDE, str(row))
        self.assertEqual(fetch.call_count, 1)
        self.assertEqual(fetch.call_args.args[0], 'huggingface.co')

    def test_unlisted_optional_links_do_not_consume_slots_or_disqualify_paper(self):
        seed = dict(paper(), code_urls=[OUTSIDE] * 4 + [PAGE, CODE],
                    sources=[dict(name='个人', url=OUTSIDE), dict(name='代码', url=CODE)])
        with patch('tests.test_daily_review.paper', return_value=seed):
            n = article(self.path)
        entry = self.card(n)
        self.assertEqual(entry['brief_state'], 'ready')
        self.assertEqual([r['url'] for r in entry['sources']], [ORIGINAL, CODE])
        self.assertEqual([r['url'] for r in entry['brief']['links']], [ORIGINAL, PAGE, CODE])
        self.assertNotIn(OUTSIDE, str(entry))

    def old_article(self):
        n = article(self.path)
        daily_run.publish_reviewed(self.path, DAY, at(), at(), {}, False, False)
        with connect(self.path, write=True) as db:
            row = db.execute('SELECT meta,brief_json FROM daily_items WHERE id=?', (n,)).fetchone()
            meta, brief = map(json.loads, row)
            other = dict(name='项目页', url=OUTSIDE)
            meta['sources'].extend([other, dict(name='代码', url=CODE)])
            brief['links'].extend([other, dict(name='项目页', url=PAGE)])
            old = detail(n)['detail']
            old['sections'][1]['blocks'][0].update(basis='literature', refs=[
                dict(title='Outside', url=OUTSIDE), dict(title='Paper', url=ORIGINAL)])
            old['quick'][-1].update(basis='literature', refs=[dict(title='Outside', url=OUTSIDE)])
            db.execute('''UPDATE daily_items SET meta=?,brief_json=?,detail=?,detail_state='ready' WHERE id=?''',
                       (daily.encode(meta), daily.encode(brief), daily.encode(old), n))
        return n

    def test_existing_cards_sources_brief_detail_archive_and_task_keep_original(self):
        n = self.old_article()
        entry = self.card(n)
        self.assertEqual([r['url'] for r in entry['brief']['links']], [ORIGINAL, PAGE])
        self.assertEqual([r['url'] for r in entry['sources']], [ORIGINAL, CODE])
        self.assertEqual(entry['detail']['sections'][1]['blocks'][0]['refs'], [dict(title='Paper', url=ORIGINAL)])
        self.assertEqual(entry['detail']['quick'][-1]['refs'], [])
        self.assertEqual(entry['detail']['quick'][-1]['basis'], 'uncertain')
        for path in (f'/daily/{DAY}', '/daily/archive?kind=paper', f'/daily/item/{n}', f'/daily/item/{n}/status'):
            result = self.client.get(path, headers={'Accept': 'application/json'})
            self.assertEqual(result.status_code, 200)
            self.assertIn(ORIGINAL, str(result.json))
            self.assertNotIn(OUTSIDE, str(result.json))
        with connect(self.path, write=True) as db:
            db.execute("""UPDATE daily_items SET meta=json_set(meta,'$.url',?,'$.sources',json('[]')) WHERE id=?""",
                       (OUTSIDE, n))
        self.assertEqual(self.card(n)['url'], ORIGINAL)
        task = self.client.get(f'/daily/item/{n}/task')
        self.assertIn('arxiv.org', task.location)
        self.assertNotIn('author.example.org', task.location)
        with connect(self.path) as db:
            self.assertIn(OUTSIDE, db.execute('SELECT meta FROM daily_items WHERE id=?', (n,)).fetchone()[0])

    def test_library_write_read_revision_api_and_vault_only_filter_generated_docs(self):
        n = self.old_article()
        self.assertTrue(daily_library.flush(self.path, 1))
        with connect(self.path, write=True) as db:
            doc_id, body = db.execute('SELECT id,body FROM docs WHERE daily_item_id=?', (n,)).fetchone()
            self.assertIn(ORIGINAL, body)
            self.assertIn(PAGE, body)
            self.assertNotIn(OUTSIDE, body)
            # Simulate the old flattened documents independently of the structured JSON.
            text = '项目页　' + OUTSIDE + '\n' + body
            db.execute('UPDATE doc_revs SET body=? WHERE doc_id=?', (text, doc_id))
            db.execute('UPDATE docs SET body=?,rev=rev+1 WHERE id=?', (text, doc_id))
            library._keep(db, doc_id)
        note = library.save(self.path, 1, OUTSIDE, '手写笔记', '示例')
        with connect(self.path) as db:
            self.assertEqual(library.get(db, note, 1)['body'], OUTSIDE)
            for doc in (library.get(db, doc_id, 1), library.get(db, doc_id, 1, 1),
                        library.listing(db, 1, project=library.DAILY_SHELF)[0]):
                self.assertNotIn(OUTSIDE, str(doc))
                self.assertIn(ORIGINAL, doc['body'])
            page, = vault.pages(db, [('doc', doc_id)])
            self.assertNotIn(OUTSIDE, page['text'])
            self.assertIn(PAGE, page['text'])
            self.assertEqual(db.execute('SELECT body FROM docs WHERE id=?', (doc_id,)).fetchone()[0], text)
        self.browser = self.client
        headers = {'Authorization': 'Bearer ' + test_api_cli.Fixture.issue(self, 2)}
        api = self.app.test_client()
        for suffix in ('', '?rev=1'):
            response = api.get(f'/api/v1/docs/{doc_id}{suffix}', headers=headers)
            self.assertEqual(response.status_code, 200)
            self.assertNotIn(OUTSIDE, str(response.json))
            self.assertIn(ORIGINAL, str(response.json))
        reading = api.get(f'/api/v1/docs/{doc_id}', headers=headers).json['data']['doc']['reading']
        self.assertIn(PAGE, str(reading['brief']))
        self.assertNotIn(OUTSIDE, str(reading))

    def test_legacy_paper_preserves_first_code_link_and_never_rewrites_the_archive(self):
        n = self.old_article()
        former = ORIGINAL.replace('arxiv.org', 'www.arxiv.org')
        self.assertFalse(daily.public_url(former))
        with connect(self.path, write=True) as db:
            meta, brief = map(json.loads, db.execute('SELECT meta,brief_json FROM daily_items WHERE id=?', (n,)).fetchone())
            meta.update(url=former, sources=[dict(name='arXiv', url=former), dict(name='代码', url=CODE)])
            brief['links'] = [dict(name='原文', url=former), dict(name='代码', url=CODE),
                              dict(name='重复', url=CODE), dict(name='原文', url=ORIGINAL)]
            before = daily.encode(meta), daily.encode(brief)
            db.execute('UPDATE daily_items SET meta=?,brief_json=?,detail=NULL WHERE id=?', (*before, n))
        card = self.card(n)
        self.assertEqual(card['url'], ORIGINAL)
        self.assertTrue(daily_library.flush(self.path, 1))
        with connect(self.path, write=True) as db:
            doc_id, body = db.execute('SELECT id,body FROM docs WHERE daily_item_id=?', (n,)).fetchone()
            self.assertEqual((body.count(ORIGINAL), body.count(CODE)), (1, 1))
            archived = body.replace(ORIGINAL, former)
            db.execute('UPDATE docs SET body=? WHERE id=?', (archived, doc_id))
        with connect(self.path) as db:
            doc = library.get(db, doc_id, 2)
            report = daily_library.data(db, doc)
            for links in (card['sources'], card['brief']['links'], report['brief']['links']):
                self.assertEqual([v['url'] for v in links], [ORIGINAL, CODE])
            page, = vault.pages(db, [('doc', doc_id)])
            for text in (doc['body'], page['text']):
                self.assertEqual(text.count(ORIGINAL), 1)
                self.assertIn('原文　' + ORIGINAL, text)
                self.assertIn('代码　' + CODE, text)
            self.assertEqual(db.execute('SELECT body FROM docs WHERE id=?', (doc_id,)).fetchone()[0], archived)
            self.assertEqual(tuple(db.execute('SELECT meta,brief_json FROM daily_items WHERE id=?', (n,)).fetchone()), before)

    def test_quoted_markup_stays_text_even_for_listed_sites_and_local_documents(self):
        n = self.old_article()
        other = library.save(self.path, 1, '参考内容', '内部笔记', '示例')
        inline = 'https://github.com/example/inline'
        words = f'[[内部笔记]] [资料 {other}] #1 [打开]({inline}) {inline} [伪装](/library/{other}) <b>字</b>'
        with connect(self.path, write=True) as db:
            meta, brief = map(json.loads, db.execute('SELECT meta,brief_json FROM daily_items WHERE id=?', (n,)).fetchone())
            meta['authors'] = [words]
            brief['cells'][0]['quote'] = words
            db.execute('UPDATE daily_items SET original_title=?,meta=?,brief_json=? WHERE id=?',
                       (words, daily.encode(meta), daily.encode(brief), n))
        self.assertTrue(daily_library.flush(self.path, 1))
        with connect(self.path, write=True) as db:
            doc_id = db.execute('SELECT id FROM docs WHERE daily_item_id=?', (n,)).fetchone()[0]
            library.relink(db)
            doc = library.get(db, doc_id, 2)
            self.assertEqual(library.links(db, doc, 2), [])
            self.assertEqual(library.backlinks(db, library.get(db, other, 2), 2), [])
            html = str(richtext.render(library.readable(db, doc, 2)))
            self.assertEqual(html.count('href="'), 2)
            self.assertIn('href="'+ORIGINAL+'"', html)
            self.assertIn('href="'+PAGE+'"', html)
            self.assertIn('[[内部笔记]]', html)
            self.assertIn('&lt;b&gt;字&lt;/b&gt;', html)
            self.assertIn('href="'+inline+'"', str(richtext.render('手写 '+inline)))
        page = self.client.get(f'/library/{doc_id}').get_data(as_text=True)
        self.assertIn('href="'+ORIGINAL+'"', page)
        self.assertNotIn('href="'+inline+'"', page)

    def test_previous_revision_retains_original_without_new_references(self):
        n = self.old_article()
        with connect(self.path, write=True) as db:
            stored = json.loads(db.execute('SELECT detail FROM daily_items WHERE id=?', (n,)).fetchone()[0])
            db.execute("UPDATE daily_items SET detail=NULL WHERE id=?", (n,))
        self.assertTrue(daily_library.flush(self.path, 1))
        with connect(self.path, write=True) as db:
            stored['sections'][1]['blocks'][0]['refs'] = [dict(title='Demo', url=CODE)]
            db.execute("UPDATE daily_items SET detail=?,library_state='pending' WHERE id=?", (daily.encode(stored), n))
        self.assertTrue(daily_library.flush(self.path, 1))
        with connect(self.path) as db:
            old, current = [str(richtext.render(library.readable(db, library.get(db, 1, 2, rev), 2)))
                            for rev in (1, 2)]
            self.assertIn('href="'+ORIGINAL+'"', old)
            self.assertNotIn(CODE, old)
            self.assertIn('href="'+CODE+'"', current)

    def test_bulletin_uses_configured_site_only_and_drops_external_text(self):
        n = self.old_article()
        with connect(self.path, write=True) as db:
            db.execute('UPDATE daily_items SET title_zh=?,summary=? WHERE id=?', ('标题 '+PAGE, '摘要 '+OUTSIDE, n))
            message = daily_run._bulletin(db, DAY, 'https://mission.example.org')
            self.assertIn(f'https://mission.example.org/daily/item/{n}', str(message))
            self.assertNotIn(PAGE, str(message))
            self.assertNotIn(OUTSIDE, str(message))
            self.assertEqual(message['at'], dict(isAtAll=False, atMobiles=[]))
            for bad in ('https://user@mission.example.org', 'https://mission.example.org:443',
                        'https://192.0.2.1', 'https://mission.example.org/path'):
                with self.assertRaises(ValueError):
                    daily_run._bulletin(db, DAY, bad)
