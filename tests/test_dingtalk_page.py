"""钉钉提醒的手机号：头像菜单里的一行和「我的」页上的一次性提示。"""
import re

from tests.test_api_cli import Fixture


class DingtalkPage(Fixture):
    def page(self, path, uid=1):
        with self.browser.session_transaction() as session:
            session.clear()
            if uid: session['user_id'] = uid
        return self.browser.get(path).text

    def test_menu_row_waits_until_the_answer_is_known(self):
        for path in ('/', '/mine', '/tags'):
            html = self.page(path)
            menu = html.split('class="me-menu"', 1)[1].split('</details>', 1)[0]
            self.assertIn('hidden', re.search(r'<div class="dt"[^>]*>', menu)[0], path)     # 没读到之前不露面
            self.assertIn('data-dingtalk="/me/dingtalk"', menu)
            self.assertIn('dingtalk.js', html)

    def test_number_cannot_reach_the_address_or_the_browser_history(self):
        html = self.page('/')
        form = re.search(r'<form class="dt-form".*?</form>', html, re.S)[0]
        self.assertNotIn(' name=', form)
        self.assertNotIn(' value=', form)
        self.assertIn('autocomplete="off"', form)

    def test_hint_is_only_on_my_page_and_starts_hidden(self):
        self.assertIn('hidden', re.search(r'<aside class="dt-hint"[^>]*>', self.page('/mine'))[0])
        for path in ('/', '/tags'):
            self.assertNotIn('dt-hint', self.page(path))

    def test_signed_out_pages_have_none_of_it(self):
        for path in ('/', '/mine'):
            html = self.page(path, uid=None)
            self.assertNotIn('data-dingtalk', html)
            self.assertNotIn('dingtalk.js', html)
