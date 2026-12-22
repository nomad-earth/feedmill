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


def check_evidence(data_dir, rules_level, expect_empty):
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

    items = os.path.join(data_dir, "issues")
    n_items, n_ph = 0, 0
    if os.path.isdir(items):
        for fn in sorted(os.listdir(items)):
            if not fn.endswith("-items.jsonl"):
                continue
            try:
                with open(os.path.join(items, fn), encoding="utf-8") as f:
                    for line in f:
                        if line.strip():
                            n_items += 1
                            if "今日无新增" in line:
                                n_ph += 1
            except Exception:
                pass
    if n_items == 0:
        out.append(("D1", "error", "本期入书清单为空（items.jsonl 0 条）"))
    if expect_empty and n_ph == 0:
        out.append(("D2", rules_level,
                    "有 %d 个源窗口内 0 条，但清单里 0 条【今日无新增】占位" % expect_empty))

    print("[assert] items=%d 占位=%d 取证册数=%s/%s"
          % (n_items, n_ph, len(reports), total))
    return out


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--data-dir", default=os.environ.get("KE_DATA_DIR", "data"))
    ap.add_argument("--epub-dir", default=None, help="默认 <data-dir>/books")
    ap.add_argument("--date", default="")
    ap.add_argument("--rules", choices=("warn", "error"), default="warn")
    ap.add_argument("--expect-empty", type=int, default=0)
    ap.add_argument("--suffix", default="", help="只查文件名含该串的成品")
    args = ap.parse_args(argv)

    epub_dir = args.epub_dir or os.path.join(args.data_dir, "books")
    files = []
    if os.path.isdir(epub_dir):
        files = [os.path.join(epub_dir, f) for f in sorted(os.listdir(epub_dir))
                 if f.lower().endswith(".epub") and args.suffix in f
                 and not os.path.basename(f).startswith("orig-")]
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

    problems = []
    for p in files:
        for code, level, msg in check_epub(p):
            problems.append((code, level, os.path.basename(p), msg))
    for code, level, msg in check_evidence(args.data_dir, args.rules, args.expect_empty):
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
