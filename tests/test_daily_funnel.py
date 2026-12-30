"""Synthetic candidates, no calls to a source, a site or a model."""
import json
import sqlite3
from collections import Counter
from unittest import TestCase
from unittest.mock import Mock, patch

from bounty import daily, daily_review, daily_run, daily_sources, daily_work, db
from tests.test_daily import DAY, paper, send
from tests.test_daily_review import compare
from tests.test_daily_sources import at

CUT = '同组比较排在后面，本期未进全文审稿'


class Funnel(TestCase):
    def setUp(self):
        self.db = sqlite3.connect(':memory:')
        self.addCleanup(self.db.close)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(db.SCHEMA)
        self.now = at(8, 20)
        for module in (daily, daily_review, daily_run, daily_work):
            self.enter(module, 'connect', lambda path, write=False: self.db)
        self.enter(daily_work, 'time', Mock(time=lambda: self.now.timestamp()))

    def enter(self, module, name, value):
        swap = patch.object(module, name, value)
        swap.start()
        self.addCleanup(swap.stop)

    def test_small_changes_budget_and_undecided_are_not_new_evidence(self):
        daily.ingest(None, DAY, [dict(paper(i), hf_upvotes=25) for i in range(1, 10)])
        with self.db:
            self.db.execute("UPDATE daily_items SET stage='rejected',brief_state='rejected' WHERE id<>1")
            self.db.execute("""UPDATE daily_items SET stage='failed',brief_state='failed',
                budget='issue',assessment=json_set(assessment,'$.reason','写作预算不足。') WHERE id=2""")
            self.db.execute("""UPDATE daily_items SET stage='failed',brief_state='failed',
                assessment=json_set(assessment,'$.reason','没拿到全文，HTML 超出传输限制。') WHERE id=3""")
            self.db.execute("UPDATE daily_items SET assessment=json_set(assessment,'$.hf_upvotes',2) WHERE id=4")
        samples = [paper(1), paper(2), paper(3), dict(paper(4),hf_upvotes=21), dict(paper(5),hf_upvotes=49),
                   dict(paper(6),hf_upvotes=50),dict(paper(7),signals='Accepted'),
                   dict(paper(8),code_urls=['https://github.com/example/baseline']),
                   dict(paper(9),comment='Our code is available at https://github.com/example/demo')]
        ids = daily.ingest(None,'2026-12-26',samples)
        self.assertEqual([r[0] for r in self.db.execute('SELECT source_key FROM daily_items WHERE day>?', (DAY,))],
                         ['2612.00003','2612.00006','2612.00009'])
        self.assertEqual(len(ids),3)
        with self.db:
            self.db.execute("UPDATE daily_items SET stage='rejected',brief_state='rejected' WHERE day>?", (DAY,))
        self.assertFalse(daily.ingest(None,'2026-12-27',[dict(paper(i),hf_upvotes=200) for i in (3,6,9)]))

    def test_three_lists_not_three_days_since_publication(self):
        self.assertEqual(daily_sources.HF_PAPERS, ('HF Papers','HF-1','HF-2'))
        raw = json.dumps([dict(paper=dict(id='2612.00001',title='Research',upvotes=20,
                                         publishedAt=at(day='2026-12-18').isoformat()))])
        self.assertEqual(len(daily_sources.news(raw, 'HF Papers', at())),1)

    def test_project_read_limit_across_topics_and_late_arrivals(self):
        def repo(i, topic, day, rate):
            return dict(kind='github',source='GitHub',url=f'https://github.com/example/r{i}',title=f'R{i}',
                        tags=[topic],published_at=day,stars_per_day=rate,stars=5000,growth_basis='observed')
        daily.ingest(None,DAY,[repo(i,'robotics','2024-01-01',i) for i in range(1,90)]
                     +[repo(90,'llm','2024-01-01',6), repo(91,'robotics',DAY,5)])
        seen = []
        def read(item):
            seen.append(item['title'])
            item.update(text='Research material. '*20,files=['src/'])
        collector = Mock(evidence=read)
        self.assertTrue(daily_review.prepare(None,collector))
        while daily_review.prepare(None,collector):
            pass
        daily.ingest(None,DAY,[repo(92,'llm',DAY,500)])
        daily_review.prepare(None,collector)
        self.assertEqual(len(seen),48)
        self.assertTrue({'R90','R91','R89'} <= set(seen))

    def reviews(self):
        jobs = []
        while (job := daily_work.next_one(None)):
            self.assertEqual(job['phase'],'review')
            jobs.append(job['items'][0])
        return jobs

    def test_800_screened_top_ten_per_group_and_no_phantom_partial(self):
        daily.ingest(None,DAY,[paper(i) for i in range(1,801)])
        sizes = Counter()
        groups = {}
        while (job := daily_work.next_one(None)):
            phase = job['phase']
            sizes[phase] += len(job['items'])
            send(None,job,compare(job))
            if phase=='compare':
                for pos, row in enumerate(job['items'],1):
                    groups[row['id']] = (sizes[phase],pos)
        self.assertEqual(sizes,{'screen':800,'compare':120})
        self.assertEqual(self.db.execute("SELECT count(*) FROM daily_items WHERE stage='read'").fetchone()[0],30)
        with self.db:
            self.db.execute("UPDATE daily_items SET stage='review' WHERE stage='read'")
            self.db.execute("UPDATE daily_issues SET final_window=1,paper_state='ready'")
        picked = [groups[r['id']] for r in self.reviews()]
        self.assertEqual(len(picked),24)
        self.assertEqual(len(set(g for g,_ in picked[:3])),3)
        self.assertEqual(max(i for _,i in picked),8)
        self.assertEqual(self.db.execute("""SELECT count(*) FROM daily_items WHERE stage='rejected'
            AND brief_state='rejected' AND json_extract(assessment,'$.reason')=?""",(CUT,)).fetchone()[0],96)
        self.assertEqual(self.db.execute("SELECT count(*) FROM daily_items WHERE stage='rejected'").fetchone()[0],776)
        with self.db:
            self.db.execute("UPDATE daily_items SET stage='rejected',brief_state='rejected' WHERE stage='review'")
        daily_run.publish_reviewed(None,DAY,at(9,20),at(),{'feed/paper/test':dict(state='ready')},False,False)
        self.assertEqual(self.db.execute("SELECT state FROM daily_issues").fetchone()[0],'published')

    def test_six_recent_then_new_and_reserved_places(self):
        daily.ingest(None,DAY,[dict(paper(i),recent=i<=30) for i in range(1,71)])
        with self.db:
            self.db.execute("UPDATE daily_items SET stage='review',review_order=id")
            self.db.execute("UPDATE daily_items SET stage='screen',due=? WHERE id>30",(int(at().timestamp()),))
        self.assertEqual(len(self.reviews()),6)
        with self.db:
            self.db.execute("UPDATE daily_items SET stage='review', review_order=id-30 WHERE id>30")
            self.db.execute("UPDATE daily_items SET kind='github' WHERE id BETWEEN 61 AND 66")
            self.db.execute("UPDATE daily_items SET kind='news' WHERE id>=67")
            self.db.execute("UPDATE daily_issues SET paper_state='ready',final_window=1")
            self.db.execute("UPDATE daily_items SET due=0 WHERE brief_state='queued'")
        remaining = self.reviews()
        self.assertEqual(len(remaining),18)
        self.assertGreaterEqual(sum(r['kind']=='github' for r in remaining),4)
        self.assertGreaterEqual(sum(r['kind']=='news' for r in remaining),2)
        self.assertTrue(any(r['kind']=='paper' and r['id']>30 for r in remaining))

    def test_rotate_kinds_before_any_one_consumes_the_available_balance(self):
        daily.ingest(None,DAY,[paper(i) for i in range(1,31)])
        with self.db:
            self.db.execute("UPDATE daily_issues SET final_window=1")
            self.db.execute("UPDATE daily_items SET stage='review',review_order=(id+4)/5")
            self.db.execute("UPDATE daily_items SET kind='news' WHERE id=30")
            self.db.execute("UPDATE daily_items SET kind='github' WHERE id=29")
        first = [daily_work.next_one(None)['items'][0] for _ in range(3)]
        self.assertCountEqual([r['kind'] for r in first],['paper','github','news'])

    def test_material_only_and_measured_growth_must_have_a_baseline(self):
        source = dict(kind='github',title='Robotics',source='GitHub',url='https://github.com/example/demo',
                      stars_per_day=50,growth_basis='since_creation')
        daily.ingest(None,DAY,[source,paper(2)])
        with self.db:
            self.db.execute("UPDATE daily_items SET stage='rejected',brief_state='rejected'")
            self.db.execute("UPDATE daily_items SET stage='failed',brief_state='failed',budget='issue' WHERE id=2")
        self.assertFalse(daily.ingest(None,'2026-12-26',[dict(source,growth_basis='observed'),
                                                         dict(paper(2),hf_upvotes=500)]))

    def test_already_read_projects_do_not_start_a_second_batch(self):
        daily.ingest(None,DAY,[dict(kind='github',source='GitHub',title=f'R{i}',
            url=f'https://github.com/example/r{i}',stars_per_day=i,growth_basis='observed') for i in range(1,75)])
        with self.db:
            self.db.execute("UPDATE daily_items SET stage='compare',material='full' WHERE id<=60")
        collector = Mock()
        daily_review.prepare(None,collector)
        collector.evidence.assert_not_called()
        self.assertEqual(self.db.execute("SELECT count(*) FROM daily_items WHERE stage='compare'").fetchone()[0],48)
        self.assertEqual(self.db.execute("SELECT count(*) FROM daily_items WHERE stage='source'").fetchone()[0],0)

    def test_reserved_places_return_when_a_category_is_empty_and_retry_reuses_slot(self):
        daily.ingest(None,DAY,[paper(i) for i in range(1,32)])
        with self.db:
            self.db.execute("UPDATE daily_items SET stage='review',review_order=id")
            self.db.execute("UPDATE daily_issues SET paper_state='ready'")
        self.assertEqual(len(self.reviews()),18)
        with self.db:
            self.db.execute("UPDATE daily_items SET brief_state='queued',due=0 WHERE id=1")
            self.db.execute("UPDATE daily_issues SET final_window=1")
        self.now=at(8,21)
        self.assertEqual([r['id'] for r in self.reviews()],[1,19,20,21,22,23,24])
