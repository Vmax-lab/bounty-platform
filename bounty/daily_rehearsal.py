"""Local operations for the explicitly marked pre-launch edition. No sender or web endpoint."""
import argparse
import os
from pathlib import Path
import sqlite3

from . import daily
from .daily_run import _bulletin
from .db import connect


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
            if not daily.public_url(origin) or daily.public_url(origin) != origin:
                raise ValueError('请核对网站域名。')
            issue = daily.issue(db,day)
            markdown = _bulletin(db,day,origin)['markdown']['text']
            counts = '，'.join(f'{s} {n}' for s,n in db.execute(
                "SELECT stage,count(*) FROM daily_items WHERE day=? GROUP BY stage ORDER BY stage",(day,)))
            return (f"演练预览，未发送。{issue['state']}，简读 {issue['completed']}/{issue['total']}，"
                    f"论文 {issue['paper_state']}，推送 {trial['push']}\n{counts}\n\n" + markdown)
        # Never remove a member's save, discussion or a link made by the task form.
        used = db.execute("""SELECT 1 FROM daily_items i WHERE i.day=? AND
            (i.topic_id IS NOT NULL OR EXISTS(SELECT 1 FROM daily_saves s WHERE s.item_id=i.id)
             OR EXISTS(SELECT 1 FROM tasks t WHERE instr(t.description,'/daily/item/'||i.id)>0))
             LIMIT 1""",(day,)).fetchone()
        if used:
            raise ValueError('该演练刊已有收藏、讨论或任务引用，已保留整期。')
        n = db.execute('DELETE FROM daily_items WHERE day=?',(day,)).rowcount
        db.execute("DELETE FROM daily_issues WHERE day=? AND rehearsal=1 AND push='off'",(day,))
        db.execute("""DELETE FROM daily_sources WHERE name LIKE 'feed/%'
                      AND CASE WHEN json_valid(value) THEN json_extract(value,'$.day') END=?""",(day,))
        return f'已撤下演练刊 {day}，共 {n} 条。'


def main():
    parser = argparse.ArgumentParser(description='只预览演练刊，或在关闭早报后撤下这份演练刊。')
    parser.add_argument('action',choices=('preview','discard'))
    parser.add_argument('--day',required=True)
    args = parser.parse_args()
    try:
        root = Path(os.environ['BOUNTY_DATA_DIR'])
        discard = args.action=='discard'
        if discard and (root/'daily.json').exists():
            raise ValueError('请先移走 daily.json 并重启以关闭后台采集，确认写作程序已停。')
        origin = 'https://'+os.environ.get('BOUNTY_DOMAIN','')
        print(inspect(root/'bounty.sqlite3',args.day,origin,discard=discard))
    except ValueError as exc:
        raise SystemExit(str(exc)) from None
    except (OSError,KeyError,sqlite3.Error):
        raise SystemExit('无法处理演练刊，请核对运行目录、应用版本和业务库。') from None


if __name__ == '__main__':
    main()
