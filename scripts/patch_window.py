#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# 投递前在容器内打补丁，全部失败安全：锚点对不上就跳过并告警，不阻断投递。
#
# 1) KE_WINDOW_DAYS / window_override.json 控制绝对抓取窗口；
# 2) 已发账本按原始 URL、规范化 URL、来源+标题+日期指纹过滤；
# 3) 过滤后的文章写 URL manifest、JSONL 明细和锚点 meta，供成功后记账。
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
    """mode=one 要求只命中一次；otherwise 替换全部。"""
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

# ---------- 2) 账本剔除 + 3) 入书身份记录 ----------
OLD_POPULATE = """        for item in entries:
            if len(self.articles) >= max_articles_per_feed:
                break
            self.parse_article(item)
"""

NEW_POPULATE = """        for item in entries:
            if len(self.articles) >= max_articles_per_feed:
                break
            self.parse_article(item)
        #PATCHED 绝对窗口：/data/window_override.json {start,end} 时间戳。
        try:
            import json as _ke_ovj, os as _ke_ovo, datetime as _ke_ovd
            _ke_p = _ke_ovo.path.join(_ke_ovo.environ.get('KE_LEDGER_DIR', '/data'), 'window_override.json')
            if _ke_ovo.path.exists(_ke_p):
                _ov = _ke_ovj.load(open(_ke_p, encoding='utf-8'))
                _s, _e = float(_ov['start']), float(_ov['end'])
                _b = len(self.articles)

                def _ke_keep(a):
                    try:
                        d = getattr(a, 'date', None)
                        if d is None or isinstance(d, str):
                            return True
                        if getattr(d, 'tzinfo', None) is None:
                            d = d.replace(tzinfo=_ke_ovd.timezone.utc)
                        return _s <= d.timestamp() <= _e
                    except Exception:
                        return True
                _ke_f = [a for a in self.articles if _ke_keep(a)]
                if _ke_f:
                    self.articles = _ke_f
                print('KE window override: %d -> %d articles' % (_b, len(self.articles)))
        except Exception as _ke_ove:
            print('window_override failed: %r' % _ke_ove)

        #PATCHED 已发账本：原始 URL + 规范化 URL + 来源/标题/日期指纹。
        _ke_dedup = None
        try:
            import sys as _ke_sys
            _ke_dedup_dir = __import__('os').environ.get('KE_DEDUP_DIR', '/patch_site')
            if _ke_dedup_dir not in _ke_sys.path:
                _ke_sys.path.insert(0, _ke_dedup_dir)
            import article_dedup as _ke_dedup
        except Exception as _ke_dpe:
            print('KE dedup module unavailable, exact URL only: %r' % (_ke_dpe,))

        try:
            import json as _ke_json, os as _ke_os, gzip as _ke_gz
            _ke_lp = _ke_os.environ.get('KE_LEDGER_FILE', '/data/sent_urls.json.gz')
            if _ke_os.path.exists(_ke_lp):
                if _ke_lp.endswith('.gz'):
                    _ke_fp = _ke_gz.open(_ke_lp, 'rt', encoding='utf-8')
                else:
                    _ke_fp = open(_ke_lp, encoding='utf-8')
                try:
                    _ke_raw = _ke_json.load(_ke_fp)
                finally:
                    _ke_fp.close()
                if isinstance(_ke_raw, dict):
                    _ke_led = set(str(k) for k in _ke_raw.keys())
                elif isinstance(_ke_raw, list):
                    _ke_led = set(str(k) for k in _ke_raw)
                else:
                    _ke_led = set()
                _ke_src = (getattr(self, 'id', None) or getattr(self, 'feed_id', None)
                           or getattr(self, 'title', None) or getattr(self, 'url', '') or '')
                _ke_before = len(self.articles)

                def _ke_is_sent(a):
                    _ke_u = (getattr(a, 'url', '') or '').strip()
                    if _ke_u in _ke_led:
                        return True
                    if _ke_dedup is not None:
                        try:
                            _ke_keys = _ke_dedup.article_keys(
                                _ke_u, getattr(a, 'title', '') or '',
                                _ke_src, getattr(a, 'date', None))
                            return any(_k in _ke_led for _k in _ke_keys)
                        except Exception:
                            return False
                    return False

                self.articles = [a for a in self.articles if not _ke_is_sent(a)]
                if _ke_before != len(self.articles):
                    print('KE ledger skipped %d article(s)' % (_ke_before - len(self.articles)))
        except Exception as _ke_le:
            print('KE ledger filter failed: %r' % (_ke_le,))

        #PATCHED 源日期水位：只拦已成功发送日期之前的滚动日报；失败不推进水位，因此可补漏。
        try:
            import json as _ke_wm_json, os as _ke_wm_os
            _ke_wm_dir = _ke_wm_os.environ.get('KE_LEDGER_DIR', '/data')
            _ke_wm_cursor_p = _ke_wm_os.path.join(_ke_wm_dir, 'last_send.json')
            # 2027-01-01 修（BUG-20270101-02）：这里原来带一个 force 开关，
            # force / 补发 / 手动窗口通道会跳过源日期水位。01-01 那次 force 重建
            # 因此把 repowatch 归档里 12-13~01-01 共 20 天的日报一次性全倒进书里。
            # 水位不是"当日去重"，而是"早于已成功发送日期的滚动日报不再发"，
            # 补发与重建同样受它约束，所以这个开关必须拿掉。
            if (_ke_dedup is not None and
                    _ke_wm_os.path.exists(_ke_wm_cursor_p)):
                with open(_ke_wm_cursor_p, encoding='utf-8') as _ke_wm_f:
                    _ke_wm_cursor = _ke_wm_json.load(_ke_wm_f)
                _ke_wms = _ke_wm_cursor.get('source_watermarks') if isinstance(_ke_wm_cursor, dict) else None
                if isinstance(_ke_wms, dict) and _ke_wms:
                    _ke_wm_before = len(self.articles)

                    def _ke_after_source_watermark(a):
                        try:
                            return _ke_dedup.source_watermark_allows(
                                (getattr(a, 'url', '') or '').strip(),
                                getattr(a, 'title', '') or '', _ke_wms)
                        except Exception:
                            return True

                    self.articles = [a for a in self.articles if _ke_after_source_watermark(a)]
                    if _ke_wm_before != len(self.articles):
                        print('KE source watermark skipped %d article(s)' %
                              (_ke_wm_before - len(self.articles)))
        except Exception as _ke_wm_e:
            print('KE source watermark filter failed: %r' % (_ke_wm_e,))

        #PATCHED 记录过滤后真正留在本 feed 的文章。JSONL 是主清单，URL txt 兼容旧脚本。
        try:
            import json as _ke_rj, os as _ke_ro, time as _ke_rt
            _ke_mdir = _ke_ro.environ.get('KE_LEDGER_DIR', '/data')
            _ke_mn = 0
            _ke_items = []
            _ke_src = (getattr(self, 'id', None) or getattr(self, 'feed_id', None)
                       or getattr(self, 'title', None) or getattr(self, 'url', '') or '')
            with open(_ke_ro.path.join(_ke_mdir, 'last_build_urls.txt'), 'a', encoding='utf-8') as _ke_mf:
                for _ke_ma in self.articles:
                    _ke_mu = (getattr(_ke_ma, 'url', '') or '').strip()
                    _ke_title = getattr(_ke_ma, 'title', '') or ''
                    _ke_date = getattr(_ke_ma, 'date', None)
                    if _ke_mu.startswith('http'):
                        _ke_mf.write(_ke_mu + '\\n')
                    _ke_keys = []
                    if _ke_dedup is not None:
                        try:
                            _ke_keys = _ke_dedup.article_keys(_ke_mu, _ke_title, _ke_src, _ke_date)
                        except Exception:
                            _ke_keys = [_ke_mu] if _ke_mu else []
                    elif _ke_mu:
                        _ke_keys = [_ke_mu]
                    _ke_items.append({
                        'url': _ke_mu,
                        'title': _ke_title,
                        'source': str(_ke_src),
                        'date': str(_ke_date or ''),
                        'keys': _ke_keys,
                    })
                    _ke_mn += 1
            with open(_ke_ro.path.join(_ke_mdir, 'last_build_items.jsonl'), 'a', encoding='utf-8') as _ke_jf:
                for _ke_rec in _ke_items:
                    _ke_jf.write(_ke_rj.dumps(_ke_rec, ensure_ascii=False) + '\\n')
            _ke_meta_p = _ke_ro.path.join(_ke_mdir, 'last_build_meta.json')
            try:
                with open(_ke_meta_p, encoding='utf-8') as _ke_cf:
                    _ke_meta = _ke_rj.load(_ke_cf)
            except Exception:
                _ke_meta = {}
            if not isinstance(_ke_meta, dict):
                _ke_meta = {}
            _ke_meta['feeds'] = int(_ke_meta.get('feeds', 0)) + 1
            _ke_meta['articles'] = int(_ke_meta.get('articles', 0)) + len(_ke_items)
            _ke_meta['updated_at'] = _ke_rt.time()
            with open(_ke_meta_p + '.tmp', 'w', encoding='utf-8') as _ke_cf:
                _ke_rj.dump(_ke_meta, _ke_cf, ensure_ascii=False, sort_keys=True)
            _ke_ro.replace(_ke_meta_p + '.tmp', _ke_meta_p)
            print('KE feed articles recorded: %d' % _ke_mn)
        except Exception as _ke_me:
            print('KE feed article record failed: %r' % (_ke_me,))
"""

p2, s2 = find_file("def populate_from_feed", '/usr/kindleear/application/lib/calibre/web/feeds/__init__.py')
if p2:
    apply(p2, OLD_POPULATE, NEW_POPULATE, '账本')

# 旧导航锚点保留为兜底；正常记账以 populate_from_feed 为准。
p3, _ = find_file("def create_article_navbar", '/usr/kindleear/application/lib/calibre/ebooks/conversion/plugins/recipe_input.py')
if p3:
    apply(p3,
          "                fileName = os.path.join(dir_, f'feed_{feedIdx}/article_{idx}/index.html')\n"
          "                if not article.downloaded or not fs.isfile(fileName):\n"
          "                    continue\n",
          "                fileName = os.path.join(dir_, f'feed_{feedIdx}/article_{idx}/index.html')\n"
          "                if not article.downloaded or not fs.isfile(fileName):\n"
          "                    continue\n"
          "                #PATCHED legacy URL record fallback\n"
          "                try:\n"
          "                    _ke_dir = os.environ.get('KE_LEDGER_DIR', '/data')\n"
          "                    with open(os.path.join(_ke_dir, 'last_build_urls.txt'), 'a', encoding='utf-8') as _ke_f:\n"
          "                        _ke_f.write((getattr(article, 'url', '') or '') + '\\n')\n"
          "                except Exception:\n"
          "                    pass\n",
          '入书记录')

p4, _ = find_file("self.create_toc_spine(opf, dir_)", '/usr/kindleear/application/lib/calibre/ebooks/conversion/plugins/recipe_input.py')
if p4:
    apply(p4,
          "        self.create_toc_spine(opf, dir_)\n",
          "        #PATCHED legacy TOC URL record fallback\n"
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
          "            print('KE ledger legacy record: %d urls' % _ke_n4)\n"
          "        except Exception as _ke_e4:\n"
          "            print('KE ledger legacy record failed: %r' % _ke_e4)\n"
          "        self.create_toc_spine(opf, dir_)\n",
          '入书记录(opf)')

sys.exit(0)
