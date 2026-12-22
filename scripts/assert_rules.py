#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""每期成品断言：把「规则静默失效」变成 Actions 里的红灯。

背景（审计 §0-2 / §G / §E-3）：这个项目的系统性风险是「没有证据也算通过」——
取证缺字段、日志缺行、账本缺条，都不会让 job 失败。于是「今日无新增」占位、
目录打磨这些规则失效了三期也没人发现。

检查项分三档：
  结构（error，永远开）：每册 EPUB 必须声明 ncx item、spine 带 toc="ncx"、
                        toc.ncx 真实存在且有 navPoint、dtb:uid 与 dc:identifier 一致。
                        缺任何一项 → Kindle 功能键目录空白。
  取证（error）：        epub-forensics.json 的 reports 条数必须等于 parts_total
                        （每册各一条，防「只坏某一册」看不见，审计 G-11）。
  规则（--rules 控制）： 取证含 toc 字段（目录打磨生效证据）、每册有 split_lang，
                        0 条源时 items.jsonl 里必须有占位条目。
                        阶段 1（目录打磨/占位还没搬回公开仓）默认只告警。

用法：
  python3 scripts/assert_rules.py --data-dir data --date 2026-12-22 [--rules warn|error]
退出码：0 = 无 error 级失败；1 = 有。
"""
import argparse
import json
import os
import re
import sys
import zipfile

NS_EPUB = "http://www.idpf.org/2007/opf"


def _attr(attrs, name):
    m = re.search(r'\b%s\s*=\s*"([^"]*)"' % re.escape(name), attrs, re.I)
    if m:
        return m.group(1)
    m = re.search(r"\b%s\s*=\s*'([^']*)'" % re.escape(name), attrs, re.I)
    return m.group(1) if m else None


def check_epub(path):
    """返回 [(code, level, msg)]。"""
    out = []
    try:
        zf = zipfile.ZipFile(path)
    except Exception as e:
        return [("S0", "error", "打不开 zip：%s" % e)]
    with zf:
        names = set(zf.namelist())
        try:
            container = zf.read("META-INF/container.xml").decode("utf-8", "replace")
        except KeyError:
            return [("S1", "error", "缺 META-INF/container.xml")]
        m = re.search(r'full-path\s*=\s*"([^"]+)"', container, re.I)
        if not m:
            return [("S1", "error", "container.xml 里没有 rootfile full-path")]
        opf_path = m.group(1)
        if opf_path not in names:
            return [("S1", "error", "rootfile %s 不在 zip 里" % opf_path)]
        opf = zf.read(opf_path).decode("utf-8", "replace")

        man = re.search(r"<manifest\b[^>]*>(.*?)</manifest>", opf, re.I | re.S)
        body = man.group(1) if man else ""
        ncx_id, ncx_href = None, None
        for im in re.finditer(r"<item\b([^>]*)/?>", body, re.I):
            a = im.group(1)
            mt = (_attr(a, "media-type") or "").lower()
            if "dtbncx" in mt:
                ncx_id, ncx_href = _attr(a, "id"), _attr(a, "href")
                break
        if not ncx_id:
            out.append(("S2", "error",
                        "manifest 没有 media-type=application/x-dtbncx+xml 的 item"))
        elif not ncx_href:
            out.append(("S2", "error", "ncx item 没有 href"))

        sp = re.search(r"<spine\b([^>]*)>", opf, re.I)
        if not sp:
            out.append(("S3", "error", "没有 spine"))
        else:
            toc = _attr(sp.group(1), "toc")
            if not toc:
                out.append(("S3", "error", 'spine 缺 toc="ncx"（Kindle 功能键目录会空白）'))
            elif ncx_id and toc != ncx_id:
                out.append(("S4", "error",
                            "spine toc=%s 与 manifest 的 ncx id=%s 不一致" % (toc, ncx_id)))

        if ncx_href:
            base = os.path.dirname(opf_path)
            full = os.path.normpath(os.path.join(base, ncx_href)).replace("\\", "/")
            if full not in names:
                out.append(("S5", "error", "ncx 指向 %s，但 zip 里没有" % full))
            else:
                ncx = zf.read(full).decode("utf-8", "replace")
                if "<navMap" not in ncx:
                    out.append(("S6", "error", "toc.ncx 没有 navMap"))
                elif len(re.findall(r"<navPoint\b", ncx, re.I)) == 0:
                    out.append(("S6", "error", "navMap 里 0 个 navPoint"))
                uid = re.search(r'name\s*=\s*"dtb:uid"\s+content\s*=\s*"([^"]*)"', ncx, re.I)
                dc = re.search(r"<dc:identifier\b[^>]*>([^<]*)</dc:identifier>", opf, re.I)
                if uid and dc and uid.group(1).strip() != dc.group(1).strip():
                    out.append(("S7", "error",
                                "dtb:uid(%s) 与 dc:identifier(%s) 不一致"
                                % (uid.group(1).strip(), dc.group(1).strip())))
    return out


def check_evidence(data_dir, rules_level, expect_empty, date=None, zero_sources=None):
    """取证 / 规则 / 数据三类。返回 [(code, level, msg)]。"""
    out = []
    fx_path = os.path.join(data_dir, "epub-forensics.json")
    fx = None
    if os.path.exists(fx_path):
        try:
            with open(fx_path, encoding="utf-8") as f:
                fx = json.load(f)
        except Exception as e:
            out.append(("F0", "error", "epub-forensics.json 读不出来：%s" % e))
    else:
        out.append(("F0", "error", "没有 epub-forensics.json（取不到任何成品证据）"))

    # 2026-12-22 修 P2：取证是仓内跟踪文件，checkout 会带上上一期；不校验 day
    # 就会拿昨天的证据判今天（构造「上期 3/3 取证 + 本期无清单」能直接骗过 F1）。
    if fx is not None and date:
        fx_day = fx.get("day")
        if not fx_day:
            out.append(("F5", "warn", "取证没有 day 字段，无法确认是不是本期"))
        elif str(fx_day) != str(date):
            out.append(("F5", "error",
                        "取证是 %s 期的，不是本期 %s（旧文件没被归档/没被覆盖）"
                        % (fx_day, date)))

    reports = (fx or {}).get("reports") or []
    total = (fx or {}).get("parts_total")
    if fx is not None and total:
        if len(reports) != int(total):
            out.append(("F1", "error",
                        "取证只有 %d 册报告，应为 parts_total=%s（G-11：只留末册）"
                        % (len(reports), total)))
    elif fx is not None:
        out.append(("F1", "warn",
                    "取证没有 parts_total 字段（老版本），无法确认每册都有报告"))

    for r in reports:
        if "toc" not in r:
            out.append(("F2", rules_level,
                        "第 %s 册取证缺 toc 字段（目录打磨没有生效证据）"
                        % r.get("part_index", "?")))
        if not r.get("split_lang"):
            out.append(("F3", rules_level,
                        "第 %s 册取证缺 split_lang" % r.get("part_index", "?")))
        if r.get("status") == "error":
            out.append(("F4", "error",
                        "第 %s 册后处理报错：%s"
                        % (r.get("part_index", "?"), r.get("error"))))

    # 2026-12-22 修 P1：原来扫 issues/ 下**所有** *-items.jsonl，是全部历史累计
    # （实测 items=19751、占位=17），本期清单真 0 条也不会报 D1，D2 又被历史占位永久压住。
    # 现在按 --date 只读本期那一份。
    items_dir = os.path.join(data_dir, "issues")
    if date:
        targets = ["%s-items.jsonl" % date]
    elif os.path.isdir(items_dir):
        targets = [f for f in sorted(os.listdir(items_dir)) if f.endswith("-items.jsonl")]
    else:
        targets = []
    n_items, n_ph = 0, 0
    for fn in targets:
        path = os.path.join(items_dir, fn)
        if not os.path.exists(path):
            if date:
                out.append(("D1", "error", "没有本期入书清单 %s" % fn))
            continue
        try:
            with open(path, encoding="utf-8") as f:
                for line in f:
                    if line.strip():
                        n_items += 1
                        if "今日无新增" in line:
                            n_ph += 1
        except Exception as e:
            out.append(("D1", "error", "读不了 %s：%s" % (fn, e)))
    if n_items == 0 and not any(c == "D1" for c, _lv, _m in out):
        out.append(("D1", "error",
                    "本期入书清单是空的（%s 条）" % ("0" if date else "全部 0")))

    zero = zero_sources if zero_sources is not None else expect_empty
    if zero and n_ph == 0:
        out.append(("D2", rules_level,
                    "有 %d 个源窗口内 0 条，但本期清单里 0 条【今日无新增】占位" % zero))

    print("[assert] date=%s items=%d 占位=%d 零条源=%s 取证册数=%s/%s"
          % (date or "-", n_items, n_ph, zero or "-", len(reports), total))
    return out


STAMP_RE = re.compile(r"^\d{8}-\d{6}-")


def select_files(epub_dir, data_dir, date="", suffix=""):
    """挑出「本期该查的成品」。返回 (files, notes)。

    2026-12-22 修 P2：`data/books` 里同一册会出现两份——capture_sent 的 `_save_message`
    存成 `<时间戳>-<原名>.epub`，`collect_books.sh` 又 `cp -n` 一份原名副本。
    只排 orig- 会把 3 册按 6 册查，问题重复报两遍、「成品 N 册」也不对。
    有 `issues/<date>-files.txt` 就以它为准（那是当期真实锁定清单）；
    没有时退回目录扫描 + 按内容 sha256 去重，同名优先取不带时间戳的那份。
    """
    notes = []
    if not os.path.isdir(epub_dir):
        return [], notes

    import hashlib

    def _h(p):
        try:
            with open(p, "rb") as fp:
                return hashlib.sha256(fp.read()).hexdigest()
        except Exception:
            return p

    files_txt = os.path.join(data_dir, "issues", "%s-files.txt" % date) if date else ""
    if files_txt and os.path.exists(files_txt):
        try:
            with open(files_txt, encoding="utf-8") as f:
                wanted = [x.strip() for x in f if x.strip()]
        except Exception as e:
            notes.append("读不了 %s：%s（退回目录扫描）" % (files_txt, e))
            wanted = []
        wanted = [w for w in wanted
                  if not os.path.basename(w).startswith("orig-") and suffix in w]
        if wanted:
            files = []
            for w in wanted:
                p = os.path.join(epub_dir, w)
                if os.path.exists(p):
                    files.append(p)
                else:
                    notes.append("清单里的成品不在 %s：%s" % (epub_dir, w))
            # 2026-12-22：清单本身也可能把同一册的两份副本都列进来（collect_books 与
            # _save_message 各存一份）。清单分支同样按内容兜一次去重，别退化成 3 册按 6 册查。
            seen, uniq = set(), []
            for p in files:
                h = _h(p)
                if h in seen:
                    notes.append("清单里内容相同的重复成品只查一份：%s"
                                 % os.path.basename(p))
                    continue
                seen.add(h)
                uniq.append(p)
            return uniq, notes

    seen = {}
    for f in sorted(os.listdir(epub_dir)):
        if not f.lower().endswith(".epub") or suffix not in f:
            continue
        if f.startswith("orig-"):
            continue
        p = os.path.join(epub_dir, f)
        try:
            with open(p, "rb") as fp:
                h = hashlib.sha256(fp.read()).hexdigest()
        except Exception:
            h = p
        stamped = bool(STAMP_RE.match(f))
        if h not in seen:
            seen[h] = (p, stamped)
            continue
        prev, prev_stamped = seen[h]
        if not stamped and prev_stamped:
            seen[h] = (p, False)          # 原名副本更好认，留它
        notes.append("内容相同的重复成品只查一份：%s" % f)
    return [v[0] for v in seen.values()], notes


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--data-dir", default=os.environ.get("KE_DATA_DIR", "data"))
    ap.add_argument("--epub-dir", default=None, help="默认 <data-dir>/books")
    ap.add_argument("--date", default="")
    ap.add_argument("--rules", choices=("warn", "error"), default="warn")
    ap.add_argument("--expect-empty", type=int, default=0)
    ap.add_argument("--status-json", default="",
                    help="capture_feed 的 _status.json；有它就按 zero 清单判占位（D2）")
    ap.add_argument("--suffix", default="", help="只查文件名含该串的成品")
    args = ap.parse_args(argv)

    epub_dir = args.epub_dir or os.path.join(args.data_dir, "books")
    files, notes = select_files(epub_dir, args.data_dir, args.date, args.suffix)
    for n in notes:
        print("::warning::assert: %s" % n)

    # 分册当天只查分册：母本是 KindleEar 自己产出的 OPF（本仓不控制它的 ncx 声明），
    # 天天拿它当红点会掩盖真正的分册问题。没有分册的日子才回落到查母本。
    parts = [p for p in files if "_第" in os.path.basename(p)]
    if parts:
        if len(parts) != len(files):
            print("[assert] 分册当天只查 %d 册成品，母本 %d 个跳过（母本 NCX 由 KindleEar 产出）"
                  % (len(parts), len(files) - len(parts)))
        files = parts
    if not files:
        print("::error::assert: %s 里没有成品 epub" % epub_dir)
        return 1

    zero_sources = None
    if args.status_json and os.path.exists(args.status_json):
        try:
            with open(args.status_json, encoding="utf-8") as f:
                st = json.load(f)
            # 2026-12-22：_status.json 每次抓取都覆盖（full/light/hourly 三档混写），
            # 抓取若停过一天，读到的是旧数据 → 先校验日期，过期就不拿它判 D2。
            st_date = st.get("date") or ""
            if args.date and st_date and st_date != args.date:
                print("::warning::assert: 状态文件是 %s 的，不是本期 %s → 跳过 D2"
                      % (st_date, args.date))
            else:
                if not st_date:
                    print("::warning::assert: 状态文件没有 date 字段（老版本），按本期处理")
                zero_sources = len(st.get("zero") or [])
        except Exception as e:
            print("::warning::assert: 读不了 %s：%s" % (args.status_json, e))

    problems = []
    for p in files:
        for code, level, msg in check_epub(p):
            problems.append((code, level, os.path.basename(p), msg))
    for code, level, msg in check_evidence(args.data_dir, args.rules,
                                           args.expect_empty, date=args.date,
                                           zero_sources=zero_sources):
        problems.append((code, level, "-", msg))

    errors = [x for x in problems if x[1] == "error"]
    for code, level, where, msg in problems:
        line = "assert[%s] %s: %s" % (code, where, msg)
        if level == "error":
            print("::error::" + line)
        else:
            print("::warning::" + line)
    print("[assert] 成品 %d 册，问题 %d 条（error %d）%s"
          % (len(files), len(problems), len(errors), args.date))
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
