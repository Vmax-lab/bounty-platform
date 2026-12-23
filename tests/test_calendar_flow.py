"""月视图的数据：大任务和独立任务各一条，分工跟着走；过期和做完的单列；看不到的连件数都不露。"""
from unittest.mock import patch

from bounty import agenda, archive
from bounty.db import connect
from tests.test_api_cli import Fixture

NOW = '2026-12-20T04:00:00+00:00'   # 上海 12 月 20 日中午


class Board(Fixture):
    def setUp(self):
        super().setUp()
        clock = patch('bounty.agenda.now', return_value=NOW)
        clock.start()
        self.addCleanup(clock.stop)
        self.browser.set_cookie('tz', 'Asia%2FShanghai')

    def put(self, title, end, start='2026-12-01T00:00:00+00:00', status='active', finished=None, **more):
        row = {**dict(title=title, description='', category='代码', importance='light', urgency='normal', requirements='', owner_id=1,
                      deadline=end, created_at=start, status=status, project='小车', kind='solo'), **more}
        with connect(self.path, write=True) as db:
            tid = db.execute(f"INSERT INTO tasks({','.join(row)}) VALUES ({','.join('?' * len(row))})", list(row.values())).lastrowid
            if finished:
                db.execute("INSERT INTO events(task_id,user_id,kind,body,created_at) VALUES (?,1,'accept','',?)", (tid, finished))
        return tid

    def flow(self, query='', uid=1, status=200):
        with self.browser.session_transaction() as session:
            session['user_id'] = uid
        response = self.browser.get('/tasks/calendar/flow?' + query)
        self.assertEqual(response.status_code, status, response.text)
        return response.json['data' if status == 200 else 'error']

    def ids(self, rows):
        return [row['id'] for row in rows]


class CalendarFlow(Board):
    def test_today_future_and_past_each_list_what_was_open_then(self):
        near = self.put('快到了', '2026-12-21T10:00:00+00:00')
        far = self.put('明年三月', '2027-03-31T10:00:00+00:00', start='2026-11-28T00:00:00+00:00')
        late = self.put('过期没关', '2026-12-10T10:00:00+00:00')
        older = self.put('更早过期', '2026-11-30T10:00:00+00:00', start='2026-11-02T00:00:00+00:00')
        done = self.put('提前做完', '2026-12-30T10:00:00+00:00', start='2026-11-20T00:00:00+00:00', status='done', finished='2026-12-05T00:00:00+00:00')
        data = self.flow()
        self.assertEqual((data['today'], data['date']), ('2026-12-20', '2026-12-20'))
        self.assertEqual((self.ids(data['tasks']), self.ids(data['late']), self.ids(data['done'])), ([near, far], [late, older], [done]))
        self.assertEqual((data['tasks'][1]['start'], data['tasks'][1]['end'], data['done'][0]['done']), ('2026-11-28', '2027-03-31', '2026-12-05'))
        ahead = self.flow('date=2027-01-01')
        self.assertEqual((self.ids(ahead['tasks']), ahead['late'], ahead['late_total'], ahead['done_total']), ([far], [], 0, 0))
        back = self.flow('date=2026-11-01')      # 十一月里开着的都在：做完的、过期的、还在做的
        self.assertEqual(self.ids(back['tasks']), [older, done, far])
        self.assertEqual([task['overdue'] for task in back['tasks']], [True, False, False])
        self.assertEqual(self.ids(self.flow('date=2026-12-01')['tasks']), [late, near, done, far])

    def test_dates_follow_the_viewer_and_finished_work_counts_by_finishing_month(self):
        self.put('半夜截止', '2026-12-31T17:00:00+00:00')                       # 上海已是 1 月 1 日
        self.put('月底做完', '2027-02-01T00:00:00+00:00', status='done', finished='2026-12-31T17:00:00+00:00')
        self.assertEqual(self.flow()['tasks'][0]['end'], '2027-01-01')
        self.assertEqual(self.flow('tz=UTC')['tasks'][0]['end'], '2026-12-31')
        self.assertEqual((self.flow()['done_total'], self.flow('date=2027-01-01')['done_total'], self.flow('tz=UTC')['done_total']), (0, 1, 1))

    def test_shares_travel_with_their_big_task_and_say_which_match(self):
        big = self.put('大任务', '2027-01-10T10:00:00+00:00', kind='team')
        kept = self.put('接相机', '2027-01-08T10:00:00+00:00', parent_id=big, status='open', place='onsite')
        over = self.put('写说明', '2026-12-18T10:00:00+00:00', parent_id=big)
        other = self.put('别的', '2027-01-09T10:00:00+00:00')
        task = self.flow()['tasks'][1]
        self.assertEqual([(s['id'], s['date'], s['overdue'], s['match']) for s in task['shares']], [(over, '2026-12-18', True, True), (kept, '2027-01-08', False, True)])
        found = self.flow('place=onsite')['tasks']                             # 只有一份分工符合，也带出整件大任务
        self.assertEqual((self.ids(found), [s['match'] for s in found[0]['shares']]), ([big], [False, True]))
        self.assertEqual(self.ids(self.flow('status=active&q=别的')['tasks']), [other])
        with connect(self.path, write=True) as db:
            db.execute('INSERT INTO task_members(task_id,user_id,joined_at) VALUES (?,3,?)', (over, NOW))
            db.execute("UPDATE tasks SET status='done' WHERE id=?", (big,))
        back = self.flow('mine=1&date=2026-12-01', uid=3)['tasks']
        self.assertEqual((self.ids(back), self.ids(back[0]['shares'])), ([big], [over]))   # 结项后没人接的分工不再列
        with connect(self.path, write=True) as db:
            db.execute('UPDATE tasks SET deadline=? WHERE id=?', ('2026-12-22T10:00:00+00:00', other))
        self.assertEqual(self.flow()['tasks'][0]['end'], '2026-12-22')          # 改期后换地方
        archive.soft_delete(self.path, other, 1)
        self.assertEqual(self.flow()['tasks_total'], 0)

    def test_overdue_and_finished_rows_say_who_and_how_late(self):
        late, done = self.put('过期没关', '2026-12-10T10:00:00+00:00'), self.put('做完了', '2026-12-18T10:00:00+00:00', status='done', finished='2026-12-05T00:00:00+00:00')
        with connect(self.path, write=True) as db:
            db.executemany('INSERT INTO task_members(task_id,user_id,joined_at) VALUES (?,?,?)', [(late, 2, NOW), (done, 2, NOW), (done, 3, NOW)])
        data = self.flow()
        self.assertEqual([[person['id'] for person in row['members']] for row in (data['late'][0], data['done'][0])], [[2], [2, 3]])
        self.assertTrue(data['late'][0]['overdue'])

    def test_a_project_keeps_one_colour_on_every_calendar_page(self):
        for n in range(3):
            self.put(f'第 {n} 件', '2027-01-05T10:00:00+00:00', status='open')
        self.put('机械臂的', '2027-01-06T10:00:00+00:00', project='机械臂', status='open')
        self.put('没归项目', '2026-12-06T10:00:00+00:00', project=None)
        big = self.put('柜子', '2027-02-06T10:00:00+00:00', project='柜子', kind='team')
        self.put('柜子的分工', '2027-02-01T10:00:00+00:00', project=None, parent_id=big)
        def hues(data):
            return {row['project']: row['hue'] for row in data['tasks'] + data['late'] + data['done']}
        every = hues(self.flow())
        self.assertEqual((set(every), len(set(every.values()))), ({'小车', '机械臂', '柜子', None}, 4))      # 各不相同
        for query in ('project=柜子', 'q=柜子', 'date=2027-02-01', 'date=2026-12-01'):                     # 换筛选、翻月都不变
            data = hues(self.flow(query))
            self.assertEqual(data, {name: every[name] for name in data}, query)
        spare = self.browser.get('/tasks/calendar/people').json['data']['spare']                          # 看人也是同样的颜色
        self.assertEqual({row['project']: row['hue'] for row in spare}, {name: every[name] for name in ('小车', '机械臂')})
        for view, date in (('week', '2027-01-05'), ('day', '2027-02-01')):                                 # 周和日也一样；命令行的结果不带颜色
            rows = self.browser.get(f'/tasks/calendar?view={view}&date={date}').json['data']['items']
            self.assertEqual({row['hue'] for row in rows}, {every[row['project']] for row in rows})
            self.assertTrue(rows)
        rows = self.api.get('/api/v1/tasks/calendar?view=week&date=2027-01-05', headers={'Authorization': 'Bearer ' + self.tokens[1]}).json['data']['items']
        self.assertTrue(rows and not any('hue' in row for row in rows))
        for n in range(9):                                                                                # 项目比颜色多：照样给得出颜色
            self.put(f'新项目 {n}', '2027-01-07T10:00:00+00:00', project=f'项目{n}')
        self.assertTrue(set(hues(self.flow()).values()) <= set(agenda.HUES))

    def test_a_hidden_project_does_not_take_a_colour_from_view(self):
        shown = self.put('看得到', '2027-01-05T10:00:00+00:00', project='公开的')
        before = self.flow(uid=3)['tasks'][0]['hue']
        for n in range(5):
            tid = self.put(f'惊喜 {n}', '2027-01-04T10:00:00+00:00', project='公开的' if n == 4 else f'藏起来的{n}', private=1)
            with connect(self.path, write=True) as db:
                db.execute('INSERT INTO task_viewers(task_id,user_id) VALUES (?,2)', (tid,))
        after = self.flow(uid=3)
        self.assertEqual((self.ids(after['tasks']), after['tasks'][0]['hue']), ([shown], before))

    def test_hidden_work_leaves_no_trace_not_even_a_number(self):
        for title, end, more in (('惊喜', '2027-01-05T10:00:00+00:00', {}), ('惊喜过期', '2026-12-05T10:00:00+00:00', {}),
                                 ('惊喜做完', '2027-01-05T10:00:00+00:00', dict(status='done', finished='2026-12-06T00:00:00+00:00'))):
            tid = self.put(title, end, private=1, kind='team', **more)
            self.put(title + '的分工', end, parent_id=tid)
            with connect(self.path, write=True) as db:
                db.execute('INSERT INTO task_viewers(task_id,user_id) VALUES (?,2)', (tid,))
        counts = lambda uid: [self.flow(uid=uid)[key] for key in ('tasks_total', 'late_total', 'done_total')]
        self.assertEqual((counts(1), counts(2), counts(3)), ([1, 1, 1], [1, 1, 1], [0, 0, 0]))
        self.assertTrue(self.flow(uid=2)['tasks'][0]['private'])
        self.assertNotIn('惊喜', str(self.flow('q=惊喜', uid=3)))
        with connect(self.path, write=True) as db:
            db.execute('DELETE FROM task_viewers WHERE user_id=2')
        self.assertEqual(counts(2), [0, 0, 0])

    def test_totals_survive_the_limit_and_bad_input_is_refused(self):
        for n in range(103):
            self.put(f'第 {n} 件', f'2027-{n // 28 + 1:02d}-{n % 28 + 1:02d}T10:00:00+00:00', project=None if n else '小车')
        data = self.flow()
        self.assertEqual((len(data['tasks']), data['tasks_total'], len(self.flow('limit=60')['tasks'])), (100, 103, 60))
        for query in ('date=2027-02-30', 'date=9999-12-31', 'limit=101', 'mine=2', 'status=oops', 'tz=Other/Zone', 'place=moon'):
            self.flow(query, status=400)
        self.assertEqual(self.api.get('/tasks/calendar/flow').status_code, 401)
        self.assertEqual(self.api.get('/api/v1/tasks/calendar/flow', headers={'Authorization': 'Bearer ' + self.tokens[1]}).status_code, 404)
