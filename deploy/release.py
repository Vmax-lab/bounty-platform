"""Fixed Mission-only SSH receiver. Install on the host, never execute uploaded scripts."""
import fcntl
import json
import os
from pathlib import Path
import re
import shutil
import signal
import sqlite3
import subprocess
import sys
import tarfile
import time
import traceback

ROOT = Path('/opt/bounty-platform')
DB = ROOT / 'data/bounty.sqlite3'
NAME = 'bounty-platform'
CONFIG = ('compose.yml', '.env')
MAX_BYTES = 256 * 1024 * 1024


def require(ok, message):
    if not ok:
        raise RuntimeError(message)


def command(*args, timeout=60):
    return subprocess.check_output(args, text=True, stderr=subprocess.PIPE, timeout=timeout).strip()


def docker(*args):
    return command('docker', *args)


def resources():
    info = {}
    for line in Path('/proc/meminfo').read_text().splitlines():
        key, value, *_ = line.split()
        info[key.rstrip(':')] = int(value)
    return info['MemAvailable'], info['SwapTotal'] - info['SwapFree']


def guard():
    samples = []
    for i in range(3):
        if i:
            time.sleep(1)
        samples.append(resources())
        require(samples[-1][0] >= 200 * 1024, 'low memory')
    a, b, c = (s[1] for s in samples)
    require(not a < b < c, 'swap increasing')
    print('resources KiB', samples, flush=True)


def verify_db(path, migrated=False):
    db = sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True)
    try:
        require(db.execute('PRAGMA integrity_check').fetchall() == [('ok',)], 'database integrity')
        require(not db.execute('PRAGMA foreign_key_check').fetchone(), 'foreign key violation')
        if migrated:
            db.execute('SELECT stage FROM honors LIMIT 0')
            for table in ('deliveries', 'delivery_people'):
                db.execute(f'SELECT 1 FROM {table} LIMIT 0')
        return {name: db.execute(f'SELECT count(*) FROM {name}').fetchone()[0]
                for name in ('tasks', 'honors')}
    finally:
        db.close()


def backup(dest):
    src = sqlite3.connect(DB.as_uri() + '?mode=ro', uri=True)
    out = sqlite3.connect(dest)
    try:
        src.backup(out)
    finally:
        out.close()
        src.close()
    before = verify_db(dest)
    require(before == verify_db(DB), 'inconsistent backup')
    print('backup', dest, before, flush=True)
    return before


def replace(path, data):
    stat = path.stat()
    tmp = path.with_suffix(path.suffix + '.release-tmp')
    tmp.write_bytes(data)
    os.chown(tmp, stat.st_uid, stat.st_gid)
    tmp.chmod(stat.st_mode & 0o777)
    tmp.replace(path)


def restore(dest):
    verify_db(dest)
    for suffix in ('-wal', '-shm', '-journal'):
        Path(str(DB) + suffix).unlink(missing_ok=True)
    tmp = dest.with_name('restore.tmp')
    shutil.copyfile(dest, tmp)
    info = DB.stat()
    os.chown(tmp, info.st_uid, info.st_gid)
    tmp.chmod(info.st_mode & 0o777)
    tmp.replace(DB)
    require(verify_db(DB) == verify_db(dest), 'database restore failed')


def check_archive(image, tag):
    with tarfile.open(image, 'r|gz') as stream:
        seen = set()
        for item in stream:
            if item.isdir():
                continue
            require(item.isfile() and item.name not in seen, 'invalid image archive')
            seen.add(item.name)
            if item.name in ('manifest.json', 'index.json'):
                require(item.size < 1024 * 1024, 'oversized manifest')
                data = json.load(stream.extractfile(item))
                if item.name == 'manifest.json':
                    require(len(data) == 1 and data[0]['RepoTags'] == [tag], 'wrong image')
                else:
                    manifest, = data['manifests']
                    annotations = manifest['annotations']
                    require(annotations['io.containerd.image.name'] == 'docker.io/library/' + tag
                            and annotations['org.opencontainers.image.ref.name'] == tag.split(':')[1],
                            'unexpected OCI image')
            else:
                require(item.name == 'oci-layout' or re.fullmatch('blobs/sha256/[a-f0-9]{64}', item.name),
                        'unexpected archive member')
        require({'index.json', 'manifest.json'} <= seen, 'missing image manifest')


# Only codes and booleans leave the container. No redirect URLs, cookies or business rows.
PROBE = """
import http.client, os, urllib.parse
def get(path):
    conn = http.client.HTTPConnection('127.0.0.1', 8080, timeout=4)
    conn.request('GET', path, headers={'Host':os.environ['BOUNTY_DOMAIN'], 'X-Forwarded-Proto':'https'})
    r = conn.getresponse()
    loc = urllib.parse.urlsplit(r.getheader('Location',''))
    conn.close()
    return r.status, loc
if get('/healthz')[0] != 200: raise SystemExit(1)
for path in ('/', '/tasks/1', '/honors'):
    code, loc = get(path)
    if code != 302 or loc.path != '/auth/login': raise SystemExit(2)
code, loc = get('/auth/login')
q = urllib.parse.parse_qs(loc.query)
if not (code == 302 and loc.scheme == 'https' and q.get('code_challenge_method') == ['S256']
        and q.get('state') and q.get('code_challenge')): raise SystemExit(3)
"""


def check_web():
    for attempt in range(15):
        try:
            docker('exec', NAME, 'python', '-c', PROBE)
            print('healthz 200, protected routes 302, OIDC PKCE OK', flush=True)
            return
        except subprocess.CalledProcessError:
            if attempt == 14:
                raise
            time.sleep(1)


def web_up(*options):
    docker('compose', '-f', 'compose.yml', *options, 'up', '-d', '--no-build',
           '--pull', 'never', '--force-recreate', '--no-deps', 'web')


def inspect():
    return json.loads(docker('inspect', NAME))[0]


def check_public(domain):
    import urllib.request
    with urllib.request.urlopen('https://' + domain + '/healthz', timeout=10) as response:
        require(response.status == 200, 'public health failed')


def web_config(tag):
    base = json.loads(docker('compose', '-f', 'compose.yml', 'config', '--format', 'json'))
    web = base['services']['web']
    require(web['image'] == tag, 'compose drift')
    key, = web['networks']
    network = base['networks'][key]['name']
    require(network and not network.startswith('mission-check-'), 'unexpected proxy network')
    return network, web['environment']['BOUNTY_DOMAIN']


def only_network(container, network):
    # A manually reconnected container may still name a deleted network at startup.
    attached = container['NetworkSettings']['Networks']
    mode = container['HostConfig']['NetworkMode']
    return list(attached) == [network] and bool(mode) and mode in (network, attached[network].get('NetworkID'))


def check_live(container, image_id, network, domain):
    require(container['Image'] == image_id and only_network(container, network),
            'unexpected live container')
    check_web()  # The new worker may still be starting after detached Compose returns.
    check_public(domain)
    guard()


def db_version(connection):
    # Compare on the same connection. Row counts cannot detect an edit or a WAL commit.
    info = DB.stat()
    return info.st_dev, info.st_ino, connection.execute('PRAGMA data_version').fetchone()[0]


def new_notification_attempts(dest):
    # The probe can start dispatchers before db_version's first sample. Both
    # record each attempt before sending, even if the reply never arrives.
    db = sqlite3.connect(DB.as_uri() + '?mode=ro', uri=True)
    try:
        db.execute('ATTACH DATABASE ? AS saved', (dest.resolve().as_uri() + '?mode=ro',))
        exists = "SELECT 1 FROM {}.sqlite_master WHERE type='table' AND name=?"
        for table, key in (('dingtalk_events', 'task_id,kind,event_id'), ('daily_issues', 'day')):
            if not db.execute(exists.format('main'), (table,)).fetchone():
                continue
            if db.execute(exists.format('saved'), (table,)).fetchone():
                query = f"""SELECT 1 FROM main.{table} AS current
                            LEFT JOIN saved.{table} AS prior USING ({key})
                            WHERE current.attempts > coalesce(prior.attempts, 0) LIMIT 1"""
            else:
                query = f'SELECT 1 FROM main.{table} WHERE attempts > 0 LIMIT 1'
            if db.execute(query).fetchone():
                return True
        return False
    finally:
        db.close()


def switch(run, old, tag, image_id):
    current = inspect()
    network, domain = web_config(old)
    require(list(current['NetworkSettings']['Networks']) == [network], 'unexpected current network')
    for name in CONFIG:
        shutil.copy2(name, run / name)
    dest = run / DB.name
    quarantine = 'mission-check-' + run.name
    override = run / 'quarantine.yml'
    override.write_text('services:\n  web:\n    networks: !override\n      check: {}\n'
                        'networks:\n  check:\n    external: true\n    name: ' + quarantine + '\n')
    docker('network', 'create', quarantine)
    candidate = None
    may_be_live = False
    monitor = None
    checkpoint = None
    try:
        docker('stop', '-t', '30', NAME)
        before = backup(dest)
        for name in CONFIG:
            path = Path(name)
            replace(path, path.read_bytes().replace(old.split(':')[1].encode(), tag.split(':')[1].encode()))
        require(docker('compose', '-f', 'compose.yml', 'config', '--images') == tag, 'wrong compose image')
        may_be_live = True
        try:
            web_up('-f', str(override))
        except subprocess.CalledProcessError:
            failed = inspect()
            if failed['Id'] == current['Id'] and not failed['State']['Running']:
                may_be_live = False  # Still the stopped old instance. Only config changed.
            elif only_network(failed, quarantine):
                candidate = failed
                may_be_live = False
            raise
        candidate = inspect()
        require(only_network(candidate, quarantine), 'unexpected candidate network')
        may_be_live = False
        require(candidate['Image'] == image_id, 'unexpected candidate image')
        check_web()
        monitor = sqlite3.connect(DB.as_uri() + '?mode=ro', uri=True)
        checkpoint = db_version(monitor)
        after = verify_db(DB, migrated=True)
        print('migrated', after, flush=True)
        require(before == after, 'task or medal count changed')
        guard()
        # Force-recreate from plain Compose so restarts use the proxy network.
        # Only an explicit failure leaving the original isolated container can be rolled back.
        may_be_live = True
        try:
            web_up()
        except subprocess.CalledProcessError:
            failed = inspect()
            may_be_live = not (failed['Id'] == candidate['Id'] and only_network(failed, quarantine))
            raise
        check_live(inspect(), image_id, network, domain)
        print('public health OK', tag, flush=True)
    except BaseException:
        if may_be_live:
            print('Traffic may be live. No automatic database restore.', flush=True)
            raise
        if candidate is not None:
            # Stop by ID. A name can already refer to a replacement.
            docker('stop', '-t', '30', candidate['Id'])
            stopped = inspect()
            require(stopped['Id'] == candidate['Id'] and not stopped['State']['Running']
                    and set(stopped['NetworkSettings']['Networks']) <= {quarantine},
                    'isolation uncertain after stop. Database preserved.')
            if monitor is not None:
                if db_version(monitor) != checkpoint:
                    print('Database changed after migration. No automatic restore.', flush=True)
                    raise
                monitor.close()
                monitor = None
            if new_notification_attempts(dest):
                print('New notification attempt. Keep current database and backup for manual review.', flush=True)
                raise
            print('Pre-open failure. Rolling back.', flush=True)
            restore(dest)
        for name in CONFIG:
            replace(Path(name), (run / name).read_bytes())
        web_up()
        check_web()
        check_public(domain)
        print('rollback OK', old, flush=True)
        raise
    finally:
        if monitor is not None:
            monitor.close()
        try:
            subprocess.run(['docker', 'network', 'rm', quarantine], capture_output=True, timeout=20, check=True)
        except (OSError, subprocess.SubprocessError):
            # Preserve the original switch result even if the daemon is unreachable.
            print('Check network cleanup failed', quarantine, flush=True)


def receive(stream, path, size):
    with path.open('xb') as out:
        while size:
            chunk = stream.read(min(size, 1024 * 1024))
            require(chunk, 'truncated image')
            out.write(chunk)
            size -= len(chunk)
        require(not stream.read(1), 'trailing input')


class FetchFailed(Exception):
    """Only transport errors before docker load may use the streamed fallback."""


def fetch_image(stream, path, revision, size):
    from urllib.parse import urlsplit
    from urllib.request import HTTPRedirectHandler, build_opener
    from zipfile import ZipFile

    class NoRedirect(HTTPRedirectHandler):
        def redirect_request(self, *args):
            return None

    url = stream.read(8193).strip().decode('ascii')
    parsed = urlsplit(url)
    if not (len(url) <= 8192 and parsed.scheme == 'https'
            and re.fullmatch(r'productionresults[a-z0-9]+\.blob\.core\.windows\.net', parsed.netloc)):
        raise FetchFailed()
    archive = path.with_suffix('.zip')
    try:
        with build_opener(NoRedirect()).open(url, timeout=35) as response:
            length = int(response.headers['Content-Length'])
            require(0 < length <= MAX_BYTES, 'invalid archive size')
            receive(response, archive, length)
        with ZipFile(archive) as bundle:
            require(bundle.getinfo('revision').file_size <= 64, 'invalid revision size')
            require(bundle.read('revision').strip() == revision.encode(), 'wrong revision')
            require(bundle.getinfo('image.tar.gz').file_size == size, 'wrong image size')
            with bundle.open('image.tar.gz') as image:
                receive(image, path, size)
    except (OSError, TimeoutError):
        raise FetchFailed() from None
    finally:
        archive.unlink(missing_ok=True)


def expired(signum, frame):
    raise TimeoutError('receive timeout')


def main():
    os.umask(0o077)
    os.chdir(ROOT)
    match = re.fullmatch(r'([a-f0-9]{40}) ([1-9][0-9]{0,8})( fetch)?', os.getenv('SSH_ORIGINAL_COMMAND', ''))
    require(match and int(match[2]) <= MAX_BYTES, 'expected commit and image length')
    tag = NAME + ':' + match[1]
    with open('.mission-release.lock', 'a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        run = ROOT / 'releases' / (time.strftime('%Y%m%dT%H%M%SZ-', time.gmtime()) + str(time.time_ns()) + '-' + match[1][:12])
        run.mkdir()
        image = run / 'image.tar.gz'
        with (run / 'deployment.log').open('x') as log:
            from contextlib import redirect_stdout
            with redirect_stdout(log):
                try:
                    guard()
                    signal.signal(signal.SIGALRM, expired)
                    if match[3]:
                        print('receiving CI artifact', flush=True)
                        signal.alarm(420)
                        fetch_image(sys.stdin.buffer, image, match[1], int(match[2]))
                    else:
                        print('receiving image stream', flush=True)
                        signal.alarm(1800)
                        receive(sys.stdin.buffer, image, int(match[2]))
                    signal.alarm(0)
                    current = inspect()
                    old = current['Config']['Image']
                    require(re.fullmatch(NAME + ':[a-f0-9]{40}', old), 'unexpected running image')
                    print('previous', old, 'target', tag, flush=True)
                    if old == tag:
                        network, domain = web_config(tag)
                        image_id = docker('image', 'inspect', '--format', '{{.Id}}', tag)
                        check_live(current, image_id, network, domain)
                        verify_db(DB, migrated=True)
                        return
                    check_archive(image, tag)
                    guard()
                    docker('load', '-i', str(image))
                    image_id = docker('image', 'inspect', '--format', '{{.Id}}', tag)
                    guard()
                    signal.signal(signal.SIGHUP, signal.SIG_IGN)
                    switch(run, old, tag, image_id)
                except FetchFailed:
                    print('Fetch unavailable, no changes made.', flush=True)
                    sys.exit(75)
                except BaseException:
                    traceback.print_exc(file=log)
                    raise
                finally:
                    image.unlink(missing_ok=True)


if __name__ == '__main__':
    try:
        main()
    except Exception:
        sys.exit('Mission release failed. See private deployment log.')
    print('Mission release verified.')
