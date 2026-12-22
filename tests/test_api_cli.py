import contextlib
from datetime import datetime, timedelta, timezone
import io
import json
import os
from pathlib import Path
import re
import tempfile
import threading
import unittest
from unittest.mock import patch
import urllib.error

from werkzeug.serving import make_server
from app import create_app
from bounty.db import connect
from bounty.service import act, create_task
from mission_cli import CLIError, Client, main, server_url


class Fixture(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = str(Path(self.temp.name) / 'business.sqlite3')
        self.app = create_app({'TESTING': True, 'DATABASE': self.path, 'SECRET_KEY': 'test-only'})
        with connect(self.path, write=True) as db:
            db.executemany("INSERT INTO users(name,password) VALUES (?, '!')", [('owner',), ('worker',), ('other',)])
        self.browser = self.app.test_client()
        self.api = self.app.test_client()
        self.tokens = {uid: self.issue(uid) for uid in (1, 2, 3)}
        self.data = dict(title='准备算法分享', description='整理例题', requirements='文档链接', tags=['讲解'],
                         deadline=(datetime.now(timezone.utc) + timedelta(days=3)).isoformat())

    def tearDown(self):
        self.temp.cleanup()

    def issue(self, uid):
        with self.browser.session_transaction() as session:
            session['user_id'] = uid
        self.browser.get('/cli')
        with self.browser.session_transaction() as session:
            csrf = session['csrf']
        response = self.browser.post('/cli', data={'csrf': csrf})
        self.assertEqual(response.status_code, 200)
        return re.search(r'<textarea[^>]*>([^<]+)</textarea>', response.text).group(1)

    def call(self, path, uid=1, data=None, status=200):
        headers = {'Authorization': 'Bearer ' + self.tokens[uid]}
        response = self.api.get('/api/v1' + path, headers=headers) if data is None else self.api.post(
            '/api/v1' + path, json=data, headers=headers)
        self.assertEqual(response.status_code, status, response.text)
        self.assertTrue(response.is_json)
        self.assertEqual(response.json['ok'], status < 400)
        return response.json.get('data', response.json.get('error'))


class APITest(Fixture):
    def test_calendar_uses_local_deadlines_including_dst_and_empty_days(self):
        path = '/tasks/calendar?date=2026-03-08&tz=America/Los_Angeles'
        # Spring forward. The local day runs from 08:00Z until 07:00Z, end excluded.
        with connect(self.path, write=True) as db:
            for at in ('2026-03-08T07:59:59', '2026-03-08T08:00:00', '2026-03-09T06:59:59', '2026-03-09T07:00:00'):
                db.execute("""INSERT INTO tasks(title,description,category,importance,urgency,deadline,requirements,owner_id,created_at)
                    VALUES ('到期','','代码','light','normal',?,'',1,'2025-01-01T00:00:00+00:00')""", (at + '+00:00',))
        with patch('bounty.agenda.now', return_value='2026-03-08T08:00:00+00:00'):
            day = self.call(path + '&view=day')
        self.assertEqual([item['id'] for item in day['items']], [2, 3])
        self.assertEqual([item['local_deadline'][-6:] for item in day['items']], ['-08:00', '-07:00'])
        self.assertEqual(day['days'], [dict(date='2026-03-08', total=2, open=2, active=0, review=0, done=0, overdue=1)])
        week = self.call(path)
        self.assertEqual((week['start'], week['end'], len(week['days']), week['total']), ('2026-03-02', '2026-03-09', 7, 3))
        month = self.call('/tasks/calendar?view=month&date=2028-02-29')
        self.assertEqual((len(month['days']), month['end'], month['total']), (29, '2028-03-01', 0))
        week = self.call('/tasks/calendar?date=2027-01-01')
        self.assertEqual((week['start'], week['end']), ('2026-12-28', '2027-01-04'))

    def test_calendar_uses_root_project_and_current_assignments_without_leaking_counts(self):
        path = '/tasks/calendar?view=day&date=2099-01-01&tz=Asia/Shanghai'
        task = self.call('/tasks', data=dict(self.data, deadline='2098-12-31T16:00:00Z', project='新项目',
                                             private=True, kind='team', assignee=2, members=[2]), status=201)
        tid = task['id']
        self.assertEqual([m['id'] for m in task['members']], [2])
        piece = dict(title='写测试', tag='讲解', kind='standard-normal', members=[2, 2])
        for bad in ([3], [1], [2, 3], [999], '2'):
            self.call(f'/tasks/{tid}/pieces', data=dict(piece, members=bad), status=400)
        sub = self.call(f'/tasks/{tid}/pieces', data=piece, status=201)
        self.assertEqual((sub['status'], sub['deadline']), ('active', task['deadline']))
        self.assertEqual([e['kind'] for e in sub['events']], ['assign'])
        with connect(self.path, write=True) as db:
            db.execute("UPDATE tasks SET project='旧项目' WHERE parent_id=?", (tid,))
        filtered = path + '&project=新项目&assignee_id=2&tag=讲解'
        result = self.call(filtered + '&mine=1', uid=2)
        self.assertEqual((result['total'], result['days'][0]['active']), (2, 2))
        self.assertEqual([r['project'] for r in result['items']], ['新项目', '新项目'])
        self.assertEqual(self.call(filtered + f'&parent_id={tid}&q=测试')['total'], 1)
        self.assertEqual(self.call('/tasks?project=新项目')['total'], 1)
        self.assertEqual(self.call(filtered, uid=3)['days'][0]['total'], 0)
        self.assertEqual(self.call(path, uid=3)['items'], [])
        self.call(f'/tasks/{tid}/extensions/push', data=dict(deadline='2099-01-02T00:00:00Z', body='改期'))
        self.assertEqual([r['id'] for r in self.call(path)['items']], [sub['id']])
        self.assertEqual(self.call(path.replace('01-01', '01-02'))['total'], 1)
        from bounty import archive
        archive.soft_delete(self.path, tid, 1)
        self.assertEqual(self.call(path)['total'], 0)

    def test_calendar_counts_the_entire_period_while_paging_and_respects_archive(self):
        with connect(self.path, write=True) as db:
            db.executemany("""INSERT INTO tasks(title,description,category,importance,urgency,deadline,requirements,owner_id,created_at,status)
                VALUES ('同一天','','代码','light','normal','2020-01-01T00:00:00+00:00','',1,'2019-01-01T00:00:00+00:00',?)""",
                           [('open',)] * 100 + [('review',), ('done',)])
        path = '/tasks/calendar?view=day&date=2020-01-01&tz=UTC&limit=100'
        first, last = self.call(path), self.call(path + '&offset=100')
        self.assertEqual((first['total'], first['next_offset'], last['next_offset']), (102, 100, None))
        self.assertEqual([i['id'] for i in first['items'] + last['items']], list(range(1, 103)))
        self.assertEqual(first['days'], last['days'])
        self.assertEqual(first['days'][0]['overdue'], 101)
        self.assertEqual(self.call(path + '&archived=0')['total'], 1)
        self.assertEqual(self.call(path + '&archived=1&status=review')['total'], 1)
        self.assertEqual(self.call(path + '&mine=1', uid=2)['total'], 0)

    def test_calendar_web_login_and_bearer_stay_separate_and_validate_inputs(self):
        path = '/tasks/calendar?view=day&date=2099-01-01'
        self.assertEqual(self.api.get(path).status_code, 401)
        self.assertEqual(self.browser.get('/api/v1' + path).status_code, 401)
        self.browser.set_cookie('tz', 'America%2FLos_Angeles')
        response = self.browser.get(path)
        self.assertEqual(response.headers['Cache-Control'], 'no-store')
        self.assertEqual(response.json['data']['tz'], 'America/Los_Angeles')
        self.assertEqual(response.json, dict(ok=True, data=self.call(path + '&tz=America/Los_Angeles', uid=3)))
        for query in ('date=2027-02-29', 'date=9999-12-31', 'date=20270101', 'view=year', 'tz=Other/Zone',
                      'mine=5', 'limit=101', 'offset=-1', 'archived=bad', 'status=oops', 'parent_id=bad'):
            self.call('/tasks/calendar?' + query, status=400)
        self.assertEqual(self.browser.get('/tasks/calendar?view=bad').status_code, 400)

    def test_activity_filters_private_tasks_pieces_and_topics_without_marking_read(self):
        project = '小组_%'
        path = '/activity?project=小组_%25'
        task = self.call('/tasks', data={**self.data, 'project': project, 'kind': 'team',
                                         'private': True, 'viewers': [2], 'join_self': True}, status=201)
        piece = self.call(f"/tasks/{task['id']}/pieces",
                          data=dict(title='准备题目', note='图论', tag='讲解', kind='standard-normal'), status=201)
        other = self.call('/tasks', data={**self.data, 'project': '别组'}, status=201)
        post = dict(title='小组_%话题', body='正文不应被下载')
        linked = self.call('/talk', data=dict(post, task_id=piece['id']), status=201)
        self.call('/talk', data=dict(post, task_id=other['id']), status=201)
        self.call('/talk', data=dict(post, title='小组123'), status=201)
        free = self.call('/talk', data=post, status=201)
        with connect(self.path, write=True) as db:
            db.execute("UPDATE topics SET only_for=',1,2,' WHERE id=?", (free['topic']['id'],))
            db.execute("UPDATE tasks SET project='旧组' WHERE id=?", (piece['id'],))
        self.assertEqual(self.call(path, uid=3)['items'], [])
        result = self.call(path, uid=2)
        rows = result['items']
        self.assertEqual(len(rows), 4)
        self.assertEqual({r['id'] for r in rows if r['kind'] != 'topic'}, {task['id'], piece['id']})
        self.assertIn(dict(kind='topic', id=linked['topic']['id'], parent_id=piece['id'],
                           last_id=linked['posts'][0]['id']), rows)
        self.assertIn(dict(kind='topic', id=free['topic']['id'], parent_id=None,
                           last_id=free['posts'][0]['id']), rows)
        self.assertTrue(all(set(r) == {'id','kind','parent_id','last_id'} for r in rows))
        with connect(self.path) as db:
            self.assertFalse(db.execute('SELECT 1 FROM topic_reads WHERE user_id=2').fetchone())
        first = self.call(path + '&limit=2', uid=2)
        second = self.call(path + '&limit=2&offset=' + str(first['next_offset']), uid=2)
        self.assertEqual(first['items'] + second['items'], rows)
        self.assertIsNone(second['next_offset'])
        with connect(self.path, write=True) as db:
            db.execute("UPDATE tasks SET deleted_at='2026-01-01' WHERE id=?", (task['id'],))
        self.assertEqual([r['id'] for r in self.call(path, uid=2)['items']], [free['topic']['id']])

    def test_activity_validation(self):
        self.assertEqual(self.api.get('/api/v1/activity?project=x').status_code, 401)
        for query in ('', 'project=  ', 'project=' + 'x'*31, 'project=x&limit=101', 'project=x&offset=-1'):
            self.call('/activity?' + query, status=400)

    def test_results_phases_and_edits(self):
        tid = self.call('/tasks', data={**self.data, 'kind': 'team', 'members': [2, 3]}, status=201)['id']
        path = f'/tasks/{tid}'
        got = self.call(path + '/deliveries', uid=2, data={'body': '第一段', 'people': [3]}, status=201)
        self.assertEqual((got['status'], got['reward']['key'], got['reward']['have'], got['reward']['left']), ('active', 'standard-normal', 1, 4))
        self.assertEqual((got['deliveries'][0]['body'], got['deliveries'][0]['via']), ('第一段', 'cli'))
        self.assertEqual(got['reward']['xp'], 6)
        outsider = self.call('/tasks', uid=2, data=self.data, status=201)['id']
        self.call(f'/tasks/{outsider}/deliveries', uid=1, data={'body': '没在做'}, status=400)
        self.call(path + '/deliveries', uid=2, data={'body': '一段', 'people': 'ann'}, status=400)

        def patch_task(uid, data, status=200):
            response = self.api.patch('/api/v1' + path, json=data, headers={'Authorization': 'Bearer ' + self.tokens[uid]})
            self.assertEqual(response.status_code, status, response.text)
            return response.json.get('data')
        self.assertEqual(patch_task(1, {'title': '新标题', 'tags': ['讲解', '代码']})['title'], '新标题')
        patch_task(2, {'title': '抢改'}, 400)
        patch_task(1, {}, 400)
        self.call(path + '/phase', data={'deadline': '2099-01-01T00:00:00'}, status=400)
        follow = self.call(path + '/phase', data={'deadline': '2099-01-01T00:00:00Z', 'body': '辛苦'}, status=201)
        self.assertEqual((follow['title'], follow['status'], len(follow['members'])), ('新标题（第 2 期）', 'active', 2))
        self.assertEqual(self.call(path)['status'], 'done')
        done = self.call(f"/tasks/{follow['id']}/actions", uid=2, data={'action': 'submit', 'body': '完成', 'people': [3]})
        self.assertEqual((done['status'], done['reward']['have']), ('review', 2))

    def test_assignment_extension_and_review_use_existing_roles(self):
        task = self.call('/tasks', data={**self.data, 'assignee': 2, 'owner_id': 3, 'future_option': True}, status=201)
        tid = task['id']; path = f'/tasks/{tid}'
        self.assertEqual((task['owner_id'], [m['id'] for m in task['members']], task['status']), (1, [2], 'active'))
        self.call(path + '/actions', uid=3, data={'action': 'submit', 'body': '越权'}, status=400)
        later = (datetime.now(timezone.utc) + timedelta(days=5)).isoformat()
        self.call(path + '/extensions/ask', uid=2, data={'deadline': later, 'body': '补充样例'})
        mine = self.call('/mine')
        self.assertIn(tid, [row['id'] for row in mine['yours']])
        self.call(path + '/extensions/approve', uid=2, data={}, status=400)
        extended = self.call(path + '/extensions/approve', data={})
        self.assertEqual(extended['extensions'][0]['status'], 'approved')
        self.call(path + '/actions', uid=2, data={'action': 'submit', 'body': 'https://example.test/result'})
        self.call(path + '/actions', uid=3, data={'action': 'accept'}, status=400)
        self.call(path + '/actions', data={'action': 'return', 'body': '补充复杂度'})
        self.call(path + '/actions', uid=2, data={'action': 'submit', 'body': '已补充'})
        self.assertEqual(self.call(path + '/actions', data={'action': 'accept'})['status'], 'done')
        self.call(path + '/actions', data={'action': 'accept'}, status=400)
        with connect(self.path) as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM honors WHERE task_id=?', (tid,)).fetchone()[0], 1)
        self.call(path + '/clap', uid=3, data={})
        self.call(path + '/clap', uid=2, data={}, status=400)

    def test_team_join_split_and_credit(self):
        task = self.call('/tasks', data={**self.data, 'kind': 'team', 'team_size': 2, 'join_self': True}, status=201)
        path = '/tasks/' + str(task['id'])
        self.call(path + '/actions', uid=2, data={'action': 'join'})
        self.call(path + '/actions', uid=3, data={'action': 'join'}, status=400)
        piece = self.call(path + '/pieces', uid=2,
                          data=dict(title='准备例题', note='图论', tag='讲解', kind='standard-normal'), status=201)
        self.assertEqual(piece['parent_id'], task['id'])
        listed = [item['id'] for item in self.call('/tasks')['items']]      # 浏览列表不含分工
        self.assertIn(task['id'], listed)
        self.assertNotIn(piece['id'], listed)
        self.assertEqual([item['id'] for item in self.call(f"/tasks?parent_id={task['id']}")['items']], [piece['id']])
        self.assertIn(piece['id'], [item['id'] for item in self.call('/tasks?owner_id=2')['items']])
        self.call(path + '/actions', uid=2, data={'action': 'submit', 'body': '完成'})
        done = self.call(path + '/actions', data={'action': 'accept', 'credit': [2]})
        self.assertEqual(done['status'], 'done')
        with connect(self.path) as db:
            self.assertEqual([r[0] for r in db.execute('SELECT user_id FROM honors WHERE task_id=?', (task['id'],))], [2])

    def test_long_titles_need_one_plain_sentence(self):
        long = {**self.data, 'title': 'R07 设备固定命名、CAN 开机服务、左右身份核对与只读开机自检'}
        self.assertIn('brief', self.call('/tasks', data=long, status=400)['message'])
        made = self.call('/tasks', data={**long, 'brief': '给两只手臂起好名字', 'place': 'onsite', 'description': ''}, status=201)
        self.assertEqual((made['brief'], made['place'], made['description']), ('给两只手臂起好名字', 'onsite', ''))
        self.call('/tasks', data={**self.data, 'place': 'moon'}, status=400)
        self.call('/tasks', data={**self.data, 'title': None}, status=400)
        big = self.call('/tasks', data={**self.data, 'kind': 'team', 'members': [2]}, status=201)['id']
        share = dict(title=long['title'], note='', tag='讲解', kind='light-normal')
        self.call(f'/tasks/{big}/pieces', uid=2, data=share, status=400)
        piece = self.call(f'/tasks/{big}/pieces', uid=2, data={**share, 'brief': '核对左右手', 'place': 'desk'}, status=201)
        self.assertEqual((piece['brief'], piece['place']), ('核对左右手', 'desk'))
        said = self.call(f'/tasks/{big}/actions', uid=2, data={'action': 'comment', 'body': '第 3 轮跑完'})
        self.assertEqual(said['status'], 'active')
        with connect(self.path) as db:
            self.assertEqual(db.execute("SELECT via FROM events WHERE body='第 3 轮跑完'").fetchone()[0], 'cli')

    def test_bearer_required_even_with_browser_cookie_and_web_csrf_stays(self):
        with self.browser.session_transaction() as session:
            session['user_id'] = 1
        response = self.browser.post('/api/v1/tasks', json=self.data)
        self.assertEqual(response.status_code, 401)
        response = self.browser.post('/cli', headers={'Authorization': 'Bearer ' + self.tokens[1]})
        self.assertEqual(response.status_code, 400)
        response = self.api.get('/api/v1/me', headers={'Authorization': 'Bearer nonsense'})
        self.assertEqual(response.status_code, 401)
        self.assertNotIn('password', json.dumps(self.call('/members')))
        self.assertNotIn('password', json.dumps(self.call('/me')))

    def test_revocation_is_independent_and_expiration_enforced(self):
        fresh = self.issue(1)
        self.call('/logout', data={})
        self.call('/me', status=401)
        response = self.api.get('/api/v1/me', headers={'Authorization': 'Bearer ' + fresh})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.browser.get('/').status_code, 200)
        with connect(self.path, write=True) as db:
            db.execute('UPDATE cli_local_sessions SET expires=1')
        self.call('/me', uid=2, status=401)

    def test_pagination_validation_and_history(self):
        for n in range(3):
            self.call('/tasks', data={**self.data, 'title': f'任务{n}'}, status=201)
        page = self.call('/tasks?limit=1&offset=0')
        self.assertEqual((page['total'], page['next_offset']), (3, 1))
        tid = page['items'][0]['id']
        next_page = self.call('/tasks?limit=1&offset=1')
        self.assertNotEqual(tid, next_page['items'][0]['id'])
        self.call('/tasks?limit=101', status=400)
        self.call('/tasks?status=nonsense', status=400)
        self.call('/tasks', data={**self.data, 'deadline': '2027-01-20T18:00'}, status=400)
        self.call('/tasks', data={**self.data, 'title': ['not', 'text']}, status=400)
        self.call('/tasks', data={**self.data, 'members': '1,2'}, status=400)
        for note in ('第一次', '第二次'):
            self.call(f'/tasks/{tid}/actions', data={'action': 'comment', 'body': note})
        events = self.call(f'/tasks/{tid}/events?limit=1')
        self.assertEqual(events['items'][0]['body'], '第一次')
        events = self.call(f'/tasks/{tid}/events?after={events["next_after"]}')
        self.assertEqual(events['items'][0]['body'], '第二次')
        self.call('/tasks/999999', status=404)
        self.call('/tasks/99999999999999999999999', status=400)
        self.assertTrue(self.api.get('/api/v1/missing').is_json)
        self.assertEqual(self.call('/tasks', data={**self.data, 'title': 'x' * 150000}, status=413)['code'], 'http_error')


class CLITest(Fixture):
    def setUp(self):
        super().setUp()
        self.server = make_server('127.0.0.1', 0, self.app, threaded=True)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.url = 'http://127.0.0.1:' + str(self.server.server_port)
        self.config = Path(self.temp.name) / 'cli.json'

    def tearDown(self):
        self.server.shutdown(); self.thread.join(); self.server.server_close()
        super().tearDown()

    def command(self, *args, stdin='', token=None):
        out, err = io.StringIO(), io.StringIO()
        with patch.dict(os.environ, {'MISSION_TOKEN': token or '', 'MISSION_SERVER': '', 'MISSION_CONFIG': ''}), \
                patch('sys.stdin', io.StringIO(stdin)), contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main(['--server', self.url, '--config', str(self.config), *args, '--json'])
        return code, json.loads(out.getvalue()), err.getvalue()

    def test_calendar_cli_with_team_and_assigned_share(self):
        def run(*args):
            code, result, _ = self.command('task', *args, token=self.tokens[1])
            self.assertEqual(code, 0, result)
            return result['data']
        task = run('create', '--kind', 'team', '--title', '整理', '--tag', '讲解', '--project', '故事 & 书',
                   '--assignee', '2', '--member', '3', '--deadline', '2099-01-01T18:00:00+08:00', '--requirements', '文档')
        self.assertEqual(sorted(m['id'] for m in task['members']), [2, 3])
        piece = run('split', str(task['id']), '--title', '图表', '--tag', '讲解', '--kind', 'standard-normal', '--member', '2')
        result = run('calendar', '--date', '2099-01-01', '--view', 'month', '--tz', 'Asia/Shanghai', '--mine',
                     '--project', '故事 & 书', '--assignee-id', '2', '--parent-id', str(task['id']))
        self.assertEqual([r['id'] for r in result['items']], [piece['id']])
        from mission_cli import display
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            display(dict(ok=True, data=result), False)
        for expected in ('2099-01-01', '18:00', '故事 & 书', '图表', 'worker', '进行中'):
            self.assertIn(expected, out.getvalue())

    def test_older_server_cannot_silently_drop_split_assignment(self):
        with patch.object(Client, 'call', return_value=dict(ok=True, data=dict(id=83, members=[]))) as send:
            code, result, _ = self.command('task', 'split', '12', '--title', '图表', '--tag', '讲解',
                                           '--kind', 'standard-normal', '--assignee', '2', token=self.tokens[1])
        self.assertEqual((code, result['error']['code']), (4, 'assignment_missing'))
        self.assertIn('#83', result['error']['message'])
        self.assertEqual(send.call_count, 1)
        self.assertEqual(send.call_args.args[2]['members'], [2])

    def test_activity_from_cli(self):
        project = '算法 & 数据'
        tid = self.call('/tasks', data={**self.data, 'project': project}, status=201)['id']
        def snapshot():
            code, result, _ = self.command('activity', '--project', project, token=self.tokens[1])
            self.assertEqual(code, 0, result)
            return result['data']['items']
        before = snapshot()
        self.assertEqual(before, snapshot())
        self.call(f'/tasks/{tid}/actions', data={'action': 'comment', 'body': '进展'})
        latest = self.call(f'/tasks/{tid}/events')['items'][-1]['id']
        self.assertGreater(latest, before[0]['last_id'])
        self.assertEqual(snapshot(), [dict(kind='solo', id=tid, parent_id=None, last_id=latest)])

    def test_web_page_explains_what_to_paste_and_what_logout_affects(self):
        page = self.browser.get('/cli')
        self.assertIn('终端里无需输入网站密码', page.text)
        self.assertIn('mission me', page.text)
        self.assertIn('只撤销当前命令行会话', page.text)
        self.assertIn('MISSION_TOKEN', page.text)
        self.assertNotIn('textarea readonly', page.text)

    def terminal(self, *args, token=''):
        out, err, keyboard = io.StringIO(), io.StringIO(), io.StringIO()
        with patch.dict(os.environ, {'MISSION_TOKEN': token, 'MISSION_SERVER': '', 'MISSION_CONFIG': ''}), \
                patch('sys.stdin', keyboard), patch.object(keyboard, 'isatty', return_value=True), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main(['--server', self.url, '--config', str(self.config), *args])
            self.assertEqual(os.environ['MISSION_TOKEN'], token)
        return code, out.getvalue(), err.getvalue()

    def test_interactive_login_pastes_a_web_credential_and_keeps_the_prompt_on_stderr(self):
        for no_browser in (False, True):
            with self.subTest(no_browser=no_browser), patch('webbrowser.open') as launch, \
                    patch('getpass.getpass', return_value=self.tokens[1]) as hidden:
                args = ['--no-browser'] if no_browser else []
                code, out, err = self.terminal('login', *args)
                self.assertEqual(code, 0)
                self.assertIn(self.url + '/cli', err)
                self.assertIn('无需输入网站密码', err)
                self.assertIn('mission me', err)
                self.assertNotIn('网站密码', out)
                self.assertNotIn(self.tokens[1], out + err)
                hidden.assert_called_once()
                self.assertIn('粘贴', hidden.call_args.args[0])
                if no_browser:
                    launch.assert_not_called()
                else:
                    launch.assert_called_once_with(self.url + '/cli')
        with patch('webbrowser.open') as launch, patch('getpass.getpass') as hidden:
            code, result, err = self.command('login', '--token-stdin', stdin=self.tokens[1])
            self.assertEqual((code, result['ok']), (0, True))
            self.assertNotIn('网站密码', err)
            self.assertNotIn(self.tokens[1], json.dumps(result) + err)
            hidden.assert_not_called()
            launch.assert_not_called()

    def test_member_guidance_does_not_replace_machine_or_ambiguous_errors(self):
        for status, exit_code, hint in ((401, 3, 'mission login'), (403, 3, '权限'), (503, 5, '暂时无法确认')):
            with self.subTest(status=status), patch.object(Client, 'call', side_effect=CLIError('原消息', 'original', exit_code, status)):
                code, out, err = self.terminal('me')
                self.assertEqual((code, out), (exit_code, ''))
                self.assertIn(hint, err)
                self.assertNotIn('停用', err)
                code, result, _ = self.command('me')
                self.assertEqual(code, exit_code)
                self.assertEqual(result, dict(ok=False, error=dict(code='original', message='原消息', status=status)))
        with patch.object(Client, 'call', side_effect=CLIError('写入结果未知', 'outcome_unknown', 5, 503)):
            self.assertEqual(self.terminal('logout'), (5, '', '写入结果未知\n'))

    def test_logout_describes_the_current_cli_only(self):
        code, out, err = self.terminal('logout', token=self.tokens[1])
        self.assertEqual(code, 0)
        self.assertIn('当前命令行', out)
        self.assertIn('MISSION_TOKEN', out)
        self.assertNotIn(self.tokens[1], out + err)
        self.assertEqual(self.command('me', token=self.tokens[1])[0], 3)
        code, result, _ = self.command('logout', token=self.tokens[2])
        self.assertEqual((code, result), (0, dict(ok=True, data=dict(logged_out=True))))

    def test_real_http_login_create_submit_logout_and_config_permissions(self):
        code, result, err = self.command('login', '--token-stdin', stdin=self.tokens[1])
        self.assertEqual(code, 0, result)
        self.assertNotIn(self.tokens[1], json.dumps(result) + err)
        if os.name != 'nt':
            self.assertEqual(self.config.stat().st_mode & 0o777, 0o600)
        code, result, _ = self.command('task', 'create', '--input', '-', stdin=json.dumps({**self.data, 'assignee': 2}))
        self.assertEqual(code, 0, result); tid = result['data']['id']
        body = Path(self.temp.name) / '成果 文档.txt'; body.write_text('交付说明\nhttps://example.test/result', encoding='utf-8')
        code, result, _ = self.command('task', 'submit', str(tid), '--body-file', str(body), token=self.tokens[2])
        self.assertEqual(code, 0, result)
        code, result, _ = self.command('task', 'accept', str(tid))
        self.assertEqual(code, 0, result)
        self.assertEqual(result['data']['status'], 'done')
        self.assertEqual(self.command('logout')[0], 0)
        self.assertEqual(self.command('me')[0], 3)
        self.assertNotIn(self.url, json.loads(self.config.read_text())['tokens'])

    def test_results_edit_phase_and_delete_from_the_command_line(self):
        ann = self.tokens[2]
        self.command('login', '--token-stdin', stdin=self.tokens[1])
        tid = str(self.command('task', 'create', '--kind', 'team', '--member', '2', '--member', '3', '--input', '-',
                               stdin=json.dumps(self.data))[1]['data']['id'])
        code, result, _ = self.command('task', 'deliver', tid, '--with', '3', '--body', '第一段', token=ann)
        self.assertEqual((code, result['data']['reward']['have']), (0, 1), result)
        out = io.StringIO()
        with patch.dict(os.environ, {'MISSION_TOKEN': ann}), contextlib.redirect_stdout(out):
            main(['--server', self.url, '--config', str(self.config), 'task', 'show', tid])
        self.assertIn('[阶段成果]  worker：第一段', out.getvalue())
        self.assertEqual(self.command('task', 'edit', tid, '--title', '抢改', token=ann)[0], 4)
        code, result, _ = self.command('task', 'edit', tid, '--title', '新标题', '--tag', '代码')
        self.assertEqual((code, result['data']['title'], result['data']['tags']), (0, '新标题', ['代码']))
        code, result, _ = self.command('task', 'edit', tid, '--brief', '办好这次分享', '--place', 'onsite')
        self.assertEqual((code, result['data']['brief'], result['data']['place']), (0, '办好这次分享', 'onsite'))
        code, result, _ = self.command('task', 'edit', tid, '--viewer', '2')
        self.assertEqual((code, result['data']['private'], sorted(person['id'] for person in result['data']['viewers'])), (0, True, [1, 2, 3]), result)
        self.assertEqual(self.command('task', 'edit', tid, '--public', '--private')[0], 2)
        self.assertFalse(self.command('task', 'edit', tid, '--public')[1]['data']['private'])
        hidden = self.command('task', 'create', '--input', '-', '--private', stdin=json.dumps(self.data))[1]['data']
        self.assertEqual(([person['id'] for person in hidden['viewers']], self.command('task', 'show', str(hidden['id']), token=ann)[0]), ([1], 4))
        code, result, _ = self.command('task', 'split', tid, '--title', '借教室', '--tag', '讲解', '--kind', 'light-normal',
                                       '--place', 'onsite', '--brief', '借好周六下午的教室', '--body', '要有投影')
        self.assertEqual((code, result['data']['brief'], result['data']['place']), (0, '借好周六下午的教室', 'onsite'), result)
        code, result, _ = self.command('task', 'phase', tid, '--deadline', '2099-01-01T00:00:00Z', '--body', '辛苦')
        self.assertEqual((code, result['data']['title']), (0, '新标题（第 2 期）'))
        follow = str(result['data']['id'])
        self.assertEqual(self.command('task', 'delete', follow, token=ann)[0], 4)
        self.assertTrue(self.command('task', 'delete', follow)[1]['data']['deleted'])

    def test_offline_schema_usage_errors_and_server_isolation(self):
        self.assertEqual(self.command('schema')[1]['data']['version'], 1)
        self.assertEqual(self.command('task', 'show', 'not-an-id')[0], 2)
        self.assertEqual(self.command('task', 'show', '999', token=self.tokens[1])[0], 4)
        self.command('login', '--token-stdin', stdin=self.tokens[1])
        out = io.StringIO()
        with patch.dict(os.environ, {'MISSION_TOKEN': ''}), contextlib.redirect_stdout(out):
            code = main(['--server', 'https://different.example.test', '--config', str(self.config), 'me', '--json'])
        self.assertEqual(code, 3)
        with self.assertRaises(CLIError):
            server_url('http://remote.example.test')


class TransportTest(unittest.TestCase):
    def test_unknown_write_is_not_repeated_and_reads_retry_once(self):
        client = Client('https://mission.example.test', 'secret-test-token')
        with patch.object(client.opener, 'open', side_effect=urllib.error.URLError('lost connection')) as mocked:
            with self.assertRaises(CLIError) as error:
                client.call('POST', '/tasks', {'title': 'test'})
            self.assertEqual(error.exception.code, 'outcome_unknown')
            self.assertEqual(mocked.call_count, 1)
        with patch.object(client.opener, 'open', side_effect=urllib.error.URLError('offline')) as mocked:
            with self.assertRaises(CLIError) as error:
                client.call('GET', '/me')
            self.assertEqual(error.exception.code, 'network_error')
            self.assertEqual(mocked.call_count, 2)


if __name__ == '__main__':
    unittest.main()
