import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

import mission_keeper
import mission_librarian
import mission_recap
from flask import g
from app import create_app
from bounty import librarian, notes, private, recap, recap_story, stages
from bounty.db import connect, initialize
from bounty.service import InvalidAction, act, create_task, now


def _tool_reply(name, args):
    return '', [dict(id='call_1', type='function', function=dict(name=name, arguments=json.dumps(args, ensure_ascii=False)))]


class RecapStoryTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = str(Path(self.tmp.name) / 'test.db')
        self.app = create_app(dict(TESTING=True, DATABASE=self.path, SECRET_KEY='test-secret-key'))
        self.term = recap.term_of(datetime.now(timezone.utc))
        # 创建三位成员：1=林岚(发布者), 2=陈舟(主力成员), 3=周宁(轻度新人)
        with connect(self.path, write=True) as db:
            for uid, name in ((1, '林岚'), (2, '陈舟'), (3, '周宁')):
                db.execute('INSERT INTO users (id,name,password) VALUES (?,?,?)', (uid, name, 'x'))
        self.deadline = (datetime.now(timezone.utc) + timedelta(days=10)).isoformat(timespec='seconds')
        self.clients = [self._login(uid) for uid in (1, 2, 3)]
        self.key = librarian.new_key(self.path, self.app.config['SECRET_KEY'])

    def tearDown(self):
        self.tmp.cleanup()

    def _login(self, uid):
        client = self.app.test_client()
        with client.session_transaction() as sess:
            sess['user_id'] = uid
            sess['csrf'] = f'csrf-{uid}'
        return client

    def _make_task(self, owner=1, title='任务', project='机械臂', kind='solo', is_private=False, viewers=()):
        tid = create_task(self.path, owner, dict(
            title=title, description=f'{title}的背景说明', requirements='完成并交付结果',
            tags='代码', project=project, importance='standard', urgency='normal',
            deadline=self.deadline, kind=kind,
        ))
        if is_private:
            with connect(self.path, write=True) as db:
                private.choose(db, tid, True, viewers)
        return tid

    def _seed_multi_project(self):
        """给陈舟(id=2)造出 3 个项目（2 个公开 + 1 个私密），含已完成、进行中与手帳记录。"""
        # 项目1：新昌机器人（主力公开项目，有已收尾与进行中任务）
        t1 = self._make_task(1, '底盘标定工具链', project='新昌机器人')
        act(self.path, t1, 2, 'claim')
        stages.deliver(self.path, t1, 2, '完成第一版 IMU 外参标定脚本')
        stages.deliver(self.path, t1, 2, '在实机上跑通重投影误差低于 0.8 像素')
        act(self.path, t1, 2, 'submit', '标定工具链与文档已全部就绪')
        act(self.path, t1, 1, 'accept', '标定误差控制很稳，现场一次就过')

        t2 = self._make_task(1, '导航避障联调', project='新昌机器人', kind='team')
        act(self.path, t2, 2, 'join')
        stages.deliver(self.path, t2, 2, '定位了激光雷达时间戳抖动问题并加上缓存队列')

        # 项目2：STARGATE（公开算力平台，仅推进中）
        t3 = self._make_task(1, '调度器队列压测', project='STARGATE')
        act(self.path, t3, 2, 'claim')
        stages.deliver(self.path, t3, 2, '完成 64 并发调度压测并修复超时重试')

        # 项目3：绝密引擎（私密项目，陈舟可见，外人不可见）
        t4 = self._make_task(1, '内部核心渲染核', project='绝密引擎', is_private=True, viewers=[1, 2])
        act(self.path, t4, 2, 'claim')
        stages.deliver(self.path, t4, 2, '打通了私有渲染管线的多线程批处理')
        act(self.path, t4, 2, 'submit', '私密管线初版交付')
        act(self.path, t4, 1, 'accept', '绝密引擎这一步非常关键')

        # 项目4：别人在私密任务里的项目（陈舟完全不可见，用于测试越权引用拦截）
        t_secret = self._make_task(1, '仅林岚可见任务', project='保密室', is_private=True, viewers=[1])

        return dict(t1=t1, t2=t2, t3=t3, t4=t4, t_secret=t_secret)

    def _machine_call(self, method, path, data=None):
        client = self.app.test_client()
        resp = client.open(
            f'/api/v1{path}',
            method=method,
            json=data if data is not None else {},
            headers={'Authorization': f'Bearer {self.key}'},
        )
        body = resp.get_json()
        if resp.status_code >= 400:
            err = RuntimeError((body or {}).get('error', {}).get('message') or f'HTTP {resp.status_code}')
            err.status = resp.status_code
            err.exit_code = 4 if 400 <= resp.status_code < 500 else 5
            raise err
        return body

    def test_full_multi_project_aggregation_and_light_member(self):
        ids = self._seed_multi_project()
        # 给周宁(id=3)造一个仅 2 次记录的轻度参与项目
        t_light = self._make_task(1, '新人环境配置', project='文档建设')
        act(self.path, t_light, 3, 'claim')
        stages.deliver(self.path, t_light, 3, '跑通本地环境并补全踩坑步骤')

        with connect(self.path) as db:
            heavy = recap.build(db, 2, self.term)
            light = recap.build(db, 3, self.term)

        names = [p['name'] for p in heavy['projects']]
        self.assertEqual(set(names), {'新昌机器人', 'STARGATE', '绝密引擎'})
        self.assertEqual(heavy['done'], 2)
        self.assertGreaterEqual(heavy['steps'], 6)
        self.assertGreaterEqual(heavy['tally']['result'], 4)
        self.assertGreaterEqual(heavy['active_days'], 1)
        by_name = {p['name']: p for p in heavy['projects']}
        self.assertTrue(by_name['绝密引擎']['is_private'])
        self.assertFalse(by_name['新昌机器人']['is_private'])
        self.assertEqual(by_name['STARGATE']['active_count'], 1)
        self.assertEqual(by_name['STARGATE']['done_count'], 0)
        self.assertIn('林岚', [pt['name'] for pt in heavy['partners']])

        # 轻度新人：无完成任务也能完整记录项目与贡献
        self.assertEqual(light['done'], 0)
        self.assertEqual(light['steps'], 1)
        self.assertEqual([p['name'] for p in light['projects']], ['文档建设'])
        # 确认未出现陈舟不可见的任务
        self.assertNotIn(ids['t_secret'], [t['raw_id'] for p in heavy['projects'] for t in p['tasks']])

    def test_preemption_only_returns_the_current_story(self):
        self._seed_multi_project()
        recap_story.request_refresh(self.path, 2, self.term, 'factual')
        old = self._machine_call('POST', '/recap/next')['data']['next']
        handoff = dict(kind='recap', user_id=2, term=self.term, style='factual', turn=old['turn'])
        def status():
            with connect(self.path) as db:
                return tuple(db.execute('SELECT status,tries,leased_at FROM recap_stories WHERE user_id=2 AND term=? AND style=?',
                                        (self.term, 'factual')).fetchone())
        librarian.ask(self.path, 2, '先回答')
        result = self._machine_call('POST', '/asks/next', dict(vault=1, handoff=handoff))
        self.assertTrue(result['data']['handoff_checked'])
        self.assertEqual(status(), ('queued', 0, None))
        new = self._machine_call('POST', '/recap/next')['data']['next']
        self.assertNotEqual(old['turn'], new['turn'])
        librarian.ask(self.path, 2, '交换后才到的请求')
        self._machine_call('POST', '/asks/next', dict(vault=1, handoff=handoff))
        self._machine_call('POST', '/recap/release', dict(handoff, transient=True))
        self.assertEqual(status(), ('running', 0, new['turn']))
        project = dict(project=old['project'], source_hash=old['source_hash'],
                       story=dict(headline='底盘标定工具链', summary='整理标定记录并复测了底盘高度。'))
        overview = dict(projects_hash=old['projects_hash'], story=dict(
            tagline='底盘标定工具链交付', rhythm_note='周初整理记录，周五集中复测。',
            seal='复测', letter='本学期从标定记录开始，逐一找回旧版的测量点，在原来的车上完成了复测，并交出了完整的标定工具链。'))
        for path, result in (('/recap/project', project), ('/recap/done', overview)):
            with self.assertRaisesRegex(RuntimeError, '本次领取'):
                self._machine_call('POST', path, dict(handoff, **result))
            self.assertEqual(status(), ('running', 0, new['turn']))
        self._machine_call('POST', '/recap/project', dict(handoff, **project, turn=new['turn']))
        self.assertEqual(status(), ('queued', 0, None))

    def test_map_reduce_incremental_cache_and_style_switch(self):
        ids = self._seed_multi_project()
        recap_story.request_refresh(self.path, 2, self.term, 'factual')

        seen_projects = []
        for _ in range(3):
            job = recap_story.next_one(self.path)
            self.assertEqual(job['kind'], 'project')
            seen_projects.append(job['project'])
            refs = [t['id'] for t in job['dossier']['tasks'] if t['id']]
            recap_story.save_project(self.path, 2, self.term, job['project'], job['source_hash'], dict(
                headline=f"{job['project']}主线稳步推进",
                summary=f"在{job['project']}上推进了核心模块与实测验证。",
                threads=[dict(title='核心交付与联调', summary='完成了主要任务验证与问题定位。', status='mixed', refs=refs[:2])],
            ))
        self.assertEqual(set(seen_projects), {'新昌机器人', 'STARGATE', '绝密引擎'})

        # 全部项目缓存齐后，下一步直接进入 Reduce
        ov_job = recap_story.next_one(self.path)
        self.assertEqual(ov_job['kind'], 'overview')
        self.assertEqual(ov_job['style'], 'factual')
        self.assertEqual(len(ov_job['projects']), 3)
        recap_story.finish(self.path, 2, self.term, 'factual', ov_job['projects_hash'], dict(
            tagline='三线并行，机器人标定与算力压测齐推进',
            rhythm_note='这学期集中交付和联调同步进行，节奏紧凑而稳健。',
            seal='多线攻坚',
            letter='陈舟这学期在新昌机器人完成标定工具链并推进避障联调，同时在 STARGATE 和内部专项上连续推进，每一次记录都落在了实处。',
        ))
        self.assertIsNone(recap_story.next_one(self.path))

        # 切换到「轻松吐槽」风格：项目 source_hash 都没变，应该跳过所有 Map，直接 Reduce！
        recap_story.request_refresh(self.path, 2, self.term, 'playful')
        playful_job = recap_story.next_one(self.path)
        self.assertEqual(playful_job['kind'], 'overview')
        self.assertEqual(playful_job['style'], 'playful')
        recap_story.finish(self.path, 2, self.term, 'playful', playful_job['projects_hash'], dict(
            tagline='一边调雷达一边压队列的实验室多面手',
            rhythm_note='刚收完标定就切去压测队列，连换战场都不带喘气。',
            seal='多面开火',
            letter='陈舟这学期几乎把实验室热门战线串了个遍：机器人底盘刚过关，STARGATE 压测紧跟其后，还顺手把内部管线也跑通了。',
        ))

        # 只给 STARGATE 新增一条进展：应该只重跑 STARGATE 这 1 个项目的 Map，其余 2 个复用缓存！
        stages.deliver(self.path, ids['t3'], 2, '补充 128 并发下的尾延迟分析报告')
        recap_story.request_refresh(self.path, 2, self.term, 'factual')
        delta_job = recap_story.next_one(self.path)
        self.assertEqual(delta_job['kind'], 'project')
        self.assertEqual(delta_job['project'], 'STARGATE')
        recap_story.save_project(self.path, 2, self.term, 'STARGATE', delta_job['source_hash'], dict(
            headline='完成 64 与 128 并发压测并修通超时重试',
            summary='推进调度器高并发压测并补齐尾延迟分析。',
            threads=[],
        ))
        next_after = recap_story.next_one(self.path)
        self.assertEqual(next_after['kind'], 'overview')

    def test_privacy_anonymization_and_evidence_ref_guard(self):
        ids = self._seed_multi_project()
        recap_story.request_refresh(self.path, 2, self.term, 'factual')
        # 拉取新昌机器人任务，故意塞入无权访问的 t_secret、别的项目 t3 和不存在的 99999
        job = recap_story.next_one(self.path)
        self.assertEqual(job['kind'], 'project')
        recap_story.save_project(self.path, 2, self.term, job['project'], job['source_hash'], dict(
            headline='完成标定工具链并推进避障联调',
            summary='在新昌机器人完成标定并通过现场验收，同时定位避障抖动。',
            threads=[dict(
                title='标定与联调',
                summary='推进标定脚本和雷达时间戳修复。',
                status='mixed',
                refs=[ids['t1'], ids['t3'], ids['t_secret'], 99999],
            )],
        ))
        with connect(self.path) as db:
            saved = json.loads(db.execute(
                'SELECT story_json FROM recap_project_stories WHERE user_id=2 AND term=? AND project=?',
                (self.term, job['project'])).fetchone()[0])
            self.assertEqual(saved['threads'][0]['refs'], [ids['t1']])

            # 写入一条故意提到私密项目名的 overview，验证公开分享版会彻底脱敏
            recap_data = recap.build(db, 2, self.term)
            story = recap_story.load(db, 2, self.term, 'factual', recap_data)
            story['overview'] = dict(tagline='新昌机器人与绝密引擎双线突破', rhythm_note='节奏稳健。', seal='双线推进', letter='测试来信内容足够长。' * 4)
            share = recap_story.share_payloads(recap_data, '陈舟', story)

        pub = share['public']
        full = share['full']
        self.assertTrue(pub['has_private'])
        self.assertNotIn('绝密引擎', [p['name'] for p in pub['projects']])
        self.assertIn('内部专项', [p['name'] for p in pub['projects']])
        self.assertNotIn('绝密引擎', pub['tagline'])
        self.assertIsNotNone(pub['quote'])
        self.assertNotIn('绝密引擎', pub['quote']['text'])
        self.assertIn('绝密引擎', [p['name'] for p in full['projects']])

    def test_cliche_blacklist_rejection_and_retry_in_recapping(self):
        self._seed_multi_project()
        recap_story.request_refresh(self.path, 2, self.term, 'factual')

        # 网站侧直接拒绝套话
        job = recap_story.next_one(self.path)
        with self.assertRaises(InvalidAction):
            recap_story.save_project(self.path, 2, self.term, job['project'], job['source_hash'], dict(
                headline='砥砺前行，新昌机器人再创辉煌',
                summary='这学期不负韶华，圆满收官了所有工作。',
                threads=[],
            ))
        recap_story.release(self.path, 2, self.term, 'factual', job['projects_hash'], '测试释放', transient=True)

        # mission_recap.Recapping：第 1 次模型吐出套话，本地校验打回并附带具体原因，第 2 次改写后成功收下
        calls_seen = []
        def fake_complete(url, model, messages, tools=None, think=False, timeout=240, output=4000):
            calls_seen.append(messages)
            if len(calls_seen) == 1:
                return _tool_reply('save_project_story', dict(
                    headline='砥砺前行推进项目赋能团队',
                    summary='这学期不负韶华，在项目上取得了可喜成绩。',
                    threads=[],
                ))
            return _tool_reply('save_project_story', dict(
                headline='标定工具链落地与避障时间戳修复',
                summary='完成底盘标定并定位激光雷达时间戳抖动，核心联调稳步推进。',
                threads=[dict(title='底盘标定工具链', summary='实机重投影误差压到 0.8 像素以内。', status='done', refs=[])],
            ))

        logs = []
        worker = mission_recap.Recapping(self._machine_call, 'http://127.0.0.1:8080/v1/chat/completions', 'qwen4',
                                         logs.append, fake_complete, lambda u: True, mission_librarian.hide)
        step = worker.turn()
        self.assertIsNotNone(step)
        self.assertFalse(step[1])  # 完成了 1 个 Map 项目，还未到整学期 Reduce
        self.assertEqual(len(calls_seen), 2)
        self.assertIn('砥砺前行', calls_seen[1][-1]['content'])

    def test_transient_model_error_preserves_retry_budget(self):
        self._seed_multi_project()
        recap_story.request_refresh(self.path, 2, self.term, 'factual')

        def boom(*args, **kwargs):
            raise mission_librarian.ModelError('模型暂时超时')

        worker = mission_recap.Recapping(self._machine_call, 'http://127.0.0.1:8080/v1/chat/completions', 'qwen4',
                                         lambda s: None, boom, lambda u: True, mission_librarian.hide)
        with self.assertRaises(mission_librarian.ModelError):
            worker.turn()
        with connect(self.path) as db:
            row = db.execute('SELECT status,tries,leased_at FROM recap_stories WHERE user_id=2 AND term=? AND style=?',
                             (self.term, 'factual')).fetchone()
            self.assertEqual(row['status'], 'queued')
            self.assertEqual(row['tries'], 0)
            self.assertIsNone(row['leased_at'])

    def test_end_to_end_serve_once_and_http_routes(self):
        ids = self._seed_multi_project()
        ann = self.clients[1]  # 陈舟(id=2)

        # 未编纂前访问 /recap：降级展示全部 3 个项目和真实任务链接
        html_before = ann.get('/recap').text
        self.assertIn('新昌机器人', html_before)
        self.assertIn('STARGATE', html_before)
        self.assertIn('绝密引擎', html_before)
        self.assertIn('data-save-recap', html_before)
        self.assertIn('公开分享版', html_before)

        # 通过 /recap/refresh 入队（校验 CSRF 与非法风格）
        self.assertEqual(ann.post('/recap/refresh', data=dict(term=self.term, style='factual')).status_code, 400)
        bad = ann.post('/recap/refresh', json=dict(term=self.term, style='invalid'), headers={'X-CSRF-Token': 'csrf-2'})
        self.assertEqual(bad.status_code, 400)
        ok_resp = ann.post('/recap/refresh', json=dict(term=self.term, style='briefing'), headers={'X-CSRF-Token': 'csrf-2'})
        self.assertEqual(ok_resp.status_code, 200)
        self.assertEqual(ok_resp.get_json()['status'], 'queued')

        # 成员 token 不能调机器人的 /recap/next
        with self.app.test_request_context():
            g.user = dict(id=2, name='陈舟')
            member_token = self.app.extensions['mission_cli_auth']['issue']()
        denied = self.app.test_client().post('/api/v1/recap/next', json={}, headers={'Authorization': f'Bearer {member_token}'})
        self.assertEqual(denied.status_code, 401)

        # 跑 mission_librarian.serve(once=True) 走完 3 次 Map + 1 次 Reduce
        vault_dir = Path(self.tmp.name) / 'vault'
        store = mission_keeper.Store(vault_dir).open()

        def fake_llm(url, model, messages, tools=None, think=False, timeout=240, output=4000):
            tool_name = tools[0]['function']['name']
            if tool_name == 'save_project_story':
                return _tool_reply('save_project_story', dict(
                    headline='多任务实测推进并完成核心交付',
                    summary='完成了本阶段主要模块搭建、联调和实机验证，关键问题均已定位。',
                    threads=[dict(title='核心模块交付', summary='顺利交付并持续完善边界场景。', status='mixed', refs=[ids['t1'], ids['t3'], ids['t4']])],
                ))
            return _tool_reply('save_recap_overview', dict(
                tagline='底盘标定与算力调度并行的实干学期',
                rhythm_note='写进展与交成果节奏稳定，每条战线都有落地记录。',
                seal='三线齐进',
                letter='陈舟这学期在新昌机器人完成底盘标定工具链与避障联调，在 STARGATE 完成并发压测，还在内部专项推进核心渲染核，每一条线都留有扎实成果。',
            ))

        with mock.patch.object(mission_librarian, 'complete', side_effect=fake_llm), \
             mock.patch.object(mission_librarian, 'awake', return_value=True):
            # recap=False 时不触碰绘卷
            skipped = mission_librarian.serve(self._machine_call, 'http://127.0.0.1:8080/v1/chat/completions', 'qwen4',
                                              once=True, store=store, tidy=False, recap=False)['data']
            self.assertNotIn('recapping', skipped)
            self.assertNotIn('recapped', skipped)

            done_flag = False
            for _ in range(6):
                step = mission_librarian.serve(self._machine_call, 'http://127.0.0.1:8080/v1/chat/completions', 'qwen4',
                                               once=True, store=store, tidy=False, recap=True)['data']
                if 'recapped' in step:
                    done_flag = True
                    break
            self.assertTrue(done_flag)

        # 状态接口返回 ready
        status = ann.get(f'/recap/status?term={self.term}&style=briefing').get_json()
        self.assertEqual(status['state'], 'ready')
        self.assertEqual(status['ready_projects'], 3)

        # 页面渲染出总主题、四字定制印章、馆长来信、可点击任务编号
        html_after = ann.get(f'/recap?term={self.term}&style=briefing').text
        self.assertIn('底盘标定与算力调度并行的实干学期', html_after)
        self.assertIn('三线齐进', html_after)
        self.assertIn('写进展与交成果节奏稳定', html_after)
        self.assertIn(f'/tasks/{ids["t1"]}', html_after)

        # 验证数据库重复初始化幂等，不丢已有绘卷数据
        initialize(self.path)
        with connect(self.path) as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM recap_stories').fetchone()[0], 1)
            self.assertEqual(db.execute('SELECT COUNT(*) FROM recap_project_stories').fetchone()[0], 3)


if __name__ == '__main__':
    unittest.main()
