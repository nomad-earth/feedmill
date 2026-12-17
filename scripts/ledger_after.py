#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# 投递成功后记账：把这次真正进入书的链接并入账本，并记录发送时刻作为下次窗口起点。
# 只在确认"确实发出去了"之后调用；没发出去就不动，免得把没发的内容永久吃掉。
import datetime
import gzip
import json
import os
import sys
import time

DATA = os.environ.get('KE_DATA_DIR', 'data')
MANIFEST = os.path.join(DATA, 'last_build_urls.txt')
LEDGER = os.path.join(DATA, 'sent_urls.json.gz')
LAST = os.path.join(DATA, 'last_send.json')
KEEP_HOURS = 72

urls = []
try:
    for line in open(MANIFEST, encoding='utf-8'):
        u = line.strip()
        if u.startswith('http') and u not in urls:
            urls.append(u)
except Exception:
    pass

if not urls:
    now0 = time.time()
    with open(LAST, 'w', encoding='utf-8') as f:
        json.dump({'epoch': now0,
                   'iso': datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')}, f)
    open(MANIFEST, 'w', encoding='utf-8').close()
    print('账本：无可用入书链接，但仍推进窗口起点到 %s'
          % datetime.datetime.fromtimestamp(now0).strftime('%Y-%m-%d %H:%M'))
    sys.exit(0)

now = time.time()
ledger = {}
try:
    ledger = json.load(gzip.open(LEDGER, 'rt', encoding='utf-8'))
    if not isinstance(ledger, dict):
        ledger = {}
except Exception:
    ledger = {}

new = 0
for u in urls:
    if u not in ledger:
        new += 1
    ledger[u] = now

cutoff = now - KEEP_HOURS * 3600
ledger = {u: t for u, t in ledger.items() if t >= cutoff}

tmp = LEDGER + '.tmp'
blob = json.dumps(ledger, ensure_ascii=False, sort_keys=True).encode('utf-8')
with open(tmp, 'wb') as raw:
    with gzip.GzipFile(fileobj=raw, mode='wb', mtime=0, compresslevel=9) as gz:
        gz.write(blob)
os.replace(tmp, LEDGER)

with open(LAST, 'w', encoding='utf-8') as f:
    json.dump({'epoch': now,
               'iso': datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')}, f)

open(MANIFEST, 'w', encoding='utf-8').close()
print('账本：本次入书 %d 条（新增 %d），账本共 %d 条，窗口起点记为 %s'
      % (len(urls), new, len(ledger),
         datetime.datetime.fromtimestamp(now).strftime('%Y-%m-%d %H:%M')))
sys.exit(0)
