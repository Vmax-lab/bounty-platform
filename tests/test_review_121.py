"""同秒删除、清理重试和可接的过期分工。"""
import sqlite3
from unittest.mock import patch

from bounty import archive, cleanup, discover, home, projects, tags, teams
from bounty.db import connect, initialize
from bounty.service import InvalidAction, act
from tests.test_api_cli import Fixture


class Review121(Fixture):
    def split(self, **options):
        data = dict(self.data, kind='team', project='分享', members=[2], deadline='2099-01-01T12:00:00Z')
        root = self.call('/tasks', data={**data, **options}, status=201)['id']
        a, b = teams.split_many(self.path, root, 1, ['单独记录', '整组记录'],
                                dict(tag='讲解', kind='light-normal', place='desk'))
        return root, a, b

    def test_same_second_does_not_restore_an_independent_delete(self):
        root, first, second = self.split()
        with patch('bounty.archive.now', return_value='2026-12-20T12:00:00+00:00'):
            archive.soft_delete(self.path, first, 1)
            archive.soft_delete(self.path, root, 1)
        initialize(self.path)
        with connect(self.path) as db:
            count = archive.trash_listing(db, 1)[0]['pieces_trashed']
        archive.restore(self.path, root, 1)
        with connect(self.path) as db:
            gone = [r[0] for r in db.execute('SELECT id FROM tasks WHERE deleted_at IS NOT NULL')]
        self.assertEqual((count, gone), (1, [first]))
        archive.restore(self.path, first, 1)
        self.assertEqual(len(self.call(f'/tasks/{root}')['pieces']), 2)

    def test_legacy_deletion_without_events_can_be_restored(self):
        root, first, second = self.split()
        with connect(self.path, write=True) as db:
            db.execute("UPDATE tasks SET deleted_at='2026-12-20T00:00:00+00:00',deleted_by=1")
        archive.restore(self.path, root, 1)
        self.assertEqual(len(self.call(f'/tasks/{root}')['pieces']), 2)

    def test_cleanup_retries_only_after_delay_and_stops_on_success(self):
        with patch('app.games.today', return_value='2099-01-01'), patch('app.cleanup.run',
                side_effect=[sqlite3.OperationalError('busy'), {}]) as run, patch.object(self.app.logger, 'exception'):
            with patch('time.monotonic', return_value=1000):
                self.browser.get('/healthz')
                self.browser.get('/healthz')
                self.assertEqual(run.call_count, 1)
                self.assertNotEqual(self.app.config.get('SWEPT_ON'), '2099-01-01')
            with patch('time.monotonic', return_value=1400):
                self.browser.get('/healthz')
                self.browser.get('/healthz')
            self.assertEqual(run.call_count, 2)
            self.assertEqual(self.app.config['SWEPT_ON'], '2099-01-01')

    def test_cleanup_budget_resets_next_day(self):
        with patch('app.cleanup.run', side_effect=sqlite3.OperationalError('busy')) as run, patch.object(
                self.app.logger, 'exception'), patch('app.games.today', return_value='2099-01-01') as day:
            for n in range(10):
                with patch('time.monotonic', return_value=1000 * n):
                    self.browser.get('/healthz')
            self.assertEqual(run.call_count, 3)
            day.return_value = '2099-01-02'
            self.browser.get('/healthz')
            self.assertEqual(run.call_count, 4)

    def test_cleanup_marker_waits_for_attachment_tidy(self):
        with patch('bounty.cleanup.today', return_value='2099-01-01'), patch(
                'bounty.cleanup.attach.tidy', side_effect=[OSError('busy'), None]) as tidy:
            with self.assertRaises(OSError):
                cleanup.run(self.path)
            self.assertIsNotNone(cleanup.run(self.path))
            self.assertEqual(tidy.call_count, 2)
            self.assertIsNone(cleanup.run(self.path))

    def test_late_open_share_stays_available_until_parent_ends(self):
        root, piece, other = self.split()
        with connect(self.path, write=True) as db:
            db.execute("UPDATE tasks SET deadline='2001-01-01T12:00:00+00:00' WHERE id=?", (piece,))
        with connect(self.path) as db:
            self.assertIn(piece, [t['id'] for t in discover.open_tasks(db, 3)])
            self.assertIn(piece, [t['id'] for t in home.needs(db, 3, 'desk')['tasks']])
            self.assertEqual(teams.share_counts(db, [root])[root][2], 2)
            self.assertEqual(next(t['open'] for t in tags.listing(db, 3) if t['name']=='讲解'), 2)
            board = projects.board(db, 3, '分享', mode='open')[0]
            self.assertEqual((board['late'], board['available']), (1, 2))
        for query in ('status=open', 'status=', 'medal=light-normal', 'place=desk', 'need=desk'):
            self.assertIn(f'data-task="{piece}"', self.browser.get('/?' + query).text)
        result = self.call(f'/tasks?parent_id={root}&status=open', uid=3)
        self.assertEqual(result['total'], 2)
        late = next(t for t in result['items'] if t['id']==piece)
        self.assertEqual(self.call(f'/tasks?parent_id={root}&archived=1')['total'], 0)
        self.assertTrue(late['overdue'])
        self.assertFalse(late['archived'])
        day = self.call('/tasks/calendar?date=2001-01-01&view=day&archived=0', uid=3)
        self.assertEqual((day['total'], day['days'][0]['overdue']), (1, 1))
        self.assertTrue(day['items'][0]['overdue'])
        self.assertFalse(day['items'][0]['archived'])
        with connect(self.path) as db:
            self.assertTrue(next(t for t in teams.shares(db, [root], 3)[root] if t['id'] == piece)['overdue'])
        act(self.path, piece, 3, 'join')
        self.assertEqual(self.call(f'/tasks/{piece}')['status'], 'active')

    def test_full_parent_restricts_open_shares_to_its_crew(self):
        root, piece, _ = self.split(team_size=2, members=[2], join_self=True)
        with connect(self.path) as db:
            self.assertNotIn(piece, [t['id'] for t in discover.open_tasks(db, 3)])
            self.assertIn(piece, [t['id'] for t in discover.open_tasks(db, 2)])
        with self.assertRaises(InvalidAction):
            act(self.path, piece, 3, 'join')
