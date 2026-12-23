"""找任务的日历：和列表共用筛选，页面本身不带任务内容。"""
import json
import re
from html import unescape

from tests.test_api_cli import Fixture


class CalendarPage(Fixture):
    def page(self, query, uid=1):
        with self.browser.session_transaction() as session:
            session['user_id'] = uid
        return self.browser.get(query).text

    def query(self, html):
        return json.loads(unescape(re.search(r'data-query="([^"]*)"', html)[1]))

    def test_calendar_shares_the_list_filters(self):
        self.call('/tasks', data=dict(self.data, title='只在列表里出现', project='巡检小车'), status=201)
        html = self.page('/?cal=week&date=2026-12-20&tag=讲解&project=巡检小车&q=出现&place=desk&effort=light&status=review&mine=1')
        self.assertEqual(self.query(html), dict(tag='讲解', project='巡检小车', q='出现', place='desk', importance='light',
                                                status='review', mine='1'))
        self.assertIn('data-cal="week"', html)
        self.assertNotIn('data-task="1"', html)     # 任务由接口按权限给，不写进页面
        back = unescape(re.search(r'layout-switch.*?href="([^"]*)"', html, re.S)[1])
        for kept in ('tag=', 'project=', 'q=', 'place=desk', 'effort=light', 'status=review'):
            self.assertIn(kept, back)
        for gone in ('cal=', 'date=', 'mine='):
            self.assertNotIn(gone, back)
        plain = unescape(re.search(r'layout-switch.*?href="([^"]*)"', self.page('/?cal=month'), re.S)[1])
        self.assertIn('只在列表里出现', self.page(plain))          # 什么都没筛时也是去列表，不是回首页
        self.assertIn('<h1>找任务</h1>', self.page(plain))

    def test_calendar_defaults_and_bad_values(self):
        for value in ('month', 'year', '1'):
            html = self.page(f'/?cal={value}')
            self.assertIn('data-cal="month"', html)
            self.assertIn('data-flow="/tasks/calendar/flow"', html)     # 月视图走自己的接口
            self.assertNotIn('status', {k: v for k, v in self.query(html).items() if v not in ('', 'all')})
        self.assertNotIn('data-cal=', self.page('/?status=open'))
        self.assertNotIn('calendar.js', self.page('/?status=open'))

    def test_filters_fold_into_one_button_that_says_what_is_on(self):
        self.call('/tasks', data=dict(self.data, title='接相机', project='巡检小车'), status=201)
        plain = self.page('/?cal=month')
        self.assertRegex(plain, r'<summary><span>筛选</span>\s*<svg')
        self.assertNotIn('清除筛选', plain)
        html = self.page('/?cal=month&date=2026-12-01&who=2&project=巡检小车&status=review&q=<b>&mine=1')
        self.assertIn('<b>等验收、巡检小车、「&lt;b&gt;」</b>', html)
        clear = unescape(re.search(r'class="find-clear" href="([^"]*)"', html)[1])
        for kept in ('cal=month', 'date=2026-12-01', 'who=2', 'mine=1'):       # 清筛选不离开正在看的人和月份
            self.assertIn(kept, clear)
        for gone in ('project=', 'status=', 'q='):
            self.assertNotIn(gone, clear)
        listed = self.page('/?status=open')                                    # 列表页还是原样摊开
        self.assertNotIn('find-more', listed)
        self.assertIn('role="search"', listed)

    def test_private_task_is_not_in_the_page(self):
        self.call('/tasks', data=dict(self.data, title='给老师的惊喜', private=True, viewers=[2]), status=201)
        for uid in (1, 3):
            self.assertNotIn('惊喜', self.page('/?cal=day', uid))
