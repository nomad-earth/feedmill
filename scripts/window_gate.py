#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# 投递前算“这次该抓多久之前的内容”，并把绝对窗口写给 patch_window。
# 从上次成功发送时间起算并保留长重叠；同一期重试时 issue_store 会复用首次窗口，
# 避免 6:07 失败、6:33 重试时窗口边界漂移后抓到另一批文章。
import datetime
import json
import os
import sys
import time

DATA = os.environ.get('KE_DATA_DIR', 'data')
LAST = os.path.join(DATA, 'last_send.json')
MANIFEST = os.path.join(DATA, 'last_build_urls.txt')
ITEMS = os.path.join(DATA, 'last_build_items.jsonl')
OVERRIDE = os.path.join(DATA, 'window_override.json')

now = time.time()
days = 1.0
note = '没有上次成功记录，按 24 小时'
forced = os.environ.get('KE_FORCE_DAYS', '').strip()
try:
    overlap_hours = float(os.environ.get('KE_OVERLAP_HOURS', '12'))
    max_hours = float(os.environ.get('KE_MAX_WINDOW_HOURS', '168'))
except ValueError:
    overlap_hours, max_hours = 12.0, 168.0

try:
    if forced:
        days = max(0.02, float(forced))
        note = '外部指定固定窗口 %.4f 天' % days
    else:
        with open(LAST, encoding='utf-8') as f:
            epoch = float(json.load(f).get('epoch', 0))
        if epoch > 0:
            elapsed = (now - epoch) / 3600.0
            # 上一轮临时抓取失败的帖子，下一轮仍能按日期重新进入候选；
            # 重叠区由 sent ledger 的 URL/标题指纹剔除。
            hours = elapsed + overlap_hours
            hours = max(6.0, min(max_hours, hours))
            days = hours / 24.0
            note = '上次成功 %s，本次窗口 %.1f 小时（含 %.1f 小时重叠）' % (
                datetime.datetime.fromtimestamp(epoch).strftime('%Y-%m-%d %H:%M'),
                hours, overlap_hours)
except Exception:
    pass

start = now - days * 86400.0
end = now
window = {
    'start': start,
    'end': end,
    'days': days,
    'generated_at': now,
    'generated_iso': datetime.datetime.fromtimestamp(now).strftime('%Y-%m-%d %H:%M:%S'),
    'forced': bool(forced),
}

# 清空上次的入书清单，避免和这次混在一起；绝对窗口供容器内补丁使用。
for path in (MANIFEST, ITEMS):
    try:
        open(path, 'w', encoding='utf-8').close()
    except Exception:
        pass
try:
    tmp = OVERRIDE + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(window, f, ensure_ascii=False, sort_keys=True)
    os.replace(tmp, OVERRIDE)
except Exception:
    pass

print('窗口：%.4f 天（%s）' % (days, note))
out = os.environ.get('GITHUB_OUTPUT')
if out:
    with open(out, 'a', encoding='utf-8') as f:
        f.write('days=%.4f\n' % days)
        f.write('window_start=%.3f\n' % start)
        f.write('window_end=%.3f\n' % end)
sys.exit(0)
