#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""回归：RepoWatch 滚动日报只能发最近一天（2027-01-01 事故 BUG-20270101-02）。

事故：2027-01-01 那本书里一次进了 12-13~01-01 共 20 天日报。两个原因：
  1) patch_window.py 的源日期水位被 force 开关关掉，force/补发通道整块跳过水位；
  2) 私仓容器里没有 article_dedup.py，_ke_dedup 恒为 None，水位块一次都没生效。

本文件守三件事：水位判定本身对；记账水位只前推；上面两处不许再回退。
"""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

import article_dedup as ad  # noqa: E402


def _daily(day):
    return "https://repowatch.top/reports/daily/%s" % day


def test_all_days_at_or_before_watermark_blocked():
    wms = {"repowatch.top": {"last_sent_date": "2027-01-01", "updated_epoch": 0}}
    days = ["2026-12-13", "2026-12-20", "2026-12-25", "2026-12-31", "2027-01-01"]
    kept = [d for d in days if ad.source_watermark_allows(_daily(d), "", wms)]
    assert kept == [], "已发日期及更早的日报必须全拦掉，实际放行：%s" % kept


def test_only_newer_day_passes():
    wms = {"repowatch.top": {"last_sent_date": "2026-12-29"}}
    assert ad.source_watermark_allows(_daily("2026-12-30"), "", wms) is True
    assert ad.source_watermark_allows(_daily("2026-12-29"), "", wms) is False
    assert ad.source_watermark_allows(_daily("2026-12-28"), "", wms) is False


def test_fail_open_for_unknown_and_malformed():
    wms = {"repowatch.top": {"last_sent_date": "2027-01-01"}}
    assert ad.source_watermark_allows("https://example.com/a", "", wms) is True
    assert ad.source_watermark_allows(_daily("2026-12-01"), "", None) is True
    assert ad.source_watermark_allows(_daily("2026-12-01"), "", {"repowatch.top": {}}) is True
    assert ad.source_watermark_allows("", "", wms) is True


def test_identity_reads_issue_date_from_url():
    assert ad.source_report_identity(_daily("2026-12-18")) == ("repowatch.top", "2026-12-18")
    assert ad.source_report_identity(
        "https://www.repowatch.top/reports/weekly/2026-12-20?from=rss")[1] == "2026-12-20"
    assert ad.source_report_identity("https://github.com/trending") == ("", "")


def test_watermark_merge_only_advances():
    wms = {"repowatch.top": {"last_sent_date": "2026-12-25"}}
    out = ad.merge_source_watermarks(wms, [
        {"url": _daily("2026-12-20")},          # 旧于水位：不动
        {"url": _daily("2026-12-30")},          # 新：推进
        {"url": "https://github.com/trending"}, # 未知源：忽略
        {"title": "无 URL"},                     # 畸形：忽略
    ], now=123.0)
    assert out["repowatch.top"]["last_sent_date"] == "2026-12-30"
    assert out["repowatch.top"]["updated_epoch"] == 123.0
    assert list(out) == ["repowatch.top"]


def test_watermark_not_disabled_on_force_channel():
    src = open(os.path.join(ROOT, "scripts", "patch_window.py"), encoding="utf-8").read()
    assert "_ke_force_ledger" not in src, "force/补发通道不许再关掉源日期水位"
    assert "__force_window_no_ledger__" not in src


def test_ledger_writes_source_watermarks():
    src = open(os.path.join(ROOT, "scripts", "ledger_after.py"), encoding="utf-8").read()
    assert "merge_source_watermarks" in src
    assert "source_watermarks" in src


if __name__ == "__main__":
    import traceback
    ok = fail = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                ok += 1
            except Exception:
                fail += 1
                print("FAIL %s" % name)
                traceback.print_exc()
    print("%d passed, %d failed" % (ok, fail))
    sys.exit(1 if fail else 0)
