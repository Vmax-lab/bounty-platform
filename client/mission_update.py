"""Opt-in updates for dedicated Mission tool environments, independent of the login server."""
import importlib.metadata
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time
import urllib.request

REPO = 'Vmax-lab/bounty-platform'
SOURCE = f'https://github.com/{REPO}.git'
API = f'https://api.github.com/repos/{REPO}'


def manager():
    """Leave source trees, custom installs and shared Python environments alone."""
    prefix = Path(sys.prefix)
    if prefix == Path(sys.base_prefix) or prefix.name != 'mission-team-cli':
        return None
    if not Path(__file__).resolve().is_relative_to(prefix.resolve()):
        return None
    package = importlib.metadata.distribution('mission-team-cli')
    origin = json.loads(package.read_text('direct_url.json') or '{}')
    if origin.get('url') not in (SOURCE, SOURCE.removesuffix('.git')):
        return None
    if (prefix / 'uv-receipt.toml').is_file():
        return 'uv'
    if (prefix / 'pipx_metadata.json').is_file():
        return 'pipx'
    return None


def fetch(url):
    request = urllib.request.Request(url, headers={'User-Agent': 'mission-cli-update'})
    with urllib.request.urlopen(request, timeout=5) as response:
        return response.read(256 * 1024).decode('utf-8')


def latest():
    rows = json.loads(fetch(API + '/deployments?environment=production&per_page=1'))
    if not rows or rows[0].get('ref') != 'main':
        return None
    revision = rows[0]['sha']
    if not re.fullmatch('[0-9a-f]{40}', revision):
        raise ValueError('Invalid revision')
    statuses = json.loads(fetch(API + '/deployments/' + str(int(rows[0]['id'])) + '/statuses?per_page=1'))
    if not statuses or statuses[0]['state'] != 'success':
        return None
    meta = fetch(f'https://raw.githubusercontent.com/{REPO}/{revision}/pyproject.toml')
    match = re.search(r'(?m)^version\s*=\s*"(\d+\.\d+\.\d+)"\s*$', meta)
    if not match:
        raise ValueError('Invalid CLI version')
    return match[1], revision


def environment():
    env = {k: v for k, v in os.environ.items() if not k.startswith(('MISSION_', 'GH_', 'GITHUB_'))}
    env['GIT_TERMINAL_PROMPT'] = '0'
    return env


def changed(revision):
    package = importlib.metadata.distribution('mission-team-cli')
    origin = json.loads(package.read_text('direct_url.json') or '{}')
    if origin.get('vcs_info', {}).get('commit_id') == revision:
        return False
    for name in ('mission_cli.py', 'mission_find.py', 'mission_job.py', 'mission_keeper.py', 'mission_librarian.py', 'mission_priority.py', 'mission_recap.py', 'mission_tidy.py', 'mission_update.py', 'mission_vault.py'):
        local = Path(__file__).with_name(name).read_text(encoding='utf-8')
        if fetch(f'https://raw.githubusercontent.com/{REPO}/{revision}/client/{name}').replace('\r\n', '\n') != local:
            return True
    return False


def update(current, tool):
    target = latest()
    if not target:
        return '尚未确认最新正式部署成功，保留当前版本。'
    version, revision = target
    if tuple(map(int, version.split('.'))) < tuple(map(int, current.split('.'))):
        return '线上版本更早，保留本机版本。'
    if version == current and not changed(revision):
        return '当前版本无需更新。'
    source = f'git+{SOURCE}@{revision}'
    # Install only into the running tool's own virtual environment. Never invoke a shell.
    if tool == 'uv':
        uv = shutil.which('uv')
        if not uv:
            raise FileNotFoundError('uv')
        args = [uv, 'pip', 'install', '--python', sys.executable]
    else:
        args = ['pipx', 'runpip', 'mission-team-cli', 'install']
    if version == current:
        args.append('--force-reinstall')
    subprocess.run([*args, '--no-deps', source], cwd=sys.prefix, env=environment(),
                   stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                   check=True, timeout=120)
    return f'已更新到 {version}（{revision[:7]}），下次运行生效。'


def state_dir():
    return Path.home() / '.config' / 'mission' / 'updates'


def configure(mode, current):
    enabled = state_dir() / 'enabled'
    if mode == 'off':
        enabled.unlink(missing_ok=True)
        return '已关闭自动更新。'
    tool = manager()
    if not tool:
        raise ValueError('仅支持通过 pipx 或 uv tool 从官方仓库安装的 Mission。')
    if mode == 'on':
        enabled.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        enabled.touch(mode=0o600)
        return '已开启自动更新。每天首次成功使用后检查，更新在下次运行生效。'
    return update(current, tool)


def schedule():
    """Never turn a completed command into a retry, even when the updater fails."""
    state = state_dir()
    if not (state / 'enabled').exists() or not manager():
        return
    stamp = state / 'checked'
    if stamp.exists() and time.time() - stamp.stat().st_mtime < 86400:
        return
    stamp.touch()
    subprocess.Popen([sys.executable, '-I', '-m', 'mission_update'], cwd=sys.prefix,
                     env=environment(), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL, start_new_session=True)


if __name__ == '__main__':
    from mission_cli import VERSION
    if (state_dir() / 'enabled').is_file():
        configure('now', VERSION)
