"""贡献账：写进展、拆分工、验收、交成果都当场有奖励；旧记录补得上；删任务不带走。"""
import sqlite3
import unittest
from datetime import datetime, timedelta, timezone

from bounty import archive, progress, stages, teams
from bounty.cleanup import sweep
from bounty.db import connect, initialize
from bounty.service import InvalidAction, act
from tests.test_stages import Fixture


class ContributionTest(Fixture):
    def tally(self, uid):
        with connect(self.path) as db:
            return {kind: n for kind, n in stages.tally(db, uid).items() if n}

    def reveal(self, uid):
        client = self.clients[uid - 1]
        client.get('/honors')
        with client.session_transaction() as session:
            csrf = session['csrf']
        return client.post('/honors/reveal', data={'csrf': csrf}).json

    def test_progress_counts_for_anyone_and_plain_talk_does_not(self):
        task = self.task(2)
        act(self.path, task, 4, 'comment', '这里怎么配环境')             # 随口问一句不算
        act(self.path, task, 4, 'comment', '跑通了', via='cli')          # 命令行写的就是工作记录，没加入也算
        self.assertEqual((self.tally(4), self.xp(4), self.have(4)), ({'log': 1}, 6, 1))
        eve = self.clients[3]
        page = self.post(eve, f'/tasks/{task}/comment', {'body': '又补了两组数据', 'progress': '1'}).text
        self.assertIn('data-confirmed-action="log"', page)
        self.assertIn('+6 经验，2 / 5，再推进 3 次拼成一枚', page)
        self.assertEqual((self.tally(4), self.xp(4)), ({'log': 2}, 12))

    def test_own_comment_can_be_counted_once(self):
        task = self.task(2)
        act(self.path, task, 4, 'comment', '昨天把标注修完了')
        with connect(self.path) as db:
            event = db.execute("SELECT id FROM events WHERE kind='comment'").fetchone()[0]
        url = f'/tasks/{task}/comments/{event}/count'
        self.assertIn(url, self.clients[3].get(f'/tasks/{task}').text)
        self.assertNotIn(url, self.clients[1].get(f'/tasks/{task}').text)
        self.assertIn('只能把自己写的记成进展', self.post(self.clients[1], url, {}).text)
        self.assertIn('data-confirmed-action="log"', self.post(self.clients[3], url, {}).text)
        self.assertIn('已经算过了', self.post(self.clients[3], url, {}).text)
        self.assertEqual((self.xp(4), self.xp(2)), (6, 0))

    def test_splitting_and_checking_count_too(self):
        big = self.task(2, kind='team', importance='major')
        shares = teams.split_many(self.path, big, 2, ['量尺寸', '挑设备'], dict(tag='代码', kind='light-normal'))
        self.assertEqual((self.tally(2), self.xp(2)), ({'split': 2}, 4))   # 按分工自己的分量算
        act(self.path, shares[0], 3, 'join')
        act(self.path, shares[0], 3, 'submit', '量完了')
        act(self.path, shares[0], 2, 'return', '少了一组')
        act(self.path, shares[0], 3, 'submit', '补上了')
        act(self.path, shares[0], 2, 'accept', '好')
        self.assertEqual((self.tally(2), self.xp(2)), ({'split': 2, 'check': 2}, 8))
        self.assertEqual((self.tally(3), self.xp(3)), ({'result': 2}, 14))

    def test_publisher_and_team_hand_in_without_joining_first(self):
        big = self.task(2, kind='team')
        shares = teams.split_many(self.path, big, 1, ['一份', '两份', '三份'], dict(tag='代码', kind='light-normal'))
        with self.assertRaises(InvalidAction):                        # 没在这个大任务里的人还是要先加入
            stages.deliver(self.path, shares[0], 4, '路过')
        for uid, share in ((1, shares[0]), (2, shares[1])):
            self.assertIn('交了就算加入', self.clients[uid - 1].get(f'/tasks/{share}').text)
            stages.deliver(self.path, share, uid, '顺手做了一段')
            self.assertEqual(self.row(share)['status'], 'active')
        self.assertNotIn('交了就算加入', self.clients[3].get(f'/tasks/{shares[2]}').text)
        self.assertEqual(act(self.path, shares[2], 2, 'submit', '直接做完了'), 'review')
        with connect(self.path) as db:
            crews = teams.members_by_task(db, shares)
        self.assertEqual([[person['id'] for person in crews[share]] for share in shares], [[1], [2], [2]])
        full = self.task(2, kind='team', team_size='2')
        act(self.path, full, 3, 'join')
        with self.assertRaises(InvalidAction):                        # 人数上限照旧，发布者也不能挤进去
            stages.deliver(self.path, full, 1, '我也做了')
        self.assertNotIn('交了就算加入', self.clients[0].get(f'/tasks/{full}').text)
        left = teams.split(self.path, full, 1, dict(title='没人接的', tag='代码', kind='light-normal'))
        act(self.path, full, 2, 'submit', '好了')
        act(self.path, full, 1, 'accept')
        with self.assertRaises(InvalidAction):                        # 大任务完成后，剩下的分工不用再做
            stages.deliver(self.path, left, 2, '又做了一点')
        with self.assertRaises(InvalidAction):                        # 没写成果就提交，不会悄悄加入
            act(self.path, self.task(), 1, 'submit', '')

    def test_deleted_work_stays_in_the_ledger(self):
        big = self.task(2, kind='team', title='大家的大任务')
        share = teams.split(self.path, big, 1, dict(title='要删的分工', tag='代码', kind='standard-normal'))
        act(self.path, share, 2, 'join')
        for _ in range(5):
            stages.deliver(self.path, share, 2, '一段机密正文')
        act(self.path, share, 2, 'submit', '好了')
        act(self.path, share, 1, 'accept', '很稳')
        before = self.xp(2), self.have(2)
        archive.soft_delete(self.path, big, 1)
        with connect(self.path, write=True) as db:
            db.execute('UPDATE tasks SET deleted_at=?', ((datetime.now(timezone.utc) - timedelta(days=9)).isoformat(timespec='seconds'),))
            self.assertEqual(sweep(db, datetime.now(timezone.utc)).get('purged_tasks'), 2)
        with connect(self.path, write=True) as db:
            self.assertFalse(sweep(db, datetime.now(timezone.utc)).get('purged_tasks'))            # 空壳不会再清一遍
            self.assertFalse(db.execute('PRAGMA foreign_key_check').fetchall())
            self.assertEqual(progress.person_progress(db, 2)['total'], 2)
        self.assertEqual((self.xp(2), self.have(2)), before)
        page = self.clients[1].get('/honors').text
        self.assertIn('要删的分工', page)
        self.assertIn('很稳', page)                                    # 刻在背面的夸奖也还在
        self.assertNotIn('一段机密正文', page)
        self.assertNotIn(f'/tasks/{share}"', page)
        for client in self.clients:
            self.assertEqual(client.get(f'/tasks/{share}').status_code, 404)
        self.assertNotIn('要删的分工', self.clients[3].get('/').text + self.clients[0].get('/tasks/trash').text)

    def test_restoring_the_big_task_leaves_purged_shares_gone(self):
        big = self.task(2, kind='team')
        share = teams.split(self.path, big, 1, dict(title='先清掉的', tag='代码', kind='standard-normal'))
        stages.deliver(self.path, share, 2, '一段')
        archive.soft_delete(self.path, big, 1)
        archive.purge_one(self.path, share, 1)
        archive.restore(self.path, big, 1)
        self.assertIsNone(self.row(big)['deleted_at'])
        self.assertIsNotNone(self.row(share)['deleted_at'])
        self.assertNotIn(f'/tasks/{share}"', self.clients[0].get(f'/tasks/{big}').text)   # 动态里还写着拆过它，但点不开
        self.assertEqual(self.xp(2), 6)

    def test_upgrade_adds_old_work_without_touching_medals(self):
        big = self.task(2, kind='team')
        share = teams.split(self.path, big, 1, dict(title='一份', tag='代码', kind='standard-normal'))
        act(self.path, share, 2, 'join')
        for i in range(11):
            act(self.path, share, 1, 'comment', f'第 {i} 天' + '今天做了这些。' * 40)
        act(self.path, share, 1, 'comment', '短的一句')
        act(self.path, share, 2, 'submit', '好了')
        act(self.path, share, 1, 'accept', '好')
        with sqlite3.connect(self.path) as db:                        # 退回上一版的样子
            db.execute("UPDATE events SET via='' WHERE kind='comment'")
            db.execute("DELETE FROM delivery_people WHERE delivery_id IN (SELECT id FROM deliveries WHERE kind<>'result')")
            db.execute("DELETE FROM deliveries WHERE kind<>'result'")
            for table, column in (('deliveries', 'kind'), ('deliveries', 'event_id'), ('tasks', 'purged')):
                db.execute(f'ALTER TABLE {table} DROP COLUMN {column}')
            honors = db.execute('SELECT * FROM honors').fetchall()
        for _ in range(2):                                            # 重复启动也不多补
            initialize(self.path)
            with sqlite3.connect(self.path) as db:
                self.assertEqual(db.execute('SELECT * FROM honors').fetchall(), honors)
            self.assertEqual((self.tally(1), self.xp(1)), ({'log': 11, 'split': 1, 'check': 1}, 13 * 6))
            self.assertEqual((self.tally(2), self.xp(2)), ({'result': 1}, 36))
        got = self.reveal(1)                                          # 打开成就页才拼，同种的合成一份报
        self.assertEqual([(a['stage'] > 0, a['n'], a['xp'], a['tier']) for a in got['awards']], [(True, 2, 78, 'new')])
        self.assertEqual((got['before']['xp'], got['after']['xp']), (0, 78))
        self.assertEqual((self.xp(1), self.have(1)), (78, 3))          # 拼起来不多给经验
        self.assertEqual(self.reveal(1)['awards'], [])

    def test_empty_chest_tells_what_counts(self):
        page = self.clients[3].get('/honors').text
        self.assertIn('推进一步就挂一条', page)
        self.assertIn('写进展', page)


if __name__ == '__main__':
    unittest.main()
