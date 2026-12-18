"""Initialize, seed, clean up or back up the local SQLite database."""
import argparse
import os
import sqlite3
from pathlib import Path
from run import ROOT
from bounty.db import initialize


def show_leads(database, names):
    """定下或者看看主负责人。成员是登录过网站的人，正式环境里名字跟着统一账号走。"""
    from bounty import library
    from bounty.db import connect
    with connect(database) as db:
        members = db.execute('SELECT id,name FROM users ORDER BY name,id').fetchall()
    ids = []
    for name in names:
        found = [row for row in members if row['name'] == name] or [row for row in members if f"#{row['id']}" == name]
        if len(found) != 1:
            raise ValueError(f'有 {len(found)} 个人叫 {name}，改写编号：' + '、'.join(f"#{row['id']}" for row in found) if found
                             else f'没有叫 {name} 的成员。TA 要先登录一次网站。现在有：' + ('、'.join(f"{row['name']} (#{row['id']})" for row in members) or '还没有人'))
        ids.append(found[0]['id'])
    if ids:
        library.set_leads(database, None, ids)
    with connect(database) as db:
        print('主负责人：' + ('、'.join(row['name'] for row in library.leads(db)) or '还没有定'))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--data-dir', type=Path, default=Path(os.environ.get('BOUNTY_DATA_DIR', ROOT / 'instance')))
    commands = parser.add_subparsers(dest='command', required=True)
    commands.add_parser('init', help='Create empty database tables')
    commands.add_parser('demo', help='Seed an empty database only')
    commands.add_parser('cleanup', help='Clear out old records now (the app also does this once a day)')
    leads = commands.add_parser('leads', help='Show the leads, or replace the whole list: they can read the whole library')
    leads.add_argument('names', nargs='*', metavar='NAME', help='member names as shown on the site, or #ID when two people share a name')
    backup = commands.add_parser('backup', help='Consistent SQLite backup; refuses to overwrite')
    backup.add_argument('output', type=Path)
    args = parser.parse_args()
    data = args.data_dir.resolve()
    database = data / 'bounty.sqlite3'
    if args.command == 'leads' and not database.exists():   # 目录写错时别悄悄建一个空库
        parser.error('Database does not exist')
    if args.command == 'backup':
        if not database.exists():
            parser.error('Database does not exist')
        output = args.output.resolve()
        if output.exists():
            parser.error('Backup output already exists; choose a new filename')
        output.parent.mkdir(parents=True, exist_ok=True)
        source = sqlite3.connect(database.as_uri() + '?mode=ro', uri=True)
        destination = sqlite3.connect(output)
        try:
            source.backup(destination)
        finally:
            source.close()
            destination.close()
        print(f'Backup: {output}')
    else:
        data.mkdir(parents=True, exist_ok=True)
        initialize(database)
        if args.command == 'cleanup':
            from bounty.cleanup import run
            for what, count in run(database, force=True).items():
                print(f'{what}: {count}')
        if args.command == 'leads':
            try:
                show_leads(database, args.names)
            except ValueError as error:
                parser.error(str(error))
            return
        if args.command == 'demo':
            from bounty.demo import seed_demo
            try:
                count = seed_demo(database)
            except ValueError as error:
                parser.error(str(error))
            print(f'Created {count} demo tasks. Password: demo12345')
        print(f'Database: {database}')


if __name__ == '__main__':
    main()
