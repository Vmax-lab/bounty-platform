"""No external calls. A pre-launch trial cannot send, enter history or displace real data."""
import json
from pathlib import Path
from unittest.mock import Mock, patch

from bounty import daily, daily_run, daily_rehearsal
from bounty.db import connect
from tests.test_daily import Fixture, DAY
from tests.test_daily_review import article
from tests.test_daily_sources import at
from tests import test_daily_sources


class Rehearsal(Fixture):
    instance = test_daily_sources.Startup.instance

    def trial(self):
        config = dict(enabled=True,pages=True,writer_token=self.key,rehearsal_day=DAY)
        app = self.instance(config)
        self.assertIn('daily_writer',app.extensions)
        self.assertFalse(app.config['DAILY_ENABLED'])
        n = article(self.path)
        with connect(self.path,write=True) as db:
            db.execute("INSERT INTO daily_sources VALUES ('feed/paper/x',?)",(json.dumps(dict(day=DAY)),))
            db.execute("INSERT INTO daily_sources VALUES ('example.org',?)",(json.dumps(dict(after=8)),))
        daily_run.publish_reviewed(self.path,DAY,at(),at(),{},True,True)
        return n

    def test_trial_hidden_non_delivery_preview_exclusive_and_discard(self):
        self.trial()
        with connect(self.path) as db:
            self.assertIsNone(daily.teaser(db))
            self.assertEqual(tuple(db.execute("SELECT rehearsal,push FROM daily_issues").fetchone()),(1,'off'))
        preview = daily_rehearsal.inspect(Path(self.path),DAY,'https://example.org')
        self.assertIn('演练预览，未发送',preview)
        self.assertIn('联合训练',preview)
        self.assertIn('看完整早报',preview)
        self.assertIn('selected 1',preview)
        c = Mock(path=self.path,clock=lambda:int(at().timestamp()*1000))
        self.assertFalse(daily_run.deliver(c))
        c.send.assert_not_called()
        app = self.instance(dict(enabled=True,pages=True,writer_token=self.key))
        self.assertNotIn('daily_writer',app.extensions)
        with patch.dict('os.environ',BOUNTY_DATA_DIR=str(self.root)),patch('sys.argv',['tool','discard','--day',DAY]):
            with self.assertRaisesRegex(SystemExit,'移走'):
                daily_rehearsal.main()
        daily_rehearsal.inspect(Path(self.path),DAY,'',discard=True)
        with connect(self.path) as db:
            self.assertFalse(db.execute('SELECT 1 FROM daily_items').fetchone())
            self.assertFalse(db.execute('SELECT 1 FROM daily_issues').fetchone())
            self.assertEqual([v[0] for v in db.execute('SELECT name FROM daily_sources')],['example.org'])
        app = self.instance(dict(enabled=True,pages=True,writer_token=self.key))
        self.assertIn('daily_writer',app.extensions)

    def test_weekend_trial_runs_now_without_daily_listing_and_status_contains_no_body(self):
        day = '2026-12-26'
        self.instance(dict(enabled=True,pages=True,writer_token=self.key,rehearsal_day=day))
        service = Mock()
        service.headlines.return_value = []
        service.projects.return_value = [],{}
        for _ in range(65):
            if not daily_run.step(self.path,service,dict(rehearsal_day=day),None,at(3,day=day)):
                break
        else:
            self.fail('周末演练应该收完来源并停在空闲状态。')
        service.papers.assert_not_called()
        service.headlines.assert_called()
        result = daily_rehearsal.status(Path(self.path),day)
        for label in ('演练 published','论文 none','推送 off','尝试 0 次','来源 ready','条目 无','入库 无'):
            self.assertIn(label,result)
        self.assertIn('今天没有特别值得看的',daily_rehearsal.inspect(Path(self.path),day,'https://example.org'))
        self.assertIn('还没有这期',daily_rehearsal.status(Path(self.path),DAY))

    def test_operator_commands_hide_text_except_preview_and_keep_official_editions(self):
        import contextlib
        from io import StringIO
        self.trial()
        def run(action):
            out = StringIO()
            with patch.dict('os.environ',BOUNTY_DATA_DIR=str(self.root),BOUNTY_DOMAIN='example.org'), \
                    patch('sys.argv',['tool',action,'--day',DAY]),contextlib.redirect_stdout(out):
                daily_rehearsal.main()
            return out.getvalue()
        text = run('status')
        self.assertIn('paper/selected 1',text)
        self.assertNotIn('联合训练',text)
        self.assertIn('联合训练',run('preview'))
        with connect(self.path,write=True) as db:
            db.execute("UPDATE daily_issues SET rehearsal=0,push='unknown',attempts=1")
        result = run('status')
        self.assertIn('正式',result)
        self.assertIn('推送 unknown，尝试 1 次',result)
        with self.assertRaisesRegex(SystemExit,'只能处理'):
            run('preview')

    def test_trial_waits_for_last_source_page_and_all_reviews_even_after_nine(self):
        self.instance(dict(enabled=True,writer_token=self.key,rehearsal_day=DAY))
        feeds = {'feed/paper/a':dict(state='paging')}
        def publish():
            daily_run.publish_reviewed(self.path,DAY,at(14),at(),feeds,False,True)
            with connect(self.path) as db:
                return tuple(db.execute('SELECT final_window,published_at,push FROM daily_issues').fetchone())
        self.assertEqual(publish(),(0,None,'off'))
        daily.ingest(self.path,DAY,[test_daily_sources.paper()])
        feeds['feed/paper/a']['state'] = 'ready'
        self.assertEqual(publish(),(1,None,'off'))

    def test_cannot_remove_member_saved_trial_or_any_real_edition(self):
        n = self.trial()
        with connect(self.path,write=True) as db:
            db.execute('INSERT INTO daily_saves VALUES (1,?)',(n,))
        with self.assertRaisesRegex(ValueError,'收藏'):
            daily_rehearsal.inspect(Path(self.path),DAY,'',discard=True)
        with connect(self.path,write=True) as db:
            db.execute('UPDATE daily_issues SET rehearsal=0')
        with self.assertRaisesRegex(ValueError,'只能处理'):
            daily_rehearsal.inspect(Path(self.path),DAY,'',discard=True)
        app = self.instance(dict(enabled=True,writer_token=self.key,rehearsal_day=DAY))
        self.assertNotIn('daily_writer',app.extensions)
        with connect(self.path) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM daily_saves').fetchone()[0],1)
