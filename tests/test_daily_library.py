"""A generated report is a team document, with no member contributions or user edits."""
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

from bounty import daily_library as store, daily_run, daily_work, library, projects, tidy, vault
from bounty.db import connect, initialize
from bounty.service import InvalidAction
from tests import test_api_cli
from tests.test_daily import Fixture, DAY, detail, send
from tests.test_daily_review import article
from tests.test_daily_sources import at
from tests.test_dingtalk import DirectoryFixture


class TaskAdminBoundary(DirectoryFixture):
    def test_archive_authority_cannot_write_reports_or_change_the_shelf(self):
        admins = self.root / 'admins.json'
        admins.write_text('["2"]')
        admins.chmod(0o600)
        self.app.config.update(DAILY_ENABLED=True, DAILY_WRITER_TOKEN='synthetic-' + 'w' * 40)
        daily_run.install(self.app)
        writer = {'Authorization': 'Bearer ' + self.app.config['DAILY_WRITER_TOKEN']}
        admin = self.headers[2]
        base = '/api/v1/'
        task = self.publish(kind='team')
        action = base + f'tasks/{task}/archive'
        self.assertEqual(self.api.post(action, json={}, headers=admin).status_code, 200)
        self.assertEqual(self.api.post(action, json={}, headers=writer).status_code, 403)
        for route in ('next', 'renew', 'done', 'release'):
            response = self.api.post(base+'daily/'+route, json={}, headers=admin)
            self.assertEqual(response.status_code, 401, route)
        self.assertEqual(self.api.post(base+'daily/next', json={}, headers=writer).status_code, 200)
        article(self.path)
        daily_run.publish_reviewed(self.path, DAY, at(), at(), {}, False, False)
        self.assertTrue(store.flush(self.path, 1))
        with connect(self.path) as db:
            doc = db.execute('SELECT id FROM docs WHERE daily_item_id IS NOT NULL').fetchone()[0]
        self.assertEqual(self.api.get(base+f'docs/{doc}', headers=admin).status_code, 200)
        for route, args in (('project', dict(name=library.DAILY_SHELF, private=True)),
                            ('docs', dict(id=doc, rev=1, body='修改')),
                            ('docs/share', dict(ids=[doc], to='leads')),
                            (f'docs/{doc}/move', dict(title='改名')),
                            (f'docs/{doc}/shelve', dict(away=True))):
            response = self.api.post(base+route, json=args, headers=admin)
            self.assertEqual(response.status_code, 400, route)
            self.assertIn('书架' if route == 'project' else '早报', response.json['error']['message'])
        initialize(self.path)
        with connect(self.path) as db:
            self.assertEqual(db.execute('SELECT archived_by FROM tasks WHERE id=?', (task,)).fetchone()[0], 2)
            self.assertEqual(library.get(db, doc, 3)['rev'], 1)
            self.assertFalse(db.execute('PRAGMA foreign_key_check').fetchall())


class Reports(Fixture):
    def prepare(self):
        number = article(self.path)
        self.assertFalse(store.flush(self.path,1))
        daily_run.publish_reviewed(self.path,DAY,at(),at(),{},False,False)
        return number

    def add_detail(self,n):
        self.assertEqual(self.post(f'/daily/item/{n}/detail').status_code,200)
        job = daily_work.next_one(self.path,True)
        draft = detail(n)
        draft['detail']['sections'][2]['blocks'][0].update(text='实验有对照。',quote='We measured')
        draft['detail']['sections'][3]['blocks'].append(dict(
            type='formula',latex='x+y',symbols=[dict(symbol='x',meaning='输入'),dict(symbol='y',meaning='残差')],
            intuition='残差与输入相加。',basis='inference',quote='',refs=[]))
        self.assertEqual(send(self.path,job,[draft]),[n])

    def test_additive_migration_and_restore_keep_existing_docs_and_source_labels(self):
        import sqlite3
        from contextlib import closing
        ident = library.save(self.path,1,'项目手稿','原记录','示例')
        with connect(self.path,write=True) as db:
            db.execute('DROP INDEX daily_report')
            db.execute('DROP INDEX daily_to_store')
            db.execute('ALTER TABLE docs DROP COLUMN daily_item_id')
            db.execute('ALTER TABLE daily_items DROP COLUMN library_due')
        initialize(self.path)
        initialize(self.path)
        n = self.prepare()
        self.assertTrue(store.flush(self.path,1))
        copy = self.root/'restored.sqlite3'
        with connect(self.path) as db, closing(sqlite3.connect(copy)) as dest:
            db.backup(dest)
        initialize(copy)
        self.assertFalse(store.flush(copy,2))
        with connect(copy) as db:
            self.assertFalse(db.execute('PRAGMA foreign_key_check').fetchall())
            old = library.get(db,ident,2)
            self.assertEqual((old['body'],old['writer'],old['daily_item_id']),('项目手稿','成员甲',None))
            doc = library.get(db,ident+1,2)
            self.assertEqual((doc['daily_item_id'],doc['writer']),(n,library.DAILY_LABEL))
            self.assertEqual(store.data(db,doc)['item_id'],n)

    def test_label_not_custodian_in_list_detail_revision_search_export_and_api(self):
        n = self.prepare()
        self.assertTrue(store.flush(self.path,1))
        self.add_detail(n)
        with connect(self.path) as db:
            # The library still points at the brief until the deep read and its new revision commit together.
            self.assertIsNone(store.data(db,library.get(db,1,2))['detail'])
        self.assertTrue(store.flush(self.path,2))
        self.assertFalse(store.flush(self.path,2))
        initialize(self.path)
        with connect(self.path) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM docs').fetchone()[0],1)
            doc = library.get(db,1,2)
            self.assertEqual((doc['shelf'],doc['rev'],doc['daily_item_id']),('论文解读',2,n))
            self.assertIsNone(doc['user_id'])
            self.assertIsNone(doc['updated_by'])
            self.assertIn('## 简读',doc['body'])
            self.assertIn('## 精读',doc['body'])
            self.assertIn('$$x+y$$',doc['body'])
            self.assertIn('【新】',doc['body'])
            self.assertIn('arXiv 2612.00001',doc['body'])
            self.assertIn('Researcher A',doc['body'])
            self.assertIn('72',doc['body'])
            old = library.get(db,1,2,1)
            self.assertNotIn('## 精读',old['body'])
            rows = [doc,old,*library.history(db,1),*library.outline(db,1),*library.listing(db,2,query='联合训练'),
                    *library.table(db,1)['rows']]
            self.assertGreaterEqual(len(rows),7)
            for one in rows:
                self.assertEqual(one['writer'],library.DAILY_LABEL)
                self.assertIn('实验室早报（模型）',one['writer'])
                self.assertIn('未经人工核对',one['writer'])
            self.assertEqual(doc['author'],library.DAILY_LABEL)
            page = next(vault.pages(db,[('doc',1)]))
            self.assertEqual(page['who'],library.DAILY_LABEL)
            self.assertTrue(page['daily'])
            self.assertNotIn('成员甲',str(page))
            self.assertNotIn('成员乙',str(page))
            self.assertFalse(projects.names(db,1))
            self.assertEqual(tidy.recent(db,1)['done'],[])
            for table in ('events','dingtalk_events','doc_guides','topics','honors'):
                self.assertFalse(db.execute(f'SELECT 1 FROM {table}').fetchone())
        self.browser = self.client
        key = test_api_cli.Fixture.issue(self,2)
        headers = {'Authorization':'Bearer '+key}
        api = self.app.test_client()
        for route in ('docs','docs?q=联合训练','docs/1','docs/1?rev=1'):
            response = api.get('/api/v1/'+route,headers=headers)
            self.assertEqual(response.status_code,200)
            self.assertIn(library.DAILY_LABEL,str(response.json))
            self.assertNotIn('成员甲',str(response.json))
            self.assertNotIn('成员乙',str(response.json))
        latest = api.get('/api/v1/docs/1',headers=headers).json['data']['doc']['reading']
        self.assertEqual(latest['brief']['chart']['rows'][1]['value'],88)
        self.assertEqual(latest['detail']['sections'][3]['blocks'][1]['latex'],'x+y')
        self.assertNotIn('reading',api.get('/api/v1/docs/1?rev=1',headers=headers).json['data']['doc'])
        self.assertEqual(api.get('/api/v1/docs/1').status_code,401)
        self.assertEqual(self.worker('docs/read',dict(ids=[1])).status_code,403)
        self.assertNotIn('联合训练',self.client.get('/library').text)
        for page in ('/library?at=论文解读','/library?q=联合训练','/library/1','/library/1?rev=1'):
            response = self.client.get(page)
            self.assertEqual(response.status_code,200)
            self.assertIn(library.DAILY_LABEL,response.text)

    def test_read_only_for_everyone_including_custodian_but_discussion_is_shared(self):
        n = self.prepare()
        store.flush(self.path,1)
        for uid in (1,2):
            browser = self.login(uid)
            self.assertEqual(browser.get('/library/1/edit').status_code,403)
            with self.assertRaises(InvalidAction):
                library.save(self.path,uid,'改写',doc_id=1,rev=1)
            with self.assertRaises(InvalidAction):
                library.move(self.path,uid,1,project='另一项目')
            with self.assertRaises(InvalidAction):
                library.shelve(self.path,uid,1)
            with self.assertRaises(InvalidAction):
                library.share(self.path,uid,[1],True)
            with self.assertRaises(InvalidAction):
                tidy.choose(self.path,uid,[1],'ask')
            self.assertEqual(self.post(f'/daily/item/{n}/talk',client=browser).json['data']['url'],'/talk/1')
        self.assertFalse(tidy.next_one(self.path))
        with self.assertRaises(InvalidAction), connect(self.path,write=True) as db:
            library.rewrite(db,1,'用后台整理路径覆写')
        human = library.save(self.path,1,'普通资料','读书笔记','例子')
        with connect(self.path) as db:
            self.assertEqual(library.get(db,human,2)['writer'],'成员甲')
            self.assertFalse(library.can_share(db,1,library.get(db,1,1)))
            self.assertEqual(db.execute('SELECT count(*) FROM topics').fetchone()[0],1)

    def test_system_shelf_cannot_be_claimed_or_closed_even_by_a_lead(self):
        name = library.DAILY_SHELF
        with connect(self.path, write=True) as db:
            db.execute("INSERT OR IGNORE INTO leads(user_id) VALUES(1)")
            for uid in (1, 2):
                with self.assertRaises(InvalidAction):
                    projects.claim(db, uid, name)
        self.prepare()
        self.assertTrue(store.flush(self.path, 1))
        for uid in (1, 2):
            with connect(self.path) as db:
                self.assertFalse(projects.runs(db, uid, name))
            for private in (True, False):
                with self.assertRaises(InvalidAction):
                    projects.set_level(self.path, uid, ' ' + name + ' ', private)
            with self.assertRaises(InvalidAction):
                library.move(self.path, uid, 1, title='私人笔记')
        with self.assertRaises(InvalidAction), connect(self.path, write=True) as db:
            library.erase(db, [1])
        with connect(self.path) as db:
            self.assertIsNone(db.execute('SELECT owner_id FROM projects WHERE name=?', (name,)).fetchone())
            self.assertEqual(library.get(db, 1, 2)['shelf'], name)

    def test_missing_custodian_retry_failure_and_parallel_idempotency(self):
        self.prepare()
        for absent in (None,False,True,-1,'1',0):
            self.assertFalse(store.flush(self.path,absent))
        with self.assertLogs(store.__name__,level='WARNING'):
            self.assertTrue(store.flush(self.path,99,now=30))
        self.assertFalse(store.flush(self.path,1,now=31))
        with patch.object(library,'_keep',side_effect=OSError),self.assertLogs(store.__name__,level='WARNING'):
            self.assertTrue(store.flush(self.path,1,now=331))
        with connect(self.path) as db:
            self.assertFalse(db.execute('SELECT * FROM docs').fetchone())
            self.assertEqual(db.execute('SELECT state FROM daily_issues').fetchone()[0],'published')
        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(lambda _:store.flush(self.path,1,now=640),range(4)))
        with connect(self.path) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM docs').fetchone()[0],1)
            self.assertEqual(db.execute('SELECT count(*) FROM doc_revs').fetchone()[0],1)

    def test_no_trial_copy(self):
        self.prepare()
        with connect(self.path,write=True) as db:
            db.execute('UPDATE daily_issues SET rehearsal=1')
        self.assertFalse(store.flush(self.path,1))
