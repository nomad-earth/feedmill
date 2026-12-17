#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""从 sources/registry.tsv 生成可回溯的信息源快照 docs/sources-log.md。

台账的 added 列是唯一时间来源，所以这张表不需要人工维护：
每次增删源、改状态之后跑一次，历史自然完整。

用法：
    python3 scripts/sources_log.py          # 写 docs/sources-log.md
    python3 scripts/sources_log.py --stdout  # 只打印
"""
import argparse
import collections
import csv
import os

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.environ.get("KE_REPO_ROOT") or os.path.dirname(HERE)
REG = os.path.join(ROOT, "sources", "registry.tsv")
OUT = os.path.join(ROOT, "docs", "sources-log.md")

STATUS_CN = {"active": "在用", "paused": "暂停", "dropped": "停用"}


def channel(row):
    """判断这个源走哪条取数通道，方便看总量和迁移情况。"""
    sid = row["id"]
    live = (row.get("live_feed") or "").strip()
    note = (row.get("note") or "").lower()
    if sid.startswith("reddit_"):
        return "Reddit·Arctic Shift"
    if "substack" in live or "substack" in note:
        return "Substack"
    # Medium 刊大量用自定义域名（pub.towardsai.net / blog.devgenius.io），
    # 光看域名会全被算成「RSS 直连」，所以 id 前缀与 note 都算判定依据。
    if (sid.startswith("medium_") or "medium.com" in live or "pub/feed" in live
            or "medium 刊" in note or "medium文件" in note):
        return "Medium"
    if not live or live.startswith("http://127.0.0.1"):
        return "自建/预生成"
    if "googlenews" in live or "news.google" in live:
        return "Google News 镜像"
    if "jina" in note:
        return "RSS（jina 中转）"
    return "RSS 直连"


def build(rows):
    by_date = collections.defaultdict(list)
    for r in rows:
        by_date[(r.get("added") or "未知").strip()].append(r)
    total = len(rows)
    st = collections.Counter((r.get("status") or "").strip() for r in rows)
    ch = collections.Counter(channel(r) for r in rows)

    lines = ["# 信息源台账快照", "",
             "本文件由 `scripts/sources_log.py` 从 `sources/registry.tsv` 自动生成，"
             "**不要手改**；台账是唯一权威。", "",
             "## 总量", "",
             "| 项 | 数 |", "| --- | --- |",
             "| 信息源总数 | %d |" % total,
             "| 在用 active | %d |" % st.get("active", 0),
             "| 暂停 paused | %d |" % st.get("paused", 0),
             "| 停用 dropped | %d |" % st.get("dropped", 0), "",
             "## 按取数通道", "",
             "| 通道 | 源数 |", "| --- | --- |"]
    for k, v in ch.most_common():
        lines.append("| %s | %d |" % (k, v))
    # 历史体检报告索引（sources/reports/*.csv 是某一次的全量体检快照，
    # 与上面的滚动台账历史互补：那些回答"当时哪些能用"，这里回答"什么时候加了什么"）
    rep = os.path.join(ROOT, "sources", "reports")
    if os.path.isdir(rep):
        lines += ["", "## 历史体检报告（一次性快照）", "",
                  "| 文件 | 数据行 |", "| --- | --- |"]
        for fn in sorted(os.listdir(rep)):
            if not fn.endswith(".csv"):
                continue
            try:
                n = max(0, sum(1 for _ in open(os.path.join(rep, fn), encoding="utf-8-sig")) - 1)
            except Exception:
                n = 0
            lines.append("| `sources/reports/%s` | %d |" % (fn, n))
        lines.append("")
        # 把最新一次全量判定摊开，两类信息合并在同一份文件里：
        # 上面的"新增历史"回答"哪天加了什么"，这里回答"这些体检当天哪些能用"。
        cands = sorted(f for f in os.listdir(rep)
                       if f.endswith(".csv") and "全量判定" in f)
        if cands:
            latest = cands[-1]
            try:
                with open(os.path.join(rep, latest), encoding="utf-8-sig") as fh:
                    rows2 = list(csv.DictReader(fh))
                dist = collections.Counter((x.get("判定") or "").strip() for x in rows2)
                ok = sum(v for k, v in dist.items() if k.startswith("可用"))
                lines += ["### 最新一次全量体检：%s" % latest, "",
                          "共 %d 个源，可用 %d 个（%.0f%%）。" % (
                              len(rows2), ok, 100.0 * ok / max(1, len(rows2))), "",
                          "| 判定 | 源数 |", "| --- | --- |"]
                for k, v in dist.most_common():
                    lines.append("| %s | %d |" % (k or "（空）", v))
                lines.append("")
            except Exception:
                pass

    lines += ["", "## 新增历史（按日期倒序）", ""]

    for date in sorted(by_date, reverse=True):
        items = by_date[date]
        lines.append("### %s · 新增 %d 个" % (date, len(items)))
        lines.append("")
        lines.append("| id | 名称 | 分类 | 通道 | 状态 |")
        lines.append("| --- | --- | --- | --- | --- |")
        for r in sorted(items, key=lambda x: x["id"]):
            name = (r.get("name_en") or "").strip()
            cn = (r.get("name_cn") or "").strip()
            label = "%s（%s）" % (name, cn) if name and cn else (name or cn)
            lines.append("| `%s` | %s | %s | %s | %s |" % (
                r["id"], label, (r.get("category") or "").strip(),
                channel(r), STATUS_CN.get((r.get("status") or "").strip(), r.get("status") or "")))
        lines.append("")
    return "\n".join(lines) + "\n"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--stdout", action="store_true")
    a = ap.parse_args()
    rows = list(csv.DictReader(open(REG, encoding="utf-8"), delimiter="\t"))
    text = build(rows)
    if a.stdout:
        print(text)
        return
    with open(OUT, "w", encoding="utf-8") as fh:
        fh.write(text)
    print("写好 %s（%d 源）" % (os.path.relpath(OUT, ROOT), len(rows)))


if __name__ == "__main__":
    main()