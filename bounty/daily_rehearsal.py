"""Local daily status, old issue closure and rehearsal tools. No sender or web endpoint."""
import argparse
from contextlib import closing
from datetime import datetime
import os
from pathlib import Path
import sqlite3

from . import daily
from .daily_run import _bulletin, close_old
from .db import connect


def status(path, day):
    """A read-only progress check even before templates exist. No text, credentials or member identifiers."""
    if not daily.valid_day(day) or not path.is_file():
        raise ValueError('请核对业务库和日期。')
    with closing(sqlite3.connect(path.resolve().as_uri()+'?mode=ro',uri=True,timeout=5)) as db:
        db.execute('BEGIN')
        state = db.execute("""SELECT rehearsal,state,paper_state,published_at,push,attempts,final_window
                              FROM daily_issues WHERE day=?""",(day,)).fetchone()
        if state is None:
            return f'{day} 还没有这期。'
        trial,issue,papers,published,push,attempts,window = state
        stages = db.execute("""SELECT kind,stage,count(*) FROM daily_items WHERE day=?
                               GROUP BY kind,stage ORDER BY kind,stage""",(day,))
        storage = db.execute("""SELECT library_state,count(*) FROM daily_items WHERE day=?
                                AND library_state<>'' GROUP BY library_state ORDER BY library_state""",(day,))
        feeds = db.execute("""SELECT json_extract(value,'$.state'),count(*) FROM daily_sources
                              WHERE name LIKE 'feed/%' AND json_extract(value,'$.day')=? GROUP BY 1 ORDER BY 1""",(day,))
        held = db.execute("""SELECT id,CASE WHEN detail_state IN ('queued','writing') THEN 'detail'
                             ELSE coalesce(json_extract(assessment,'$.held_stage'),stage) END
                             FROM daily_items WHERE day=? AND json_extract(assessment,'$.hold') IS NOT NULL
                             AND (brief_state IN ('queued','writing','failed','rejected') OR detail_state IN ('queued','writing'))
                             ORDER BY id""", (day,))
        def counts(rows):
            return '，'.join('/'.join(str(k) for k in row[:-1])+' '+str(row[-1]) for row in rows) or '无'
        return '\n'.join((f"{day} {'演练' if trial else '正式'} {issue}，论文 {papers}，终审窗口 {window}",
                          f"发布 {published or '未发布'}，推送 {push}，尝试 {attempts} 次",
                          '来源 '+counts(feeds),'条目 '+counts(stages),'入库 '+counts(storage),
                          *(f'等人核对 {phase} 条目 {n}' for n, phase in held)))


def inspect(path, day, origin, *, discard=False):
    if not daily.valid_day(day) or not path.is_file():
        raise ValueError('请核对业务库和演练日期。')
    with connect(path,write=discard) as db:
        if not discard:
            db.execute('BEGIN')
        trial = db.execute("""SELECT state,paper_state,push FROM daily_issues
                              WHERE day=? AND rehearsal=1 AND push='off'""",(day,)).fetchone()
        if not trial:
            raise ValueError('只能处理标为演练且推送关闭的期次。')
        if not discard:
            issue = daily.issue(db,day)
            markdown = _bulletin(db,day,origin)['markdown']['text']
            counts = '，'.join(f'{s} {n}' for s,n in db.execute(
                "SELECT stage,count(*) FROM daily_items WHERE day=? GROUP BY stage ORDER BY stage",(day,)))
            return (f"演练预览，未发送。{issue['state']}，简读 {issue['completed']}/{issue['total']}，"
                    f"论文 {issue['paper_state']}，推送 {trial['push']}\n{counts}\n\n" + markdown)
        # Never remove a member's save, discussion or a link made by the task form.
        used = db.execute("""SELECT 1 FROM daily_items i WHERE i.day=? AND
            (i.topic_id IS NOT NULL OR EXISTS(SELECT 1 FROM docs d WHERE d.daily_item_id=i.id)
             OR EXISTS(SELECT 1 FROM daily_saves s WHERE s.item_id=i.id)
             OR EXISTS(SELECT 1 FROM tasks t WHERE instr(t.description,'/daily/item/'||i.id)>0))
             LIMIT 1""",(day,)).fetchone()
        if used:
            raise ValueError('该演练刊已有收藏、入库、讨论或任务引用，已保留整期。')
        n = db.execute('DELETE FROM daily_items WHERE day=?',(day,)).rowcount
        db.execute("DELETE FROM daily_issues WHERE day=? AND rehearsal=1 AND push='off'",(day,))
        db.execute("""DELETE FROM daily_sources WHERE name LIKE 'feed/%'
                      AND CASE WHEN json_valid(value) THEN json_extract(value,'$.day') END=?""",(day,))
        return f'已撤下演练刊 {day}，共 {n} 条。'


def close(path, day, *, apply=False):
    if not path.is_file():
        raise ValueError('请核对业务库。')
    return close_old(path,datetime.now(daily.BEIJING),day,apply=apply) or '本期无需收尾或还有写作任务在途。'


def main():
    parser = argparse.ArgumentParser(description='查看计数、收尾往期或核对演练刊。')
    parser.add_argument('action',choices=('status','preview','discard','close'))
    parser.add_argument('--apply',action='store_true',help='收尾往期，省略时仅预览。')
    parser.add_argument('--day',required=True)
    args = parser.parse_args()
    try:
        root = Path(os.environ['BOUNTY_DATA_DIR'])
        if args.action=='close':
            print(close(root/'bounty.sqlite3',args.day,apply=args.apply))
            return
        if args.apply:
            parser.error('--apply 只用于 close。')
        if args.action=='status':
            print(status(root/'bounty.sqlite3',args.day))
            return
        discard = args.action=='discard'
        if discard and os.path.lexists(root/'daily.json'):
            raise ValueError('请先移走 daily.json 并重启以关闭后台采集，确认写作程序已停。')
        origin = 'https://'+os.environ.get('BOUNTY_DOMAIN','')
        print(inspect(root/'bounty.sqlite3',args.day,origin,discard=discard))
    except ValueError as exc:
        raise SystemExit(str(exc)) from None
    except (OSError,KeyError,sqlite3.Error):
        raise SystemExit('无法处理演练刊，请核对运行目录、应用版本和业务库。') from None


if __name__ == '__main__':
    main()
