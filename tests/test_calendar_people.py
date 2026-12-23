"""看人：每个人手上的事、做完几件、每天的进展；看不到的私密任务连件数和进展都不露。"""
from bounty.db import connect
from tests.test_calendar_flow import NOW, Board


class CalendarPeople(Board):
    def join(self, tid, *people):
        with connect(self.path, write=True) as db:
            db.executemany('INSERT INTO task_members(task_id,user_id,joined_at) VALUES (?,?,?)', [(tid, uid, NOW) for uid in people])

    def move(self, tid, at, *people):
        with connect(self.path, write=True) as db:
            did = db.execute("INSERT INTO deliveries(task_id,user_id,body,created_at) VALUES (?,?,'',?)", (tid, people[0], at)).lastrowid
            db.executemany('INSERT INTO delivery_people(delivery_id,user_id) VALUES (?,?)', [(did, uid) for uid in people])

    def crew(self, query='', uid=1, status=200):
        with self.browser.session_transaction() as session:
            session['user_id'] = uid
        response = self.browser.get('/tasks/calendar/people?' + query)
        self.assertEqual(response.status_code, status, response.text)
        return response.json['data' if status == 200 else 'error']

    def person(self, data, uid):
        return next(person for person in data['people'] + data['rest'] if person['id'] == uid)

    def test_each_person_lists_open_work_and_this_months_finished(self):
        big = self.put('大任务', '2027-01-10T10:00:00+00:00', kind='team')
        share = self.put('接相机', '2026-12-31T17:00:00+00:00', parent_id=big)      # 上海已是 1 月 1 日
        late = self.put('过期没关', '2026-12-10T10:00:00+00:00')
        now_done = self.put('这个月做完', '2026-12-30T10:00:00+00:00', status='done', finished='2026-12-05T00:00:00+00:00')
        old_done = self.put('上个月做完', '2026-11-30T10:00:00+00:00', status='done', finished='2026-11-30T15:00:00+00:00')
        free = self.put('没人接', '2026-12-25T10:00:00+00:00', status='open')
        self.join(big, 1, 2); self.join(share, 2); self.join(late, 2); self.join(now_done, 2); self.join(old_done, 2)
        data = self.crew(uid=1)
        two = self.person(data, 2)
        self.assertEqual([person['id'] for person in data['people']], [1, 2])        # 自己在最前，不按多少
        self.assertEqual([(task['id'], task['end'], task['overdue'], task['shares']) for task in two['tasks']],
                         [(late, '2026-12-10', True, 0), (share, '2027-01-01', False, 0), (big, '2027-01-10', False, 1)])
        self.assertEqual((two['done'], self.ids(data['spare'])), (1, [free]))
        self.assertIn(3, self.ids(data['rest']))
        self.assertEqual([person['id'] for person in self.crew(uid=3)['people']], [2, 1])
        self.assertEqual(self.person(self.crew('tz=UTC'), 2)['tasks'][1]['end'], '2026-12-31')

    def test_filters_narrow_the_work_and_progress_follows_the_project(self):
        car, arm = self.put('车', '2027-01-10T10:00:00+00:00'), self.put('臂', '2027-01-12T10:00:00+00:00', project='机械臂', place='onsite')
        self.join(car, 2); self.join(arm, 2, 3)
        for at in ('2026-12-18T17:00:00+00:00', '2026-12-19T01:00:00+00:00'):         # 上海都是 19 日
            self.move(car, at, 2)
        self.move(arm, '2026-12-19T02:00:00+00:00', 2, 3)
        self.move(arm, '2026-07-01T02:00:00+00:00', 2)                                # 太早的不带
        two = self.person(self.crew(), 2)
        colors = {task['project']: task['hue'] for task in two['tasks']}               # 进展的点和任务同色
        self.assertEqual(two['days'], [dict(date='2026-12-19', n=3, project='小车', hue=colors['小车'])])
        only = self.crew('project=机械臂')
        self.assertEqual((self.ids(self.person(only, 2)['tasks']), self.person(only, 2)['days']), ([arm], [dict(date='2026-12-19', n=1, project='机械臂', hue=colors['机械臂'])]))
        self.assertEqual(sorted(self.ids(self.crew('place=onsite')['people'])), [2, 3])
        self.assertEqual(self.crew('status=done')['people'], [])

    def test_hidden_work_leaves_no_count_no_progress_no_name(self):
        secret = self.put('惊喜', '2027-01-05T10:00:00+00:00', private=1, kind='team')
        part = self.put('惊喜的分工', '2027-01-04T10:00:00+00:00', parent_id=secret, status='open')
        done = self.put('惊喜做完', '2027-01-05T10:00:00+00:00', private=1, status='done', finished='2026-12-06T00:00:00+00:00')
        self.join(secret, 2); self.join(done, 2); self.move(secret, '2026-12-19T01:00:00+00:00', 2)
        blank = self.crew(uid=3)
        self.assertEqual((blank['people'], blank['spare'], self.person(blank, 2)['days'], self.person(blank, 2)['done']), ([], [], [], 0))
        self.assertNotIn('惊喜', str(blank))
        shown = self.crew(uid=2)
        self.assertEqual((self.ids(self.person(shown, 2)['tasks']), self.ids(shown['spare']), self.person(shown, 2)['done'], len(self.person(shown, 2)['days'])),
                         ([secret], [part], 1, 1))
        self.assertTrue(self.person(shown, 2)['tasks'][0]['private'])
        self.assertEqual([self.flow('who=2', uid=uid)['tasks_total'] for uid in (2, 3)], [1, 0])

    def test_one_persons_month_counts_big_tasks_and_shares_separately(self):
        big = self.put('大任务', '2027-01-10T10:00:00+00:00', kind='team')
        mine, other = (self.put(title, '2027-01-08T10:00:00+00:00', parent_id=big) for title in ('我的', '别人的'))
        ended = self.put('做完的分工', '2026-12-30T10:00:00+00:00', parent_id=big, status='done', finished='2026-12-05T00:00:00+00:00')
        self.join(big, 1); self.join(mine, 2); self.join(other, 1); self.join(ended, 2)
        data = self.flow('who=2')
        self.assertEqual((self.ids(data['tasks']), self.ids(data['done'])), ([mine], [ended]))
        self.assertEqual(self.ids(self.flow('who=1')['tasks']), [other, big])
        self.assertEqual(self.ids(self.flow()['tasks']), [big])                        # 看事还是一件大任务一条
        for wrong in ('x', '-1', '99999', '9' * 30):
            self.flow('who=' + wrong, status=400)

    def test_signed_out_and_token_only_callers_are_turned_away(self):
        with self.browser.session_transaction() as session:
            session.clear()
        self.assertEqual(self.browser.get('/tasks/calendar/people').status_code, 401)
        self.assertEqual(self.browser.get('/api/v1/tasks/calendar/people').status_code, 404)
