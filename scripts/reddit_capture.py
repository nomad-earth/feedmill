#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Reddit 子版 → 归档 feed（含评论区）。

官方 RSS 2026-11 已停、官方 API 2026-10-31 起不再接受新申请，且 reddit.com 对机房 IP
整段 403（Actions 出口实测 old./www. 的 .json 全 Blocked）。唯一云端可用通道是社区归档
Arctic Shift（arctic-shift.photon-reddit.com），帖子与评论都能取。

它自带的 format=rss 只能给帖子正文，评论区拿不到，而 Reddit 的价值主要在下面对话，
所以这里走 JSON 自己拼：帖子正文 + 评论区按赞数取前 N 条（带层级）。

产物：feeds/reddit_<sub>.xml（标准 RSS 2.0，capture_feed 与 KindleEar 都当普通 feed 用）。
台账里对应行的 live_feed 留空——这类源由本脚本预生成，不归 capture_feed 抓。

用法：
    python3 scripts/reddit_capture.py                 # 按 sources/reddit.txt 全部跑
    python3 scripts/reddit_capture.py --sub programming # 只跑一个
"""
import argparse
import html
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from email.utils import format_datetime
from xml.sax.saxutils import escape

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.environ.get("KE_REPO_ROOT") or os.path.dirname(HERE)
OUT_DIR = os.environ.get("KE_FEED_DIR") or os.path.join(ROOT, "feeds")
LIST = os.path.join(ROOT, "sources", "reddit.txt")
API = "https://arctic-shift.photon-reddit.com/api"
UA = "kindleear-reddit/1.0 (kindle archive; contact via github)"

HOURS = 72          # 只取最近多久的帖子
POST_LIMIT = 100    # 每个子版一次最多取多少帖
MIN_SELFTEXT = 200  # 正文短于这个字数的是外链/水帖，直接跳过
MIN_AGE_H = 3       # 太新的帖子评论还没进归档，跳过（实测 3 小时前的帖子常见 0 条评论）
TOP_COMMENTS = 6    # 每帖附几条高赞评论
MAX_PER_DAY = 8     # 所有子版合计每天最多新入库几帖（总量制：加板块不会把书撑大）
MAX_PER_SUB = 3     # 单个子版每天的上限，防止一个板块吃光总预算
MIN_COMMENT = 40    # 评论短于这个字数不带（"这"、"同问"之类）
CAP = 60            # 归档最多保留多少帖
KEEP_DAYS = 30      # 归档保留多少天


def log(msg):
    print(msg, flush=True)


def api_get(path, params, tries=4):
    """422 多半是服务器「Timeout. Maybe slow down a bit」，重试即可。"""
    qs = "&".join("%s=%s" % (k, v) for k, v in params.items())
    url = "%s/%s?%s" % (API, path, qs)
    last = None
    for i in range(tries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA})
            return json.loads(urllib.request.urlopen(req, timeout=60).read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", "replace")[:120]
            last = "%s %s" % (e.code, body.strip())
            time.sleep(3 + 3 * i)
        except Exception as e:  # 网络抖动
            last = str(e)[:120]
            time.sleep(3 + 3 * i)
    log("    ! %s 查询失败：%s" % (path, last))
    return {"data": []}


def fetch_posts(sub, hours=HOURS, limit=POST_LIMIT):
    after = int(time.time()) - int(hours * 3600)
    d = api_get("posts/search", {"subreddit": sub, "limit": limit,
                                 "sort": "desc", "after": after}) or {}
    return d.get("data") or []


def walk_comments(nodes, depth=0, out=None):
    """树里子评论挂在 data.replies（Reddit 原样结构），不是 children。"""
    out = out if out is not None else []
    for n in nodes:
        if not isinstance(n, dict) or n.get("kind") != "t1":
            continue
        d = n.get("data") or {}
        out.append((depth, d))
        rep = d.get("replies")
        if isinstance(rep, dict):
            walk_comments(rep.get("data", {}).get("children") or [], depth + 1, out)
    return out


def fetch_comments(post_id, top=TOP_COMMENTS, min_len=MIN_COMMENT):
    d = api_get("comments/tree", {"link_id": "t3_" + post_id, "limit": 200,
                                  "start_breadth": 100, "start_depth": 20,
                                  "md2html": "true"}) or {}
    flat = walk_comments(d.get("data") or [])
    picked = [c for _, c in flat if len((c.get("body") or "")) >= min_len]
    picked.sort(key=lambda c: -(c.get("score") or 0))
    return picked[:top], len(flat)


def body_html(c):
    h = c.get("body_html")
    if h:
        # arctic shift 的 body_html 是完整 div，去掉外层容器交给 Kindle 自己排
        return re.sub(r'^\s*<div class="md">|</div>\s*$', "", h.strip())
    return "<p>" + html.escape(c.get("body") or "").replace("\n", "<br/>") + "</p>"


def render_post(post, comments, total_comments):
    parts = []
    text = (post.get("selftext") or "").strip()
    if text:
        parts.append("<p>" + html.escape(text).replace("\n\n", "</p><p>").replace("\n", "<br/>") + "</p>")
    else:
        parts.append('<p>（外链帖，正文在原文：%s）</p>' % html.escape(post.get("url") or ""))
    if comments:
        parts.append("<hr/><h4>评论区 · 高赞 %d 条（归档共 %d 条）</h4>" % (len(comments), total_comments))
        for c in comments:
            parts.append(
                '<blockquote><p><b>%s</b> · %s 赞</p>%s</blockquote>'
                % (html.escape(c.get("author") or "?"), c.get("score") or 0, body_html(c)))
    else:
        parts.append("<hr/><p><i>评论区暂无归档评论</i></p>")
    parts.append('<p><a href="%s">原帖</a></p>'
                 % html.escape("https://www.reddit.com" + (post.get("permalink") or "")))
    return "".join(parts)


def item_xml(post, comments, total_comments):
    link = "https://www.reddit.com" + (post.get("permalink") or "")
    ts = datetime.fromtimestamp(post.get("created_utc") or time.time(), tz=timezone.utc)
    title = "%s" % (post.get("title") or "(untitled)")
    desc = render_post(post, comments, total_comments)
    return (
        "    <item>\n"
        "      <title>%s</title>\n"
        "      <link>%s</link>\n"
        "      <guid isPermaLink=\"true\">%s</guid>\n"
        "      <pubDate>%s</pubDate>\n"
        "      <author>%s</author>\n"
        "      <description><![CDATA[%s]]></description>\n"
        "    </item>\n"
        % (escape(title), escape(link), escape(link), format_datetime(ts),
           escape("u/" + (post.get("author") or "?")), desc)
    )


def load_existing(path):
    """只取 link 与 title/pubDate，够去重和排序；正文不重新解析（下次自然会刷新）。"""
    if not os.path.exists(path):
        return []
    raw = open(path, encoding="utf-8").read()
    out = []
    for m in re.finditer(r"<item>(.*?)</item>", raw, re.S):
        blk = m.group(1)
        def field(tag):
            mm = re.search(r"<%s[^>]*>(.*?)</%s>" % (tag, tag), blk, re.S)
            return mm.group(1) if mm else ""
        out.append({"link": html.unescape(field("link")), "block": m.group(0)})
    return out


def merge(sub, new_blocks, cap=CAP, keep_days=KEEP_DAYS):
    path = os.path.join(OUT_DIR, "reddit_%s.xml" % sub)
    old = load_existing(path)
    old_links = {it["link"] for it in old}
    seen, blocks = set(), []
    for b in new_blocks:
        link = re.search(r"<link>(.*?)</link>", b, re.S).group(1)
        if link in seen:
            continue
        seen.add(link)
        blocks.append(b)
    added = sum(1 for b in blocks
                if html.unescape(re.search(r"<link>(.*?)</link>", b, re.S).group(1)) not in old_links)
    for it in old:
        if it["link"] in seen:
            continue
        blocks.append(it["block"])
    # 只留最近 keep_days 条，cap 兜底
    cutoff = time.time() - keep_days * 86400
    kept = []
    for b in blocks:
        mm = re.search(r"<pubDate>(.*?)</pubDate>", b)
        ts = 0
        if mm:
            try:
                from email.utils import parsedate_to_datetime
                ts = parsedate_to_datetime(mm.group(1)).timestamp()
            except Exception:
                ts = 0
        if ts and ts < cutoff:
            continue
        kept.append(b)
    kept = kept[:cap]
    xml = ('<?xml version="1.0" encoding="UTF-8"?>\n<rss version="2.0">\n  <channel>\n'
           "    <title>r/%s</title>\n    <link>https://www.reddit.com/r/%s/</link>\n"
           "    <description>Reddit r/%s（Arctic Shift 归档，含评论区）</description>\n"
           % (sub, sub, sub)
           + "".join(kept) + "  </channel>\n</rss>\n")
    os.makedirs(OUT_DIR, exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(xml)
    return path, added, len(kept)


def read_list():
    if not os.path.exists(LIST):
        return []
    subs = []
    for line in open(LIST, encoding="utf-8"):
        line = line.split("#")[0].strip()
        if line:
            subs.append(line.split()[0].lstrip("r/"))
    return subs


BUDGET = os.path.join(ROOT, "data", "reddit-budget.json")


def budget_left(sub, per_sub, total):
    """返回今天还能新入库几条（同时受单版上限与全平台总量约束）。

    工作流每 2 小时跑一次，只能按天限额；早期版本按「每版 6 条」限，
    加一个板块就等于多 6 条/天，三个板块 18 条/天，一份日报装不下。
    现在改成总量制：所有子版合计 8 条/天，单版最多 3 条。
    """
    today = time.strftime("%Y-%m-%d")
    try:
        data = json.load(open(BUDGET, encoding="utf-8"))
    except Exception:
        data = {}
    day = data.get(today, {})
    used_sub = day.get(sub, 0)
    used_total = day.get("__total__", 0)
    return max(0, min(per_sub - used_sub, total - used_total)), data, today


def budget_add(data, today, sub, n):
    data.setdefault(today, {})
    data["__date__"] = today
    if n:
        data[today][sub] = data[today].get(sub, 0) + n
        data[today]["__total__"] = data[today].get("__total__", 0) + n
    # 只留最近两天，别让状态文件无限长大
    for k in list(data.keys()):
        if k != "__date__" and k < time.strftime("%Y-%m-%d", time.localtime(time.time() - 172800)):
            data.pop(k, None)
    os.makedirs(os.path.dirname(BUDGET), exist_ok=True)
    json.dump(data, open(BUDGET, "w", encoding="utf-8"), ensure_ascii=False)


def run(sub):
    log("== r/%s" % sub)
    posts = fetch_posts(sub)
    log("   近 %dh 取到 %d 帖" % (HOURS, len(posts)))
    fresh_cut = int(time.time()) - MIN_AGE_H * 3600
    picked = [p for p in posts
              if len((p.get("selftext") or "").strip()) >= MIN_SELFTEXT
              and (p.get("created_utc") or 0) < fresh_cut]
    path_probe = os.path.join(OUT_DIR, "reddit_%s.xml" % sub)
    done = {it["link"] for it in load_existing(path_probe)}
    picked = [p for p in picked
              if "https://www.reddit.com" + (p.get("permalink") or "") not in done]
    left, bud, today = budget_left(sub, MAX_PER_SUB, MAX_PER_DAY)
    if left <= 0:
        log("   今日预算已用完（单版 %d / 全平台 %d），跳过" % (MAX_PER_SUB, MAX_PER_DAY))
        return 0, 0
    picked.sort(key=lambda p: -(len((p.get("selftext") or "").strip())))
    picked = picked[:left]
    log("   正文 ≥%d 字且满 %dh 的 %d 帖（今日剩余配额 %d，本次取 %d）"
        % (MIN_SELFTEXT, MIN_AGE_H, len(picked), left, len(picked)))
    blocks = []
    for p in picked:
        comments, total = fetch_comments(p["id"])
        blocks.append(item_xml(p, comments, total))
        log("   · %-52s 评论 %d/%d" % ((p.get("title") or "")[:52], len(comments), total))
        time.sleep(1.2)
    path, added, kept = merge(sub, blocks)
    budget_add(bud, today, sub, added)
    size = os.path.getsize(path)
    log("   → %s：新增 %d，归档 %d 条，%d KB" % (os.path.basename(path), added, kept, size // 1024))
    return added, kept


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--sub", help="只跑指定子版（逗号分隔），默认按 sources/reddit.txt")
    a = ap.parse_args()
    subs = [s.strip() for s in a.sub.split(",")] if a.sub else read_list()
    if not subs:
        log("sources/reddit.txt 里还没有子版，先跑 scripts/add_reddit.py --sub <名字>")
        return 1
    # 总量制下先跑的板块会吃掉预算，按日期轮换起点，免得后面的板块永远饿着
    if len(subs) > 1:
        k = time.localtime().tm_yday % len(subs)
        subs = subs[k:] + subs[:k]
        log("今日顺序：%s" % " → ".join("r/" + s for s in subs))
    for s in subs:
        run(s)
    return 0


if __name__ == "__main__":
    sys.exit(main())