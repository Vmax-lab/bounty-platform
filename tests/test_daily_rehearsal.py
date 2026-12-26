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
