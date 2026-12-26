"""Readings are evidence about papers, never the current state of a team."""
import json

import mission_find as search
from bounty import daily_library, daily_run, librarian, library
from bounty.db import connect
from tests import test_find
from tests.test_daily import Fixture, DAY
from tests.test_daily_review import article
from tests.test_daily_sources import at


class Evidence(Fixture):
    def setUp(self):
        super().setUp()
        article(self.path)
        daily_run.publish_reviewed(self.path,DAY,at(),at(),{},False,False)
        self.assertTrue(daily_library.flush(self.path,1))

    def answer(self, question, text, after=None, ref=1, research=True):
        number = librarian.ask(self.path,2,question,after=after)
        job = librarian.next_ask(self.path)
        self.assertIs(job['readings'],research)
        librarian.step(self.path,number,[dict(say='查看',refs=[['doc',ref]])])
        librarian.answer(self.path,number,text)
        with connect(self.path) as db:
            row = db.execute('SELECT answer,sources FROM asks WHERE id=?',(number,)).fetchone()
        return number,job['before'],row['answer'],json.loads(row['sources'])

    def test_reference_label_and_no_reading_in_next_status_turn(self):
        n,_,text,refs = self.answer('这篇论文的方法是什么？','文章采用联合训练[资料 1]')
        self.assertIn('[资料 1]（论文解读，'+library.DAILY_LABEL,text)
        self.assertEqual(refs,[['doc',1]])
        normal = library.save(self.path,1,'还在联系。','项目进展','示例')
        _,before,text,refs = self.answer('我们项目现在用了什么方法？','还在联系[资料 2]',n,normal,False)
        self.assertEqual((before,text,refs),([],'还在联系[资料 2]',[['doc',normal]]))

    def test_old_worker_cannot_report_a_paper_as_current_or_drop_attribution(self):
        for q in ('项目现在进度如何','本项目用的算法是什么','这个任务已完成了没','project status and methods'):
            _,_,text,refs = self.answer(q,'已经完成[资料 1]',research=False)
            self.assertEqual(refs,[])
            self.assertNotIn('已经完成',text)
            self.assertIn('无法确认',text)
        _,_,text,refs = self.answer('有哪些相关工作？','没有标出处的推断')
        self.assertEqual(refs,[])
        self.assertIn('无法确认',text)
        for q in ('这篇论文讲了什么','要读哪些文献','最新简读','申请精读','早报有哪些','arXiv 2612.00001'):
            self.assertTrue(librarian._readings(dict(question=q,project='示例')))
        self.assertFalse(librarian._readings(dict(question='项目已经采用了论文里的方法吗', project='示例')))
        for q in ('还有别的方法吗','related work on pose estimation','示例现在的基线是什么','示例目前用的数据集呢'):
            self.assertFalse(librarian._readings(dict(question=q,project='示例')))
            self.assertTrue(librarian._readings(dict(question=q,project='')))
            self.assertTrue(librarian._readings(dict(question=q,project=library.DAILY_SHELF)))


class Scope(test_find.Fixture):
    def test_links_in_quoted_paper_text_do_not_create_notebook_edges(self):
        n = self.put('论文解读/联合训练.md', '[[状态]] [查看](状态.md)', daily=True)
        m = self.put('项目/状态.md', '见 [[联合训练]]。')
        graph = search.Shelf(self.root, [test_find.ALL], readings=True).graph()
        self.assertFalse(graph.get(('doc', n)))
        self.assertEqual(graph[('doc', m)], [('doc', n)])

    def test_status_excludes_small_shelf_five_tools_links_and_vectors_until_research(self):
        daily = self.put('论文解读/联合训练.md','专用对照法。显存不够。',daily=True,who=library.DAILY_LABEL)
        manual = self.put('项目/状态.md','尚未决定。见 [[联合训练]]。')
        # Same folder name alone never changes the origin.
        other = self.put('论文解读/成员笔记.md','成员自己的文献表。')
        meaning = test_find.Vectors()
        index = search.Index(self.root,meaning)
        self.assertFalse(index.turn())
        self.assertTrue(any('专用对照法' in s for s in meaning.sent))
        shelf = self.shelf()
        self.assertIn(('doc',other),shelf.at)
        self.assertNotIn(('doc',daily),shelf.at)
        self.assertNotIn(('doc',daily),shelf.graph().get(('doc',manual),[]))
        with search.Child(self.root,[test_find.ALL]) as child:
            hits = [child.open('项目现状'),child.use('ls',{}),child.use('read',dict(ref='资料 1')),
                    child.use('find',dict(queries=['论文','资料 1','专用对照法']),meaning.of(['OOM'])),
                    child.use('find',dict(queries=['OOM']),meaning.of(['OOM'])),
                    child.use('grep',dict(words='专用对照')),child.use('table',dict(path='论文解读'))]
            for hit in hits:
                self.assertNotIn('没查成',hit['text'])
                self.assertNotIn('专用对照法',hit['text'])
                self.assertNotIn(['doc',daily],hit['refs'])
            self.assertIn('尚未决定',hits[0]['text'])
        with search.Child(self.root,[test_find.ALL],readings=True) as child:
            first = child.open('这个方法的论文呢？')
            self.assertIn('专用对照法',first['text'])
            self.assertIn(library.DAILY_LABEL,first['text'])
            self.assertIn(['doc',daily],first['evidence'])
            result = child.use('find',dict(queries=['OOM']),meaning.of(['OOM']))
            self.assertIn(['doc',daily],result['refs'])
