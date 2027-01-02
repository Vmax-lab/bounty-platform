"""Real child processes and a temporary ledger. No network or model calls."""
import json
import select
import subprocess
import sys
from threading import Event
from unittest.mock import Mock, patch

from daily_writer import writer
from bounty import daily, daily_work
from bounty.db import connect
from tests.test_daily import DAY, paper
from tests.test_daily_writer import WritingFixture, completion


CHILD = """
import json, os, signal, sys
from daily_writer import writer as w
mode = sys.argv.pop(1)
if mode == 'idle':
    def serve(profile, gate, stop, demand_only=False, once=False):
        print('poll',flush=True)
        if not once:
            stop.wait(20)
    w.serve = serve
else:
    job = json.load(sys.stdin)
    editor = w.Editor
    def transport(endpoint,token,route,body,timeout):
        if route.endswith('/done'):
            if mode=='lost':
                os._exit(13)
            return 200,dict(ok=True,data=dict(accepted=[1]))
        data = dict(next=job) if route.endswith('/next') else dict(active=True,pending=0)
        return 200,dict(ok=True,data=data)
    def model(key,path,body):
        if mode=='crash':
            os._exit(12)
        if mode=='term':
            os.kill(os.getpid(),signal.SIGTERM)
        result = dict(items=[dict(id=1,grade='一般',reason='改进有限。',score=58)])
        choice = dict(finish_reason='stop',message=dict(content=json.dumps(result)))
        return 200,{},dict(choices=[choice],usage=dict(prompt_tokens=500,completion_tokens=100))
    w.Editor = lambda profile,gate: editor(profile,transport,model,gate)
w.main()
"""


class Resident(WritingFixture):
    def setUp(self):
        super().setUp()
        self.config = self.root/'profile.json'
        self.config.write_text(json.dumps(self.profile))
        self.config.chmod(0o600)

    def command(self,mode='idle'):
        return [sys.executable,'-B','-S','-c',CHILD,mode,'--config',str(self.config)]

    def test_single_instance_includes_once_and_releases_on_term_or_kill(self):
        for graceful in (True,False):
            with subprocess.Popen(self.command(),stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True) as child:
                try:
                    self.assertTrue(select.select([child.stdout],[],[],10)[0])
                    self.assertEqual(child.stdout.readline().strip(),'poll')
                    other = subprocess.run(self.command()+['--once'],capture_output=True,text=True,timeout=10)
                    self.assertNotEqual(other.returncode,0)
                    self.assertNotIn('poll',other.stdout)
                    self.assertIn('运行',other.stderr)
                    if graceful:
                        child.terminate()
                    else:
                        child.kill()
                    result = child.wait(10)
                    self.assertEqual(result==0,graceful)
                finally:
                    if child.poll() is None:
                        child.kill()
            again = subprocess.run(self.command()+['--once'],capture_output=True,text=True,timeout=10)
            self.assertEqual((again.returncode,again.stdout.strip()),(0,'poll'))

    def restart(self, mode):
        daily.ingest(self.path,DAY,[paper()])
        job = daily_work.next_one(self.path)
        first = subprocess.run(self.command(mode)+['--once'],input=json.dumps(job),text=True,
                               capture_output=True,timeout=15)
        self.assertEqual(first.returncode,{'crash':12,'lost':13,'term':0}[mode],first.stderr)
        with connect(self.path,write=True) as db:
            db.execute("UPDATE daily_items SET due=0")
        self.assertIsNone(self.editor.turn())  # expire the abandoned lease and observe backoff
        with connect(self.path,write=True) as db:
            db.execute("UPDATE daily_items SET due=0")
        result = self.editor.turn()
        self.model.assert_not_called()
        self.assertEqual(self.editor.pool.db.execute('SELECT count(*) FROM calls').fetchone()[0],1)
        return result

    def test_death_during_request_keeps_the_reservation_and_holds_for_reconciliation(self):
        self.assertEqual(self.restart('crash'),0)
        with connect(self.path) as db:
            self.assertTrue(json.loads(db.execute('SELECT assessment FROM daily_items').fetchone()[0])['hold'])

    def test_term_during_request_finishes_and_a_repeated_lease_reuses_the_result(self):
        self.assertEqual(self.restart('term'),1)

    def test_death_after_result_before_delivery_replays_without_purchase(self):
        self.assertEqual(self.restart('lost'),1)
        with connect(self.path) as db:
            self.assertEqual(db.execute('SELECT stage FROM daily_items').fetchone()[0],'rejected')

    def test_idle_backoff_is_bounded_and_resets_after_work(self):
        for clicks,maximum in ((True,20),(False,60)):
            stop = Mock()
            waits = []
            stop.wait.side_effect = waits.append
            stop.is_set.side_effect = lambda:len(waits)>=7
            editor = Mock()
            editor.turn.side_effect = [None]*6+[1,None]
            with patch.object(writer,'Editor',return_value=editor):
                writer.serve(self.profile,writer.Gate(),stop,clicks)
            self.assertEqual(max(waits),maximum)
            self.assertEqual(waits[-1],waits[0])
            self.assertLess(waits[0],maximum)
            self.assertEqual(waits[:-1],sorted(waits[:-1]))
            editor.pool.close.assert_called_once()

    def test_disconnect_site_restart_then_next_beijing_day(self):
        tomorrow = '2026-12-26'
        daily.ingest(self.path,DAY,[paper()])
        stop = Event()
        now = [DAY]
        queries = []
        def transport(*args):
            if args[2].endswith('/next'):
                queries.append(now[0])
                if len(queries)==1:
                    raise OSError()
                if len(queries)==2:
                    return 503,{}
                if len(queries)==4:
                    now[0]=tomorrow
                    daily.ingest(self.path,tomorrow,[paper(2)])
                if len(queries)>=5:
                    stop.set()
            return self.transport(*args)
        self.editor.request = transport
        self.model.side_effect = [completion([dict(id=n,grade='一般',reason='改进有限。',score=58)]) for n in [1,2]]
        with patch.object(writer,'Editor',return_value=self.editor),patch.object(stop,'wait') as wait, \
                patch('daily_writer.pool.day',side_effect=lambda:now[0]):
            writer.serve(self.profile,writer.Gate(),stop)
        self.assertEqual(wait.call_count,3)
        self.assertEqual(self.model.call_count,2)
        with connect(self.path) as db:
            self.assertEqual([tuple(r) for r in db.execute('SELECT day,stage FROM daily_items ORDER BY id')],
                             [(DAY,'rejected'),(tomorrow,'rejected')])
