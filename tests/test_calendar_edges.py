"""任务日历按本地日期归日，委派、退出和结项沿用原任务规则。"""
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
from io import StringIO
from itertools import chain, repeat
from unittest.mock import patch

from bounty.db import connect
from bounty.service import edit_task, now
from mission_cli import display
from tests.test_api_cli import Fixture


class CalendarEdges(Fixture):
    def historical_tasks(self, *utc_times):
        # 只把发布时间拨到这些截止之前。截止时间仍走正常的 API 解析、入库。
        with patch('bounty.service.now', return_value='2000-01-01T00:00:00+00:00'):
            return [self.call('/tasks', data=dict(self.data, deadline=at + 'Z'), status=201)['id']
                    for at in utc_times]

    def test_fall_back_orders_both_0130s_by_instant_and_keeps_the_25th_hour(self):
        # 先发布第二个 01:30 的任务，避免按编号排序也能通过。
        second, first, last, _ = self.historical_tasks(
            '2026-11-01T09:30:00', '2026-11-01T08:30:00', '2026-11-02T07:59:59', '2026-11-02T08:00:00')
        with patch('bounty.agenda.now', return_value='2026-11-01T09:00:00+00:00'):
            day = self.call('/tasks/calendar?view=day&date=2026-11-01&tz=America/Los_Angeles')
        self.assertEqual([(i['id'], i['local_deadline'], i['archived']) for i in day['items']], [
            (first, '2026-11-01T01:30:00-07:00', True),
            (second, '2026-11-01T01:30:00-08:00', False),
            (last, '2026-11-01T23:59:59-08:00', False),
        ])
        self.assertEqual((day['total'], day['days'][0]['overdue']), (3, 1))
        with redirect_stdout(StringIO()) as out:
            display(dict(ok=True, data=day), False)
        self.assertIn('01:30 UTC-07:00', out.getvalue())
        self.assertIn('01:30 UTC-08:00', out.getvalue())

    def test_archive_filter_and_counts_agree_when_the_clock_crosses_a_deadline(self):
        _, later = self.historical_tasks('2026-11-01T09:00:00', '2026-11-01T09:00:01')
        cutoff = datetime(2026, 11, 1, 9, tzinfo=timezone.utc)
        # 第一次读钟在截止前一微秒，随后刚好到点。允许采用任一时刻，但筛选和统计必须一致。
        with patch('bounty.service.datetime', wraps=datetime) as clock:
            clock.now.side_effect = chain([cutoff - timedelta(microseconds=1)], repeat(cutoff))
            day = self.call('/tasks/calendar?view=day&date=2026-11-01&tz=UTC&archived=0')
        self.assertIn(later, [i['id'] for i in day['items']])
        self.assertEqual(([i['id'] for i in day['items'] if i['archived']], day['days'][0]['overdue']), ([], 0))

    def test_skipped_date_stays_empty_between_adjacent_seconds(self):
        before, after = self.historical_tasks('2011-12-30T09:59:59', '2011-12-30T10:00:00')
        path = '/tasks/calendar?tz=Pacific/Apia'
        missing = self.call(path + '&view=day&date=2011-12-30')
        self.assertEqual((missing['total'], missing['items']), (0, []))
        self.assertEqual(missing['days'], [dict(date='2011-12-30', total=0, open=0, active=0,
                                               review=0, done=0, overdue=0)])
        with patch('bounty.agenda.now', return_value='2011-12-30T10:00:00+00:00'):
            week = self.call(path + '&view=week')
        self.assertEqual((week['date'], week['today']), ('2011-12-31', '2011-12-31'))
        self.assertEqual([(i['id'], i['date']) for i in week['items']],
                         [(before, '2011-12-29'), (after, '2011-12-31')])
        self.assertEqual(week['days'][4], missing['days'][0])

    def test_fall_back_across_midnight_splits_one_local_date_into_two_utc_ranges(self):
        # 当地 11 月 1 日 00:01 回拨至 10 月 31 日 23:01，随后第二次进入 11 月。
        before, first, back, second = self.historical_tasks(
            '2009-11-01T02:29:59', '2009-11-01T02:30:00', '2009-11-01T02:31:00', '2009-11-01T03:30:00')
        path = '/tasks/calendar?tz=America/St_Johns'
        week = self.call(path + '&view=week&date=2009-11-01')
        self.assertEqual([i['id'] for i in week['items']], [before, first, back, second])
        self.assertEqual([day['total'] for day in week['days'][-2:]], [2, 2])
        with redirect_stdout(StringIO()) as out:
            display(dict(ok=True, data=week), False)
        self.assertEqual(out.getvalue().count('  2 件'), 2)
        for view in ('day', 'month'):
            for date, expected in [('2009-10-31', [before, back]), ('2009-11-01', [first, second])]:
                with self.subTest(view=view, date=date):
                    result = self.call(f'{path}&view={view}&date={date}')
                    self.assertEqual([(i['id'], i['date']) for i in result['items']], [(i, date) for i in expected])
                    self.assertEqual([(day['date'], day['total']) for day in result['days'] if day['total']],
                                     [(date, 2)])


class CalendarDelegation(Fixture):
    calendar = '/tasks/calendar?view=day&date=2099-01-01&tz=UTC'

    def team(self, **options):
        data = dict(self.data, kind='team', members=[2, 3], deadline='2099-01-01T12:00:00Z')
        return self.call('/tasks', data={**data, **options}, status=201)['id']

    def piece(self, root, uid=1, status=201, **options):
        data = dict(title='核对例题', tag='讲解', kind='standard-normal')
        return self.call(f'/tasks/{root}/pieces', uid=uid, data={**data, **options}, status=status)

    def test_place_importance_and_big_title(self):
        root = self.team(title='联合讲解', place='desk', importance='major', private=True, members=[2])
        pid = self.piece(root, place='onsite', kind='light-normal')['id']
        solo = self.call('/tasks', data=dict(self.data, place='desk', importance='light',
                                             deadline='2099-01-01T12:00:00Z'), status=201)['id']
        self.assertEqual(self.call('/tasks?place=onsite')['total'], 0)
        self.assertEqual(self.call('/tasks?importance=major')['total'], 1)
        self.assertEqual(self.call(f'/tasks?parent_id={root}&place=onsite&importance=light')['total'], 1)
        day = self.call(self.calendar, uid=2)
        self.assertEqual({t['id']: t['big_title'] for t in day['items']},
                         {root: None, pid: '联合讲解', solo: None})
        query = self.calendar + '&place=onsite&importance=light'
        for user, count in ((2, 1), (3, 0)):
            day = self.call(query, uid=user)
            self.assertEqual((len(day['items']), day['total'], day['days'][0]['total']), (count, count, count))
        with self.browser.session_transaction() as session:
            session['user_id'] = 2
        self.assertEqual(self.browser.get(query).json['data']['items'][0]['big_title'], '联合讲解')

    def test_invalid_place_and_importance(self):
        for param in ('place', 'importance'):
            for url in ('/tasks?', self.calendar + '&'):
                with self.subTest(param=param, url=url):
                    self.assertIn(param, self.call(url + param + '=bad', status=400)['message'])

    def test_share_cannot_bypass_full_team_or_expired_parent(self):
        root = self.team(team_size=2)
        piece = self.piece(root)['id']
        for action in ('join', 'submit'):
            self.call(f'/tasks/{piece}/actions', data=dict(action=action, body='成果'), status=400)
        self.assertEqual(self.call(f'/tasks/{piece}')['members'], [])
        self.assertEqual(len(self.call(f'/tasks/{root}')['members']), 2)
        self.call(f'/tasks/{piece}/actions', uid=2, data=dict(action='join'))
        root = self.team(members=[2])
        piece = self.piece(root)['id']
        with connect(self.path, write=True) as db:
            db.execute('UPDATE tasks SET deadline=? WHERE id=?', ('2001-01-01T00:00:00+00:00', root))
        self.call(f'/tasks/{piece}/actions', uid=3, data=dict(action='join'), status=400)
        self.call(f'/tasks/{piece}/actions', uid=2, data=dict(action='join'))
        self.assertEqual([p['id'] for p in self.call(f'/tasks/{root}')['members']], [2])

    def test_parent_in_review_cannot_gain_an_active_share(self):
        root = self.team(members=[2])
        piece = self.piece(root)['id']
        self.call(f'/tasks/{root}/actions', uid=2, data=dict(action='submit', body='报告'))
        for uid in (2, 3):
            self.call(f'/tasks/{piece}/actions', uid=uid, data=dict(action='join'), status=400)
        self.call(f'/tasks/{piece}/actions', data=dict(action='submit', body='补交'), status=400)
        # A legacy active share must be resolved before its parent is accepted.
        with connect(self.path, write=True) as db:
            db.execute("UPDATE tasks SET status='active' WHERE id=?", (piece,))
        self.call(f'/tasks/{root}/actions', data=dict(action='accept'), status=400)
        self.assertEqual(self.call(f'/tasks/{root}')['status'], 'review')

    def test_automatic_parent_join_does_not_steal_assignment_notice(self):
        cursor = self.call('/news', uid=3)['cursor']
        with patch('bounty.service.now', return_value=now()):
            root = self.team(members=[2])
            piece = self.piece(root, members=[2])['id']
            self.call(f'/tasks/{piece}/actions', uid=3, data=dict(action='join'))
        for uid, expected in ((2, [root, piece]), (3, [])):
            feed = self.call('/news?after=' + cursor, uid=uid)
            self.assertCountEqual([n['task_id'] for n in feed['notices'] if n['kind'] == 'assign'], expected)

    def test_project_move_and_brief_search_match_in_calendar_list_and_detail(self):
        root = self.team(project='Alpha')
        piece = self.piece(root, brief='Delta')['id']
        edit_task(self.path, root, 1, dict(project='Beta'))
        self.assertEqual(self.call(f'/tasks/{piece}')['project'], 'Beta')
        for prefix in ('/tasks?', self.calendar + '&'):
            query = prefix + f'parent_id={root}&q=Delta&project='
            self.assertEqual(self.call(query + 'Alpha')['total'], 0)
            self.assertEqual([(i['id'],i['project']) for i in self.call(query + 'Beta')['items']], [(piece, 'Beta')])

    def test_only_approved_extension_moves_a_piece_across_local_new_year(self):
        # UTC 日期不变，上海时间从 23:59:59 到次年 00:00:00。
        root = self.team(deadline='2098-12-31T15:59:59Z')
        piece = self.piece(root, assignee=2)['id']
        extension = f'/tasks/{piece}/extensions'
        old = '/tasks/calendar?view=month&tz=Asia/Shanghai&mine=1&date=2098-12-31'
        new = '/tasks/calendar?view=month&tz=Asia/Shanghai&mine=1&date=2099-01-01'
        self.call(extension + '/ask', uid=2, data=dict(deadline='2098-12-31T16:00:00Z', body='再核对一次'))
        self.assertEqual([i['id'] for i in self.call(old, uid=2)['items']], [root, piece])
        self.assertEqual(self.call(new, uid=2)['total'], 0)
        self.call(extension + '/approve', data={})
        december, january = self.call(old, uid=2), self.call(new, uid=2)
        self.assertEqual([i['id'] for i in december['items']], [root])
        self.assertEqual([(i['id'], i['local_deadline']) for i in january['items']],
                         [(piece, '2099-01-01T00:00:00+08:00')])
        self.assertEqual((december['days'][-1]['active'], january['days'][0]['active']), (1, 1))

    def test_private_membership_then_explicit_revocation_hides_the_whole_branch(self):
        root = self.team(private=True)
        piece = self.piece(root, assignee=3)['id']
        self.call(f'/tasks/{root}/actions', uid=3, data=dict(action='leave'))
        edit_task(self.path, root, 1, dict(private=True, viewers=[]))
        # 仍在做分工的人继续可见，退出分工后保留查看权，直到发布者移除名单。
        self.assertEqual([i['id'] for i in self.call(self.calendar + '&mine=1', uid=3)['items']], [piece])
        self.call(f'/tasks/{piece}/actions', uid=3, data=dict(action='leave'))
        self.assertEqual(self.call(self.calendar + '&mine=1', uid=3)['total'], 0)
        self.assertEqual(self.call(self.calendar, uid=3)['total'], 2)
        edit_task(self.path, root, 1, dict(private=True, viewers=[]))
        hidden = self.call(self.calendar, uid=3)
        self.assertEqual((hidden['total'], hidden['items'], hidden['next_offset']), (0, [], None))
        self.assertEqual(hidden['days'], [dict(date='2099-01-01', total=0, open=0, active=0,
                                              review=0, done=0, overdue=0)])
        self.assertEqual(self.call(self.calendar + f'&parent_id={root}', uid=3)['total'], 0)
        self.assertEqual(self.call(self.calendar, uid=2)['total'], 2)
        self.call(f'/tasks/{piece}', uid=3, status=404)
        # 同日的公开任务仍然可见，网页会话也不应把已撤权的两条算进去。
        public = self.call('/tasks', data=dict(self.data, deadline='2099-01-01T12:00:00Z'), status=201)['id']
        with self.browser.session_transaction() as session:
            session['user_id'] = 3
        visible = self.browser.get(self.calendar).json['data']
        self.assertEqual([i['id'] for i in visible['items']], [public])
        self.assertEqual((visible['total'], visible['days'][0]['total']), (1, 1))

    def test_viewer_who_left_cannot_be_assigned_alongside_a_current_member(self):
        root = self.team(private=True)
        self.call(f'/tasks/{root}/actions', uid=3, data=dict(action='leave'))
        cursor = self.call('/news', uid=2)['cursor']
        self.piece(root, members=[2], assignee=3, status=400)
        self.assertEqual(self.call(self.calendar + f'&parent_id={root}')['total'], 0)
        self.assertEqual(self.call('/news?after=' + cursor, uid=2)['notices'], [])
        self.assertEqual([m['id'] for m in self.call(f'/tasks/{root}', uid=3)['members']], [2])

    def test_close_retires_only_unclaimed_pieces_and_keeps_completed_deadlines(self):
        root = self.team()
        finished = self.piece(root, uid=2, assignee=3)['id']
        spare = self.piece(root, title='补充说明')['id']
        self.call(f'/tasks/{finished}/actions', uid=3, data=dict(action='submit', body='核对完毕'))
        # 大任务发布者也负责验收另一位成员拆的分工。
        review = self.call(self.calendar + '&mine=1&status=review')
        self.assertEqual([i['id'] for i in review['items']], [finished])
        self.call(f'/tasks/{finished}/actions', data=dict(action='accept'))
        self.assertEqual(self.call(self.calendar)['days'][0]['open'], 1)
        closed = self.call(f'/tasks/{root}/close', data={})
        self.assertIn(spare, [p['id'] for p in closed['pieces'] if p['status'] == 'open'])
        result = self.call(self.calendar)
        self.assertEqual([i['id'] for i in result['items']], [root, finished])
        self.assertEqual((result['total'], result['days'][0]['done'], result['days'][0]['open']), (2, 2, 0))
        self.assertEqual(self.call(self.calendar + f'&parent_id={root}&status=open')['total'], 0)

    def test_new_phase_moves_inherited_deadlines_but_preserves_explicit_ones(self):
        root = self.team()
        inherited = self.piece(root)['id']
        explicit = self.piece(root, title='提前校对', deadline='2099-01-01T10:00:00Z')['id']
        self.call(f'/tasks/{root}/deliveries', uid=2, data=dict(body='第一版'), status=201)
        follow = self.call(f'/tasks/{root}/phase', data=dict(deadline='2099-01-02T12:00:00Z'), status=201)['id']
        result = self.call('/tasks/calendar?view=month&date=2099-01-01&tz=UTC')
        self.assertEqual([(i['id'], i['parent_id'], i['date']) for i in result['items']], [
            (explicit, follow, '2099-01-01'), (root, None, '2099-01-01'),
            (inherited, follow, '2099-01-02'), (follow, None, '2099-01-02'),
        ])
        self.assertEqual([day['open'] for day in result['days'][:2]], [1, 1])

    def test_one_assignment_notice_per_recipient_and_no_cursor_replay(self):
        root = self.team(private=True)
        after = '/news?after=' + self.call('/news', uid=3)['cursor']
        piece = self.piece(root, uid=2, assignee=3, members=[3, 3])['id']
        feed = self.call(after, uid=3)
        self.assertEqual([(n['kind'], n['task_id'], n['who_id'], n['todo']) for n in feed['notices']],
                         [('assign', piece, 2, True)])
        self.assertEqual(self.call('/news?after=' + feed['cursor'], uid=3)['notices'], [])
        self.assertEqual(self.call(after, uid=2)['notices'], [])
        self.assertEqual([(n['kind'], n['task_id']) for n in self.call(after)['notices']], [('split', root)])

    def test_later_join_in_same_second_does_not_receive_someone_elses_assignment(self):
        root = self.team()
        after = '/news?after=' + self.call('/news', uid=3)['cursor']
        # 两份分工都只指定给成员 2。成员 3 在同秒加入第一份，隔一秒再加入第二份。
        with patch('bounty.service.now', return_value=now()) as stamp:
            same = self.piece(root, assignee=2)['id']
            later = self.piece(root, title='隔秒加入', assignee=2)['id']
            self.call(f'/tasks/{same}/actions', uid=3, data=dict(action='join'))
            stamp.return_value = (datetime.fromisoformat(stamp.return_value) + timedelta(seconds=1)).isoformat()
            self.call(f'/tasks/{later}/actions', uid=3, data=dict(action='join'))
        for uid, expected in [(2, [same, later]), (3, [])]:
            with self.subTest(uid=uid):
                notices = self.call(after, uid=uid)['notices']
                self.assertCountEqual([n['task_id'] for n in notices if n['kind'] == 'assign'], expected)
