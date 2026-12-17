#!/usr/bin/env python3
"""逐源实测 feed 的保留跨度（span = 最新条目时间 − 最早条目时间），给归档分档提供依据：
span 明显小于全量间隔（8h）的源必须进小时档，否则会被源站冲掉。

只读公开 RSS，不动 feeds/ 归档。输出 sources/reports/feed-span-<日期>.csv。
用法：
  python3 scripts/feed_span_audit.py                 # 台账全部 active 源
  python3 scripts/feed_span_audit.py --only a,b,c
  python3 scripts/feed_span_audit.py --out /tmp/x.csv
"""
import argparse
import csv
import gzip
import sys
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
import xml.etree.ElementTree as ET

UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")
HEADERS = {
    "User-Agent": UA,
    "Accept": "application/rss+xml,application/atom+xml,application/xml;q=0.9,text/xml;q=0.8,*/*;q=0.7",
    "Accept-Language": "en-US,en;q=0.9,zh-CN;q=0.8",
    "Accept-Encoding": "gzip",
    "Connection": "close",
}


def parse_date(text):
    if not text:
        return None
    text = text.strip()
    try:
        d = parsedate_to_datetime(text)
    except Exception:
        try:
            d = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except Exception:
            return None
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def fetch(url, timeout=25, retries=1):
    last = None
    for attempt in range(retries + 1):
        try:
            req = urllib.request.Request(url, headers=HEADERS)
            resp = urllib.request.urlopen(req, timeout=timeout)
            raw = resp.read()
            if resp.headers.get("Content-Encoding") == "gzip":
                raw = gzip.decompress(raw)
            return raw
        except Exception as exc:  # noqa: BLE001
            last = exc
            if attempt < retries:
                time.sleep(2)
    raise last


def probe(row):
    sid = row["id"]
    url = (row.get("live_feed") or row.get("feed") or "").strip()
    rec = {"id": sid, "name": row.get("name_en", ""), "url": url}
    if not url or "127.0.0.1" in url or "localhost" in url:
        rec.update(status="skip_local", items="", span_h="", items_24h="", rate_h="",
                   latest_age_h="", tier="light")
        return rec
    try:
        raw = fetch(url)
        root = ET.fromstring(raw)
    except Exception as exc:  # noqa: BLE001
        rec.update(status="fail:%s" % str(exc)[:70], items="", span_h="", items_24h="",
                   rate_h="", latest_age_h="", tier="")
        return rec

    dates = []
    items = 0
    for node in root.iter():
        if node.tag.split("}")[-1] not in ("item", "entry"):
            continue
        items += 1
        for child in node:
            if child.tag.split("}")[-1] in ("pubDate", "published", "updated", "date"):
                d = parse_date(child.text)
                if d:
                    dates.append(d)
                break

    now = datetime.now(timezone.utc)
    if not dates:
        rec.update(status="ok_nodate", items=items, span_h="", items_24h="", rate_h="",
                   latest_age_h="", tier="light")
        return rec

    newest, oldest = max(dates), min(dates)
    span = (newest - oldest).total_seconds() / 3600.0
    items_24h = sum(1 for d in dates if now - d <= timedelta(hours=24))
    rate = round(items / span, 2) if span > 0.05 else ""
    age = round((now - newest).total_seconds() / 3600.0, 1)
    rec.update(status="ok", items=items, span_h=round(span, 2), items_24h=items_24h,
               rate_h=rate, latest_age_h=age, tier="light" if span < 10 else "full")
    return rec


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", default="", help="逗号分隔的源 id")
    ap.add_argument("--out", default="")
    ap.add_argument("--workers", type=int, default=12)
    args = ap.parse_args()

    with open("sources/registry.tsv", encoding="utf-8") as fh:
        rows = [r for r in csv.DictReader(fh, delimiter="\t") if r.get("status") == "active"]
    if args.only:
        wanted = {x.strip() for x in args.only.split(",") if x.strip()}
        rows = [r for r in rows if r["id"] in wanted]

    today = datetime.now(timezone.utc).astimezone().strftime("%Y-%m-%d")
    out = args.out or "sources/reports/feed-span-%s.csv" % today

    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        results = list(pool.map(probe, rows))

    fields = ["id", "name", "url", "status", "items", "span_h", "items_24h", "rate_h",
              "latest_age_h", "tier"]
    with open(out, "w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=fields)
        writer.writeheader()
        for rec in results:
            writer.writerow({k: rec.get(k, "") for k in fields})

    ok = [r for r in results if r["status"] == "ok"]
    fail = [r for r in results if str(r["status"]).startswith("fail")]
    light = sorted([r for r in ok if r["tier"] == "light"], key=lambda r: r["span_h"])
    print("源 %d｜可读 %d｜失败 %d｜写入 %s" % (len(results), len(ok), len(fail), out), flush=True)
    print("span<10h 需小时档 %d 个：%s" % (len(light), ",".join(r["id"] for r in light)), flush=True)
    for r in light:
        print("  %-28s span=%sh 24h=%s rate=%s/h" % (r["id"], r["span_h"], r["items_24h"], r["rate_h"]),
              flush=True)
    if fail:
        print("读取失败（多为出口 IP 被拒或超时）：", flush=True)
        for r in fail:
            print("  %-28s %s" % (r["id"], r["status"][:70]), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
