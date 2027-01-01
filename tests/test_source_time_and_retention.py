#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""回归：源时间取首发日 + 已发身份保留 30 天（2027-01-01 旧期重复投递事故）。

每个断言都对着那次事故的一个成因，改回去就会红：
  1. capture_feed.parse_items 必须取 Atom 的 published（首发），不能取 updated；
  2. ledger_after 的账本保留期必须是 720 小时起步，且不许被环境变量调低；
  3. repeat_audit 必须能把「同一链接出现在两本书里」判成重复。
"""
import importlib.util
import json
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _load(name):
    path = os.path.join(ROOT, "scripts", name + ".py")
    spec = importlib.util.spec_from_file_location("regr_" + name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


ATOM = """<?xml version="1.0" encoding="utf-8"?>
<feed xmlns="http://www.w3.org/2005/Atom">
  <title>阮一峰的网络日志</title>
  <updated>2026-12-31T08:12:58Z</updated>
  <entry>
    <title>科技爱好者周刊（第 425 期）：数学末日</title>
    <link href="http://www.ruanyifeng.com/blog/2026/12/weekly-issue-425.html"/>
    <published>2026-12-25T00:21:46Z</published>
    <updated>2026-12-31T08:12:58Z</updated>
    <content type="html">正文</content>
  </entry>
  <entry>
    <title>只有 updated 的条目</title>
    <link href="http://example.com/only-updated"/>
    <updated>2026-12-30T01:02:03Z</updated>
    <content type="html">正文</content>
  </entry>
</feed>
"""

RSS = """<?xml version="1.0" encoding="utf-8"?>
<rss version="2.0"><channel><title>t</title>
<item><title>一篇</title><link>http://example.com/a</link>
<pubDate>Fri, 25 Dec 2026 08:21:46 +0800</pubDate><description>x</description></item>
</channel></rss>
"""


def test_atom_uses_published_not_updated():
    cf = _load("capture_feed")
    items = {it["link"]: it for it in cf.parse_items(ATOM)}
    got = items["http://www.ruanyifeng.com/blog/2026/12/weekly-issue-425.html"]["pubDate"]
    assert got.startswith("2026-12-25"), "取到的是 updated（%s），旧期会因此复活" % got


def test_atom_falls_back_to_updated_when_no_published():
    cf = _load("capture_feed")
    items = {it["link"]: it for it in cf.parse_items(ATOM)}
    assert items["http://example.com/only-updated"]["pubDate"] == "2026-12-30T01:02:03Z"


def test_rss_pubdate_untouched():
    cf = _load("capture_feed")
    items = cf.parse_items(RSS)
    assert items and items[0]["pubDate"].startswith("Fri, 25 Dec 2026")


def test_source_order_published_before_updated():
    """顺序断言：两仓同步时有人改回 updated 优先，这里立刻红。"""
    src = open(os.path.join(ROOT, "scripts", "capture_feed.py"), encoding="utf-8").read()
    a = src.find('entry.findtext(ns + "published")')
    b = src.find('entry.findtext(ns + "updated")', a)
    assert a != -1 and b != -1 and a < b


def test_ledger_keep_hours_floor_is_720():
    src = open(os.path.join(ROOT, "scripts", "ledger_after.py"), encoding="utf-8").read()
    assert re.search(r"^LEDGER_KEEP_MIN_HOURS\s*=\s*720", src, re.M), "保留期下限丢了"
    assert re.search(r"KEEP_HOURS\s*=\s*max\(\s*LEDGER_KEEP_MIN_HOURS", src), "max() 兜底丢了"


def test_repeat_audit_detects_cross_issue_duplicate():
    ra = _load("repeat_audit")
    rows = [
        {"day": "2026-12-26", "url": "http://x/425", "title": "第425期", "source": "s", "date": ""},
        {"day": "2027-01-01", "url": "http://x/425", "title": "第425期", "source": "s", "date": ""},
        {"day": "2027-01-01", "url": "http://x/426", "title": "第426期", "source": "s", "date": ""},
    ]
    cross, inner = ra.audit(rows)
    assert len(cross) == 1 and cross[0]["url"] == "http://x/425", cross
    assert inner == []


def test_repeat_audit_detects_same_issue_duplicate():
    ra = _load("repeat_audit")
    rows = [
        {"day": "2026-12-26", "url": "http://x/425", "title": "t", "source": "a", "date": ""},
        {"day": "2026-12-26", "url": "http://x/425", "title": "t", "source": "b", "date": ""},
    ]
    cross, inner = ra.audit(rows)
    assert cross == [] and len(inner) == 1 and inner[0]["count"] == 2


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
