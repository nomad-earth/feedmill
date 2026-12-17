#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""投递前自检：按每个源的「feed 自带正文字数」自动决定抓取模式。

背景：KindleEar 里 isfulltext=1 的真实语义是 use_embedded_content=True
（只用 feed 自带内容，不抓原页面）。很多 RSS 只给几十字导语，
于是 Kindle 上只剩一个标题。
本脚本在投递前跑一遍：
  - feed 自带内容平均 >= RICH：保持 1（用自带内容，快且原排版好）
  - 否则置 0（让 calibre 抓原页面 + 自动清洗出正文）
  - 条目数过多（> MAX_ITEMS）的源不翻 0，避免投递时间爆炸
"""
import os, re, sqlite3, urllib.request, xml.etree.ElementTree as ET

RICH = 220          # 平均正文字数达到这个就认为 feed 自带内容够用

# 这几个源必须保持「用自带内容」，原因各不相同：
#  73 新趣集      —— 正文由 capture_feed.py 抓产品页补全后写进归档，再抓页面反而更差
# 110（某地方新闻源）——原站封锁机房 IP，calibre 抓不到；正文待归档侧补全
# 111 OPC 同行社   —— 链接是「列表页#锚点」，抓原页面拿不到东西
KEEP_EMBEDDED = {
    73: "新趣集：归档已补全正文",
    110: "某地方新闻源：原站封机房IP",
    111: "OPC：链接为列表页锚点",
    58: "掘金本周最热：抓原页面反而更短（实测 217→135 字）",
    84: "OSCHINA：抓原页面反而更短（实测 315→102 字）",
    78: "某财经源：归档已补全正文；calibre 提取器在其页面上失败",
}
MAX_ITEMS = 250     # 条目太多、翻 0 会拖慢投递的源保持原样
UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "Chrome/120.0 Safari/537.36")
HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DB = os.environ.get("KINDLEEAR_DB", os.path.join(HERE, "data", "kindleear.db"))
FEEDS = os.environ.get("KINDLEEAR_FEEDS", os.path.join(HERE, "feeds"))


def txt(h):
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", h or "")).strip()


def stats(xml_text):
    try:
        root = ET.fromstring(xml_text.lstrip())
    except Exception:
        return None
    lens = []
    for it in root.iter("item"):
        d = txt(it.findtext("description") or "")
        ce = [c for c in it.iter() if "encoded" in c.tag]
        e = txt(ce[0].text or "") if ce else ""
        lens.append(max(len(d), len(e)))
    ns = "{http://www.w3.org/2005/Atom}"
    for en in root.iter(ns + "entry"):
        d = txt(en.findtext(ns + "summary") or "")
        e = txt(en.findtext(ns + "content") or "")
        lens.append(max(len(d), len(e)))
    if not lens:
        return None
    return len(lens), sum(lens) / len(lens)


def load(url, timeout=25):
    m = re.match(r"http://127\.0\.0\.1:8123/(.*)\.xml", url)
    if m:
        p = os.path.join(FEEDS, m.group(1) + ".xml")
        if not os.path.exists(p):
            return None
        return stats(open(p, encoding="utf-8").read())
    req = urllib.request.Request(url, headers={"User-Agent": UA,
        "Accept": "application/rss+xml, application/xml, text/xml, */*"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return stats(r.read().decode("utf-8", "ignore"))


def main():
    # 先照信息源台账把订阅库对齐（sources/registry.tsv 是唯一权威）。
    # 放在这里是因为它在投递前必跑，且本来就动同一个库；台账没变就是空跑。
    try:
        import apply_sources
        apply_sources.main()
    except SystemExit:
        pass
    except Exception as e:
        print("[apply_sources] 台账同步失败，按现状继续：%r" % (e,))
    con = sqlite3.connect(DB)
    rows = con.execute("select id,title,url,isfulltext from recipe where type_='custom' order by id").fetchall()
    changed, kept = 0, 0
    for rid, title, url, full in rows:
        try:
            s = load(url)
        except Exception as e:
            print("  ? %-22s 抓不到源，保持 isfulltext=%d (%s)" % (title[:22], full, type(e).__name__))
            continue
        if not s:
            print("  ? %-22s 无条目，保持 isfulltext=%d" % (title[:22], full))
            continue
        n, avg = s
        if rid in KEEP_EMBEDDED:
            want = 1
            if want != full:
                con.execute("update recipe set isfulltext=1 where id=?", (rid,))
                changed += 1
                print("  * %-22s 强制回 isfulltext=1（%s）" % (title[:22], KEEP_EMBEDDED[rid]))
            else:
                kept += 1
            continue
        if avg >= RICH:
            want = 1
        elif n > MAX_ITEMS:
            want = 1
            print("  ! %-22s 平均 %d 字但 %d 条，条目过多不翻全文抓取" % (title[:22], avg, n))
        else:
            want = 0
        if want != full:
            con.execute("update recipe set isfulltext=? where id=?", (want, rid))
            changed += 1
            print("  * %-22s 平均 %4d 字 / %3d 条 -> isfulltext=%d" % (title[:22], avg, n, want))
        else:
            kept += 1
    con.commit()
    print("---- 全文模式自检：调整 %d 个，不变 %d 个" % (changed, kept))
    con.close()


if __name__ == "__main__":
    main()
