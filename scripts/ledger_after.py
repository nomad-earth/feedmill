#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# 投递成功后记账：把这次真正进入书的文章身份并入账本，并记录发送时刻作为下次窗口起点。
# 只在确认“确实发出去了”之后调用；没发出去就不动，免得把没发的内容永久吃掉。
from __future__ import annotations

import datetime
import gzip
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from article_dedup import article_keys  # noqa: E402

DATA = os.environ.get('KE_DATA_DIR', 'data')
MANIFEST = os.path.join(DATA, 'last_build_urls.txt')
ITEMS = os.path.join(DATA, 'last_build_items.jsonl')
META = os.path.join(DATA, 'last_build_meta.json')
LEDGER = os.path.join(DATA, 'sent_urls.json.gz')
LAST = os.path.join(DATA, 'last_send.json')
KEEP_HOURS = float(os.environ.get('KE_LEDGER_KEEP_HOURS', '168'))
REQUIRE_MARKER = os.environ.get('KE_REQUIRE_RECORD_MARKER', '') == '1'


def load_items():
    """Return (raw_urls, dedup_keys, item_count)."""
    raw_urls = []
    records = []

    try:
        for line in open(MANIFEST, encoding='utf-8'):
            u = line.strip()
            if u.startswith('http') and u not in raw_urls:
                raw_urls.append(u)
    except Exception:
        pass

    try:
        for line in open(ITEMS, encoding='utf-8'):
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
            except Exception:
                continue
            records.append(rec)
            u = (rec.get('url') or '').strip()
            if u.startswith('http') and u not in raw_urls:
                raw_urls.append(u)
    except Exception:
        pass

    keys = []
    seen = set()

    def add(key):
        if key and key not in seen:
            seen.add(key)
            keys.append(key)

    for u in raw_urls:
        add(u)
        for key in article_keys(url=u):
            add(key)
    for rec in records:
        for key in article_keys(
                url=rec.get('url', ''),
                title=rec.get('title', ''),
                source=rec.get('source', ''),
                date_value=rec.get('date', '')):
            add(key)

    return raw_urls, keys, max(len(records), len(raw_urls))


def load_ledger():
    try:
        with gzip.open(LEDGER, 'rt', encoding='utf-8') as f:
            ledger = json.load(f)
        if isinstance(ledger, dict):
            return ledger
    except Exception:
        pass
    return {}


def save_ledger(ledger):
    tmp = LEDGER + '.tmp'
    blob = json.dumps(ledger, ensure_ascii=False, sort_keys=True).encode('utf-8')
    with open(tmp, 'wb') as raw:
        with gzip.GzipFile(fileobj=raw, mode='wb', mtime=0, compresslevel=9) as gz:
            gz.write(blob)
    os.replace(tmp, LEDGER)


def write_cursor(now):
    with open(LAST, 'w', encoding='utf-8') as f:
        json.dump({'epoch': now,
                   'iso': datetime.datetime.fromtimestamp(now).strftime('%Y-%m-%d %H:%M:%S')}, f)


def reset_manifests():
    for path in (MANIFEST, ITEMS):
        try:
            open(path, 'w', encoding='utf-8').close()
        except Exception:
            pass


urls, keys, item_count = load_items()

# 补丁锚点失效时不能把“没记到 URL”误判成“今天真的 0 篇”，否则窗口水位推进后会漏。
marker_ok = False
try:
    meta = json.load(open(META, encoding='utf-8'))
    marker_ok = isinstance(meta, dict) and int(meta.get('feeds', 0)) > 0
except Exception:
    marker_ok = False

if item_count == 0 and REQUIRE_MARKER and not marker_ok:
    print('账本：未发现入书记录锚点（%s 缺失或 feeds=0），不推进窗口起点' % META)
    sys.exit(3)

now = time.time()
if not keys:
    write_cursor(now)
    reset_manifests()
    print('账本：本次无可用文章身份（记录数=%d, marker=%s），仍推进窗口起点到 %s'
          % (item_count, marker_ok,
             datetime.datetime.fromtimestamp(now).strftime('%Y-%m-%d %H:%M')))
    sys.exit(0)

ledger = load_ledger()
new = sum(1 for key in keys if key not in ledger)
for key in keys:
    ledger[key] = now

cutoff = now - KEEP_HOURS * 3600
ledger = {u: t for u, t in ledger.items() if not isinstance(t, (int, float)) or t >= cutoff}
save_ledger(ledger)
write_cursor(now)
reset_manifests()
print('账本：本次入书 %d 条、身份键 %d 个（新增 %d），账本共 %d 键，窗口起点记为 %s'
      % (item_count, len(keys), new, len(ledger),
         datetime.datetime.fromtimestamp(now).strftime('%Y-%m-%d %H:%M')))
sys.exit(0)
