"""新动静：和我有关的事能触发本机的 hook，别人的、自己做的和看不到的不来打扰。"""
import contextlib
import io
import json
import os
import re
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from werkzeug.serving import make_server

import mission_cli
from app import create_app
from bounty import archive, extend, news, notes, stages, talk, teams
from bounty.db import connect
from bounty.service import InvalidAction, act, create_task, edit_task

OWNER, ANN, BOB, EVE = 1, 2, 3, 4   # 发布者、两个来做的人、一个无关的人


def at(**ahead):
    return (datetime.now(timezone.utc) + timedelta(**ahead)).isoformat(timespec='seconds')


class Fixture(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = str(Path(self.temp.name) / 'test.sqlite3')
        self.app = create_app({'TESTING': True, 'DATABASE': self.path, 'SECRET_KEY': 'test'})
        with connect(self.path, write=True) as db:
            db.executemany("INSERT INTO users(name,password) VALUES (?, '!')", [('小岚',), ('小舟',), ('小舟舟',), ('路人',)])

    def tearDown(self):
        self.temp.cleanup()

    def task(self, title='整理图鉴', owner=OWNER, days=9, **extra):
        return create_task(self.path, owner, dict(title=title, description='', requirements='交图鉴', tags='代码', importance='standard',
                                                  urgency='normal', deadline=at(days=days), **extra), timezone.utc)

    def look(self, uid, after='', limit=50):
        with connect(self.path) as db:
            return news.since(db, uid, after, limit)

    def kinds(self, uid, after=''):
        return [note['kind'] for note in self.look(uid, after)['notices']]

    def mark(self):
        return self.look(EVE)['cursor']

    def step(self, do, *people):
        """做一步，看每个人从这一步起收到什么；顺带确认动手的人和路人什么都没收到。"""
        cursor = self.mark()
        do()
        return [self.kinds(uid, cursor) for uid in people]

    def sql(self, sql, *values):
        with connect(self.path, write=True) as db:
            db.execute(sql, values)


class NewsTest(Fixture):
    def test_each_step_reaches_the_people_it_concerns(self):
        tid = self.task()
        go = lambda uid, action, body='', **more: lambda: act(self.path, tid, uid, action, body, **more)
        everyone = (OWNER, ANN, BOB, EVE)
        self.assertEqual(self.step(go(ANN, 'claim'), *everyone), [['join'], [], [], []])
        self.assertEqual(self.step(go(BOB, 'join'), *everyone), [['join'], ['join'], [], []])
        self.assertEqual(self.step(go(BOB, 'comment', '图例放哪？'), *everyone), [['comment'], ['comment'], [], []])
        self.assertEqual(self.step(lambda: stages.deliver(self.path, tid, ANN, '初稿在 docs'), *everyone), [['deliver'], [], [], []])
        self.assertEqual(self.step(lambda: edit_task(self.path, tid, OWNER, {'requirements': '再加一页'}), *everyone), [[], ['edit'], ['edit'], []])
        self.assertEqual(self.step(go(ANN, 'submit', '交了'), *everyone), [['submit'], [], [], []])
        self.assertEqual(self.step(go(OWNER, 'return', '缺图例'), *everyone), [[], ['return'], ['return'], []])
        back = self.look(ANN)['notices'][0]
        self.assertEqual((back['text'], back['excerpt'], back['todo'], back['task_id']), ('小岚 退回来了，要你改一下：整理图鉴', '缺图例', True, tid))
        act(self.path, tid, ANN, 'submit', '补上了')
        self.assertEqual(self.step(go(OWNER, 'accept'), *everyone), [[], ['accept'], ['accept'], []])
        self.assertEqual(self.look(ANN)['notices'][0]['text'], '小岚 验收通过，做完了：整理图鉴')
        # 处理过的不再说等你动手
        self.assertNotIn('submit', self.kinds(OWNER))
        self.assertNotIn('return', self.kinds(ANN))

    def test_extensions_and_removal(self):
        tid = self.task()
        act(self.path, tid, ANN, 'claim')
        ask = lambda: extend.ask(self.path, tid, ANN, at(days=12), '数据晚到', timezone.utc)
        self.assertEqual(self.step(ask, OWNER, ANN, EVE), [['extend_ask'], [], []])
        self.assertEqual(self.step(lambda: extend.decide(self.path, tid, OWNER, False), OWNER, ANN), [[], ['extend_no']])
        self.assertNotIn('extend_ask', self.kinds(OWNER))
        ask()
        self.assertEqual(self.step(lambda: extend.decide(self.path, tid, OWNER, True), OWNER, ANN), [[], ['extend']])
        self.assertEqual(self.step(lambda: archive.soft_delete(self.path, tid, OWNER), OWNER, ANN, EVE), [[], ['delete'], []])
        self.assertEqual(self.step(lambda: archive.restore(self.path, tid, OWNER), ANN), [['restore']])

    def test_being_assigned_and_not_hearing_about_the_past(self):
        cursor = self.mark()
        tid = self.task(members=[ANN])
        self.assertEqual((self.kinds(ANN, cursor), self.kinds(EVE, cursor)), (['assign'], []))
        self.sql('UPDATE events SET created_at=? WHERE task_id=?', at(hours=-2), tid)
        act(self.path, tid, BOB, 'join')
        self.assertEqual(self.kinds(BOB), [])

    def big(self):
        big = self.task('做一本图鉴', kind='team')
        shares = [teams.split(self.path, big, OWNER, dict(title=title, tag='代码', kind='standard-normal')) for title in ('画封面', '排版')]
        act(self.path, shares[0], ANN, 'join')
        act(self.path, shares[1], BOB, 'join')
        return big, shares

    def test_teammates_hear_when_a_share_is_done(self):
        big, (cover, _) = self.big()
        act(self.path, cover, ANN, 'submit', '封面好了')
        self.assertEqual(self.step(lambda: act(self.path, cover, OWNER, 'accept'), OWNER, ANN, BOB, EVE), [[], ['accept'], ['accept'], []])
        self.assertEqual(self.look(BOB)['notices'][0]['text'], '小舟 做完了：画封面')
        cursor = self.mark()
        stages.settle(self.path, big, OWNER, '第一期收了', at(days=20), tz=timezone.utc)
        self.assertEqual((self.kinds(ANN, cursor), self.kinds(BOB, cursor), self.kinds(EVE, cursor)), (['phase'], ['phase'], []))

    def later(self, cursor, **back):
        """把游标里的时刻往前拨，相当于上次是那时候问的。"""
        head, moment = cursor.rsplit('-', 1)
        return f'{head}-{int(moment) - int(timedelta(**back).total_seconds())}'

    def test_deadlines_are_announced_once(self):
        tid, idle = self.task(), self.task('没人接的')
        act(self.path, tid, ANN, 'claim')
        self.sql('UPDATE tasks SET deadline=? WHERE id IN (?,?)', at(hours=23, minutes=30), tid, idle)
        before = self.later(self.mark(), hours=1)
        self.assertEqual([self.kinds(uid, before) for uid in (OWNER, ANN, EVE)], [[], ['due'], []])
        self.assertEqual(self.kinds(ANN, self.mark()), [])
        self.sql('UPDATE tasks SET deadline=? WHERE id IN (?,?)', at(minutes=-30), tid, idle)
        self.assertEqual([self.kinds(uid, before) for uid in (OWNER, ANN, EVE)], [['expired', 'expired'], ['expired'], []])
        self.assertEqual({note['text'] for note in self.look(OWNER, before)['notices']}, {'过期了，还没交上来：整理图鉴', '过期了，没人接：没人接的'})
        self.assertEqual(self.kinds(ANN, self.mark()), [])
        # 已经交了的，过期只提醒验收的人；做完的不提醒
        act(self.path, tid, ANN, 'submit', '交了')
        self.assertEqual((self.kinds(ANN, before), 'expired' in self.kinds(OWNER, before)), ([], True))
        act(self.path, tid, OWNER, 'accept')
        self.assertNotIn(tid, [note['task_id'] for note in self.look(OWNER, before)['notices']])

    def test_a_big_task_and_its_shares_expire_as_one(self):
        big, (cover, _) = self.big()
        self.sql('UPDATE tasks SET deadline=? WHERE id=? OR parent_id=?', at(minutes=-30), big, big)
        before = self.later(self.mark(), hours=1)
        self.assertEqual([note['task_id'] for note in self.look(OWNER, before)['notices']], [big])
        self.assertEqual([note['task_id'] for note in self.look(ANN, before)['notices']], [cover])

    def test_mentions_in_comments_and_notes(self):
        tid = self.task()
        self.assertEqual(self.step(lambda: act(self.path, tid, ANN, 'comment', '@小舟舟 你来看看'), OWNER, ANN, BOB, EVE),
                         [['comment'], [], ['mention'], []])
        self.assertEqual(self.look(BOB)['notices'][0]['text'], '小舟 在任务里 @ 了你：整理图鉴')
        cursor = self.mark()
        note, _ = notes.write(self.path, ANN, '缺一张水塘的照片 @小舟舟')
        found = self.look(BOB, cursor)['notices']
        self.assertEqual([(item['kind'], item['note_id'], item['todo']) for item in found], [('mention', note, True)])
        notes.mark_seen(self.path, BOB, [note])
        self.assertEqual(self.kinds(BOB, cursor), [])

    def test_private_tasks_stay_hidden(self):
        cursor = self.mark()
        tid = self.task('秘密图鉴', private=True, viewers=[ANN])
        act(self.path, tid, ANN, 'claim')
        act(self.path, tid, ANN, 'comment', '@路人 @小舟舟 看看')
        notes.write(self.path, ANN, '秘密进展 @路人', task_id=tid)
        self.sql('UPDATE tasks SET deadline=? WHERE id=?', at(minutes=-1), tid)
        for uid in (BOB, EVE):
            self.assertEqual(self.look(uid, self.later(cursor, hours=1))['notices'], [])
        self.assertIn('comment', self.kinds(OWNER, cursor))

    def test_cursor(self):
        tid = self.task()
        act(self.path, tid, ANN, 'claim')
        first = self.look(OWNER)
        self.assertRegex(first['cursor'], r'^\d+-\d+-\d+-\d+$')
        self.assertEqual(self.kinds(OWNER, first['cursor']), [])
        self.assertEqual(self.kinds(OWNER, '0'), [])   # 旧版寄合的 cursor：任务动静从现在算起
        self.sql('UPDATE events SET created_at=? WHERE task_id=?', at(days=-4), tid)
        self.assertEqual(self.kinds(OWNER), [])
        for bad in ('x', '1-2', '-1', '1-2-3-4-5'):
            with self.assertRaises(InvalidAction):
                self.look(OWNER, bad)


class CommandTest(Fixture):
    """从命令行走一遍：本机服务、真的请求。"""

    def setUp(self):
        super().setUp()
        self.server = make_server('127.0.0.1', 0, self.app, threaded=True)
        self.url = f'http://127.0.0.1:{self.server.server_port}'
        self.thread = threading.Thread(target=self.server.serve_forever)
        self.thread.start()
        self.tokens = {uid: self.issue(uid) for uid in (OWNER, ANN)}

    def tearDown(self):
        self.server.shutdown(); self.thread.join(); self.server.server_close()
        super().tearDown()

    def issue(self, uid):
        client = self.app.test_client()
        with client.session_transaction() as session:
            session['user_id'] = uid
        client.get('/talk')
        with client.session_transaction() as session:
            csrf = session['csrf']
        return re.search(r'<textarea[^>]*>([^<]+)</textarea>', client.post('/cli', data={'csrf': csrf}).text).group(1)

    def command(self, *args, uid=OWNER):
        out, err = io.StringIO(), io.StringIO()
        env = {'MISSION_TOKEN': self.tokens[uid], 'MISSION_SERVER': '', 'MISSION_CONFIG': ''}
        with patch.dict(os.environ, env), contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = mission_cli.main(['--server', self.url, '--config', str(Path(self.temp.name) / 'cli.json'), *args])
        return code, out.getvalue(), err.getvalue()

    def test_inbox_lists_notices(self):
        self.assertIn('没有新动静', self.command('inbox')[1])
        tid = self.task()
        act(self.path, tid, ANN, 'claim')
        act(self.path, tid, ANN, 'submit', '图鉴在 docs')
        code, out, _ = self.command('inbox')
        self.assertEqual(code, 0)
        self.assertIn(f'● 小舟 交上来了，等你验收：整理图鉴  #{tid}', out)
        self.assertIn('没有新动静', self.command('inbox', '--talk-only')[1])
        self.assertEqual(self.command('inbox', '--after', 'x')[0], 4)

    def test_waiting_and_the_hook(self):
        tid = self.task()
        steps = [lambda: act(self.path, tid, ANN, 'claim'), lambda: act(self.path, tid, ANN, 'submit', '好了')]
        with patch.object(mission_cli.time, 'sleep', lambda seconds: steps.pop(0)()):
            code, out, _ = self.command('inbox', '--wait', '--json')
        data = json.loads(out)['data']
        self.assertEqual((code, data['items'], [note['kind'] for note in data['notices']]), (0, [], ['join']))
        seen = []

        def run(command, shell, input, text):
            seen.append(json.loads(input)['data'])
            raise KeyboardInterrupt
        with patch.object(mission_cli.time, 'sleep', lambda seconds: steps.pop(0)()), patch.object(mission_cli.subprocess, 'run', run):
            code, _, err = self.command('watch', '--after', data['cursor'], '--run', 'my-hook')
        self.assertEqual((code, [note['kind'] for note in seen[0]['notices']]), (130, ['submit']))
        self.assertIn('任务和手帳来了 1 条动静', err)

    def test_talk_only_sleeps_through_tasks(self):
        tid = self.task()
        steps = [lambda: act(self.path, tid, ANN, 'claim'), lambda: talk.start(self.path, ANN, '找人', '@小岚 在吗')]
        with patch.object(mission_cli.time, 'sleep', lambda seconds: steps.pop(0)()):
            data = json.loads(self.command('inbox', '--wait', '--talk-only', '--json')[1])['data']
        self.assertEqual(([item['title'] for item in data['items']], data['notices'], steps), (['找人'], [], []))


if __name__ == '__main__':
    unittest.main()
