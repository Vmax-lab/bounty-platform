"""Run a supplied public reading sample in a temporary, local-only Mission. No live integrations."""
import argparse
import json
import os
import re
from pathlib import Path
import tempfile

from bounty import daily
from bounty.db import connect


def read(path):
    return json.loads(path.read_bytes())


def build(source, temporary):
    if os.environ.get('TEAM_ACCOUNTS_DATABASE') or os.environ.get('BOUNTY_DATA_DIR'):
        raise ValueError('请在未配置站点数据库的独立终端启动样例。')
    from app import create_app
    app = create_app(dict(DATA_DIR=str(temporary), TESTING=True, DAILY_ENABLED=True, DAILY_WRITER_TOKEN='',
                          PROPAGATE_EXCEPTIONS=False))
    if source:
        source = Path(source)
        book = read(source/'daily-real.json')
        fixtures = None
    else:
        docs = Path(__file__).resolve().parent.parent/'docs'/'daily-contract.md'
        book,*details = [json.loads(s) for s in re.findall(r'\x60\x60\x60json\n(.*?)\n\x60\x60\x60',
                                                          docs.read_text(encoding='utf8'), re.S)]
        fixtures = {item['entry']['id']:item['entry'] for item in details}
    day = book['issue']['day']
    if not daily.valid_day(day):
        raise ValueError('样例日期不正确。')
    path = app.config['DATABASE']
    with connect(path, write=True) as db:
        db.execute("""INSERT INTO daily_issues(day,state,paper_state,notice,published_at,curated,selected)
                    VALUES(?,?,?,?,?,1,1)""", (day,book['issue']['state'],book['issue']['paper_state'],
                                              book['issue']['notice'],day+'T09:30:00+08:00'))
        for i,card in enumerate(book['entries']):
            n = card['id']
            if type(n) is not int or n<=0:
                raise ValueError('样例条目编号不正确。')
            entry = fixtures[n] if fixtures is not None else read(source/'daily-items-real'/f'{n}.json')['entry']
            if entry['id']!=n or entry['day']!=day or not entry.get('brief'):
                raise ValueError('请使用有简读内容的样刊。')
            kind = entry['kind']
            links = daily.sources(entry)
            if not links:
                continue
            meta = daily._meta(entry, links)
            key = daily._key(kind,meta['url'])
            detail = entry.get('detail')
            db.execute("""INSERT INTO daily_items
                (id,day,kind,source_key,original_title,meta,abstract,title_zh,summary,tags,score,
                 grade,review_order,featured,brief_state,stage,brief_json,material,detail_state,detail)
                 VALUES(?,?,?,?,?,?,'',?,?,?,?,?,?,?,'ready','selected',?,'full',?,?)""",
                 (n, day, kind, key, entry['original_title'], daily.encode(meta), entry['title'],
                  entry['summary'], daily.encode(entry['tags']), entry['score'], entry['grade'], i+1,
                  entry['featured'], daily.encode(entry['brief']), 'ready' if detail else 'idle',
                  daily.encode(detail) if detail else None))
    app.config['DAILY_DEMO_DAY'] = day
    return app,day


def main():
    parser = argparse.ArgumentParser(description='只在本机临时站点载入一份质选样刊。')
    parser.add_argument('directory',type=Path,nargs='?')
    parser.add_argument('--port',type=int,default=5177)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix='mission-daily-demo-') as tmp:
        try:
            app,day = build(args.directory, tmp)
        except (KeyError, ValueError, TypeError, OSError, IndexError):
            raise SystemExit('请关闭真实账号和业务目录环境变量，确认使用完整的 r6 页面样刊目录。') from None
        print(f'临时站点。先到 /auth/register 创建虚构成员，再打开 /daily/{day}?format=json 。')
        print('不抓取、不写稿、不通知。手动请求只会在临时库排队。关闭进程后临时站点消失。')
        app.run(host='127.0.0.1',port=args.port,debug=False,use_reloader=False)


if __name__=='__main__':
    main()
