#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# 投递前在容器内打三个小补丁，都失败安全：锚点对不上就跳过并告警，绝不阻断投递。
#
# 1) 窗口起点可配置：recipe_helper 里 oldest_article 改成可由 KE_WINDOW_DAYS 覆盖，
#    这样"往前多少小时"由上次成功发送时间决定，而不是死板的 24 小时。
# 2) 已发账本：解析 feed 后，把账本里出现过的链接剔掉，避免源篡改发布时间导致重复推送。
# 3) 记录本次入书链接：每篇进入书的文章把原始链接写到 /data/last_build_urls.txt，
#    投递成功后再并入账本。
import os
import sys

SKIP = {'/proc', '/sys', '/dev', '/run'}


def find_file(mark, path_hint):
    """返回 (路径, 内容)；先试固定路径，再全盘按标记找。"""
    if os.path.exists(path_hint):
        try:
            s = open(path_hint, encoding='utf-8', errors='ignore').read()
            if mark in s:
                return path_hint, s
        except Exception:
            pass
    for root, dirs, files in os.walk('/'):
        dirs[:] = [d for d in dirs if os.path.join(root, d) not in SKIP]
        for f in files:
            if not f.endswith('.py'):
                continue
            p = os.path.join(root, f)
            try:
                s = open(p, encoding='utf-8', errors='ignore').read()
            except Exception:
                continue
            if mark in s:
                return p, s
    return None, None


def apply(path, old, new, tag, mode='one'):
    """mode=one 要求只命中一次；otherwise 用 replace 全部。"""
    try:
        s = open(path, encoding='utf-8', errors='ignore').read()
    except Exception as e:
        print('[%s] 读取失败 %r' % (tag, e))
        return False
    n = s.count(old)
    if n < 1:
        print('[%s] 锚点未找到，跳过（不影响投递）' % tag)
        return False
    if mode == 'one' and n != 1:
        print('[%s] 锚点命中 %d 次（应为1），跳过以免误伤' % (tag, n))
        return False
    try:
        open(path, 'w', encoding='utf-8').write(s.replace(old, new))
        print('[%s] ok -> %s' % (tag, path))
        return True
    except Exception as e:
        print('[%s] 写入失败 %r' % (tag, e))
        return False


# ---------- 1) 窗口起点：KE_WINDOW_DAYS 覆盖 oldest_article ----------
p, _ = find_file("def GenerateRecipeSource", '/usr/kindleear/application/lib/recipe_helper.py')
if p:
    apply(p,
          "    oldest_article = user.book_cfg('oldest_article')",
          "    oldest_article = user.book_cfg('oldest_article')\n"
          "    _ke_win = os.environ.get('KE_WINDOW_DAYS')\n"
          "    if _ke_win:\n"
          "        try:\n"
          "            oldest_article = float(_ke_win)\n"
          "        except Exception:\n"
          "            pass",
          '窗口')

# ---------- 2) 账本剔除 + 3) 记录入书链接 ----------
p2, s2 = find_file("def populate_from_feed", '/usr/kindleear/application/lib/calibre/web/feeds/__init__.py')
if p2:
    apply(p2,
          "        for item in entries:\n"
          "            if len(self.articles) >= max_articles_per_feed:\n"
          "                break\n"
          "            self.parse_article(item)\n",
          "        for item in entries:\n"
          "            if len(self.articles) >= max_articles_per_feed:\n"
          "                break\n"
          "            self.parse_article(item)\n"
          "        #PATCHED 绝对窗口：/data/window_override.json {start,end} 时间戳，\n"
          "        # 用来重发「某天 06:00 往前 24 小时」这种指定区间，\n"
          "        # 平时没有这个文件就完全不影响日常投递。\n"
          "        try:\n"
          "            import json as _ke_ovj, os as _ke_ovo, datetime as _ke_ovd\n"
          "            _ke_p = _ke_ovo.path.join(_ke_ovo.environ.get('KE_LEDGER_DIR', '/data'), 'window_override.json')\n"
          "            if _ke_ovo.path.exists(_ke_p):\n"
          "                _ov = _ke_ovj.load(open(_ke_p, encoding='utf-8'))\n"
          "                _s, _e = float(_ov['start']), float(_ov['end'])\n"
          "                _b = len(self.articles)\n"
          "\n"
          "                def _ke_keep(a):\n"
          "                    try:\n"
          "                        d = getattr(a, 'date', None)\n"
          "                        if d is None or isinstance(d, str):\n"
          "                            return True\n"
          "                        if getattr(d, 'tzinfo', None) is None:\n"
          "                            d = d.replace(tzinfo=_ke_ovd.timezone.utc)\n"
          "                        return _s <= d.timestamp() <= _e\n"
          "                    except Exception:\n"
          "                        return True\n"
          "                _ke_f = [a for a in self.articles if _ke_keep(a)]\n"
          "                if _ke_f:\n"
          "                    self.articles = _ke_f\n"
          "                print('KE window override: %d -> %d articles' % (_b, len(self.articles)))\n"
          "        except Exception as _ke_ove:\n"
          "            print('window_override failed: %r' % _ke_ove)\n"
          "        #PATCHED 剔除已推送过的链接（账本）\n"
          "        try:\n"
          "            import json as _ke_json, os as _ke_os, gzip as _ke_gz\n"
          "            _ke_lp = _ke_os.environ.get('KE_LEDGER_FILE', '/data/sent_urls.json.gz')\n"
          "            if _ke_os.path.exists(_ke_lp):\n"
          "                _ke_fp = _ke_gz.open(_ke_lp, 'rt', encoding='utf-8') if _ke_lp.endswith('.gz') else open(_ke_lp, encoding='utf-8')\n"
          "                _ke_raw = _ke_json.load(_ke_fp)\n"
          "                if isinstance(_ke_raw, dict):\n"
          "                    _ke_led = set(_ke_raw.keys())\n"
          "                else:\n"
          "                    _ke_led = set(_ke_raw)\n"
          "                _ke_before = len(self.articles)\n"
          "                self.articles = [a for a in self.articles\n"
          "                                 if not ((getattr(a, 'url', '') or '') in _ke_led)]\n"
          "                if _ke_before != len(self.articles):\n"
          "                    print('KE ledger skipped %d article(s)' % (_ke_before - len(self.articles)))\n"
          "        except Exception as _ke_le:\n"
          "            print('KE ledger filter failed: %r' % (_ke_le,))\n"
          "        #PATCHED 记录过滤后真正留在本 feed 的 URL。populate_from_feed 的\n"
          "        # self.articles 是当前 feed 的文章列表；旧实现挂在 create_toc_spine\n"
          "        # 里遍历 self.feeds，实测该结构不可迭代出文章，导致 record 恒为 0。\n"
          "        try:\n"
          "            import os as _ke_mos\n"
          "            _ke_mdir = _ke_mos.environ.get('KE_LEDGER_DIR', '/data')\n"
          "            _ke_mn = 0\n"
          "            with open(_ke_mos.path.join(_ke_mdir, 'last_build_urls.txt'), 'a', encoding='utf-8') as _ke_mf:\n"
          "                for _ke_ma in self.articles:\n"
          "                    _ke_mu = (getattr(_ke_ma, 'url', '') or '')\n"
          "                    if _ke_mu.startswith('http'):\n"
          "                        _ke_mf.write(_ke_mu + '\\n')\n"
          "                        _ke_mn += 1\n"
          "            print('KE feed urls recorded: %d' % _ke_mn)\n"
          "        except Exception as _ke_me:\n"
          "            print('KE feed url record failed: %r' % (_ke_me,))\n",
          '账本')

p3, _ = find_file("def create_article_navbar", '/usr/kindleear/application/lib/calibre/ebooks/conversion/plugins/recipe_input.py')
if p3:
    apply(p3,
          "                fileName = os.path.join(dir_, f'feed_{feedIdx}/article_{idx}/index.html')\n"
          "                if not article.downloaded or not fs.isfile(fileName):\n"
          "                    continue\n",
          "                fileName = os.path.join(dir_, f'feed_{feedIdx}/article_{idx}/index.html')\n"
          "                if not article.downloaded or not fs.isfile(fileName):\n"
          "                    continue\n"
          "                #PATCHED 记录本篇入书链接，供投递成功后台账\n"
          "                try:\n"
          "                    _ke_dir = os.environ.get('KE_LEDGER_DIR', '/data')\n"
          "                    with open(os.path.join(_ke_dir, 'last_build_urls.txt'), 'a', encoding='utf-8') as _ke_f:\n"
          "                        _ke_f.write((getattr(article, 'url', '') or '') + '\\n')\n"
          "                except Exception:\n"
          "                    pass\n",
          '入书记录')

# 4) 入书记录（可靠版）：上面的 3) 挂在 create_article_navbar 里，
#    而该函数开头就是 `if not navbarSetting: return`，本项目的 book_config 没开 navbar，
#    所以那段代码一次都没执行过 → last_build_urls.txt 恒为 0 字节、sent_urls.json.gz 从未生成，
#    「已发链接剔除」形同虚设。2026-12-14 实测证据：12-14 06:39 那轮 last_send.json 已更新
#    （说明 ledger_after 跑过），但走的是「无可用入书链接」分支，账本文件在仓库历史里 0 次提交。
#    改挂到 write_opf 里的 create_toc_spine 调用点——写 opf 必然发生，与 navbar 开关无关。
p4, _ = find_file("self.create_toc_spine(opf, dir_)", '/usr/kindleear/application/lib/calibre/ebooks/conversion/plugins/recipe_input.py')
if p4:
    apply(p4,
          "        self.create_toc_spine(opf, dir_)\n",
          "        #PATCHED 记录入书链接（与 navbar 是否开启无关）\n"
          "        try:\n"
          "            import os as _ke_os4\n"
          "            _ke_dir4 = _ke_os4.environ.get('KE_LEDGER_DIR', '/data')\n"
          "            _ke_n4 = 0\n"
          "            with open(_ke_os4.path.join(_ke_dir4, 'last_build_urls.txt'), 'a', encoding='utf-8') as _ke_f4:\n"
          "                for _ke_fd4 in self.feeds:\n"
          "                    for _ke_a4 in _ke_fd4:\n"
          "                        _ke_u4 = (getattr(_ke_a4, 'url', '') or '')\n"
          "                        if _ke_u4.startswith('http'):\n"
          "                            _ke_f4.write(_ke_u4 + '\\n')\n"
          "                            _ke_n4 += 1\n"
          "            print('KE ledger record: %d urls' % _ke_n4)\n"
          "        except Exception as _ke_e4:\n"
          "            print('KE ledger record failed: %r' % _ke_e4)\n"
          "        self.create_toc_spine(opf, dir_)\n",
          '入书记录(opf)')

sys.exit(0)
