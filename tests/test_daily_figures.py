"""Original figure provenance and the one existing editing call. No network or real papers."""
import json
from unittest import TestCase
from unittest.mock import Mock

from bounty import daily, daily_digest, daily_figures, daily_links, daily_review, daily_work
from bounty.daily_evidence import Evidence
from bounty.daily_text import PaperHTML
from mission_daily_judge import review_prompt
from mission_daily_schema import complete
from tests.test_daily import DAY, paper, send
from tests.test_daily_reading import QUOTE, review
from tests.test_daily_review import begin_vote, compare, examined, verdict
from tests.test_daily_writer import WritingFixture, completion

URL = 'https://arxiv.org/abs/2612.00001v2'
BASE = 'https://arxiv.org/html/2612.00001v2'
IMG = '<img src="2612.00001v2/assets/test.png">'


def html():
    return ('<article><p>' + QUOTE * 36 + '</p>'
            '<figure id="S1.F1">' + IMG + '<figcaption><span>Figure 1:</span> Robot and target.'
            '</figcaption></figure><figure id="p2.fig2"><img src="2612.00001v2/x2.jpg">'
            '<figcaption>Fig. 2: Results from 3 trials.</figcaption></figure></article>')


def parse(raw):
    doc = PaperHTML()
    for i in range(0,len(raw),17):
        doc.feed(raw[i:i+17])
    doc.text()
    return doc.figures.candidates(URL)


class Originals(TestCase):
    def test_missing_optional_caption_never_weakens_other_checks_or_loses_a_paid_article(self):
        policy = dict(daily_digest.POLICY,headline='标题')
        _, schema = review_prompt('paper',policy,edit=True,figures=parse(html()))
        data = review()
        schema = schema['json_schema']['schema']
        self.assertTrue(complete(data,schema))
        self.assertTrue(complete(dict(data,figures=[None]),schema))
        self.assertFalse(complete(dict(data,cells={}),schema))
        self.assertFalse(complete({},schema))

    def test_same_paper_and_version_only(self):
        figures = parse(html())
        self.assertEqual(figures[0],dict(image=BASE+'/assets/test.png',source=BASE+'#S1.F1',
                                         label='图 1',caption='Robot and target.'))
        self.assertEqual(figures[1]['source'],BASE+'#p2.fig2')
        self.assertFalse(daily_figures.verified(URL[:-2],figures))
        self.assertFalse(daily_figures.verified(URL.replace('00001','00002'),figures))
        for image in ('../other.png','ab.png?key=x','x.svg','a.png#test','/x.png','%2f.png','dir/../x.png'):
            self.assertFalse(daily_figures.verified(URL,[dict(figures[0],image=BASE+'/'+image)]))
        self.assertEqual(daily_links.brief(dict(figures=figures), 'paper', URL)['figures'], figures)
        self.assertNotIn('figures',daily_links.brief(dict(figures=figures),'github',URL))

    def test_omit_partial_tables_hidden_and_ambiguous_sources(self):
        for element in (IMG+IMG, '<table>'+IMG+'</table>', IMG.replace('v2','v3'),
                        '<img src="https://example.org/asset.png">', '<figure>'+IMG+'</figure>'):
            self.assertFalse(parse('<figure id="a">'+element+'<figcaption>Fig. 1: Text</figcaption></figure>'))
        self.assertFalse(parse('<nav>'+html()+'</nav>'))
        self.assertFalse(parse(html().replace('Fig. 2:', 'Table 2:').replace('Figure 1:', 'Table 1:')))

    def test_editor_cannot_supply_a_link_duplicate_or_move_numbers_between_figures(self):
        originals = parse(html())
        first = dict(label='图 1',caption='目标与机器人。',image='https://example.org/other.png')
        row = dict(url=URL,figures=originals)
        self.assertEqual(daily_digest.illustrations(row,[first,first]),
                         [dict(originals[0],caption='目标与机器人。')])
        for bad in (None, '图 1', [None], [dict(label='图 3',caption='未知。')],
                    [dict(first,caption='测试 3 次。')], [dict(first,caption='看 https://example.org')]):
            self.assertEqual(daily_digest.illustrations(row,bad), [])


class OriginalWorkflow(WritingFixture):
    def test_html_to_member_brief_no_extra_request_or_model_url(self):
        daily.ingest(self.path,DAY,[dict(paper(), url=URL)])
        for phase in ('screen','compare'):
            job = daily_work.next_one(self.path)
            self.assertEqual(job['phase'],phase)
            send(self.path,job,compare(job))
        evidence = Evidence(daily_digest.POLICY)
        evidence.read = Mock(return_value=html().encode())
        collector = Mock(evidence=evidence.fulltext)
        self.assertTrue(daily_review.prepare(self.path,collector))
        evidence.read.assert_called_once_with('arxiv.org','/html/2612.00001v2',5_000_000)
        reviewed = daily_work.next_one(self.path)
        self.assertNotIn('figures',reviewed['items'][0])
        send(self.path,reviewed,[dict(id=1,manuscript=examined())])
        begin_vote(self.path)
        send(self.path,daily_work.next_one(self.path),[verdict(1)])
        picks = [dict(label='图 2',caption='这里对照了 3 次试验的结果。'),dict(label='图 1',caption='机器人与目标物。')]
        self.model.return_value = completion(dict(review(),figures=picks))
        self.assertEqual(self.editor.turn(),1)
        self.assertEqual(self.model.call_count,1)
        message = self.model.call_args.args[0]
        sent = json.loads(message['messages'][1]['content'])
        self.assertEqual([set(item) for item in sent['figures']],[{'label','caption'}]*2)
        self.assertNotIn('/assets/test.png',str(message))
        report = self.card(1)['brief']
        self.assertEqual([fig['source'] for fig in report['figures']],[BASE+'#p2.fig2',BASE+'#S1.F1'])
        self.assertEqual(report['figures'][0]['caption'],picks[0]['caption'])
