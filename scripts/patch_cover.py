#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
投递前把 21 张 WhereMyLife 原版封面装进容器，并让 KindleEar 按天轮换（21 天一轮）。

1) 把 /covers/*.jpg 复制到 <application>/images/wml/（容器内）
2) 替换 back_end/db_models.py 里 get_cover_data() 的「随机 0~6 / 按星期」选图逻辑，
   改为「按日期取模 21」，即每天固定一张，第 22 天回到第 1 张。

失败安全：找不到锚点或复制失败只告警，保留 KindleEar 原有 7 张素描封面，绝不阻断投递。
"""
import glob
import os
import shutil
import sys

# 第 1 张封面使用的日期（北京时间的投递日），之后每天顺延
START_DATE = (2026, 12, 11)

OLD = (
    "        covers = self.covers or {}\n"
    "        order = covers.get('order', 'random')\n"
    "        idx = random.randint(0, 6) if (order == 'random') else self.local_time().weekday()\n"
)

NEW = (
    "        covers = self.covers or {}\n"
    "        #PATCHED 21 张封面池：按天轮换，21 天一轮\n"
    "        try:\n"
    "            import glob as _ke_glob, datetime as _ke_dt\n"
    "            _ke_pool = sorted(_ke_glob.glob(os.path.join(appDir, 'application', 'images', 'wml', '*.jpg')))\n"
    "            if _ke_pool:\n"
    "                _ke_idx = (self.local_time().date().toordinal() - _ke_dt.date(2026, 12, 11).toordinal()) % len(_ke_pool)\n"
    "                with open(_ke_pool[_ke_idx], 'rb') as _ke_f:\n"
    "                    return _ke_f.read()\n"
    "        except Exception as _ke_e:\n"
    "            print('=cover pool failed:', _ke_e)\n"
    "        order = covers.get('order', 'random')\n"
    "        idx = random.randint(0, 6) if (order == 'random') else self.local_time().weekday()\n"
)

SKIP = {'/proc', '/sys', '/dev', '/run', '/data'}


def find_db_models():
    env_path = os.environ.get('KE_DB_MODELS')
    if env_path and os.path.exists(env_path):
        return env_path
    for root, dirs, files in os.walk('/'):
        if root in SKIP:
            dirs[:] = []
            continue
        if 'db_models.py' in files:
            p = os.path.join(root, 'db_models.py')
            try:
                s = open(p, encoding='utf-8', errors='ignore').read()
            except Exception:
                continue
            if OLD in s:
                return p
    return None


def copy_covers(images_dir):
    src_dir = os.environ.get('KE_COVERS_SRC', '/covers')
    files = sorted(glob.glob(os.path.join(src_dir, '*.jpg')))
    if not files:
        print('=cover pool: 源目录没有图片 ->', src_dir)
        return 0
    os.makedirs(images_dir, exist_ok=True)
    for f in files:
        shutil.copy2(f, os.path.join(images_dir, os.path.basename(f)))
    return len(files)


def main():
    target = find_db_models()
    if not target:
        print('=cover pool: 没找到可替换的 db_models.py，跳过（保留原封面）')
        return 0

    app_dir = os.path.dirname(os.path.dirname(target))   # .../application
    images_dir = os.path.join(app_dir, 'images', 'wml')
    n = copy_covers(images_dir)
    if not n:
        print('=cover pool: 没有封面可装，跳过')
        return 0

    s = open(target, encoding='utf-8', errors='ignore').read()
    if NEW in s:
        print('=cover pool: 补丁已存在，封面 %d 张，跳过改写' % n)
        return 0
    if OLD not in s:
        print('=cover pool: 锚点不匹配，跳过改写（保留原封面）')
        return 0

    open(target, 'w', encoding='utf-8').write(s.replace(OLD, NEW, 1))
    print('=cover pool: 已装 %d 张封面并改为按天轮换 -> %s' % (n, target))
    return 0


if __name__ == '__main__':
    sys.exit(main())
