"""The instructions for the page team must work against a throwaway local database."""
from pathlib import Path
import json
import tempfile
import unittest
from unittest.mock import patch

from bounty import daily
from bounty.db import connect
from daily_writer import demo as demo


class LocalPreview(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.root = Path(root.name)

    def test_contract_and_export_use_the_same_member_endpoints(self):
        for source in (None, self.root):
            site, day = demo.build(source, self.root/('synthetic' if not source else 'export'))
            browser = site.test_client()
            self.assertEqual(browser.get('/daily?format=json').status_code,401)
            browser.get('/auth/register')
            with browser.session_transaction() as session:
                token = session['csrf']
            response = browser.post('/auth/register',data=dict(name='sample-user',password='local-only',csrf=token))
            self.assertEqual(response.status_code,302)
            book = browser.get('/daily?format=json').json['data']
            self.assertEqual(book['issue']['day'],day)
            self.assertEqual(len(book['entries']),3)
            self.assertEqual(book['entries'],book['picks'])
            self.assertEqual(browser.get('/daily/archive?format=json').json['data']['total'],1)
            for c in book['entries']:
                self.assertNotIn('brief',c)
                u = f"/daily/item/{c['id']}"
                data = browser.get(u+'?format=json').json['data']
                entry = data['entry']
                self.assertNotIn('assessment',entry)
                self.assertNotIn('abstract',entry)
                self.assertNotIn('abstract_zh',entry)
                self.assertEqual(entry['brief']['kind'],entry['kind'])
                self.assertEqual(entry['brief']['cells'][0]['text'],entry['summary'])
                self.assertEqual(entry['can_generate'],entry['kind']!='paper')
                if entry['kind']=='paper':
                    self.assertEqual(len(entry['detail']['sections']),4)
                if not source:
                    sub = self.root/'daily-items-real'
                    sub.mkdir(exist_ok=True)
                    (sub/f"{c['id']}.json").write_text(json.dumps(data))
            if not source:
                (self.root/'daily-real.json').write_text(json.dumps(book))
            with browser.session_transaction() as session:
                token = session['csrf']
            sent = browser.post('/daily/item/42/detail',data={'csrf':token},headers={'Accept':'application/json'})
            self.assertEqual(sent.json['data']['entry']['detail_state'],'queued')
            self.assertNotIn('daily_wake',site.extensions)

    def test_hidden_candidates_do_not_leak_through_lists_search_or_post(self):
        app, day = demo.build(None,self.root)
        with connect(app.config['DATABASE'],write=True) as db:
            db.execute("UPDATE daily_items SET stage='rejected' WHERE id=42")
            db.execute("UPDATE daily_items SET stage='compare' WHERE id=41")
            self.assertEqual(daily.teaser(db)['counts'],dict(paper=0,github=0,news=1))
            self.assertEqual([c['id'] for c in daily.edition(db,1,day)['entries']],[43])
            self.assertIsNone(daily.entry(db,1,42))
            self.assertEqual(daily.archive(db,1,kind='github')['total'],0)
            db.execute("INSERT INTO users(name,password) VALUES('test','!')")
        browser = app.test_client()
        with browser.session_transaction() as session:
            session.update(user_id=1,csrf='test')
        for end in ('save','detail','talk'):
            response = browser.post('/daily/item/42/'+end,data={'csrf':'test','saved':'1'})
            self.assertEqual(response.status_code,404)

    def test_never_reuse_real_paths(self):
        with patch.dict('os.environ',{'TEAM_ACCOUNTS_DATABASE':'unused'}), self.assertRaises(ValueError):
            demo.build(None,self.root)
        self.assertFalse(list(self.root.iterdir()))
