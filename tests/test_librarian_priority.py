"""临时目录和回环假模型。线程只能交回本次计算结果，只有主循环能取题、交答。"""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
from types import SimpleNamespace
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

import mission_librarian as librarian
import mission_priority as priority
import mission_recap


class Stop(BaseException):
    pass


class BlockedModel(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        self.rfile.read(int(self.headers['Content-Length']))
        if self.server.partial:
            self.send_response(200)
            self.send_header('Content-Length', '500')
            self.end_headers()
            self.wfile.write(b'{"choices":[')
            self.wfile.flush()
        self.server.started.set()
        self.connection.settimeout(3)
        if self.connection.recv(1) == b'':
            self.server.closed.set()


def filed():
    args = json.dumps(dict(title='测量', folder='笔记', summary='量了两次', points=['尺寸相同']))
    return '', [dict(id='one', function=dict(name='file_document', arguments=args))]


class PriorityTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.doc = Path(tmp.name) / 'doc.txt'
        self.doc.write_text('测量记录')
        self.store = SimpleNamespace(root=self.doc.parent, find=lambda n: self.doc)
        self.main = threading.get_ident()
        self.requests = []
        self.question = dict(id=16, turn=2)
        self.queued = threading.Event()
        self.model_exit = threading.Event()
        self.addCleanup(self.model_exit.set)
        poll = patch.object(priority, 'POLL', .025)
        poll.start()
        self.addCleanup(poll.stop)

    def call(self, method, path, payload):
        self.assertEqual(threading.get_ident(), self.main)
        self.requests.append((path, payload))
        if path == '/asks/next':
            return dict(data=dict(next=self.question if self.queued.is_set() else None))
        if path == '/jobs/next':
            return dict(data=dict(next=None))
        if path == '/filing/next':
            return dict(data=dict(next=dict(id=7, turn='a')))
        if path == '/filing/7/text':
            return dict(data=dict(messages=[dict(role='user', content='测量记录')], tools=[]))
        if path == '/filing/7/done':
            return dict(data=dict(doc_id=1))
        if path == '/recap/next':
            return dict(data=dict(next=dict(kind='project', user_id=3, user_name='虚构',
                                            term='2026', dossier={}, projects_hash='rev')))
        if path.endswith('/release'):
            return dict(data={})
        self.fail(path)

    def line(self):
        return priority.Questions(self.call, lambda m: None, 5, False)

    def blocked(self, *args):
        self.queued.set()
        self.model_exit.wait(3)
        return filed()

    def test_disconnect_before_first_byte_and_mid_response(self):
        for partial in (False, True):
            with self.subTest(partial=partial), ThreadingHTTPServer(('127.0.0.1', 0), BlockedModel) as model:
                model.started = self.queued
                model.closed = threading.Event()
                model.partial = partial
                self.queued.clear()
                thread = threading.Thread(target=model.handle_request, daemon=True)
                thread.start()
                queue = self.line()
                with self.assertRaises(priority.Interrupted):
                    queue.run(librarian.complete, f'http://127.0.0.1:{model.server_port}/v1/chat/completions', 'test', [])
                self.assertTrue(model.closed.wait(1), '模型仍占着旧连接')
                self.assertIs(queue.next(), self.question)
                if not queue.ready():
                    self.assertTrue(queue.retiring.wait(1))
                thread.join(1)

    def test_computation_finishing_inside_claim_is_discarded(self):
        done = threading.Event()
        def claim(*args):
            self.model_exit.set()
            self.assertTrue(done.wait(1))
            return self.call(*args)

        def work():
            self.blocked()
            done.set()
            return '完整但已过时'

        queue = priority.Questions(claim, lambda m: None, 5, False)
        with self.assertRaises(priority.Interrupted):
            queue.run(work)
        self.assertIs(queue.next(), self.question)
        self.assertEqual(len(self.requests), 1)

    def test_filing_pauses_before_text_or_during_model_then_resumes(self):
        for step in ('extract', 'complete'):
            with self.subTest(step=step), patch.object(librarian, 'awake', return_value=True):
                self.requests.clear()
                self.queued.clear()
                self.model_exit.clear()
                queue = self.line()
                with patch.object(librarian, step, self.blocked), self.assertRaises(priority.Interrupted):
                    librarian.file_next(self.call, 'url', 'model', self.store, str, queue.run)
                self.model_exit.set()
                self.assertTrue(queue.retiring.wait(1))
                self.assertEqual(self.requests[0], ('/filing/next', {'interruptible': True}))
                self.assertEqual(self.requests[-1], ('/filing/7/release', {'turn':'a', 'transient':True}))
                self.assertEqual(sum(k.endswith('/text') for k, _ in self.requests), int(step == 'complete'))
                self.assertFalse(any(k.endswith('/done') for k, _ in self.requests))
                self.assertIs(queue.next(), self.question)
                self.queued.clear()
                with patch.object(librarian, 'complete', return_value=filed()):
                    self.assertEqual(librarian.file_next(self.call, 'url', 'model', self.store, str, queue.run), (7, True))
                self.assertEqual(self.requests[-1][0], '/filing/7/done')
                self.assertEqual(self.requests[-1][1]['turn'], 'a')
                self.assertEqual(self.requests[-2][1]['turn'], 'a')

    def test_already_submitting_is_never_released(self):
        def commit(*args):
            if args[1].endswith('/done'):
                self.queued.set()
            return self.call(*args)
        queue = self.line()
        with patch.object(librarian, 'awake', return_value=True), patch.object(librarian, 'complete', return_value=filed()):
            self.assertEqual(librarian.file_next(commit, 'url', 'model', self.store, str, queue.run), (7, True))
        self.assertIs(queue.next(), self.question)
        self.assertEqual([k for k, _ in self.requests if k.endswith(('/done','/release'))], ['/filing/7/done'])

    def test_tidy_drops_only_open_step_and_rechecks_source(self):
        queue = self.line()
        desk = librarian.Tidying(self.call, 'url', 'model', self.store, str, queue.run)
        desk.item = dict(id=3, rev=4, name='整理')
        desk.looked, desk.strikes = time.monotonic(), 1
        kept = dict(steps={'first': ['已核对']}, given={'rev': 4})
        desk.desk._save(3, kept)
        def question(item, load, ask, *args):
            desk.desk.open = dict(talk=['尚未交回'])
            return ask([], [])
        with patch.object(librarian, 'awake', return_value=True), patch.object(librarian, 'complete', self.blocked), \
             patch.object(desk.desk, 'turn', question), self.assertRaises(priority.Interrupted):
            desk.turn()
        self.model_exit.set()
        self.assertTrue(queue.retiring.wait(1))
        self.assertEqual((desk.looked, desk.desk.open, desk.strikes), (None, None, 1))
        self.assertEqual(desk.desk._saved(3), kept)
        self.assertIs(queue.next(), self.question)
        self.assertEqual({k for k, _ in self.requests}, {'/asks/next'})
        with patch.object(desk, 'call', return_value=dict(data=dict(next=None))) as reload:
            self.assertIsNone(desk.turn())
            reload.assert_called_once_with('POST', '/tidy/next', {})

    def test_recap_yields_without_writing_or_charging_a_retry(self):
        queue = self.line()
        book = mission_recap.Recapping(self.call, 'url', 'model', str,
                                       lambda *a: queue.run(self.blocked), lambda u: True)
        with patch.object(mission_recap, 'format_project_prompt', return_value='回顾'), self.assertRaises(priority.Interrupted):
            book.turn()
        self.model_exit.set()
        self.assertTrue(queue.retiring.wait(1))
        self.assertEqual([p for p, _ in self.requests if p.startswith('/recap/')], ['/recap/next', '/recap/release'])
        self.assertIs(self.requests[-1][1]['transient'], True)
        self.assertIs(queue.next(), self.question)

    def test_foreground_drains_both_questions_despite_unknown_release(self):
        class Offline(Exception):
            exit_code = 5
        waiting = [self.question, dict(id=25, turn=1)]
        answered = []
        def call(*args):
            if args[1] == '/asks/next' and self.queued.is_set():
                if not waiting:
                    raise Stop()
                return dict(data=dict(next=waiting.pop(0)))
            result = self.call(*args)
            if args[1].endswith('/release'):
                raise Offline()
            return result
        def respond(item, *args):
            self.assertEqual(threading.get_ident(), self.main)
            answered.append((item['id'], item['turn']))
            return True, 1
        with patch.object(librarian, 'complete', self.blocked), patch.object(librarian, 'awake', return_value=True), \
              patch.object(librarian, 'respond', respond), self.assertRaises(Stop):
            librarian.serve(call, 'url', 'model', store=self.store, recap=False, tidy=False)
        self.assertEqual(answered, [(16,2), (25,1)])
        self.assertEqual(sum(p == '/filing/next' for p, _ in self.requests), 1)

    def test_foreground_never_waits_for_a_second_release_request(self):
        for kind in ('filing', 'recap'):
            with self.subTest(kind=kind):
                self.queued.clear()
                self.model_exit.clear()
                checked = []
                def call(method, path, payload):
                    self.assertFalse(path.endswith('/release'), '有人等回答时不能再发一次暂退')
                    if kind == 'recap' and path == '/filing/next':
                        return dict(data=dict(next=None))
                    out = self.call(method, path, payload)
                    if path == '/recap/next':
                        out['data']['next']['turn'] = 'r'
                    if path == '/asks/next' and out['data']['next']:
                        checked.append(payload.get('handoff'))
                        out['data']['handoff_checked'] = True
                    return out
                def respond(item, *args):
                    self.assertIs(item, self.question)
                    self.model_exit.set()
                    raise Stop()
                with patch.object(librarian, 'complete', self.blocked), patch.object(librarian, 'awake', return_value=True), \
                        patch.object(mission_recap, 'format_project_prompt', return_value='回顾'), \
                        patch.object(librarian, 'respond', respond), self.assertRaises(Stop):
                    librarian.serve(call, 'url', 'model', store=self.store, tidy=False)
                self.assertEqual(checked, [dict(kind='filing', id=7, turn='a') if kind == 'filing' else
                                           dict(kind='recap', user_id=3, term='2026', style='factual', turn='r')])

    def test_background_failure_does_not_pause_question_polling(self):
        self.store.find = lambda n: None
        sleeps = []
        def delay(seconds):
            sleeps.append(seconds)
            self.queued.set()
        with patch.object(librarian.time, 'sleep', delay), patch.object(librarian, 'awake', return_value=True), \
                patch.object(librarian, 'respond', side_effect=Stop), self.assertRaises(Stop):
            librarian.serve(self.call, 'url', 'model', interval=20, store=self.store, recap=False, tidy=False)
        self.assertEqual(sleeps, [priority.POLL])
        self.assertEqual(sum(p == '/filing/next' for p, _ in self.requests), 1)

    def test_once_never_asks_for_another_question_after_one_index_batch(self):
        polls = []
        def call(method, path, payload):
            if path == '/asks/next':
                polls.append(path)
                self.assertEqual(len(polls), 1)
            return self.call(method, path, payload)
        with patch.object(librarian.mission_find, 'Index') as index, patch.object(librarian, 'file_next', return_value=None):
            index.return_value.turn.return_value = True
            result = librarian.serve(call, 'url', 'model', store=self.store, once=True,
                                     meaning=SimpleNamespace(codes=str, model='embed'), recap=False, tidy=False)
        self.assertIsNone(result['data']['handled'])
        self.assertEqual(polls, ['/asks/next'])

    def test_background_rejects_truncated_model_reply_even_with_a_complete_first_tool(self):
        calls = filed()[1] + [dict(function=dict(name='file_document', arguments='{"title":'))]
        raw = dict(choices=[dict(finish_reason='length', message=dict(tool_calls=calls))])
        with patch.object(priority, 'open_model') as opened:
            opened.return_value.__enter__.return_value.read.return_value = json.dumps(raw).encode()
            with self.assertRaises(librarian.ModelError):
                librarian.complete('http://localhost/', 'model', [], [], True, librarian.WAIT, librarian.OUTPUT)

    def test_embedding_yields_and_retries_before_index_is_marked_done(self):
        written = []
        class Index:
            def __init__(self, root, meaning, *, check):
                self.meaning = meaning
                self.changed = False
            def turn(self):
                written.append(self.meaning.codes(['测试']))
                raise Stop()
        def codes(text):
            if not self.model_exit.is_set():
                self.blocked()
                return '旧的'
            return '新的'
        def respond(item, *args):
            self.assertIs(item, self.question)
            self.assertEqual(written, [])
            self.queued.clear()
            self.model_exit.set()
            return True, 1
        with patch.object(librarian, 'file_next', return_value=None), patch.object(librarian, 'respond', respond), \
                patch.object(librarian.mission_find, 'Index', Index), self.assertRaises(Stop):
            librarian.serve(self.call, 'url', 'model', store=self.store, recap=False, tidy=False,
                            meaning=SimpleNamespace(model='embed', codes=codes))
        self.assertEqual(written, ['新的'])
