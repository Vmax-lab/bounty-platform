"""Only the elected rows become public. No reader, model, URL or robot outside these fixtures."""
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
import json
from unittest.mock import Mock, patch

from bounty import daily, daily_run, daily_review, daily_sources, daily_work
from bounty.db import connect
from bounty.service import InvalidAction
from tests.test_daily import DAY, Fixture, paper, send
from tests.test_daily_reading import QUOTE, review
from tests.test_daily_sources import at, listing


def compare(job,grade='值得看'):
    return [dict(id=r['id'],grade=grade,reason='有明确实验。',score=84) for r in job['items']]


def prepare(item):
    item.update(text=QUOTE+' '+item['abstract'],files=['src/'])



def examined(score=3, defect='无'):
    return dict(defect=defect,review=review(score=score)['review'],
                strength=dict(quote=QUOTE,reason='实测联合训练的成功率。'),
                doubt=dict(quote=QUOTE,reason='只测了一个场景，代码没核实。'))


def verdict(n,grade='必看'):
    return dict(id=n,grade=grade,defect='无',reason='可改变训练选择。')


def begin_vote(path, day=DAY):
    daily_run.publish_reviewed(path,day,at(),at(),{'feed/paper/test':dict(state='ready')},False,False)


def article(path, n=1, day=DAY):
    """Run the same three leased stages as the mini."""
    daily.ingest(path,day,[paper(n)])
    for phase in ('screen','compare'):
        job = daily_work.next_one(path)
        assert job['phase']==phase
        send(path,job,compare(job))
    collector = Mock()
    collector.evidence.side_effect = prepare
    assert daily_review.prepare(path,collector)
    job = daily_work.next_one(path)
    assert job['phase']=='review'
    number = job['items'][0]['id']
    send(path,job,[dict(id=number,manuscript=examined())])
    begin_vote(path,day)
    send(path,daily_work.next_one(path),[verdict(number)])
    send(path,daily_work.next_one(path),[dict(id=number,manuscript=review())])
    return number


class AnnouncementReview(Fixture):
    def setUp(self):
        super().setUp()
        # Exercise waiting once this edition has no remaining early places.
        exhausted = patch.dict(daily_review.SLOTS, early=0)
        exhausted.start()
        self.addCleanup(exhausted.stop)
        self.now = at(8, 15)
        clock = patch.object(daily_work, 'time', Mock(time=lambda: self.now.timestamp()))
        clock.start()
        self.addCleanup(clock.stop)
        daily.ingest(self.path, DAY, [dict(paper(), source='HF Papers', recent=True)])
        for phase in ('screen', 'compare'):
            job = daily_work.next_one(self.path)
            self.assertEqual(job['phase'], phase)
            send(self.path, job, compare(job))
        collector = Mock()
        collector.evidence.side_effect = prepare
        self.assertTrue(daily_review.prepare(self.path, collector))

    def publish(self, state, trial=False):
        feeds = {'feed/paper/cs.RO': dict(state=state)} if state else {}
        daily_run.publish_reviewed(self.path, DAY, self.now, at(), feeds, False, trial)

    def test_recent_review_waits_without_taking_a_turn_or_blocking_other_kinds(self):
        self.publish('new')
        self.assertIsNone(daily_work.next_one(self.path))
        daily.ingest(self.path, DAY, [dict(kind='github', source='GitHub', title='Tool',
                     url='https://github.com/example/tool'), dict(kind='news', source='Google Research',
                     title='Evaluation', url='https://research.google/blog/evaluation')])
        with connect(self.path, write=True) as db:
            db.execute("UPDATE daily_items SET stage='review',material='full',body=? WHERE kind<>'paper'", (QUOTE,))
            self.assertEqual(tuple(db.execute('SELECT stage,turn,tries,budget FROM daily_items WHERE id=1').fetchone()),
                             ('review', 2, 0, ''))
        self.assertEqual({daily_work.next_one(self.path)['items'][0]['kind'] for _ in range(2)}, {'github', 'news'})
        self.now = at(9, 2)
        daily.ingest(self.path, DAY, [paper(2)])
        self.publish('ready')
        self.assertEqual(daily_work.next_one(self.path)['phase'], 'screen')
        self.assertEqual(daily_work.next_one(self.path)['items'][0]['id'], 1)

    def test_waiting_announcement_cannot_block_the_final_window(self):
        self.publish('waiting')
        self.assertIsNone(daily_work.next_one(self.path))
        self.now = at(9, 32)
        self.publish('waiting')
        self.assertEqual(daily_work.next_one(self.path)['phase'], 'review')

    def test_transient_listing_failure_does_not_release_recent_reviews_early(self):
        self.publish('waiting')
        self.assertIsNone(daily_work.next_one(self.path))
        self.now = at(9, 2)
        self.publish('failed')
        self.assertIsNone(daily_work.next_one(self.path))
        self.now = at(9, 32)
        self.publish('failed')
        self.assertEqual(daily_work.next_one(self.path)['phase'], 'review')

    def test_a_partial_listing_only_releases_new_papers(self):
        self.publish('waiting')
        self.assertIsNone(daily_work.next_one(self.path))
        self.now = at(9, 2)
        daily.ingest(self.path, DAY, [paper(2)])
        self.publish('waiting')
        for phase in ('screen', 'compare'):
            job = daily_work.next_one(self.path)
            self.assertEqual(job['phase'], phase)
            send(self.path, job, compare(job))
        collector = Mock()
        collector.evidence.side_effect = prepare
        self.assertTrue(daily_review.prepare(self.path, collector))
        job = daily_work.next_one(self.path)
        self.assertEqual((job['phase'], job['items'][0]['id']), ('review', 2))
        self.now = at(9, 4)
        self.assertIsNone(daily_work.next_one(self.path))
        self.publish('ready')
        self.now = at(9, 5)
        self.assertEqual(daily_work.next_one(self.path)['items'][0]['id'], 1)

    def test_yesterdays_stale_wait_does_not_defer_review_forever(self):
        self.publish('waiting')
        self.now += timedelta(days=1)
        self.assertEqual(daily_work.next_one(self.path)['phase'], 'review')

    def test_retry_of_a_claimed_review_keeps_its_original_input(self):
        self.publish(None)
        first = daily_work.next_one(self.path)
        self.publish('waiting')
        self.now += timedelta(seconds=daily_work.LEASE)
        self.assertIsNone(daily_work.next_one(self.path))
        self.now += timedelta(seconds=61)
        retry = daily_work.next_one(self.path)
        self.assertEqual(retry, dict(first, turn=first['turn']+1))

    def test_no_announcement_needs_no_delay(self):
        self.publish(None)
        self.assertEqual(daily_work.next_one(self.path)['phase'], 'review')

    def test_rehearsal_needs_no_delay(self):
        with connect(self.path, write=True) as db:
            db.execute("UPDATE daily_issues SET rehearsal=1")
        self.publish('waiting', trial=True)
        self.assertEqual(daily_work.next_one(self.path)['phase'], 'review')


class FollowupVote(Fixture):
    def queue(self, count=1, previous=True):
        if previous:
            article(self.path)
        ids = daily.ingest(self.path, DAY, [paper(n+2) for n in range(count+1)])
        with connect(self.path, write=True) as db:
            db.execute('UPDATE daily_issues SET final_window=2')
            info = daily.encode(dict(examined(), compare=dict(grade='值得看')))
            db.execute("""UPDATE daily_items SET stage='decide',review_order=1000001,
                          body=?,material='full',assessment=? WHERE stage='screen'""", (QUOTE, info))
            db.execute("UPDATE daily_items SET stage='review' WHERE id=?", (ids[-1],))
        return ids

    def test_first_vote_is_immediate(self):
        self.queue(previous=False)
        self.assertEqual(daily_work.next_one(self.path)['phase'], 'decide')

    def test_rejected_first_vote_also_groups_followups(self):
        a, b, c = self.queue(2, previous=False)
        with connect(self.path, write=True) as db:
            db.execute("UPDATE daily_items SET stage='review' WHERE id=?", (b,))
        vote = daily_work.next_one(self.path)
        self.assertEqual([r['id'] for r in vote['items']], [a])
        send(self.path, vote, [verdict(a, '一般')])
        for number in (b, c):
            job = daily_work.next_one(self.path)
            self.assertEqual((job['phase'], job['items'][0]['id']), ('review', number))
            send(self.path, job, [dict(id=number, manuscript=examined())])
        together = daily_work.next_one(self.path)
        self.assertEqual([r['id'] for r in together['items']], [b,c])

    def test_ready_peer_joins_the_next_vote_without_waiting_for_other_sources(self):
        a, b = self.queue()
        daily.ingest(self.path, DAY, [dict(kind='github', source='GitHub', title='Tool',
                     url='https://github.com/example/tool')])
        job = daily_work.next_one(self.path)
        self.assertEqual(job['phase'], 'review')
        self.assertEqual(send(self.path, job, [dict(id=b, manuscript=examined())]), [b])
        vote = daily_work.next_one(self.path)
        self.assertEqual(vote['phase'], 'decide')
        self.assertEqual([r['id'] for r in vote['items']], [a,b])

    def test_twenty_ready_peers_are_enough_to_start_the_next_vote(self):
        self.queue(20)
        vote = daily_work.next_one(self.path)
        self.assertEqual(vote['phase'], 'decide')
        self.assertEqual(len(vote['items']), 20)

    def test_lower_grade_or_held_peer_cannot_delay_a_vote(self):
        a, b, c = self.queue(2)
        with connect(self.path, write=True) as db:
            db.execute("""UPDATE daily_items SET review_order=1,
                assessment=json_set(assessment,'$.compare.grade','必看') WHERE id IN (?,?)""", (a,b))
            db.execute("""UPDATE daily_items SET stage='review',
                assessment=json_set(assessment,'$.hold',id) WHERE id=?""", (b,))
        vote = daily_work.next_one(self.path)
        self.assertEqual(vote['phase'], 'decide')
        self.assertEqual([r['id'] for r in vote['items']], [a])

    def test_vote_skips_backoff_and_reclaims_its_frozen_batch_before_new_work(self):
        a, b = self.queue()
        with connect(self.path, write=True) as db:
            db.execute("UPDATE daily_items SET due=4102444800 WHERE id=?", (b,))
        job = daily_work.next_one(self.path)
        self.assertEqual(job['phase'], 'decide')
        daily_work.finish(self.path, dict(phase='decide', ids=[a], turn=job['turn']), release=True)
        with connect(self.path, write=True) as db:
            db.execute("UPDATE daily_items SET due=0 WHERE id IN (?,?)", (a,b))
        retry = daily_work.next_one(self.path)
        self.assertEqual(retry['phase'], 'decide')
        self.assertEqual(retry['items'], job['items'])
        self.assertEqual(retry['source_digest'], job['source_digest'])


class EditLeases(Fixture):
    def setUp(self):
        super().setUp()
        self.now = 1000
        clock = patch.object(daily_work, 'time', Mock(time=lambda: self.now))
        clock.start()
        self.addCleanup(clock.stop)
        daily.ingest(self.path, DAY, [paper(1), paper(2), dict(kind='github', title='Robot',
                     source='GitHub', url='https://github.com/example/robot')])
        with connect(self.path, write=True) as db:
            db.execute("""UPDATE daily_items SET stage='edit',material='full',body=?,assessment=?,
                          grade='必看',review_order=id""", (QUOTE, daily.encode(examined())))
            db.execute("UPDATE daily_items SET grade='值得看',review_order=1000001 WHERE id=1")

    def test_concurrent_edit_claims_share_one_slot_across_kinds_in_vote_order(self):
        with ThreadPoolExecutor(max_workers=3) as workers:
            jobs = list(workers.map(daily_work.next_one, [self.path]*3))
        claimed = [job for job in jobs if job]
        self.assertEqual([job['items'][0]['id'] for job in claimed], [2])
        self.assertEqual(send(self.path, claimed[0], [dict(id=2, manuscript=review())]), [2])
        self.assertEqual(daily_work.next_one(self.path)['items'][0]['id'], 3)
        self.assertIsNone(daily_work.next_one(self.path))

    def test_expired_editor_cannot_submit_or_displace_the_next_editor(self):
        old = daily_work.next_one(self.path)
        self.now += daily_work.LEASE
        self.assertEqual(daily_work.next_one(self.path)['items'][0]['id'], 3)
        self.assertEqual(send(self.path, old, [dict(id=2, manuscript=review())]), [])
        self.now += 60
        self.assertIsNone(daily_work.next_one(self.path))

    def test_hold_backoff_and_failure_leave_the_slot_free(self):
        job = daily_work.next_one(self.path)
        self.assertTrue(daily_work.renew(self.path, dict(phase='edit', day=DAY, ids=[2],
                        turn=job['turn'], hold=True))['active'])
        for n, reason in ((3, dict(transient=True)), (1, dict(budget='issue'))):
            job = daily_work.next_one(self.path)
            self.assertEqual(job['items'][0]['id'], n)
            daily_work.finish(self.path, dict(phase='edit', turn=job['turn'], ids=[n], **reason), release=True)
        self.now += 60
        self.assertEqual(daily_work.next_one(self.path)['items'][0]['id'], 3)

    def test_busy_edition_allows_other_editions_and_other_stages(self):
        older = '2026-12-24'
        daily.ingest(self.path, older, [paper(4)])
        with connect(self.path, write=True) as db:
            db.execute("""UPDATE daily_items SET stage='edit',material='full',body=?,assessment=?,
                          grade='必看' WHERE day=?""", (QUOTE, daily.encode(examined()), older))
        daily.ingest(self.path, DAY, [paper(5)])
        jobs = [daily_work.next_one(self.path) for _ in range(3)]
        self.assertEqual([(job['day'], job['phase']) for job in jobs],
                         [(DAY, 'edit'), (DAY, 'screen'), (older, 'edit')])


class Publication(Fixture):
    def test_late_repository_is_visible_to_next_intake_only_and_does_not_reopen_publication(self):
        article(self.path)
        n, = daily.ingest(self.path, DAY, [paper(2)])
        url = 'https://github.com/example/late-demo'
        with connect(self.path, write=True) as db:
            db.execute("""UPDATE daily_items SET stage='edit',material='full',body=?,assessment=?,grade='必看'
                          WHERE id=?""", (QUOTE, daily.encode(dict(examined(), official=[url], code_urls=[url])), n))
        job = daily_work.next_one(self.path)
        self.assertEqual(job['phase'], 'edit')
        with connect(self.path, write=True) as db:
            db.execute("""UPDATE daily_issues SET state='published',published_at='already',selected=1,push='sent'
                          WHERE day=?""", (DAY,))
        self.assertEqual(send(self.path, job, [dict(id=n, manuscript=review())]), [n])
        self.assertEqual(daily.ingest(self.path, DAY, [paper(3)]), [])
        daily_run.publish_reviewed(self.path, DAY, at(), at(), {'feed/news/x':dict(state='failed')}, True, False)
        with connect(self.path) as db:
            issue = db.execute('SELECT state,selected,published_at,push FROM daily_issues WHERE day=?', (DAY,)).fetchone()
            self.assertEqual(tuple(issue), ('published', 1, 'already', 'sent'))
            repo, = db.execute("SELECT day,stage,due FROM daily_items WHERE kind='github'")
            midnight = at(0) + timedelta(days=1)
            self.assertEqual(tuple(repo), (midnight.date().isoformat(), 'source', int(midnight.timestamp())))

    def test_late_rehearsal_repository_never_creates_a_real_edition(self):
        article(self.path)
        with connect(self.path, write=True) as db:
            db.execute("UPDATE daily_issues SET rehearsal=1,state='published',published_at='already'")
            daily_review._repositories(db, DAY, [dict(kind='github', title='demo', url='https://github.com/example/demo')])
            self.assertEqual(db.execute('SELECT count(*) FROM daily_issues').fetchone()[0], 1)
            self.assertIsNone(db.execute("SELECT day FROM daily_items WHERE kind='github'").fetchone())

    def test_grouping_rejections_expired_jobs_and_no_partial_reads(self):
        daily.ingest(self.path,DAY,[paper(n) for n in range(75)])
        batches = [daily_work.next_one(self.path) for _ in range(3)]
        self.assertEqual([len(b['items']) for b in batches],[36,36,3])
        self.assertIsNone(daily_work.next_one(self.path))
        for job in batches:
            self.assertEqual(job['phase'],'screen')
            records = compare(job)
            self.assertFalse(send(self.path,dict(job,phase='brief'),records[:1]))
            self.assertEqual(len(send(self.path,job,records)),len(records))
            self.assertFalse(send(self.path,job,records))
        first, last = (daily_work.next_one(self.path) for _ in range(2))
        self.assertEqual([len(first['items']),len(last['items'])],[40,35])
        self.assertNotIn('summary',first['items'][0])
        for job in (first,last):
            send(self.path,job,compare(job,'一般'))
        with connect(self.path) as db:
            self.assertEqual(daily.edition(db,1,DAY)['entries'],[])
            self.assertEqual(daily.archive(db,1,q='Sparse')['total'],0)
            self.assertEqual(db.execute("SELECT count(*) FROM daily_items WHERE stage='rejected'").fetchone()[0],75)
            self.assertIn('明确实验',db.execute('SELECT assessment FROM daily_items LIMIT 1').fetchone()[0])
        self.assertIsNone(daily_work.next_one(self.path))

    def test_late_code_or_new_interest_can_reopen_only_unpublished_within_two_weeks(self):
        daily.ingest(self.path,DAY,[paper(1),paper(2),paper(3)])
        job = daily_work.next_one(self.path)
        send(self.path,job,compare(job,'一般'))
        self.assertFalse(daily.ingest(self.path,'2026-12-26',[paper(1)]))
        self.assertEqual(len(daily.ingest(self.path,'2026-12-26',[
            dict(paper(1),hf_upvotes=41),dict(paper(2),comment='Our code is available at https://github.com/example/demo')])),2)
        self.assertFalse(daily.ingest(self.path,'2027-01-08',[dict(paper(3),signals='Accepted')]))
        with connect(self.path,write=True) as db:
            db.execute("UPDATE daily_items SET stage='selected' WHERE day=?",('2026-12-26',))
        self.assertFalse(daily.ingest(self.path,'2026-12-27',[dict(paper(1),hf_upvotes=80)]))

    def test_full_text_review_must_use_own_quotes_and_numeric_evidence(self):
        daily.ingest(self.path,DAY,[paper(1)])
        for phase in ('screen','compare'):
            job = daily_work.next_one(self.path)
            send(self.path,job,compare(job))
        self.assertFalse(daily_work.next_one(self.path))
        fake = Mock()
        fake.evidence.side_effect = prepare
        daily_review.prepare(self.path,fake)
        job = daily_work.next_one(self.path)
        self.assertIn(QUOTE,job['items'][0]['text'])
        raw = review()
        with self.assertRaises(InvalidAction):
            send(self.path,job,[dict(id=1,manuscript={})])
        self.assertEqual(self.post('/daily/item/1/detail').status_code,404)
        send(self.path,job,[dict(id=1,manuscript=examined(score=1))])
        self.assertIsNone(daily_work.next_one(self.path))
        begin_vote(self.path)
        vote = daily_work.next_one(self.path)
        self.assertEqual(vote['phase'],'decide')
        self.assertNotIn('score',str(vote))
        self.assertNotIn('grade',str(vote))
        send(self.path,vote,[verdict(1)])
        job = daily_work.next_one(self.path)
        self.assertEqual(job['phase'],'edit')
        self.assertEqual(self.post('/daily/item/1/detail').status_code,404)
        raw['chart']['rows'][1]['value'] = 91
        self.assertEqual(send(self.path,job,[dict(id=1,manuscript=raw)]),[1])
        entry = self.card(1)
        self.assertIsNone(entry['brief']['chart'])
        self.assertEqual(entry['brief']['omitted'],1)
        self.assertEqual(entry['grade'],'必看')
        self.assertNotIn('review',entry)
        self.assertNotIn('assessment',entry)
        self.assertIsNone(daily_work.next_one(self.path))
        self.assertEqual(self.post('/daily/item/1/detail').json['data']['entry']['detail_state'],'queued')
        self.assertEqual(daily_work.next_one(self.path,True)['phase'],'detail')

    def test_no_new_and_no_accepted_results_are_different(self):
        feeds = {k:dict(state='ready') for k in ('feed/paper/cs.RO','feed/github/x','feed/news/y')}
        daily.ingest(self.path, DAY, [paper(1)])
        job = daily_work.next_one(self.path)
        send(self.path,job,compare(job,'不上'))
        daily_run.publish_reviewed(self.path,DAY,at(),at(),feeds,True,False)
        with connect(self.path) as db:
            report = daily.issue(db,DAY)
            self.assertEqual(report['total'],0)
            self.assertEqual(report['paper_state'],'ready')
            self.assertEqual(report['state'],'published')
            body = daily_run._bulletin(db,DAY,'https://example.org')['markdown']['text']
            self.assertIn('今天没有特别值得看的',body)
            self.assertNotIn('没有新论文',body)
            self.assertNotIn('Sparse',body)

    def test_budget_does_not_admit_unreviewed_items(self):
        article(self.path)
        daily.ingest(self.path,DAY,[paper(2)])
        job = daily_work.next_one(self.path)
        daily_work.finish(self.path,dict(phase='screen',turn=job['turn'],ids=[2],budget='issue'),True)
        daily_run.publish_reviewed(self.path,DAY,at(9,40),at(),{},True,False)
        with connect(self.path) as db:
            result = daily.edition(db,1,DAY)
            self.assertNotIn('额度',result['issue']['notice'])
            self.assertEqual(result['issue']['state'],'published')
            self.assertEqual([x['id'] for x in result['entries']],[1])
        self.assertIsNone(daily_work.next_one(self.path))

    def test_hf_window_and_arxiv_comment_evidence(self):
        now = at()
        hits = [dict(paper=dict(id=f'2601.{num:05}',publishedAt=(now-timedelta(days=num)).isoformat(),
                                title='Joint method',upvotes=40,summary='World model')) for num in (1,16)]
        fake = Mock(return_value=json.dumps(hits).encode())
        rows = daily_sources.Collector(self.path,fake).headlines('HF-1',now)
        self.assertEqual(len(rows),1)
        self.assertEqual((rows[0]['kind'],rows[0]['hf_upvotes']),('paper',40))
        self.assertTrue(rows[0]['recent'])
        self.assertIn('date=2026-12-24',fake.call_args.args[1])
        h = '<h3>News for Fri, 25 Dec 2026</h3>'
        note = '<div class="list-comments">Accepted at a venue. https://github.com/example/demo</div>'
        data = h+listing().replace('<p class=',note+'<p class=')
        rows,_ = daily_sources.announcements(data.encode(),'cs.RO',DAY,0)
        daily.ingest(self.path,DAY,rows)
        job = daily_work.next_one(self.path)
        self.assertIn('Accepted',job['items'][0]['comment'])
        self.assertEqual(job['items'][0]['code_urls'],['https://github.com/example/demo'])

    def test_veto_needs_evidence_and_final_order_is_atomic(self):
        daily.ingest(self.path,DAY,[paper(n) for n in (1,2,3,4)])
        for _ in range(2):
            job = daily_work.next_one(self.path)
            send(self.path,job,compare(job))
        fake = Mock()
        fake.evidence.side_effect = prepare
        for _ in range(4):
            self.assertTrue(daily_review.prepare(self.path,fake))
        begin_vote(self.path)
        for idx in range(4):
            job = daily_work.next_one(self.path)
            self.assertEqual(job['phase'],'review')
            item = examined(score=4,defect='对比不公' if idx==0 else '无')
            if idx==0:
                wrong = dict(item,doubt=dict(quote='Imaginary result.',reason='这个实验不公平。'))
                with self.assertRaises(InvalidAction):
                    send(self.path,job,[dict(id=1,manuscript=wrong)])
            send(self.path,job,[dict(id=idx+1,manuscript=item)])
        vote = daily_work.next_one(self.path)
        self.assertEqual([r['id'] for r in vote['items']],[2,3,4])
        with self.assertRaises(InvalidAction):
            send(self.path,vote,[verdict(2)])
        self.assertIsNone(daily_work.next_one(self.path))
        send(self.path,vote,[verdict(4),verdict(2),verdict(3,'一般')])
        for n in (4,2):
            job = daily_work.next_one(self.path)
            self.assertEqual(job['items'][0]['id'],n)
            send(self.path,job,[dict(id=n,manuscript=review())])
        with connect(self.path) as db:
            self.assertEqual([e['id'] for e in daily.edition(db,1,DAY)['entries']],[4,2])
            self.assertIn('对比不公',db.execute('SELECT assessment FROM daily_items WHERE id=1').fetchone()[0])
        self.assertIsNone(daily_work.next_one(self.path))

    def test_recent_project_growth_and_quota_backoff(self):
        source = dict(kind='github',title='Robotics',abstract='Robot training',stars=800,stars_per_day=6,
                      growth_basis='observed',source='GitHub',url='https://github.com/example/robot')
        daily.ingest(self.path,DAY,[source])
        collector = Mock()
        collector.evidence.side_effect = daily_sources.Backoff(300)
        self.assertTrue(daily_review.prepare(self.path,collector))
        self.assertFalse(daily_review.prepare(self.path,collector))
        with connect(self.path,write=True) as db:
            row = db.execute("SELECT tries,stage,brief_state FROM daily_items").fetchone()
            self.assertEqual(tuple(row),(1,'source','queued'))
            db.execute("UPDATE daily_items SET stage='rejected',brief_state='rejected'")
        self.assertFalse(daily.ingest(self.path,'2026-12-26',[source]))
        self.assertTrue(daily.ingest(self.path,'2026-12-26',[dict(source,stars_per_day=26)]))
