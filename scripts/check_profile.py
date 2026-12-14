"""Local browser regression. Run with Playwright and Chrome: python scripts/check_profile.py."""
import logging
import sys
import tempfile
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

from playwright.sync_api import sync_playwright
from werkzeug.serving import make_server

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app import create_app
from bounty import notes
from bounty.db import connect
from bounty.service import act, create_task


def check(browser, url, session, width, reduced):
    errors = []
    page = browser.new_page(viewport={'width': width, 'height': 844}, has_touch=width < 500,
                            reduced_motion='reduce' if reduced else 'no-preference')
    page.set_default_timeout(10000)
    page.context.add_cookies([dict(name='session', value=session, url=url)])
    page.on('pageerror', lambda error: errors.append(str(error)))
    page.on('console', lambda msg: errors.append(msg.text) if msg.type == 'error' else None)
    try:
        page.goto(url)
        if reduced:
            page.locator('.me-btn').click()
            page.locator('.me-head').click()
            page.wait_for_url('**/honors')
        else:
            page.locator('.level-card').click()
            page.wait_for_url('**/honors#case')
        # The old counter replaced the whole <details> on its first animation frame.
        page.wait_for_function("document.querySelector('[data-case-total]').textContent === '1'")
        page.evaluate("() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))")
        assert page.locator('.tile > summary .tile-stage').count() == 6
        assert 'NaN' not in page.locator('#case').text_content()
        tile = page.locator('[data-collection-key="standard-normal"] summary')
        if width < 500:
            tile.tap()
        else:
            tile.click()
        page.locator('dialog.inspect[open]').wait_for()
        assert page.locator('.ticket a').inner_text() == '整理图鉴'
        assert '图例清晰' in page.locator('[data-coin-back]').text_content()
        page.keyboard.press('Escape')
        page.locator('dialog.inspect').wait_for(state='hidden')
        page.locator('.tile.locked summary').first.press('Enter')
        page.locator('.inspect-lock').wait_for()
        assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
        page.goto(url + '/notes?new=2#n2')
        page.locator('#n2 .ent-more summary').click()
        page.locator('#n2 .ent-pop .dark').click(trial=True)
        page.locator('#n2 .ent-more summary').click()
        toggle = page.locator('#n1 .solve-it summary')
        toggle.click()
        toggle.click()
        assert not page.locator('#n1 .solve-it input[name=how]').is_visible()
        assert not errors, errors
    finally:
        page.context.close()


def main():
    logging.getLogger('werkzeug').setLevel(logging.ERROR)
    with tempfile.TemporaryDirectory(prefix='profile-') as tmp:
        path = str(Path(tmp) / 'test.sqlite3')
        app = create_app({'TESTING': True, 'DATABASE': path, 'SECRET_KEY': 'browser-test'})
        with connect(path, write=True) as db:
            db.executemany("INSERT INTO users(name,password) VALUES (?, '!')", [('发布者',), ('记录员',)])
        tid = create_task(path, 1, dict(title='整理图鉴', description='整理植物图片', requirements='交图鉴',
                                        tags='记录', importance='standard', urgency='normal',
                                        deadline=(datetime.now(timezone.utc) + timedelta(days=3)).isoformat()))
        act(path, tid, 2, 'claim')
        act(path, tid, 2, 'submit', '已整理')
        act(path, tid, 1, 'accept', '图例清晰')
        with connect(path, write=True) as db:
            db.execute('UPDATE honors SET seen_at=awarded_at')
        notes.write(path, 2, '还缺一张照片', kind='problem')
        notes.write(path, 2, '整理完成')
        client = app.test_client()
        with client.session_transaction() as session:
            session['user_id'] = 2
        with make_server('127.0.0.1', 0, app, threaded=True) as server, sync_playwright() as pw:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                browser = pw.chromium.launch(channel='chrome')
                for width in (1440, 390, 320):
                    for reduced in (False, True):
                        check(browser, f'http://127.0.0.1:{server.server_port}', client.get_cookie('session').value,
                              width, reduced)
                browser.close()
            finally:
                server.shutdown()
                thread.join()


if __name__ == '__main__':
    main()
