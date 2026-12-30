"""往期没有头条时，只有已完成的空刊能下空刊结论。"""
import tempfile
import unittest

from flask import render_template

from app import create_app


class DailyArchiveState(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        root = tempfile.TemporaryDirectory()
        cls.addClassCleanup(root.cleanup)
        cls.app = create_app(dict(TESTING=True, DAILY_ENABLED=True, DATA_DIR=root.name, SECRET_KEY='test'))

    def archive(self, state, papers='ready', notice='', lead='', **counts):
        issue = dict(day='2026-12-27', state=state, paper_state=papers, notice=notice, lead=lead,
                     counts=dict(dict(paper=0, github=0, news=0), **counts))
        data = dict(q='', kind='', tag='', saved=False, page=1, pages=1, total=1, issues=[issue], entries=[])
        with self.app.test_request_context('/daily/archive'):
            return render_template('daily_archive.html', daily=data)

    def test_unfinished_without_new_announcement(self):
        for notice in ('部分简读还在审稿。', '1 篇还没定稿。', '部分原文未取得或简读未通过核对。'):
            with self.subTest(notice=notice):
                page = self.archive('partial', 'none', notice)
                self.assertIn('还没定稿', page)
                self.assertIn('没有新论文公告', page)
                self.assertNotIn('没有特别值得看的', page)

    def test_progress_is_reader_facing(self):
        for state, papers, status in [('waiting', 'waiting', '等论文公告'), ('writing', 'ready', '审稿'),
                                      ('partial', 'failed', '暂时读不到'), ('published', 'ready', '查看本期说明')]:
            with self.subTest(state=state):
                page = self.archive(state, papers, '内部核对记录')
                self.assertIn(status, page)
                self.assertNotIn('内部核对记录', page)
                self.assertNotIn('没有特别值得看的', page)

    def test_only_an_empty_finished_issue_uses_the_empty_headline(self):
        for papers in ('ready', 'none'):
            self.assertIn('没有特别值得看的', self.archive('published', papers))
        for kind in ('paper', 'github', 'news'):
            with self.subTest(kind=kind):
                page = self.archive('published', 'ready' if kind == 'paper' else 'none', **{kind: 1})
                self.assertIn('查看本期内容', page)
                self.assertNotIn('没有特别值得看的', page)
        self.assertNotIn('没有特别值得看的', self.archive('published', 'unknown'))
        self.assertIn('第一篇简读', self.archive('partial', lead='第一篇简读', paper=1))
