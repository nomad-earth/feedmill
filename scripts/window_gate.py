#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# 投递前算"这次该抓多久之前的内容"。
# 原来固定 24 小时，问题：发送时间一漂移（GitHub 定时不准），
# 漂移那段就既不属于上一本，也不属于这一本，永久漏掉。
# 现在改成：从"上次成功发送的时间"开始算到今天，再留 12 小时重试重叠（重叠部分由已发账本去重）。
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
    overlap_hours = float(os.environ.get('KE_OVERLAP_HOURS', '12'))
    max_hours = float(os.environ.get('KE_MAX_WINDOW_HOURS', '48'))
except ValueError:
    overlap_hours, max_hours = 12.0, 48.0
try:
    with open(LAST, encoding='utf-8') as f:
        epoch = float(json.load(f).get('epoch', 0))
    if epoch > 0:
        elapsed = (time.time() - epoch) / 3600.0
        # 保留较长重叠：上一轮临时抓取失败的帖子，下一轮仍能按日期重新进入候选；
        # 重叠区的已发文章由 sent_urls 账本剔除。账本不可用时可用环境变量调小。
        hours = elapsed + overlap_hours
        hours = max(6.0, min(max_hours, hours))
        days = hours / 24.0
        note = '上次成功 %s，本次窗口 %.1f 小时（含 %.1f 小时重叠）' % (
            datetime.datetime.fromtimestamp(epoch).strftime('%Y-%m-%d %H:%M'),
            hours, overlap_hours)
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
