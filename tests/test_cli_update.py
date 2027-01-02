import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import mission_cli
import mission_update as updates


class Updates(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.state = Path(directory.name)
        for mock in (patch.object(updates, 'state_dir', return_value=self.state),
                     patch.object(updates, 'manager', return_value='uv')):
            mock.start()
            self.addCleanup(mock.stop)

    def test_versions_match(self):
        project = (Path(mission_cli.__file__).parent.parent / 'pyproject.toml').read_text()
        self.assertIn(f'version = "{mission_cli.VERSION}"', project)

    @patch('mission_update.subprocess.Popen')
    def test_opt_in_daily_and_disable(self, start):
        updates.schedule()
        start.assert_not_called()
        with patch.dict(os.environ, MISSION_TOKEN='test', MISSION_SERVER='https://example.test'):
            updates.configure('on', '0.1.0')
            updates.schedule()
            updates.schedule()
        start.assert_called_once()
        self.assertNotIn('MISSION_TOKEN', start.call_args.kwargs['env'])
        os.utime(self.state / 'checked', (1, 1))
        updates.configure('off', '0.1.0')
        updates.schedule()
        start.assert_called_once()

    @patch('mission_update.subprocess.Popen', side_effect=OSError)
    def test_background_error_does_not_retry_action(self, _):
        updates.configure('on', '0.1.0')
        with patch('sys.argv', ['mission', '--json', 'task', 'claim', '1']), \
                patch('mission_cli.perform', return_value={'ok': True, 'data': {}}) as call, \
                patch('mission_cli.display'):
            self.assertEqual(mission_cli.main(), 0)
            call.assert_called_once()

    @patch('mission_update.subprocess.run')
    def test_uses_successful_main_revision_only(self, run):
        commit = 'a' * 40
        rows = json.dumps([{'id': 42, 'sha': commit, 'ref': 'main'}])
        for status in ('failure', 'in_progress'):
            with patch.object(updates, 'fetch', side_effect=[rows, json.dumps([{'state': status}])]):
                updates.update('0.1.0', 'pipx')
        run.assert_not_called()
        with patch.object(updates, 'fetch', side_effect=[rows, '[{"state":"success"}]', 'version = "0.2.0"']):
            updates.update('0.1.0', 'pipx')
        self.assertEqual(run.call_args.args[0][:4], ['pipx', 'runpip', 'mission-team-cli', 'install'])
        self.assertEqual(run.call_args.args[0][-1], f'git+{updates.SOURCE}@{commit}')

    @patch('mission_update.subprocess.run')
    @patch('mission_update.changed', return_value=False)
    def test_no_downgrade_or_unmanaged_install(self, changed, run):
        with patch.object(updates, 'latest', return_value=('0.2.0', 'a' * 40)):
            updates.update('0.2.0', 'uv')
            updates.update('0.3.0', 'pipx')
        with patch.object(updates, 'manager', return_value=None), self.assertRaises(ValueError):
            updates.configure('on', '0.2.0')
        run.assert_not_called()

    @patch('mission_update.subprocess.run')
    def test_same_version_changed_client(self, run):
        with patch.object(updates, 'latest', return_value=('0.2.0', 'b' * 40)), \
                patch.object(updates, 'changed', return_value=True):
            updates.update('0.2.0', 'pipx')
        self.assertIn('--force-reinstall', run.call_args.args[0])
