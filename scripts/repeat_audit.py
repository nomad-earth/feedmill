#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""同一篇文章被重复投递的审计工具（回归用，2027-01-01 建立）。

为什么有它
----------
2027-01-01 发现「阮一峰周刊第 425 期」在 12-26 和 01-01 两本书里都出现过，
第 423 期（首发 12-10）在 12-28 那本书里也出现过一次。根因是两条：
  1) 账本只保留 48 小时（私仓写死），两天后就"失忆"；
  2) Atom 的 updated 会被站点改写，旧期带着新时间回到窗口。
修完之后需要一件**可反复运行、可回溯**的东西来证明没再犯，所以有了这个脚本。

怎么用
------
  python3 scripts/repeat_audit.py                      # 扫 data/issues/*-items.jsonl
  python3 scripts/repeat_audit.py --since 2026-12-01    # 只看某天之后的书
  python3 scripts/repeat_audit.py --source 阮一峰       # 只看某个源（标题/来源模糊匹配）
  python3 scripts/repeat_audit.py --json out.json       # 机器可读结果

退出码：0=没有重复；1=出现跨期重复；2=同一本书内出现两次。
把它挂进哨兵后，一旦复发会自己红。
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import sys
from collections import defaultdict


def load(data_dir, since="", source=""):
    rows = []
    for path in sorted(glob.glob(os.path.join(data_dir, "issues", "*-items.jsonl"))):
        day = os.path.basename(path)[:10]
        if since and day < since:
            continue
        try:
            fh = open(path, encoding="utf-8")
        except OSError:
            continue
        with fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                except Exception:
                    continue
                url = (rec.get("url") or "").strip()
                if not url.startswith("http"):
                    continue
                title = rec.get("title") or ""
                src = rec.get("source") or ""
                if source and source not in title and source not in src:
                    continue
                rows.append({"day": day, "url": url, "title": title, "source": src,
                             "date": str(rec.get("date") or "")})
    return rows


def audit(rows):
    by_url = defaultdict(list)
    for r in rows:
        by_url[r["url"]].append(r)

    cross, inner = [], []
    for url, items in by_url.items():
        days = sorted({i["day"] for i in items})
        if len(days) > 1:
            cross.append({"url": url, "days": days, "items": items})
            continue
        for day in days:
            same = [i for i in items if i["day"] == day]
            if len(same) > 1:
                inner.append({"url": url, "day": day, "count": len(same), "items": same})
    cross.sort(key=lambda x: (x["days"][0], x["url"]))
    inner.sort(key=lambda x: (x["day"], x["url"]))
    return cross, inner


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--data-dir", default=os.environ.get("KE_DATA_DIR", "data"))
    ap.add_argument("--since", default="")
    ap.add_argument("--source", default="")
    ap.add_argument("--json", default="")
    args = ap.parse_args(argv)

    rows = load(args.data_dir, args.since, args.source)
    cross, inner = audit(rows)
    print("扫描 %d 条入书条目（%s）" % (len(rows), args.data_dir))
    print("跨期重复：%d 条链接；同期重复：%d 条链接" % (len(cross), len(inner)))

    for grp in cross:
        print("  [跨期 %d 次] %s" % (len(grp["days"]), grp["url"]))
        print("      书名日期：%s" % "、".join(grp["days"]))
        print("      标题：%s（source=%s）" % (grp["items"][0]["title"][:60], grp["items"][0]["source"]))
    for grp in inner:
        print("  [同期 %d 条] %s" % (grp["count"], grp["day"]))
        print("      %s（source=%s）" % (grp["url"], grp["items"][0]["source"]))

    if args.json:
        with open(args.json, "w", encoding="utf-8") as fh:
            json.dump({"scanned": len(rows), "cross_issue": cross, "same_issue": inner},
                      fh, ensure_ascii=False, indent=1)
        print("结果已写入 %s" % args.json)

    if cross:
        return 1
    if inner:
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
