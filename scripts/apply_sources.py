#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把 sources/registry.tsv 的台账落到 KindleEar 订阅库（data/kindleear.db）。

台账是唯一权威：本脚本只做"照表执行"，不自己判断源好坏。

  active   → 确保 recipe + bookedrecipe 各一行（自定义 RSS，type=custom）
  paused   → 从 bookedrecipe 撤下，recipe 行保留（下次恢复不用重建）
  dropped  → 从 bookedrecipe 撤下，并删除 recipe 行（台账里仍有完整记录）

用法：
  python3 scripts/apply_sources.py --dry-run     # 只看会动什么
  python3 scripts/apply_sources.py               # 真写库
  python3 scripts/apply_sources.py --tsv <路径>  # 指定台账
"""
import argparse
import os
import sqlite3
import sys
from datetime import datetime

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_TSV = os.path.join(HERE, 'sources', 'registry.tsv')
DEFAULT_DB = os.environ.get('KINDLEEAR_DB', os.path.join(HERE, 'data', 'kindleear.db'))


def read_tsv(path):
    import csv
    with open(path, encoding='utf-8') as f:
        return list(csv.DictReader(f, delimiter='\t'))


def title_of(row):
    en = (row.get('name_en') or '').strip()
    cn = (row.get('name_cn') or '').strip()
    if en and cn:
        return '%s（%s）' % (en, cn)
    return en or cn


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--tsv', default=DEFAULT_TSV)
    ap.add_argument('--db', default=DEFAULT_DB)
    ap.add_argument('--dry-run', action='store_true')
    args = ap.parse_args()

    rows = read_tsv(args.tsv)
    conn = sqlite3.connect(args.db)
    cur = conn.cursor()
    now = datetime.now().strftime('%Y-%m-%d %H:%M:%S.%f')

    # 现有订阅：url → recipe.id（同址可能多条，取最早那条），title → recipe.id
    url2rid, title2rid = {}, {}
    for rid, url, title in cur.execute('select id, url, title from recipe where type_=?', ('custom',)):
        u = (url or '').strip()
        url2rid.setdefault(u, rid)
        title2rid.setdefault((title or '').strip(), rid)
    booked = {r[0] for r in cur.execute('select recipe_id from bookedrecipe')}

    stats = {'new': 0, 'exists': 0, 'drop': 0, 'pause': 0, 'skip': 0}
    for row in rows:
        url = (row.get('feed') or '').strip()
        status = (row.get('status') or 'active').strip()
        if not url:
            stats['skip'] += 1
            continue
        rid = url2rid.get(url)

        if status == 'active':
            if rid is not None:
                stats['exists'] += 1
                if ('custom:%d' % rid) not in booked:
                    if not args.dry_run:
                        cur.execute(
                            'insert into bookedrecipe (recipe_id, separated, user, title, description, '
                            'needs_subscription, account, encrypted_pwd, send_days, send_times, time, '
                            'translator, tts, summarizer, custom) values (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                            ('custom:%d' % rid, 0, 'admin', title_of(row),
                             (row.get('category') or ''), 0, '', '', '{}', '[]', now,
                             '{}', '{}', '{}', '{"separated": false}'))
                    stats['new'] += 1
                continue
            # 台账地址改成「本机 2 小时归档 feed」（http://127.0.0.1:8123/xxx.xml）时，
            # 按标题原地改地址，不新建一行——否则同一个源会变成两行、书里出现两遍。
            # 只对归档地址生效，其它改址仍按新源处理（避免误并两个真不同的源）。
            trid = title2rid.get(title_of(row)) if url.startswith('http://127.0.0.1:8123/') else None
            if trid is not None:
                print('  改判归档地址: %s -> %s' % (title_of(row), url))
                if not args.dry_run:
                    cur.execute('update recipe set url=? where id=?', (url, trid))
                stats['exists'] += 1
                continue
            if args.dry_run:
                stats['new'] += 1
                continue
            cur.execute(
                'insert into recipe (title, url, description, isfulltext, type_, needs_subscription, src, '
                'time, user, language, translator, tts, summarizer, custom) '
                'values (?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                (title_of(row), url, (row.get('category') or '') + ' · ' + (row.get('variant') or ''),
                 0, 'custom', 0, '', now, 'admin', '', '{}', '{}', '{}', '{"separated": false}'))
            rid = cur.lastrowid
            cur.execute(
                'insert into bookedrecipe (recipe_id, separated, user, title, description, needs_subscription, '
                'account, encrypted_pwd, send_days, send_times, time, translator, tts, summarizer, custom) '
                'values (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                ('custom:%d' % rid, 0, 'admin', title_of(row), (row.get('category') or ''), 0, '', '',
                 '{}', '[]', now, '{}', '{}', '{}', '{"separated": false}'))
            stats['new'] += 1
        elif status in ('dropped', 'paused'):
            # 撤下必须按标题定位，不能按地址：同址的重名源会把仍在用的那条一起删掉
            rid = title2rid.get(title_of(row))
            if rid is None:
                stats['skip'] += 1
                continue
            if not args.dry_run:
                cur.execute('delete from bookedrecipe where recipe_id=?', ('custom:%d' % rid,))
                if status == 'dropped':
                    cur.execute('delete from recipe where id=?', (rid,))
            stats['drop' if status == 'dropped' else 'pause'] += 1

    if args.dry_run:
        print('DRY-RUN 会新增/补订阅 %d，已存在 %d，撤下 %d，暂停 %d，无效 %d'
              % (stats['new'], stats['exists'], stats['drop'], stats['pause'], stats['skip']))
        print('库内现有订阅 %d' % cur.execute('select count(*) from bookedrecipe').fetchone()[0])
        conn.close()
        return

    conn.commit()
    total = cur.execute('select count(*) from bookedrecipe').fetchone()[0]
    feeds = cur.execute('select count(*) from recipe where type_=?', ('custom',)).fetchone()[0]
    print('完成：新增/补订阅 %d，已存在 %d，撤下 %d，暂停 %d，无效 %d'
          % (stats['new'], stats['exists'], stats['drop'], stats['pause'], stats['skip']))
    print('库内订阅总数 %d，自定义 feed 总数 %d' % (total, feeds))
    conn.close()


if __name__ == '__main__':
    sys.exit(main())
