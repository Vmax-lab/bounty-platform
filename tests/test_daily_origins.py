"""Only fake public feeds. An additional origin can nominate work but cannot approve it."""
from datetime import timedelta
import json
from unittest.mock import Mock, patch

from bounty import daily, daily_review, daily_sources as feeds, daily_work
from bounty.daily_digest import POLICY
from bounty.daily_evidence import Evidence, author_code
from bounty.db import connect
from tests.test_daily import DAY, Fixture, paper, send
from tests import test_daily_review as review
from tests.test_daily_sources import at


class Sources(Fixture):
    def test_two_week_observations_admit_surging_old_projects_not_old_star_totals(self):
        now = at()
        def repo(name,age,stars):
            return dict(full_name='sample/'+name,stargazers_count=stars,language='Python',forks_count=5,
                        created_at=(now-timedelta(days=age)).isoformat(),description='Robot training')
        recent = [repo('grow',3,30),repo('slow',9,18)]
        older = [repo('established',100,800),repo('old',60,700),repo('stale',60,600)]
        known = {'sample/established':[now.timestamp()-2*86400,770],'sample/stale':[now.timestamp()-15*86400,10]}
        collector = feeds.Collector(self.path)
        with patch.object(collector,'_read',side_effect=[json.dumps(dict(items=group)) for group in (recent,older)]) as read:
            rows,observed = collector.projects(feeds.TOPICS[0],now,known)
        self.assertIn('pushed',read.call_args.args[1])
        self.assertEqual(len(observed),5)
        self.assertEqual([(r['title'],r['stars_per_day']) for r in rows],
                         [('sample/established',15),('sample/grow',10)])
        self.assertEqual([r['growth_basis'] for r in rows],['observed','since_creation'])

    def test_model_and_dataset_cards_must_be_recent_and_on_the_matching_publisher(self):
        collector = feeds.Collector(self.path)
        for kind,prefix in [('models',''),('datasets','datasets/')]:
            source = 'google '+kind
            now = at()
            release = dict(id='google/test-model',createdAt=(now-timedelta(hours=1)).isoformat())
            raw = json.dumps([release,dict(release,id='third-party/test-model'),dict(release,private=True),
                              dict(release,id='google/..'),dict(release,disabled=True),
                              dict(release,createdAt=(now-timedelta(days=4)).isoformat())])
            with patch.object(collector,'_read',return_value=raw) as read:
                rows = collector.headlines(source,now)
            host,path = read.call_args.args
            self.assertEqual(host,'hf-mirror.com')
            self.assertTrue(path.startswith('/api/'+kind+'?author=google&'))
            self.assertEqual(len(rows),1)
            url = 'https://huggingface.co/'+prefix+'google/test-model'
            self.assertEqual(rows[0]['url'],url)
            get = Mock(return_value=b'Valid training and evaluation details. '*14)
            evidence = Evidence(POLICY,get=get,sleep=lambda _:None)
            evidence.supplement(rows[0])
            self.assertEqual(get.call_args.args[:2],('hf-mirror.com','/'+prefix+'google/test-model/raw/main/README.md'))
            self.assertIn('Valid training',rows[0]['text'])
            for bad in (url.replace('google/','other/'),url.replace('huggingface.co','openai.com')):
                with self.assertRaises(ValueError):
                    evidence.supplement(dict(rows[0],url=bad))
            get.return_value = b'Just a teaser.'
            with self.assertRaises(ValueError):
                evidence.supplement(rows[0])

    def test_only_authors_explicit_code_and_never_a_baseline_or_reference(self):
        url = 'https://github.com/sample/Released'
        other = 'https://github.com/sample/baseline'
        text = f'We compare against {other}. Our code is available at {url}.\n## References\nCode: {other}'
        self.assertEqual(author_code(text),[url])
        self.assertFalse(author_code('Follow this link '+url))
        for prefix in ('Their code is available at ', 'The baseline implementation is at ', 'Unofficial repository: '):
            self.assertFalse(author_code(prefix+url))
        html = ('<article><p>We compare against '+other+'.</p><p>Our implementation is available at '
                '<a href="'+url+'">this link</a>.</p>'+'<p>Valid public paper.</p>'*110+'</article>')
        row = paper(1)
        Evidence(POLICY,get=lambda *_:html.encode()).fulltext(row)
        self.assertEqual(row['official'],[url])
        self.assertEqual(row['code_urls'],[url])
        self.assertNotIn(url,row['text'])

    def test_only_selected_paper_nominates_one_codebase_then_review_can_reject_it(self):
        url = 'https://github.com/sample/Released'
        with patch.object(review,'paper',return_value=dict(paper(1),comment='Code: '+url)):
            review.article(self.path)
        with connect(self.path) as db:
            self.assertEqual([tuple(r) for r in db.execute('SELECT kind,stage FROM daily_items ORDER BY id')],
                             [('paper','selected'),('github','source')])
            self.assertEqual(db.execute("SELECT library_state FROM daily_items WHERE kind='github'").fetchone()[0],'')
        self.assertFalse(daily.ingest(self.path,DAY,[dict(kind='github',title='sample/released',url=url.lower())]))
        self.assertIsNone(daily_work.next_one(self.path))
        collector = feeds.Collector(self.path)
        with patch.object(collector,'_read',side_effect=[b'Training. '*36,b'[{"type":"dir","name":"src"}]']) as read:
            self.assertTrue(daily_review.prepare(self.path,collector))
        self.assertEqual([r.args[1] for r in read.call_args_list],
                         ['/repos/sample/released/readme','/repos/sample/released/contents'])
        job = daily_work.next_one(self.path)
        self.assertEqual(job['phase'],'screen')
        send(self.path,job,review.compare(job))
        job = daily_work.next_one(self.path)
        self.assertEqual(job['phase'],'compare')
        self.assertEqual(job['items'][0]['files'],['src/'])
        send(self.path,job,review.compare(job,'一般'))
        with connect(self.path) as db:
            self.assertEqual(db.execute("SELECT stage FROM daily_items WHERE kind='github'").fetchone()[0],'rejected')
        daily.ingest(self.path,DAY,[dict(paper(2),comment='Code: https://github.com/sample/Rejected')])
        job = daily_work.next_one(self.path)
        send(self.path,job,review.compare(job,'一般'))
        with connect(self.path) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM daily_items WHERE kind='github'").fetchone()[0],1)
