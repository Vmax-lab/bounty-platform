"""No paid model, local draft or external feed is needed for this edition."""
import io
import json
from pathlib import Path
from unittest.mock import Mock, patch

from bounty import daily, daily_rehearsal, daily_review, daily_run, daily_sources, daily_work
from bounty.db import connect
from tests.test_daily import DAY, Fixture, paper, send
from tests.test_daily_sources import at
from tests.test_daily_writer import WritingFixture, completion


def grade(n, score=74):
    return dict(id=n, grade='值得看', reason='有具体对照。', score=score)


class Candidates(Fixture):
    def test_all_screened_then_best_120_even_if_last_and_on_another_worker(self):
        daily.ingest(self.path, DAY, [paper(i) for i in range(1, 1501)])
        screened = []
        while len(screened) < 1500:
            job = daily_work.next_one(self.path)
            self.assertEqual(job['phase'], 'screen')
            rows = [grade(r['id'], 96 if r['id'] > 1380 else 71) for r in job['items']]
            screened.extend(send(self.path, job, rows))
        self.assertEqual(len(set(screened)), 1500)
        # Three simultaneous claims must share the same per-day limit.
        jobs = [daily_work.next_one(self.path) for _ in range(3)]
        self.assertEqual([j['phase'] for j in jobs], ['compare'] * 3)
        self.assertCountEqual([r['id'] for j in jobs for r in j['items']], range(1381, 1501))
        self.assertIsNone(daily_work.next_one(self.path))
        daily.ingest(self.path, DAY, [paper(1501)])
        send(self.path, daily_work.next_one(self.path), [grade(1501, 100)])
        self.assertIsNone(daily_work.next_one(self.path))
        for job in jobs:
            send(self.path, job, [dict(grade(r['id']), grade='一般') for r in job['items']])
        self.assertIsNone(daily_work.next_one(self.path))
        with connect(self.path) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM daily_items WHERE stage='rejected'").fetchone()[0], 1501)

    def test_recent_early_batch_cannot_spend_all_comparisons_before_announcement(self):
        daily.ingest(self.path, DAY, [dict(paper(i), recent=True) for i in range(1, 133)])
        now = int(at(8, 15).timestamp())
        batches = []
        for wave in (0, 1):
            if wave:
                with connect(self.path, write=True) as db:
                    db.execute("UPDATE daily_issues SET paper_state='ready',final_window=1")
                daily.ingest(self.path, DAY, [paper(i) for i in range(200, 300)])
                now += 3600
            chosen = []
            with patch.object(daily_work, 'time', Mock(time=lambda:now)):
                while (job := daily_work.next_one(self.path)):
                    if job['phase'] == 'compare':
                        chosen += [r['id'] for r in job['items']]
                    send(self.path, job, [dict(grade(r['id'], 92 if r['id'] > 132 else 73),
                                              grade='一般' if job['phase']=='compare' else '值得看')
                                          for r in job['items']])
            batches.append(chosen)
        self.assertEqual(len(batches[0]), 40)
        self.assertEqual(len(batches[1]), 80)
        self.assertTrue(all(n > 132 for n in batches[1]))

    def test_unpolled_categories_still_get_compared(self):
        daily.ingest(self.path,DAY,[paper(i) for i in range(1,125)])
        with connect(self.path, write=True) as db:
            daily_sources.record(db,'feed/paper/cs.RO',dict(day=DAY,state='ready'))
        with patch.object(daily_work,'time',Mock(time=lambda:at(9,1).timestamp())):
            for _ in range(4):
                job = daily_work.next_one(self.path)
                send(self.path,job,[grade(r['id']) for r in job['items']])
            self.assertIsNone(daily_work.next_one(self.path))
            daily.ingest(self.path,DAY,[paper(125)])
            with connect(self.path, write=True) as db:
                for name in daily_sources.ARXIV:
                    daily_sources.record(db,'feed/paper/'+name,dict(day=DAY,state='ready'))
            send(self.path,daily_work.next_one(self.path),[grade(125,100)])
            self.assertIn(125,[r['id'] for r in daily_work.next_one(self.path)['items']])

    def test_early_batch_does_not_mix_unranked_rows_into_the_lease(self):
        daily.ingest(self.path, DAY, [dict(paper(i), recent=True) for i in range(1, 81)])
        with patch.object(daily_work,'time',Mock(time=lambda:at(8,16).timestamp())):
            for _ in range(3):
                job = daily_work.next_one(self.path)
                send(self.path,job,[dict(grade(r['id'],99 if r['id']>40 else 90),grade='必看')
                                    for r in job['items']])
            self.assertCountEqual([r['id'] for r in daily_work.next_one(self.path)['items']],range(41,81))
            self.assertIsNone(daily_work.next_one(self.path))

    def test_signals_break_close_scores_but_cannot_rescue_a_rejection(self):
        rows = [dict(paper(i), tags=[]) for i in range(1, 126)]
        rows[-5].update(authors=['Example University Research Group'])
        rows[-4].update(hf_upvotes=35)
        rows[-3].update(tags=['具身智能'])
        rows[-2].update(code_urls=['https://github.com/example/demo'])
        rows[-1].update(hf_upvotes=9000)
        daily.ingest(self.path, DAY, rows)
        chosen = set()
        while (job := daily_work.next_one(self.path)):
            if job['phase'] == 'compare':
                chosen.update(r['id'] for r in job['items'])
            send(self.path, job, [dict(grade(r['id']), grade='一般' if r['id']==125 or job['phase']=='compare'
                                       else '值得看') for r in job['items']])
        self.assertEqual(len(chosen), 120)
        self.assertTrue({121,122,123,124} <= chosen)
        self.assertNotIn(125, chosen)

    def test_project_and_news_require_material_and_their_own_screen(self):
        rows = [dict(kind='github', source='GitHub', title=f'Tool {n}', url=f'https://github.com/example/r{n}')
                for n in range(48)]
        rows += [dict(kind='news', source='Google Research', title=f'AI model {n}',
                      url=f'https://research.google/blog/model-{n}') for n in range(25)]
        daily.ingest(self.path, DAY, rows)
        collector = Mock(evidence=lambda r:r.update(text='Measured performance on a task. '*8,files=['src/']))
        while daily_review.prepare(self.path, collector):
            pass
        sizes = {}
        while (job := daily_work.next_one(self.path)):
            phase, items = job['phase'], job['items']
            key = phase, items[0]['kind']
            sizes[key] = sizes.get(key, 0) + len(items)
            self.assertTrue(all(r['text'] for r in items))
            send(self.path, job, [dict(grade(r['id']), grade='一般' if phase=='compare' else '值得看')
                                  for r in items])
        self.assertEqual(sizes, {('screen','github'):48, ('screen','news'):25,
                                 ('compare','github'):40, ('compare','news'):16})


class Corrections(WritingFixture):
    def test_small_retry_groups_fallback_and_replay_do_not_rebill(self):
        daily.ingest(self.path, DAY, [paper(i) for i in range(1, 37)])
        self.editor.evidence = Mock()
        batches = []
        def answer(body):
            ids = [r['id'] for r in json.loads(body['messages'][1]['content'])]
            batches.append((body['model'], ids))
            return completion([grade(ids[0])])
        self.model.side_effect = answer
        original = self.editor.exchange
        def lose(route, data):
            if route == 'done':
                raise ConnectionError()
            return original(route, data)
        with patch.object(self.editor, 'exchange', lose), self.assertRaises(ConnectionError):
            self.editor.turn()
        self.assertEqual([len(ids) for _,ids in batches], [36,8,8,8,8,3])
        self.assertTrue(all(model==self.editor.pool.models['fast'] for model,_ in batches))
        self.assertEqual([n for _,ids in batches[1:] for n in ids], list(range(2,37)))
        with connect(self.path, write=True) as db:
            db.execute("UPDATE daily_items SET due=0,brief_state='queued'")
        with patch('sys.stderr', new_callable=io.StringIO) as log:
            self.editor.turn()
            self.assertEqual(len(batches), 6)
            self.editor.turn()
        self.assertEqual(len(batches), 8)
        self.assertCountEqual(batches[6][1], range(1,37))
        self.assertIn('未能判断', log.getvalue())
        with connect(self.path) as db:
            self.assertFalse(daily.unfinished_notice(db, DAY))
            self.assertEqual(db.execute("""SELECT count(*) FROM daily_items WHERE stage='rejected'
                AND json_extract(assessment,'$.reason')='未能判断'""").fetchone()[0], 34)
            self.assertFalse(db.execute("SELECT 1 FROM daily_items WHERE stage IN ('screen','compare')").fetchone())

    def test_per_item_schema_misses_do_not_park_a_saved_batch(self):
        daily.ingest(self.path,DAY,[paper(1),paper(2)])
        self.editor.evidence = Mock()
        self.model.side_effect = [completion([grade(1),dict(id=2,grade='未知')]),completion([]),
                                  completion([grade(1)]),completion([])]
        with patch('sys.stderr',new_callable=io.StringIO) as log:
            self.assertEqual(self.editor.turn(),1)
            self.assertEqual(self.editor.turn(),1)
        self.assertNotIn('已暂停',log.getvalue())
        self.assertIn('未能判断',log.getvalue())
        with connect(self.path) as db:
            self.assertEqual([r[0] for r in db.execute('SELECT stage FROM daily_items ORDER BY id')],
                             ['read','rejected'])
        self.assertEqual(self.model.call_count,4)

    def test_bad_scores_retry_and_all_omitted_compare_ends_privately(self):
        daily.ingest(self.path,DAY,[paper(1),paper(2)])
        self.editor.evidence = Mock()
        self.model.side_effect = [completion([grade(1,-1),grade(2,101)]),completion([grade(100)]),
                                  completion([grade(100)]),completion([grade(100)])]
        with patch('sys.stderr',new_callable=io.StringIO) as log:
            self.assertEqual(self.editor.turn(),0)
            self.assertEqual(self.editor.turn(),0)
        self.assertIn('未能判断',log.getvalue())
        with connect(self.path) as db:
            self.assertEqual(db.execute("""SELECT count(*) FROM daily_items WHERE stage='rejected'
                AND json_extract(assessment,'$.screen_missing') AND json_extract(assessment,'$.compare_slot')
                AND json_extract(assessment,'$.reason')='未能判断'""").fetchone()[0],2)
        self.assertIsNone(self.editor.turn())
        self.assertEqual(self.model.call_count,4)

    def test_budget_returns_after_final_ballot_and_edit(self):
        daily.ingest(self.path, DAY, [paper()])
        with self.editor.pool.db as db:
            db.execute("INSERT INTO calls(day,alias,issue,cost) VALUES(?,?,?,?)", (DAY,'fixture',DAY,3_000_000_000))
        self.model.return_value = completion([grade(1, 91)])
        self.assertEqual(self.editor.turn(), 1)
        self.assertEqual(self.model.call_count, 1)
        with connect(self.path) as db:
            data = json.loads(db.execute("SELECT assessment FROM daily_items").fetchone()[0])
            self.assertEqual(data['screen']['score'], 91)

    def test_large_edition_can_finish_through_the_real_leases_and_pool(self):
        from collections import Counter
        from tests.test_daily_reading import QUOTE, review
        from tests.test_daily_review import examined
        from tests.test_daily_selection import answer
        calls = Counter()
        daily.ingest(self.path, DAY, [paper(n) for n in range(1,1501)])
        self.editor.evidence = Mock()
        collector = Mock()
        collector.evidence.side_effect = lambda item:item.update(text=QUOTE)

        def provider(body):
            name = body['response_format']['json_schema']['name']
            rows = json.loads(body['messages'][1]['content'])
            calls[name] += 1
            if name in ('screen','compare'):
                value = [grade(r['id']) for r in rows]
            elif name=='selection':
                value = [answer(r['id'], r['id']%3==1) for r in rows]
            elif name=='referee':
                value = examined()
            else:
                self.assertEqual(name, 'edit_paper')
                value = review()
            status, reply = completion(value)
            # Simulate usage, including longer inputs and output for scoring and drafts.
            tokens = {'screen':(14000,2800), 'compare':(20000,2200),
                      'referee':(7000,700), 'edit_paper':(14000,3000)}
            prompt, output = tokens.get(name,(1800,450))
            reply['usage'].update(prompt_tokens=prompt,completion_tokens=output)
            return status,reply

        self.model.side_effect = provider
        feeds = {'feed/paper/cs.RO':dict(state='ready')}
        daily_run.publish_reviewed(self.path,DAY,at(9,41),at(),feeds,False,False)
        for _ in range(160):
            if self.editor.turn() is None and not daily_review.prepare(self.path,collector):
                break
        else:
            self.fail('the review queue never emptied')
        with connect(self.path) as db:
            issue = daily.issue(db,DAY)
            self.assertEqual(issue['state'],'published')
            self.assertGreater(issue['completed'],0)
            self.assertEqual(issue['completed'],calls['edit_paper'])
            self.assertEqual(db.execute("SELECT count(*) FROM daily_items WHERE budget<>''").fetchone()[0],0)
        self.assertEqual((calls['screen'],calls['compare'],calls['referee']),(42,3,24))
        self.assertLess(self.editor.pool._bucket('issue',DAY)[0],2_000_000_000)


class Publication(Fixture):
    def test_settling_private_billing_hold_preserves_the_stage_in_status(self):
        daily.ingest(self.path,DAY,[paper(1)])
        with connect(self.path,write=True) as db:
            db.execute("""UPDATE daily_items SET assessment='{"hold":1,"missing_decision":true,"paid_hold":true}'""")
        issue = self.publish({})
        self.assertEqual((issue['state'],issue['notice']),('published',''))
        self.assertIn('等人核对 screen 条目 1', daily_rehearsal.status(Path(self.path),DAY))
        self.assertIsNone(daily_work.next_one(self.path))

    def publish(self, feeds, when=at(9, 41)):
        daily_run.publish_reviewed(self.path, DAY, when, at(), feeds, True, False)
        with connect(self.path) as db:
            return daily.issue(db, DAY)

    def test_old_listing_is_not_an_outage_and_noon_closes_even_with_a_failed_feed(self):
        feeds = {'feed/paper/cs.CV':dict(day=DAY,state='failed'), 'feed/paper/cs.RO':dict(day=DAY,state='waiting'),
                 'feed/news/Google Research':dict(day=DAY,state='failed'), 'feed/news/OpenAI':dict(day=DAY,state='ready')}
        report = self.publish(feeds)
        self.assertEqual(report['paper_state'], 'waiting')
        self.assertIn('arXiv 今天还没有发布新公告', report['notice'])
        self.assertIn('cs.CV', report['notice'])
        self.assertEqual(self.publish(feeds, at(11,59))['state'], 'partial')
        final = self.publish(feeds, at(12))
        self.assertEqual((final['state'], final['paper_state']), ('published', 'none'))
        with connect(self.path, write=True) as db:
            db.execute("UPDATE daily_issues SET push='sent'")
        late = Mock(papers=Mock(return_value=([paper(1)],0)))
        with patch.object(daily_sources,'record',wraps=daily_sources.record):
            daily_run._collect(self.path,late,at(12,1),at(),feeds)
        with connect(self.path) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM daily_items WHERE day=?", (DAY,)).fetchone()[0],0)
            row = db.execute("SELECT day,due FROM daily_items").fetchone()
            self.assertEqual(row['day'], '2026-12-26')
            self.assertGreaterEqual(row['due'], at(0,0,row['day']).timestamp())
            self.assertEqual(db.execute('SELECT push FROM daily_issues WHERE day=?',(DAY,)).fetchone()[0],'sent')

    def test_papers_held_over_from_yesterday_are_not_announced_as_a_quiet_day(self):
        feeds = {'feed/paper/cs.CV':dict(day=DAY,state='waiting')}
        daily.ingest(self.path, DAY, [dict(paper(), recent=True)])
        with connect(self.path,write=True) as db:
            db.execute("UPDATE daily_items SET stage='selected',brief_state='ready'")
        for when in (at(9,41), at(12)):
            self.assertEqual(self.publish(feeds, when)['notice'], '')
        with connect(self.path) as db:
            self.assertNotIn('没有新论文', daily_run._bulletin(db, DAY, 'https://example.test')['markdown']['text'])

    def test_one_failure_cannot_mask_today_or_announce_a_total_outage_as_empty(self):
        feeds = {'feed/paper/cs.CV':dict(state='failed'), 'feed/paper/cs.RO':dict(state='ready')}
        daily.ingest(self.path, DAY, [paper()])
        with connect(self.path,write=True) as db:
            db.execute("UPDATE daily_items SET stage='selected',brief_state='ready'")
        report = self.publish(feeds)
        self.assertEqual(report['state'], 'published')
        self.assertEqual(report['paper_state'], 'ready')
        self.assertIn('cs.CV', report['notice'])
        with connect(self.path,write=True) as db:
            db.execute("UPDATE daily_issues SET state='partial'")
        outage = self.publish({'feed/paper/cs.CV':dict(state='failed')}, at(12))
        self.assertEqual(outage['paper_state'],'failed')
        self.assertNotIn('没有发布',outage['notice'])

    def test_no_budget_or_draft_warning_for_unselected_items(self):
        daily.ingest(self.path, DAY, [paper(i) for i in range(1,5)])
        with connect(self.path, write=True) as db:
            db.execute("UPDATE daily_items SET stage='selected',brief_state='ready' WHERE id=1")
            db.execute("UPDATE daily_items SET stage='failed',brief_state='failed',budget='issue' WHERE id=2")
            db.execute("""UPDATE daily_items SET assessment='{"hold":3,"missing_decision":true}' WHERE id=3""")
            db.execute("UPDATE daily_items SET stage='failed',brief_state='failed' WHERE id=4")
        report = self.publish({})
        self.assertEqual((report['state'],report['completed'],report['notice']),('published',1,''))
        with connect(self.path) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM daily_items WHERE stage='rejected'").fetchone()[0],3)

    def test_close_past_preview_repeat_and_rollover_keep_selected_and_detail(self):
        daily.ingest(self.path, DAY, [paper(i) for i in range(1,5)])
        with connect(self.path,write=True) as db:
            db.execute("UPDATE daily_issues SET state='partial',published_at='first',push='sent',attempts=1")
            db.execute("UPDATE daily_items SET stage='selected',brief_state='ready',detail_state='queued' WHERE id=1")
            db.execute("UPDATE daily_items SET stage='failed',brief_state='failed',budget='issue' WHERE id=2")
            db.execute("""UPDATE daily_items SET assessment='{"hold":3,"missing_decision":true}' WHERE id=3""")
            db.execute("UPDATE daily_items SET stage='failed',brief_state='failed',budget='issue',grade='值得看' WHERE id=4")
            original = tuple(db.execute("SELECT * FROM daily_items WHERE id=1").fetchone())
        with patch.object(daily_rehearsal, 'datetime', Mock(now=lambda tz: at(0,1,'2026-12-26'))):
            self.assertIn('预览', daily_rehearsal.close(Path(self.path), DAY))
            with connect(self.path) as db:
                self.assertEqual(db.execute('SELECT state FROM daily_issues').fetchone()[0],'partial')
            with self.assertRaises(ValueError):
                daily_rehearsal.close(Path(self.path), '2026-12-26', apply=True)
            self.assertTrue(daily_run.step(self.path,Mock(),{},None,at(0,1,'2026-12-26')))
            self.assertIn('无需', daily_rehearsal.close(Path(self.path), DAY, apply=True))
        with connect(self.path) as db:
            self.assertEqual(tuple(db.execute("SELECT * FROM daily_items WHERE id=1").fetchone()),original)
            self.assertEqual(tuple(db.execute('SELECT state,push,published_at,attempts FROM daily_issues').fetchone()),
                             ('published','sent','first',1))
            self.assertEqual(db.execute("SELECT count(*) FROM daily_items WHERE stage='rejected'").fetchone()[0],2)
            self.assertEqual(db.execute("SELECT grade FROM daily_items WHERE id=4").fetchone()[0],'值得看')
            self.assertFalse(daily.issue(db,DAY)['notice'])

    def test_last_writer_closes_without_losing_failed_category(self):
        daily.ingest(self.path,DAY,[paper(1), paper(2)])
        with connect(self.path, write=True) as db:
            db.execute("UPDATE daily_items SET stage='failed',brief_state='failed',budget='issue' WHERE id=1")
        self.publish({'feed/paper/cs.RO':dict(state='ready'), 'feed/paper/cs.CV':dict(state='failed')})
        send(self.path,daily_work.next_one(self.path),[dict(grade(2),grade='一般')])
        with connect(self.path) as db:
            report = daily.issue(db,DAY)
            self.assertEqual(report['state'],'published')
            self.assertIn('cs.CV',report['notice'])
            self.assertNotIn('审稿',report['notice'])
            self.assertNotIn('额度',report['notice'])
            self.assertEqual(db.execute("SELECT count(*) FROM daily_items WHERE stage='rejected'").fetchone()[0],2)

    def test_noon_routes_all_late_pages_once_and_keeps_tomorrow_recent(self):
        feeds = {'feed/paper/cs.RO':dict(day=DAY,state='waiting'),
                 'feed/paper/cs.GR':dict(day=DAY,state='waiting')}
        self.assertEqual(self.publish(feeds, at(12))['state'],'published')
        service = Mock()
        service.papers.side_effect = [([paper(1)],500),([paper(2)],0),([paper(1)],0)]
        for _ in range(3):
            self.assertTrue(daily_run._collect(self.path, service, at(12,1), at(), feeds))
        with connect(self.path) as db:
            self.assertEqual(db.execute("""SELECT count(*) FROM daily_items WHERE day='2026-12-26'
                         AND json_extract(assessment,'$.recent')""").fetchone()[0],2)
            self.assertEqual(daily.issue(db,DAY)['paper_state'],'none')
        with patch.object(daily_work,'time', Mock(time=lambda:at(12,2).timestamp())):
            self.assertIsNone(daily_work.next_one(self.path))
