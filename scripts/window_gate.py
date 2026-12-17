#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# 投递前算"这次该抓多久之前的内容"。
# 原来固定 24 小时，问题：发送时间一漂移（GitHub 定时不准），
# 漂移那段就既不属于上一本，也不属于这一本，永久漏掉。
# 现在改成：从"上次成功发送的时间"开始算到今天，再留 1 小时重叠（重叠部分由已发账本去重）。
import datetime
import json
import os
import sys
import time

DATA = os.environ.get('KE_DATA_DIR', 'data')
LAST = os.path.join(DATA, 'last_send.json')
MANIFEST = os.path.join(DATA, 'last_build_urls.txt')

days = 1.0
note = '没有上次成功记录，按 24 小时'
try:
    with open(LAST, encoding='utf-8') as f:
        epoch = float(json.load(f).get('epoch', 0))
    if epoch > 0:
        hours = (time.time() - epoch) / 3600.0 + 1.0      # +1h 重叠，防边界丢条
        hours = max(6.0, min(36.0, hours))                # 兜底：6~36 小时（上限防构建超时）
        days = hours / 24.0
        note = '上次成功 %s，本次窗口 %.1f 小时' % (
            datetime.datetime.fromtimestamp(epoch).strftime('%Y-%m-%d %H:%M'), hours)
except Exception:
    pass

# 清空上次的入书清单，避免和这次混在一起
try:
    open(MANIFEST, 'w', encoding='utf-8').close()
except Exception:
    pass

print('窗口：%.4f 天（%s）' % (days, note))
out = os.environ.get('GITHUB_OUTPUT')
if out:
    with open(out, 'a', encoding='utf-8') as f:
        f.write('days=%.4f\n' % days)
sys.exit(0)
