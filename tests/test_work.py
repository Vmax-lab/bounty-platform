"""工作量和收尾：每一笔都查得到来源，看不到的任务不露名字；做完的任务有人提醒、一步就能关。"""
import contextlib
import io
from datetime import datetime, timedelta, timezone

import mission_cli
from bounty import archive, stages, teams, work, wrapup
from bounty.db import connect, initialize
from bounty.service import InvalidAction, act
from tests import test_api_cli
from tests.test_stages import Fixture


def ago(days):
    return (datetime.now(timezone.utc) - timedelta(days=days)).isoformat(timespec='seconds')


class WorkTest(Fixture):
    def person(self, uid, viewer=None, start=''):
        with connect(self.path) as db:
            return work.one(db, uid, viewer or uid, start)

    def wrap(self, uid):
        with connect(self.path) as db:
            return {item['task_id']: item['kind'] for item in wrapup.listing(db, uid)['wrap']}

    def sql(self, *statement):
        with connect(self.path, write=True) as db:
            return db.execute(*statement).rowcount

    def test_every_medal_names_its_sources(self):
        first, second = self.task(2, title='甲任务'), self.task(2, title='乙任务')
        for n in range(3):
            stages.deliver(self.path, first, 2, f'甲 {n}')
        for n in range(3):
            act(self.path, second, 2, 'comment', f'乙 {n}', via='cli')
        act(self.path, first, 2, 'submit', '做完了')
        act(self.path, first, 1, 'accept', '很稳')
        medals = {medal['whole']: medal for medal in self.person(2)['medals']}
        self.assertEqual(sorted(row['line'] for row in medals[False]['parts']), ['乙 0', '乙 1', '甲 0', '甲 1', '甲 2'])
        self.assertEqual((medals[True]['title'], medals[True]['by'], medals[True]['praise']), ('甲任务', 'owner', '很稳'))
        page = self.clients[0].get('/team/work/2?period=all').text
        self.assertIn('5 份小贡献拼成', page)
        for row in medals[False]['parts']:   # 每一笔都落在任务页上真有的那一条
            link = f'/tasks/{row["task_id"]}?view={row["view"]}'
            self.assertIn(link, page)
            self.assertIn(f'id="{row["anchor"]}"', self.clients[0].get(f'{link}&all=1').text)
        self.assertIn('"line": "', self.clients[1].get('/honors').text.replace('":"', '": "'))   # 勋章柜里也带着来源

    def test_board_counts_everyone_by_period(self):
        task = self.task(2, 3)
        for uid, times in ((2, 4), (3, 1)):
            for n in range(times):
                act(self.path, task, uid, 'comment', f'第 {n} 步', via='cli')
        self.sql("UPDATE deliveries SET created_at=? WHERE user_id=3", (ago(400),))
        with connect(self.path) as db:
            month, whole = work.everyone(db, 1, ago(30)), work.everyone(db, 1, '')
        self.assertEqual([(p['name'], p['total'], p['xp'], p['open']) for p in month['people']], [('ann', 4, 24, 1)])
        self.assertEqual([p['name'] for p in whole['people']], ['ann', 'bob'])
        self.assertIn('bob', [p['name'] for p in month['idle']])
        for period in work.PERIODS:
            self.assertEqual(self.clients[3].get(f'/team/work?period={period}').status_code, 200)
            self.assertEqual(self.clients[3].get(f'/team/work/2?period={period}').status_code, 200)
        self.assertEqual(self.clients[3].get('/team/work/999').status_code, 404)

    def test_hidden_and_deleted_tasks_keep_their_names_to_themselves(self):
        secret = self.task(title='秘密比赛', private=True, viewers=[2])
        act(self.path, secret, 2, 'join')
        stages.deliver(self.path, secret, 2, '秘密成果')
        gone = self.task(2, title='删掉的任务')
        stages.deliver(self.path, gone, 2, '删掉的成果')
        archive.soft_delete(self.path, gone, 1)
        for uid, sees in ((2, True), (4, False)):
            page = self.clients[uid - 1].get('/team/work/2?period=all').text
            self.assertEqual(('秘密比赛' in page, '秘密成果' in page), (sees, sees))
            self.assertEqual(('删掉的任务' in page, '删掉的成果' in page), (sees, sees))
            self.assertNotIn(f'/tasks/{gone}?', page)
        page = self.clients[3].get('/team/work/2?period=all').text
        self.assertNotIn(f'/tasks/{secret}', page)
        self.assertIn('私密任务', page)
        self.assertIn('已删除的任务', page)
        self.assertEqual(len(self.person(2, viewer=4)['rows']), 2)   # 数量照算

    def test_old_medals_get_their_sources_on_upgrade(self):
        task, other = self.task(2), self.task(2)
        for n in range(7):
            stages.deliver(self.path, task if n < 6 else other, 2, f'第 {n} 段')
        for n in range(3):
            stages.deliver(self.path, other, 2, f'后 {n} 段')
        with connect(self.path, write=True) as db:
            before = [tuple(row) for row in db.execute('SELECT delivery_id,user_id,medal_task,medal_stage FROM delivery_people ORDER BY 1,2')]
            db.execute('ALTER TABLE delivery_people DROP COLUMN medal_task')
            db.execute('ALTER TABLE delivery_people DROP COLUMN medal_stage')
        for _ in range(2):   # 重复启动也一样
            initialize(self.path)
            with connect(self.path) as db:
                after = [tuple(row) for row in db.execute('SELECT delivery_id,user_id,medal_task,medal_stage FROM delivery_people ORDER BY 1,2')]
                medals = db.execute('SELECT COUNT(*) FROM honors WHERE stage>0').fetchone()[0]
            self.assertEqual(after, before)
        self.assertEqual(([row[2] for row in after], medals), ([task] * 5 + [other] * 5, 2))

    def test_what_needs_closing(self):
        quiet, silent, late, busy = (self.task(2, title=name) for name in ('写过没交', '没记录', '过期', '正在做'))
        for task in (quiet, busy):
            act(self.path, task, 2, 'comment', '跑通了', via='cli')
        self.sql('UPDATE deliveries SET created_at=? WHERE task_id=?', (ago(4), quiet))
        self.sql('UPDATE task_members SET joined_at=? WHERE task_id IN (?,?)', (ago(9), silent, busy))
        self.sql('UPDATE tasks SET deadline=? WHERE id=?', (ago(2), late))
        self.assertEqual(self.wrap(2), {quiet: 'quiet', silent: 'silent', late: 'late'})
        self.assertEqual(self.wrap(3), {})
        ann = self.clients[1]
        page = ann.get('/mine?view=wrap').text
        for words in ('4 天没有新进展，做完了就交', '接了 9 天，还没有记录', '过期 2 天了，还没交', '该收尾了 3'):
            self.assertIn(words, page)
        self.assertNotIn('正在做', page)
        self.assertNotIn('过期 2 天了', ann.get('/mine').text)   # 过期的单独任务平时还是收在归档里
        self.assertIn('4 天没有新进展', ann.get('/').text)
        self.sql('UPDATE tasks SET deadline=? WHERE id=?', (ago(-5), late))
        act(self.path, late, 2, 'submit', '交了')
        act(self.path, late, 1, 'return', '少一组')
        self.sql('UPDATE tasks SET deadline=? WHERE id=?', (ago(1), late))   # 退回来又过期：两处数得一样，只在收尾里列
        for page in (ann.get('/').text, ann.get('/mine').text):
            self.assertNotIn(f'/tasks/{late}"', page)
        self.assertIn(f'/tasks/{late}"', ann.get('/mine?view=wrap').text)
        act(self.path, quiet, 2, 'submit', '交了')
        self.assertEqual((self.wrap(2).get(quiet), self.wrap(1)), (None, {quiet: 'check'}))

    def test_a_finished_big_task_comes_back_to_its_publisher_and_closes_in_one_step(self):
        big = self.task(2, 3, kind='team', importance='major')
        shares = teams.split_many(self.path, big, 1, ['一份', '两份', '三份'], dict(tag='代码', kind='light-normal'))
        for share in shares[:2]:
            act(self.path, share, 2, 'join')
        with self.assertRaisesRegex(InvalidAction, '还有 2 份分工在做'):
            stages.close(self.path, big, 1)
        self.assertEqual(self.wrap(1), {})
        for share in shares[:2]:
            act(self.path, share, 2, 'submit', '好了')
            act(self.path, share, 1, 'accept', '好')
        self.assertEqual((self.wrap(1), self.wrap(2)), ({big: 'phase'}, {}))   # 剩一份没人在做
        self.assertIn('2 份做完了，剩下 1 份没人在做', self.clients[0].get('/').text)
        act(self.path, shares[2], 3, 'join')
        act(self.path, shares[2], 3, 'submit', '好了')
        act(self.path, shares[2], 1, 'accept', '好')
        self.assertEqual(self.wrap(1), {big: 'finish'})
        with self.assertRaisesRegex(InvalidAction, '只有大任务的发布者'):
            stages.close(self.path, big, 2)
        page = self.post(self.clients[0], f'/tasks/{big}/phase', {'close': '1', 'body': '收工', 'credit_form': '1', 'credit': ['2', '3']}).text
        self.assertIn('大任务收尾了', page)
        self.assertEqual((self.row(big)['status'], self.medals(big, 2), self.medals(big, 3), self.wrap(1)), ('done', [0], [0], {}))
        with self.assertRaises(InvalidAction):
            stages.close(self.path, big, 1)

    def test_an_empty_big_task_cannot_be_closed(self):
        with self.assertRaisesRegex(InvalidAction, '先做出一点再收'):
            stages.close(self.path, self.task(2, kind='team'), 1)


class WorkCommandTest(test_api_cli.Fixture):
    def test_writes_say_what_comes_next(self):
        task = self.call('/tasks', data={**self.data, 'members': [2]}, status=201)['id']
        path = f'/tasks/{task}'
        step = self.call(path + '/deliveries', uid=2, data=dict(body='做了一段'), status=201)
        self.assertIn('不交任务不会关', step['next']['text'])
        self.assertEqual(step['next']['commands'][0]['run'], f'mission task submit {task} --body-file <成果说明>')
        self.assertIsNone(self.call(path + '/actions', uid=3, data=dict(action='comment', body='路过'))['next'])
        self.assertEqual(self.call(path + '/actions', uid=2, data=dict(action='submit', body='做完了'))['next']['commands'], [])
        item = self.call('/wrapup')['wrap'][0]
        self.assertEqual((item['task_id'], item['kind'], len(item['commands'])), (task, 'check', 2))

    def test_last_share_points_at_the_big_task_and_close_finishes_it(self):
        big = self.call('/tasks', data={**self.data, 'kind': 'team', 'members': [2]}, status=201)['id']
        share = self.call(f'/tasks/{big}/pieces', data=dict(title='一份', note='', tag='讲解', kind='standard-normal'), status=201)['id']
        self.call(f'/tasks/{share}/actions', uid=2, data=dict(action='join'))
        self.call(f'/tasks/{share}/actions', uid=2, data=dict(action='submit', body='好了'))
        done = self.call(f'/tasks/{share}/actions', data=dict(action='accept', body='好'))
        self.assertEqual(done['next']['commands'][0]['run'], f'mission task close {big} --body "<夸一句>"')
        self.call(f'/tasks/{big}/close', uid=2, data={}, status=400)
        self.assertEqual(self.call(f'/tasks/{big}/close', data=dict(body='辛苦'))['status'], 'done')

    def test_workload_lists_sources_and_hides_private_titles(self):
        task = self.call('/tasks', data={**self.data, 'title': '不公开的题', 'private': True, 'viewers': [2], 'members': [2]}, status=201)['id']
        for n in range(5):
            self.call(f'/tasks/{task}/actions', uid=2, data=dict(action='comment', body=f'第 {n} 步'))
        for uid, title, number in ((2, '不公开的题', task), (3, '私密任务', None)):
            one = self.call('/work?user_id=2', uid=uid)
            self.assertEqual((one['entries_total'], one['tally']['log'], len(one['medals'][0]['sources'])), (5, 5, 5))
            self.assertEqual({(row['title'], row['task_id']) for row in one['entries']}, {(title, number)})
        self.assertEqual([(p['id'], p['total'], p['medals']) for p in self.call('/work?period=all', uid=3)['people']], [(2, 5, {'standard-normal': 1})])
        self.call('/work?period=year', status=400)
        self.call('/work?user_id=99', status=400)

    def test_command_line_reads_like_plain_text(self):
        commands = {c['command'] for c in mission_cli.schema(mission_cli.build_parser()[1])['commands']}
        self.assertLessEqual({'mission wrap', 'mission work', 'mission task close'}, commands)
        task = self.call('/tasks', data={**self.data, 'members': [2]}, status=201)['id']
        for n in range(5):
            step = self.call(f'/tasks/{task}/deliveries', uid=2, data=dict(body=f'第 {n} 段'), status=201)
        self.call(f'/tasks/{task}/actions', uid=2, data=dict(action='submit', body='好了'))

        def text(data):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                mission_cli.display(dict(ok=True, data=data), False)
            return out.getvalue()
        self.assertIn('下一步：这件事要是全部做完了', text(step))
        wrap = text(self.call('/wrapup'))
        self.assertIn('worker 交上来了，等你验收', wrap)
        self.assertIn(f'mission task accept {task}', wrap)
        self.assertIn('手上 1 件，1 件该收尾了', wrap)
        self.assertIn('worker（2）  6 份（交成果 6）  +36 经验  1 枚勋章', text(self.call('/work')))
        person = text(self.call('/work?user_id=2'))
        self.assertIn('小贡献拼成', person)
        self.assertIn('第 3 段', person)
