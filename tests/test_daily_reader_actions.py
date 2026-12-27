"""详情页明确区分发起讨论和查看已有讨论。"""
from tests.test_daily import DAY, Fixture, paper


class DailyReaderActions(Fixture):
    def test_new_topic_requires_an_explicit_action_then_becomes_a_link(self):
        self.legacy(DAY, [paper()])
        item = '/daily/item/1'
        page = self.client.get(item).text
        self.assertIn('method="post" action="/daily/item/1/talk"', page)
        self.assertIn('发起讨论', page)
        self.assertIsNone(self.card(1)['talk_url'])

        reply = self.client.post(item + '/talk', data={'csrf': 'daily-test'})
        self.assertEqual(reply.status_code, 303)
        self.assertEqual(reply.location, self.card(1)['talk_url'])
        page = self.client.get(item).text
        self.assertIn(f'href="{reply.location}"', page)
        self.assertIn('看讨论', page)
        self.assertNotIn('发起讨论', page)
        self.assertNotIn('action="/daily/item/1/talk"', page)
