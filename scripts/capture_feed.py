#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
feed-capture: 解决「源站 feed 只保留最近 N 条」的通用做法
====================================================
原理：高频轮询 + 本地归档（与 FreshRSS / miniflux / Inoreader 等阅读器的做法一致）。
站点的 feed 通常只挂最近 60 条（IT之家 的 60 条仅覆盖约 3 小时），
单次抓取永远只能拿到这 3 小时。但同一秒过去之后，这 60 条就会被新文章挤掉。

本脚本每 2 小时跑一次，把每次看到的条目按 link 去重后合并进本地归档 XML。
跑满 24 小时后，归档里就是过去一整天的全部文章，而不是最后一小段。

用法: python3 scripts/capture_feed.py
输出: feeds/<name>.xml  (RSS 2.0，可直接被 KindleEar / 任意阅读器订阅)
"""

import email.utils
import socket
import ssl
import inspect
import html
import os
import json
import re
import sys
import time
import urllib.error
import urllib.request
from urllib.parse import quote, urljoin, urlsplit, urlunsplit
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone

# ---- 配置 ----
# 收录标准：一次抓取覆盖不到 22 小时的源（用 scripts/probe_feeds.py 体检得出）
# cap = 单个源每天最多保留多少条，防止高流量源把 epub 撑爆
# ---- 源清单：外置（私有数据，不进公开仓）----
# 真实清单在 sources/registry.json；未提供时为空，仅能跑示例源。
# 可用 KE_SOURCES_JSON 指定其它路径（生产环境用 secrets 注入）。
import os as _os
import json as _json

SOURCES = {}
_CFG = _os.environ.get("KE_SOURCES_JSON") or _os.path.join(
    _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "sources", "registry.json")
try:
    with open(_CFG, encoding="utf-8") as _f:
        _loaded = _json.load(_f)
    if isinstance(_loaded, dict):
        SOURCES = _loaded
except Exception as _e:      # 缺失即空清单，不阻断导入
    print("[capture_feed] 源清单未加载：%s (%s)" % (_CFG, _e))

KEEP_HOURS = 48        # 归档保留时长（比 24 小时窗口多留 24 小时，
                       # 防止某次采样失败时把当天内容提前剪掉）

# ---- 无 RSS 的站点：直接从列表页抓成 feed ----
# RSSHub 没有这些栏目的路由，公共实例对我们又 403，所以自己解析列表页。
SITE_SOURCES = {
    # 政策类站点普遍没有 RSS（实测 gov.cn/nhsa/mohrss/12333 全无），这里直接抓栏目列表页，
    # 按社保/医保/户籍等关键词筛标题，只把命中的条目做成 feed。
    "shaanxi_zcjd": {
        "url": "https://rst.shaanxi.gov.cn/zcfg/zcjd/",
        "parser": "policy_shaanxi", "cn_fetch": True,
        "cap": 120,
        "keep_hours": 1440,         # 60 天：政策解读一周才一两篇
        "title": "陕西人社 · 政策解读（社保/医保/劳动）",
    },
    # 其余政策站：结构各不相同，但都能用 policy_list 通用解析（抓链接 + 就近日期 + 关键词）。
    # cn_fetch 表示走「直连 → jina → allorigins」三通道，专门对付 Actions 海外出口被墙。
    "bj_rsj_zcjd": {
        "url": "https://rsj.beijing.gov.cn/xxgk/2024zcjd/",
        "parser": "policy_list", "cn_fetch": True, "cap": 200, "keep_hours": 1440,
        "title": "北京人社 · 政策解读", "author": "北京市人社局",
        "base": "https://rsj.beijing.gov.cn/xxgk/2024zcjd/",
    },
    "zj_rlsbt_zc": {
        "url": "http://rlsbt.zj.gov.cn/col/col1389535/index.html",
        "parser": "policy_list", "cn_fetch": True, "cap": 200, "keep_hours": 2160,
        "title": "浙江人社 · 最新政策", "author": "浙江省人社厅",
        "base": "http://rlsbt.zj.gov.cn/",
    },
    "nhsa_zcjd": {
        "url": "https://www.nhsa.gov.cn/col/col105/index.html",
        "parser": "policy_list", "cn_fetch": True, "cap": 300, "keep_hours": 4320,
        "title": "国家医保局 · 政策解读", "author": "国家医保局",
        "base": "https://www.nhsa.gov.cn/",
    },
    "xa_ybj_zcfg": {
        "url": "http://ybj.xa.gov.cn/zcfg/zcfg/1.html",
        "parser": "policy_list", "cn_fetch": True, "cap": 200, "keep_hours": 1440,
        "title": "西安医保 · 政策法规", "author": "西安市医保局",
        "base": "http://ybj.xa.gov.cn/zcfg/zcfg/",
    },
    # 第三批（54 个政务域名体检后能解析出条目的其余站点，2026-12-09 实测）
    "nhsa_zcfg": {
        "url": "https://www.nhsa.gov.cn/col/col104/index.html",
        "parser": "policy_list", "cn_fetch": True, "cap": 400, "keep_hours": 4320,
        "title": "国家医保局 · 政策法规", "author": "国家医保局",
        "base": "https://www.nhsa.gov.cn/col/col104/index.html",
    },
    "hsa_gd_tzgg": {
        "url": "https://hsa.gd.gov.cn/zwdt/snkb/",
        "parser": "policy_list", "cn_fetch": True, "cap": 300, "keep_hours": 1440,
        "title": "广东医保 · 通知公告", "author": "广东省医保局",
        "base": "https://hsa.gd.gov.cn/zwdt/snkb/",
    },
    "hsa_sz_tzgg": {   # 该站 https 在 Actions 出口报 BAD_ECPOINT，只能走 http
        "url": "http://hsa.sz.gov.cn/xwzx/tzgg/index.html",
        "parser": "policy_list", "cn_fetch": True, "cap": 300, "keep_hours": 1440,
        "title": "深圳医保 · 通知公告", "author": "深圳市医保局",
        "base": "http://hsa.sz.gov.cn/xwzx/tzgg/index.html",
    },
    "rst_gxzf_zczs": {
        "url": "http://rst.gxzf.gov.cn/xwdt/zczs/",
        "parser": "policy_list", "cn_fetch": True, "cap": 200, "keep_hours": 2160,
        "title": "广西人社 · 政策知识问答", "author": "广西人社厅",
        "base": "http://rst.gxzf.gov.cn/xwdt/zczs/",
    },
    "rsj_gz_tzgg": {
        "url": "https://rsj.gz.gov.cn/zwdt/tzgg",
        "parser": "policy_list", "cn_fetch": True, "cap": 200, "keep_hours": 2160,
        "title": "广州人社 · 通知公告", "author": "广州市人社局",
        "base": "https://rsj.gz.gov.cn/zwdt/tzgg",
    },
    "xa_gov_zcjd": {
        "url": "https://www.xa.gov.cn/gk/zcfg/zcjd/1.html",
        "parser": "policy_list", "cn_fetch": True, "cap": 200, "keep_hours": 2160,
        "title": "西安市 · 政策解读", "author": "西安市人民政府",
        "base": "https://www.xa.gov.cn/gk/zcfg/zcjd/1.html",
    },
    "sh_rsj_zcjd": {
        "url": "https://rsj.sh.gov.cn/tzcjd_17351/index.html",
        "parser": "policy_list", "cn_fetch": True, "cap": 200, "keep_hours": 4320,
        "title": "上海人社 · 政策解读", "author": "上海市人社局",
        "base": "https://rsj.sh.gov.cn/tzcjd_17351/index.html",
    },
    # paulgraham.com 没有官方 RSS：站上自己声明的那个 aaronsw 抓取源停在 2023 年，
    # 新文章根本进不来。这里直接解析文章索引页，自己定 pubDate。
    "paulgraham": {
        "url": "https://www.paulgraham.com/articles.html",
        "parser": "paulgraham",
        "cap": 60,
        "title": "Paul Graham 随笔",
    },
    "xinquji": {
        "url": "https://xinquji.com/rss",
        "parser": "xinquji",
        "cap": 5000,
        "title": "新趣集",
    },
    "opc": {
        "url": "https://www.opc.community/feed.zh.xml",
        "parser": "opc",
        "cap": 5000,
        "title": "OPC 同行社 · 每日 AI 摘要",
    },
    # 中国气象局「重要天气」：无 RSS，静态栏目页，一条一天一两篇，但都是寒潮/暴雨/台风级预警。
    "cma_zhongyao": {
        "url": "https://www.cma.gov.cn/2011xwzx/2011xqxxw/2011xzytq/index.html",
        "parser": "cma_zhongyao", "cn_fetch": True,
        "cap": 200,
        "keep_hours": 1440,        # 60 天：气象稿稀疏，别被 48h 窗口剪掉
        "title": "中国气象局 · 重要天气",
        "base": "https://www.cma.gov.cn/2011xwzx/2011xqxxw/2011xzytq/",
    },
    "sznews": {
        "url": "https://news.sznews.com/node_31180.htm",
        "parser": "sznews",
        "cap": 5000,
        "title": "深圳新闻",
    },
}


def parse_sznews(html):
    """深圳新闻网「深圳新闻」栏目列表页 → 条目列表。

    页面结构：div.newslist-item > a[href=...content_数字.html]
                > div.newslist-item-title（标题）
                > div.newslist-item-publishTime（2026-11-27 07:59）
    """
    out = []
    for blk in re.findall(r'<div class="newslist-item[^"]*">(.*?)</a>\s*</div>', html, re.S):
        h = re.search(r'href="([^"]*content_\d+\.html?)"', blk)
        t = re.search(r'<div class="newslist-item-title">(.*?)</div>', blk, re.S)
        p = re.search(r'newslist-item-publishTime">\s*([\d\-: ]{10,20})', blk)
        if not (h and t):
            continue
        title = re.sub(r'<[^>]+>', '', t.group(1)).strip()
        if not title:
            continue
        dt = None
        if p:
            try:
                dt = datetime.strptime(p.group(1).strip(), "%Y-%m-%d %H:%M").replace(
                    tzinfo=timezone(timedelta(hours=8)))
            except ValueError:
                dt = None
        if dt is None:
            # 兜底：从链接路径取日期，兼容 /202611/27/ 与 /2026-12/02/ 两种写法
            m = re.search(r'/20(\d{2})-?(\d{2})/(\d{2})/', h.group(1))
            if m:
                dt = datetime(2000 + int(m.group(1)), int(m.group(2)), int(m.group(3)),
                              tzinfo=timezone(timedelta(hours=8)))
        out.append({
            "title": title,
            "link": h.group(1),
            "description": title,
            "pubDate": email.utils.format_datetime(dt) if dt else "",
            "guid": "",
            "author": "",
        })
    return out


SZNEWS_BODY_MAX = 200     # 单次最多补几篇正文（一轮抓不完就下一轮继续补）
SZNEWS_BODY_MIN = 120     # 正文少于这个汉字数视为没抓到，保留标题兜底


def sznews_body(url, timeout=20):
    """深圳新闻网文章页 → 正文 HTML 段落。

    结构：div.article-txt > div.article-content > <html><body><p>…</p>…
    后面紧跟 <!--enpproperty …--> 元数据块，要截断。
    """
    from html import unescape
    h = http_get(url, timeout=timeout)
    i = h.find('article-content')
    if i < 0:
        return ""
    seg = h[i:]
    j = seg.find('enpproperty')
    if j > 0:
        seg = seg[:j]
    ps = re.findall(r'<p[^>]*>(.*?)</p>', seg, re.S)
    out = []
    for p in ps:
        t = unescape(re.sub(r'<[^>]+>', '', p))
        t = re.sub(r'\s+', ' ', t).strip()
        if t:
            out.append('<p>%s</p>' % t)
    return "\n".join(out)


JIEMIAN_BODY_MAX = 80      # 单次最多补几篇正文，防止一轮跑太久
JIEMIAN_BODY_MIN = 80      # 正文少于这个汉字数视为没抓到，保留标题兜底
JIEMIAN_NAV = {"评论", "看评论", "分享至", "微信公众号", "赞", "收藏", "转载", "纠错"}


def jiemian_body(url, timeout=20):
    """界面新闻文章页 → 正文 HTML 段落。

    结构：div.article-content > <p>…</p>…，正文结束后是评论/分享导航块。
    calibre 的 readability 算法在该页面上提取失败（实测每篇都回退 raw html 后被丢弃），
    所以在这里直接把段落抓出来写进归档，投递端用归档内容即可。
    """
    from html import unescape
    h = http_get(url, timeout=timeout)
    i = h.find('article-content')
    if i < 0:
        return ""
    seg = h[i:]
    for marker in ('article-navbar', 'opt-comment__box', 'article-share',
                   '<footer', '相关推荐', 'article-related'):
        j = seg.find(marker)
        if j > 0:
            seg = seg[:j]
    ps = re.findall(r'<p[^>]*>(.*?)</p>', seg, re.S)
    out = []
    for p in ps:
        t = unescape(re.sub(r'<[^>]+>', '', p))
        t = re.sub(r'\s+', ' ', t).strip()
        if len(t) < 5 or t in JIEMIAN_NAV:
            continue
        out.append('<p>%s</p>' % t)
    return "\n".join(out)


def parse_opc(xml_text):
    """OPC 同行社「每日 AI 摘要」→ 条目列表。

    这个源的 feed 里 30 条共用一个 <link>（都是 /china/news 列表页），
    而 KindleEar 按 URL 去重，直接用会导致每天只剩 1 条。
    所以这里把 link 改写成每一项唯一的地址（优先喂原站 bestblogs 原文链接，
    取不到就用 guid 的片段），正文沿用 feed 自带的 content:encoded。
    """
    out = []
    for blk in re.findall(r"<item[ >](.*?)</item>", xml_text, re.S):
        t = re.search(r"<title>(.*?)</title>", blk, re.S)
        g = re.search(r"<guid[^>]*>(.*?)</guid>", blk, re.S)
        body = re.search(r"<content:encoded><!\[CDATA\[(.*?)\]\]></content:encoded>", blk, re.S)
        desc = re.search(r"<description>(.*?)</description>", blk, re.S)
        p = re.search(r"<pubDate>(.*?)</pubDate>", blk, re.S)
        if not t:
            continue
        title = re.sub(r"<[^>]+>", "", t.group(1)).strip()
        html_body = body.group(1) if body else (desc.group(1) if desc else "")
        # 优先取正文里的「查看原文」真实链接，作为唯一标识
        link = ""
        m = re.search(r'href="(https?://[^"]+)"', html_body)
        if m:
            link = m.group(1).replace("&amp;", "&")
        if not link:
            frag = (g.group(1).split("#", 1)[-1] if g and "#" in g.group(1) else "")
            link = "https://www.opc.community/china/news#" + (frag or title)
        out.append({
            "title": title,
            "link": link,
            "description": html_body,
            "pubDate": p.group(1).strip() if p else "",
            "guid": g.group(1) if g else "",
            "author": "",
        })
    return out



PG_SKIP = {"rss.html", "index.html", "articles.html", "books.html", "bn.html"}


def _pg_state_path():
    repo = REPO_ROOT
    return os.path.join(repo, "data", "paulgraham_dates.json")


def parse_paulgraham(page):
    """把文章列表页变成条目；每篇的 pubDate 用「首次发现时间」固定下来。

    这样同一篇随笔不会因为每次重抓就把日期刷成今天，也不会被 48h 归档窗过滤掉。
    首轮按名次给日期：第 1 篇=今天，第 2 篇=昨天，其余按天往前推（会落在归档窗之外，
    等于只投最新两篇，其余等以后再要）。
    """
    essays = re.findall(r'<a href="([^"]+\.html)">([^<]+)</a>', page)
    items = [(h, t.strip()) for h, t in essays if h not in PG_SKIP and t.strip()]
    path = _pg_state_path()
    state = {}
    if os.path.exists(path):
        try:
            state = json.load(open(path, encoding="utf-8"))
        except Exception:
            state = {}
    now = datetime.now().astimezone()
    out, changed = [], False
    for i, (href, title) in enumerate(items):
        link = "https://www.paulgraham.com/" + href
        d = state.get(link)
        if not d:
            dt = now - timedelta(days=i)
            d = email.utils.format_datetime(dt)
            state[link] = d
            changed = True
        out.append({"title": title, "link": link, "guid": link,
                    "description": "", "pubDate": d, "author": "Paul Graham"})
    if changed:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        json.dump(state, open(path, "w", encoding="utf-8"), ensure_ascii=False, indent=0)
    return out


POLICY_KW = ("社保", "社会保险", "医保", "医疗保险", "养老", "医疗", "户籍", "落户",
             "居住证", "灵活就业", "公积金", "异地就医", "参保", "工伤", "失业",
             "生育保险", "缴费", "退休", "劳动能力鉴定")

_POLICY_ITEM = re.compile(
    r'<li class="list-item">\s*<a[^>]*href="([^"]+)"[^>]*>\s*'
    r'<div class="text[^"]*">\s*(.*?)\s*</div>\s*'
    r'<div class="time[^"]*">\s*(20\d\d-\d\d-\d\d)\s*</div>', re.S)


def parse_policy_shaanxi(page):
    """陕西人社「政策解读」列表页 → 只保留命中关键词的条目。"""
    out = []
    for href, title, date in _POLICY_ITEM.findall(page):
        title = re.sub(r"<[^>]+>", " ", title)
        title = re.sub(r"\s+", " ", title).strip()
        if not title or not any(k in title for k in POLICY_KW):
            continue
        link = href if href.startswith("http") else urljoin("https://rst.shaanxi.gov.cn/zcfg/zcjd/", href)
        dt = datetime.strptime(date, "%Y-%m-%d").replace(hour=8, tzinfo=timezone.utc)
        out.append({"title": title, "link": link, "guid": link, "description": "",
                    "pubDate": email.utils.format_datetime(dt), "author": "陕西省人社厅"})
    return out


NAV_JUNK = ("登录注册", "全部工具", "举报该产品", "还没有人点赞", "发布者", "发布日期",
            "新趣集 是连接创新者", "今日热门", "产品管理面板")


def strip_tags(h):
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", h or "")).strip()


def fetch_xinquji_body(link):
    """新趣集的产品页正文极短（往往只有一两段产品简介），RSS 里只给 50 字导语。
    这里把页面上的正文段抓出来，补进归档。"""
    try:
        html_text = http_get(link)
    except Exception:
        return ""
    chunks = []
    for m in re.finditer(r"<p[^>]*>(.*?)</p>", html_text, re.S):
        t = strip_tags(m.group(1))
        if len(t) < 40:
            continue
        if any(k in t for k in NAV_JUNK) and "关于产品" not in t:
            continue
        # 页面把导航和正文并成了一段，正文从「关于产品」开始
        for marker in ("关于产品", "产品简介"):
            if marker in t:
                t = t.split(marker, 1)[1].strip()
                break
        else:
            if "尚未到上架时间" in t:
                t = t.split("尚未到上架时间", 1)[1]
                t = re.sub(r"^[^。！？]{0,60}?出现在首页榜单。", "", t).strip()
        # 掐掉尾部混进来的导航
        for tail in ("举报该产品", "发布者", "发布日期", "点赞用户", "分类", "标签"):
            if tail in t:
                t = t.split(tail, 1)[0].strip()
        if len(t) >= 25 and not any(k in t for k in NAV_JUNK):
            chunks.append(t)
            if sum(len(c) for c in chunks) > 1200:
                break
            if "关于产品" in m.group(1) or "产品简介" in m.group(1):
                break          # 正文段之后是「相关产品」推荐卡片，属于噪音，截断
    uniq = []
    for c in chunks:
        if c not in uniq:
            uniq.append(c)
    return "".join("<p>%s</p>" % c for c in uniq)


def parse_xinquji(xml_text):
    items = parse_items(xml_text, default_title="新趣集")
    path = os.path.join(OUT_DIR, "xinquji.xml")
    old = {}
    if os.path.exists(path):
        try:
            for it in load_archive(path):
                if it.get("link"):
                    old[it["link"]] = it.get("description") or ""
        except Exception:
            pass
    out = []
    for it in items:
        link = (it.get("link") or "").split("?")[0]
        if not link:
            continue
        body = old.get(link) or ""
        if len(strip_tags(body)) < 120:          # 旧档没有正文才去抓页面，省请求
            body = fetch_xinquji_body(link) or body
        blurb = strip_tags(it.get("description"))
        desc = body if len(strip_tags(body)) >= 120 else ("<p>%s</p>" % blurb if blurb else body)
        out.append({"title": it["title"], "link": link, "description": desc,
                    "pubDate": it.get("pubDate", ""), "guid": it.get("guid", ""),
                    "author": ""})
    return out


POLICY_EXCLUDE = ("公示名单", "拟聘", "招聘", "招录", "笔试", "面试", "成绩",
                  "招标", "中标", "采购", "成交公告", "惠民购", "抽奖",
                  "年度报表", "送达公告", "满意度调查", "征求意见", "拟聘人员")

_POLICY_A = re.compile(r'<a[^>]+href="([^"#]+)"[^>]*>(.*?)</a>', re.S)
_POLICY_DATE = re.compile(r'(20\d{2})[-/.年](\d{1,2})[-/.月](\d{1,2})')


def parse_policy_list(page, cfg=None):
    """通用政策列表解析：<a href>标题</a> 附近（后 260 字或前 160 字）能配到日期就算一条。

    政务站列表页样式五花八门（有的标题带 <span>、有的日期在 li 尾部、有的用「2026年12月9日」），
    所以不写死某一种结构：抓所有链接 → 就近找日期 → 长度门槛 → 关键词命中 → 排除公示/招聘类噪音。
    """
    cfg = cfg or {}
    kw = cfg.get("kw") or POLICY_KW
    excl = tuple(cfg.get("exclude") or POLICY_EXCLUDE)
    base = cfg.get("base") or cfg.get("url") or ""
    out, seen = [], set()
    for m in _POLICY_A.finditer(page):
        href = m.group(1)
        if href.lower().startswith(("javascript:", "#", "mailto:")):
            continue
        title = strip_tags(m.group(2))
        title = re.sub(r"\s+", " ", title).strip()
        if len(title) < 8:
            continue
        if any(k in title for k in excl):
            continue
        if not any(k in title for k in kw):
            continue
        tail = page[m.end():m.end() + 260]
        dm = _POLICY_DATE.search(tail) or _POLICY_DATE.search(page[max(0, m.start() - 160):m.start()])
        if not dm:
            continue
        try:
            y, mo, d = int(dm.group(1)), int(dm.group(2)), int(dm.group(3))
            dt = datetime(y, mo, d).replace(hour=8, tzinfo=timezone.utc)
        except ValueError:
            continue
        link = urljoin(base, href)
        if link in seen:
            continue
        seen.add(link)
        out.append({"title": title, "link": link, "guid": link, "description": "",
                    "pubDate": email.utils.format_datetime(dt),
                    "author": cfg.get("author", "")})
    return out



def parse_cma_zhongyao(body, cfg=None):
    """中国气象局「重要天气」栏目列表页 → 条目列表。

    列表页是纯静态 HTML（首页 20 条，index_1..index_4 翻页），条目结构：
        <div class="con_list_news_zt">
            <a href="./202612/t20261211_8187383.html" target=_blank>标题</a>
            <span class="hidden-xs hidden-sm">2026-12-11</span>
        </div>
    站上没有 RSS（/rss.xml 一律 302 回首页），所以只从列表页取标题+链接+日期，
    正文交给 cma_body() 逐篇补。
    """
    base = (cfg or {}).get("base") or "https://www.cma.gov.cn/2011xwzx/2011xqxxw/2011xzytq/"
    out = []
    for m in re.finditer(r'<div class="con_list_news_zt">\s*<a href="([^"]+)"[^>]*>(.*?)</a>(.*?)</div>',
                         body, re.S):
        href, title, tail = m.group(1), m.group(2), m.group(3)
        title = re.sub(r'\s+', ' ', strip_tags(title)).strip()
        if not title or not re.search(r't\d{8}_\d+\.html', href):
            continue
        dm = re.search(r'(\d{4}-\d{2}-\d{2})', tail)
        pub = None
        if dm:
            try:
                # 栏目只给日期、不给时刻。若按 00:00 入档，一篇上午发的稿
                # 到次日早班车（06:0x 建书、窗口 24h）已 30 小时，会被整源滤掉。
                # 气象局实际在上午发稿，统一按当天 10:00 入档，次日早班车仍在窗口内。
                pub = email.utils.format_datetime(
                    datetime.strptime(dm.group(1), "%Y-%m-%d").replace(
                        hour=10, tzinfo=timezone(timedelta(hours=8))))
            except ValueError:
                pub = None
        out.append({"title": title, "link": urljoin(base, href), "pubDate": pub})
    return out


def cma_body(link):
    """正文页 → 干净的 HTML 片段（段落 + 图片），图片地址改成绝对路径。"""
    page = http_get_cn(link)
    i = page.find('id="con_content"')
    if i < 0:
        return ""
    j = page.find('class="con_', i + 20)      # 正文之后紧接着是 con_ 系列区块
    seg = page[i:j if j > 0 else i + 30000]
    seg = re.sub(r'<(script|style)[^>]*>.*?</\1>', '', seg, flags=re.S)
    seg = re.sub(r'\s(?:class|style|data-[a-z-]+|needdownload|picname|oldsrc|title|width|height)="[^"]*"',
                 '', seg, flags=re.I)
    seg = re.sub(r'src="([^"]+)"', lambda m: 'src="%s"' % urljoin(link, m.group(1)), seg)
    paras = re.findall(r'<p[^>]*>.*?</p>', seg, re.S)
    if not paras:
        return ""
    txt = "".join(paras)
    txt = re.sub(r'<p[^>]*>\s*</p>', '', txt)
    return txt.strip()

PAGE_PARSERS = {"sznews": parse_sznews, "opc": parse_opc, "xinquji": parse_xinquji,
                "cma_zhongyao": parse_cma_zhongyao,
                "paulgraham": parse_paulgraham, "policy_shaanxi": parse_policy_shaanxi,
                "policy_list": parse_policy_list}


def run_parser(fn, body, cfg):
    """老解析器只收 body；新的通用/配置型解析器还要知道 base、关键词，用参数个数区分。"""
    try:
        n = len(inspect.signature(fn).parameters)
    except (TypeError, ValueError):
        n = 1
    return fn(body, cfg) if n >= 2 else fn(body)

# 数据目录根：默认取脚本所在仓库，运行时可用 KE_REPO_ROOT 指向私有数据副本
REPO_ROOT = os.environ.get("KE_REPO_ROOT") or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

FAIL_RETRY = 2         # 抓取失败重试次数
OUT_DIR = os.environ.get("KE_FEED_DIR") or os.path.join(REPO_ROOT, "feeds")

# 只能在本机住宅 IP 抓的源：云端（Actions）出口被封，抓了也是空档。
# 这些源的归档由本机脚本维护（sznews → local_sznews_capture.sh，
# Substack → local_substack_capture.sh），--all-active 必须绕开它们。
LOCAL_ONLY = {"sznews"}
UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120.0 Safari/537.36")


_RAW_CACHE = {}


def http_get(url, timeout=30):
    if url in _RAW_CACHE:
        return _RAW_CACHE[url]
    return _http_get(url, timeout)

# ---- 中国政府站取页：直连 + 两个境外中转兜底 ----
# Actions 出口是海外 IP，rst.shaanxi.gov.cn / rsj.beijing.gov.cn 这类政务站会直接封掉
# （深圳新闻网就是这样，只能在 --skip 里摘出去）。所以政务源单独走这条腿：
# 先按中文浏览器头直连，不通再依次换 r.jina.ai（可要求返回原始 HTML）和 allorigins。
# 三家拿回来的都是原始列表页，解析器不用改。
CN_HEADERS = {
    "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                   "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.6",
    "Connection": "close",
}


_CN_SSL = ssl.create_default_context()
_CN_SSL.check_hostname = False
_CN_SSL.verify_mode = ssl.CERT_NONE
try:
    _CN_SSL.set_ciphers("DEFAULT:@SECLEVEL=0")   # 兼容 TLS1.0 / 1024 位 DH 的老站
except Exception:
    pass


def _cn_direct(url, timeout=30):
    req = urllib.request.Request(url, headers=CN_HEADERS)
    with urllib.request.urlopen(req, timeout=timeout, context=_CN_SSL) as r:
        raw = r.read()
    for enc in ("utf-8", "gb18030"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="ignore")


def _cn_jina(url, timeout=45):
    req = urllib.request.Request("https://r.jina.ai/" + url, headers=dict(CN_HEADERS,
        **{"X-Return-Format": "html", "X-Timeout": "30"}))
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode("utf-8", errors="ignore")


def _cn_allorigins(url, timeout=45):
    q = "https://api.allorigins.win/raw?url=" + quote(url, safe="")
    req = urllib.request.Request(q, headers=CN_HEADERS)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode("utf-8", errors="ignore")


_IPV4_ON = [False]
_ORIG_GAI = [None]


def _force_ipv4(on=True):
    """Actions 出口没有 IPv6，而这些政务站几乎都有 AAAA 记录。
    不掐掉 IPv6，urllib 会先撞上 [Errno 101] Network is unreachable——陕西人社那次就是这么挂的。"""
    if on and not _IPV4_ON[0]:
        _ORIG_GAI[0] = socket.getaddrinfo
        def gai(host, port, family=0, type=0, proto=0, flags=0):
            return _ORIG_GAI[0](host, port, socket.AF_INET, type, proto, flags)
        socket.getaddrinfo = gai
        _IPV4_ON[0] = True


def http_get_cn(url, timeout=30):
    """政务站取页：直连 → jina → allorigins，任一成功即返回。"""
    errs = []
    _force_ipv4(True)
    for tag, fn in (("直连", _cn_direct), ("jina", _cn_jina),
                    ("allorigins", _cn_allorigins)):
        try:
            html = fn(url, timeout)
            if html and len(html) > 1500 and "<a" in html:
                if tag != "直连":
                    print("      ↺ 取页通道回退：%s" % tag)
                return html
            errs.append("%s 内容过短(%d 字节)" % (tag, len(html or "")))
        except Exception as e:
            errs.append("%s %s" % (tag, str(e)[:70]))
    raise RuntimeError("政务站取页失败：" + "；".join(errs))


# 被源站风控拦掉（403/405/429）时改用的完整浏览器请求头。
# 实测 Guardian / Slashdot / Science Based Medicine / New Scientist 在 Actions 出口
# 用这套头能读到，用精简头会被判成爬虫。
BROWSER_HEADERS = {
    "User-Agent": ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
                   "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"),
    "Accept": ("application/rss+xml,application/atom+xml,application/xml;q=0.9,"
               "text/xml;q=0.8,*/*;q=0.7"),
    "Accept-Language": "en-US,en;q=0.9,zh-CN;q=0.8",
    "Connection": "close",
}


# ---- 风控源兜底：r.jina.ai 中转 ----
# Substack / Medium 对 GitHub 机房 IP 是「时通时封」：同一地址 11:38 拿到 200，
# 11:58 的下一轮全量就 403。实测 r.jina.ai 从 Actions 代取同一 feed 稳定 200，
# 且加 X-Return-Format: html 时原样返回 XML，解析器无需改动。
# 只对命中的域名走这条腿，避免把 250 个源的失败都甩给 jina（免费额度约 20 次/分钟）。
JINA_HOSTS = ("substack.com", "medium.com")
JINA_URLS = set()          # 由台账/config 显式登记的额外地址


def _needs_jina(url):
    if url in JINA_URLS:
        return True
    host = urlsplit(url).netloc.lower()
    return any(host == h or host.endswith("." + h) for h in JINA_HOSTS)


def _jina_get(url, timeout=60):
    # 别冒充浏览器：jina 对「假 Chrome UA」直接 403，对空 UA / 普通标识放行。
    req = urllib.request.Request("https://r.jina.ai/" + url, headers={
        "User-Agent": "kindleear-feed-capture/1.0",
        "X-Return-Format": "html",
        "Accept": "*/*",
    })
    for attempt in (1, 2):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read()
        except urllib.error.HTTPError as exc:
            if exc.code != 429 or attempt == 2:
                raise
            time.sleep(10)


def _http_get(url, timeout=30):
    req = urllib.request.Request(url, headers={
        "User-Agent": UA,
        "Accept": "application/rss+xml, application/xml, text/xml, */*",
    })
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read()
    except urllib.error.HTTPError as exc:
        if exc.code not in (403, 405, 406, 429):
            raise
        # 先退避，再换浏览器头重试一次：429 是限流，403 多是 UA 风控
        time.sleep(3 if exc.code == 429 else 1)
        req2 = urllib.request.Request(url, headers=BROWSER_HEADERS)
        try:
            with urllib.request.urlopen(req2, timeout=timeout) as r:
                raw = r.read()
        except urllib.error.HTTPError:
            if not _needs_jina(url):
                raise
            raw = _jina_get(url)
    except urllib.error.URLError:
        if not _needs_jina(url):
            raise
        raw = _jina_get(url)
    # 兼容 gb18030 编码的老站
    for enc in ("utf-8", "gb18030"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="ignore")


def parse_items(xml_text, default_title="untitled"):
    """把 RSS/Atom 解析成 [{title, link, description, pubDate}]"""
    out = []
    try:
        root = ET.fromstring(xml_text.lstrip())
    except ET.ParseError as e:
        raise ValueError("XML 解析失败: %s" % e)

    # RSS 2.0 / RSS 1.0(RDF)：按本地名匹配，兼容带命名空间的 item
    def _child(node, names):
        for c in node:
            if c.tag.split("}")[-1] in names:
                return (c.text or "").strip()
        return ""

    for it in root.iter():
        if it.tag.split("}")[-1] != "item":
            continue
        d = {t: _child(it, {t}) for t in
             ("title", "link", "description", "guid", "pubDate", "author")}
        if not d["pubDate"]:
            d["pubDate"] = _child(it, {"date"})          # dc:date（RSS 1.0 / RDF）
        if not d["description"]:
            d["description"] = _child(it, {"encoded", "summary", "content"})
        else:
            # Substack / Medium 这类源：<description> 只放一句副标题，
            # 正文在 <content:encoded>。谁长用谁，否则 Kindle 上只剩标题。
            enc = _child(it, {"encoded", "summary", "content"})
            if len(re.sub(r"<[^>]+>", "", enc)) > len(re.sub(r"<[^>]+>", "", d["description"])):
                d["description"] = enc
        if not d["link"]:
            d["link"] = d["guid"] or (it.get("{http://www.w3.org/1999/02/22-rdf-syntax-ns#}about") or "")
        if not d["title"]:
            d["title"] = default_title
        out.append(d)

    # Atom
    ns = "{http://www.w3.org/2005/Atom}"
    for entry in root.iter(ns + "entry"):
        d = {"guid": "", "author": ""}
        d["title"] = (entry.findtext(ns + "title") or "").strip()
        link_el = entry.find(ns + "link")
        d["link"] = (link_el.get("href") if link_el is not None else "") or ""
        d["description"] = (entry.findtext(ns + "content")
                            or entry.findtext(ns + "summary") or "").strip()
        d["pubDate"] = (entry.findtext(ns + "updated")
                        or entry.findtext(ns + "published") or "").strip()
        if d["link"]:
            out.append(d)
    return out


def parse_time(s):
    """尽量把各种时间格式统一成 aware datetime(UTC)"""
    s = (s or "").strip()
    if not s:
        return None
    # RFC 822 (RSS 常见): Fri, 27 Nov 2026 03:11:00 +0800
    try:
        dt = email.utils.parsedate_to_datetime(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except Exception:
        pass
    # ISO 8601 (Atom 常见)
    for fmt in ("%Y-%m-%dT%H:%M:%S%z", "%Y-%m-%dT%H:%M:%SZ", "%Y-%m-%d %H:%M:%S"):
        try:
            dt = datetime.strptime(s.replace("Z", "+0000") if fmt.endswith("%z") else s, fmt)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt.astimezone(timezone.utc)
        except Exception:
            continue
    return None


def load_archive(path):
    if not os.path.exists(path):
        return []
    try:
        with open(path, encoding="utf-8") as f:
            return parse_items(f.read())
    except Exception as e:
        print("  ! 归档读取失败，按空档处理: %s" % e)
        return []


_URL_SAFE_PATH = "/%:@&=+$,;~-._!*'()"
_URL_SAFE_QUERY = "=&%:+,;~-._!*'()/?:@$"
_HREF_RE = re.compile(r'href="([^"]*)"')


def sanitize_url(u):
    """把不能进 URL 的字符清掉。

    calibre 解析文章链接时会对 netloc 做 NFKC 归一化，遇到全角括号、
    中文标点（如 'ofd.quirekit.com）：'）直接抛 ValueError 让整本书失败
    （2026-12-03 10:57 那次就是这样没发出去）。这里统一：netloc 只留
    合法字符，path/query 里的非 ASCII 一律百分号编码。
    """
    if not u:
        return u
    u = u.strip()
    if u.startswith(("/", "#", "mailto:", "tel:")):
        return u
    try:
        sp = urlsplit(u)
    except Exception:
        return ""
    if not sp.scheme or sp.scheme not in ("http", "https"):
        return ""
    host = sp.netloc.split("@")[-1].split(":")[0]
    if any(ord(c) > 127 for c in host):
        return ""  # 中文域名/带全角标点的垃圾链接，直接丢弃
    if not re.match(r"^[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)+$", host):
        return ""
    netloc = re.sub(r"[^A-Za-z0-9.\-_:\[\]@]", "", sp.netloc)
    path = quote(sp.path, safe=_URL_SAFE_PATH)
    query = quote(sp.query, safe=_URL_SAFE_QUERY)
    frag = quote(sp.fragment, safe=_URL_SAFE_QUERY)
    return urlunsplit((sp.scheme, netloc, path, query, frag))


def sanitize_html_links(html):
    """清洗正文里所有 href，避免 calibre 在 build 阶段崩掉。"""
    if not html:
        return html

    def _sub(m):
        new = sanitize_url(m.group(1))
        return 'href="%s"' % (new if new else "#")

    return _HREF_RE.sub(_sub, html)


# ---- V2EX 评论注入 ----
# V2EX 官方 RSS 只有「主题列表」，没有任何评论流（节点/用户/tab/index 全是首帖正文）；
# API 2.0 的 topics/:id/replies 仅对 PRO 开放（匿名直接 401）；但 V1 老接口仍匿名可用：
#   GET https://www.v2ex.com/api/replies/show.json?topic_id=N   一次返回全部回复（无分页）
# 所以评论只能在抓取端自己补进 <description>，不动 workflow。
# 阈值：回复数少于 V2EX_REPLY_MIN 的主题不抓，避免把闲聊灌进简报。
V2EX_REPLY_MIN = 3        # 同主题回复数门槛
V2EX_REPLY_SHOW = 30      # 每帖最多渲染多少条评论
V2EX_REPLY_CHARS = 500    # 单条评论最多保留多少字
V2EX_REPLY_MAX = 60       # 单次运行最多请求几个主题（老接口约 120 次/小时/IP）
_V2EX_TID = re.compile(r"/t/(\d+)")
_V2EX_HINT = re.compile(r"#reply(\d+)")
_V2EX_MARK = re.compile(r"<!--v2ex:cnt=(\d+)-->")     # 上次抓到的回复条数（当缓存用）
_V2EX_BLK = re.compile(r"<!--v2ex-start-->.*?<!--v2ex-end-->", re.S)
_V2EX_NOISE = re.compile(
    r"^(mark|感谢|谢谢|支持|顶|\+1|收藏|关注了|同问|插眼|火钳刘明|路过)[\s。.!]*$", re.I)


# ---- 小众软件论坛（Discourse）楼层合并 + 回帖注入 ----
# meta.appinn.net 的 posts.rss 是「最新回复流」：同一个主题的每一层楼都单独成为一条 item，
# 实测 164 条归档里只有 78 个主题（一个帖子最多被拆成 8 条），在 Kindle 上表现为
# 同一个标题重复出现、正文只是某一楼的一句话。所以这里做两件事：
#   1) 按 topic id 合并成一条：正文取楼主首帖（/t/<id>.json 的 post_stream.posts[0]）
#   2) 把 2 楼以后的回复渲染成回帖块，接在正文后面（与 V2EX 同一套块结构）
# Discourse 的 /t/<id>.json 匿名可读，返回前 20 条帖子（首帖 + 19 楼），足够展示。
APPINN_REPLY_MIN = 3      # 回帖数（posts_count - 1）低于此门槛就不补回帖块
APPINN_REPLY_SHOW = 20    # 每帖最多渲染多少条回帖
APPINN_REPLY_CHARS = 500  # 单条回帖最多保留多少字
APPINN_REPLY_MAX = 45     # 单次运行最多请求几个主题（Discourse 匿名限速约 60 次/分钟/IP）
_APPINN_TID = re.compile(r"/t/(?:topic/)?(\d+)")
_APPINN_HINT = re.compile(r"#post_(\d+)")
_APPINN_MARK = re.compile(r"<!--appinn:cnt=(\d+)-->")
_APPINN_BLK = re.compile(r"<!--appinn-start-->.*?<!--appinn-end-->", re.S)
_APPINN_NOISE = re.compile(
    r"^(mark|感谢|谢谢|支持|顶|\+1|收藏|关注了|同求|同问|插眼|沙发|板凳|路过|哈哈哈?|笑死)[\s。.!？]*$", re.I)
_APPINN_CALLOUT = re.compile(r"\[!(tip|note|warning|danger|info|caution|important)\]", re.I)
_APPINN_IMG = re.compile(r"<img[^>]*>", re.I)
_APPINN_QUOTE = re.compile(r"<aside[\s\S]{0,4000}?</aside>", re.I)
# Discourse 的图片被包成 <div class="lightbox-wrapper"><a class="lightbox">…<img>
# <div class="meta"><span class="filename">…(尺寸/大小)</div></a></div>
# 只删 <img> 会把「文件名 850×1376 78.4 KB」这串元信息留在正文里，所以整块替换成「［图］」
_APPINN_LIGHTBOX = re.compile(r'<div class="lightbox-wrapper">[\s\S]{0,4000}?</a></div>', re.I)
_APPINN_META = re.compile(r'<div class="meta">[\s\S]{0,600}?</div>', re.I)
_APPINN_A = re.compile(r'<a\s[^>]*?href="([^"]*)"[^>]*>([\s\S]*?)</a>', re.I)


def appinn_unlink(m):
    """<a> 全部转纯文本：href 只留裸链。

    calibre 在 build 阶段会去解析每个锚点，相对链接（Discourse 的 /u/xxx 提及）
    拼不出绝对地址会直接抛错；站外绝对链接则是之前「整本书退化成 PDF」的嫌疑根因。
    所以正文里一个 <a> 都不留，URL 以裸文本跟在后面（与 V2EX 同一处理）。
    """
    href = html.unescape(m.group(1) or "").strip()
    text = html.unescape(re.sub(r"<[^>]+>", "", m.group(2) or "")).strip()
    if not href.startswith("http"):
        return text
    if not text or text == href or text.lower().startswith("http"):
        return text or href
    return "%s %s" % (text, href)


def appinn_topic_id(u):
    m = _APPINN_TID.search(u or "")
    return m.group(1) if m else None


def appinn_post_hint(u):
    m = _APPINN_HINT.search(u or "")
    return int(m.group(1)) if m else 0


def appinn_merge(items):
    """把 posts.rss 里「一帖一楼一条 item」合并成「一帖一条」。

    正文留最长的那条（通常是 1 楼，内容最全），时间留最早的（= 发帖时间），
    否则每来一个新回复，这条就跳到简报最上面。
    """
    out, seen = [], {}
    for it in items:
        tid = appinn_topic_id(it.get("link"))
        if not tid:
            out.append(it)
            continue
        it["appinn_id"] = tid
        _h = appinn_post_hint(it.get("link"))
        it["link"] = it["guid"] = "https://meta.appinn.net/t/%s" % tid
        m = _APPINN_MARK.search(it.get("description") or "")
        it["appinn_cnt"] = int(m.group(1)) if m else -1
        it["appinn_hint"] = max(_h, it["appinn_cnt"])
        if tid in seen:
            i0 = seen[tid]
            prev = out[i0]
            prev["appinn_hint"] = max(prev["appinn_hint"], it["appinn_hint"])
            prev["appinn_cnt"] = max(prev["appinn_cnt"], it["appinn_cnt"])
            longer = it if len(it.get("description") or "") > len(prev.get("description") or "") else prev
            ts = [t for t in (parse_time(prev.get("pubDate")), parse_time(it.get("pubDate"))) if t]
            if ts:
                longer["pubDate"] = email.utils.format_datetime(min(ts))
            out[i0] = longer
            continue
        seen[tid] = len(out)
        out.append(it)
    return out


def appinn_fetch(tid, timeout=20):
    url = "https://meta.appinn.net/t/%s.json" % tid
    req = urllib.request.Request(url, headers={"User-Agent": UA,
                                               "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        raw = r.read()
    d = json.loads(raw.decode("utf-8", errors="ignore"))
    return d if isinstance(d, dict) else {}


def appinn_clean(cooked, limit=None):
    """Discourse cooked HTML → 纯文本（回帖楼层用，摘掉引用块与图片）。"""
    h = _APPINN_LIGHTBOX.sub(" ［图］ ", cooked or "")
    h = _APPINN_META.sub(" ", h)
    h = _APPINN_A.sub(appinn_unlink, h)
    h = _APPINN_IMG.sub(" ［图］ ", h)
    h = _APPINN_QUOTE.sub(" ", h)
    t = html.unescape(re.sub(r"<[^>]+>", " ", h))
    t = _APPINN_CALLOUT.sub("", t)
    t = re.sub(r"\s+", " ", t).strip()
    return t[:limit] if limit else t


def appinn_body(cooked):
    """首帖正文：保留段落结构，只剥图片与 callout 标记（图在 Kindle 上没意义）。"""
    if not cooked:
        return ""
    h = _APPINN_LIGHTBOX.sub("<p>［图］</p>", cooked)
    h = _APPINN_META.sub("", h)
    h = _APPINN_A.sub(appinn_unlink, h)
    h = _APPINN_QUOTE.sub("", h)
    h = _APPINN_IMG.sub("［图］", h)
    h = _APPINN_CALLOUT.sub("", h)
    # 只还原这两个实体：>&quot; 不会引出标签，而 &lt;/&amp; 留在 CDATA 里是安全的
    h = h.replace("&gt;", ">").replace("&quot;", '"')
    return re.sub(r"\n{3,}", "\n\n", h).strip()


def appinn_block(tid, posts, total):
    """渲染回帖块。纯文本 + 裸 URL，不带任何 <a>（避免整本退化成 PDF 的老问题）。"""
    lis, shown = [], 0
    for p in posts:
        if int(p.get("post_number") or 0) == 1:
            continue
        if shown >= APPINN_REPLY_SHOW:
            break
        txt = appinn_clean(p.get("cooked"), APPINN_REPLY_CHARS)
        if len(txt) < 8 or _APPINN_NOISE.match(txt):
            continue
        who = p.get("username") or "匿名"
        lis.append("<li><b>%s</b>：%s</li>"
                   % (html.escape(who), html.escape(txt, quote=False)))
        shown += 1
    if not lis:
        return "", shown
    if total > shown:
        tail = ("<p>显示 %d 条中的 %d 条 · 完整讨论 https://meta.appinn.net/t/%s</p>"
                % (total, shown, tid))
    else:
        tail = "<p>完整讨论 https://meta.appinn.net/t/%s</p>" % tid
    blk = ('<!--appinn-start--><hr/><p><b>回帖 %d 条</b></p><ol>%s</ol>%s'
           '<!--appinn-end-->' % (total, "".join(lis), tail))
    return blk, shown


def appinn_enrich(kept):
    """给留在归档里的主题补首帖正文与回帖块。幂等：靠 <!--appinn:cnt=N-->
    判断上次抓到的楼层号是否已覆盖当前最新楼层，没新回复就不重复请求。"""
    cand = []
    for it in kept:
        tid = it.get("appinn_id") or appinn_topic_id(it.get("link"))
        if not tid:
            continue
        it["appinn_id"] = tid
        m = _APPINN_MARK.search(it.get("description") or "")
        cnt = int(m.group(1)) if m else -1
        hint = max(it.get("appinn_hint") or 0, cnt)
        if cnt >= 0 and hint <= cnt:
            continue
        cand.append((it, tid))
    cand.sort(key=lambda x: (parse_time(x[0].get("pubDate"))
                             or datetime(1970, 1, 1, tzinfo=timezone.utc)),
              reverse=True)
    tried = ok = 0
    for it, tid in cand:
        if tried >= APPINN_REPLY_MAX:
            print("  ! 达到单轮请求上限 %d，剩余主题下一轮继续补" % APPINN_REPLY_MAX)
            break
        tried += 1
        try:
            d = appinn_fetch(tid)
        except Exception as e:
            code = getattr(e, "code", None)
            print("  ! 楼层抓取失败 topic=%s: %s" % (tid, e))
            if code in (403, 429):
                print("  ! 触发限流/拦截，本轮停止补楼层（已补的保留）")
                break
            continue
        posts = (d.get("post_stream") or {}).get("posts") or []
        if not posts:
            continue
        total = max(int(d.get("posts_count") or len(posts)) - 1, len(posts) - 1)
        base = _APPINN_MARK.sub("", _APPINN_BLK.sub("", it.get("description") or "")).rstrip()
        first = appinn_body(posts[0].get("cooked"))
        if len(re.sub(r"<[^>]+>", "", first)) >= 60:
            base = first
        if len(re.sub(r"<[^>]+>", "", base).strip()) < 20:
            # 纯图帖（正文只有截图）清完会变空，至少留个标题，别在 Kindle 上开天窗
            base = "<p>%s</p>" % html.escape(it.get("title") or "（无正文）")
        # 首帖正文太短时会退回 RSS 原始 description（Discourse 的 onebox 卡片），
        # 那里同样带 <a>，一并清掉，保证整个 feed 一个锚点都不剩
        base = _APPINN_A.sub(appinn_unlink, base)
        blk, shown = ("", 0)
        if total >= APPINN_REPLY_MIN:
            blk, shown = appinn_block(tid, posts, total)
        it["description"] = "%s\n%s<!--appinn:cnt=%d-->" % (base, blk, total + 1)
        ok += 1
        time.sleep(0.5)
    print("  · 楼层补抓 %d 个主题，成功 %d 个" % (tried, ok))
    return ok


def v2ex_topic_id(u):
    m = _V2EX_TID.search(u or "")
    return m.group(1) if m else None


def v2ex_reply_hint(u):
    m = _V2EX_HINT.search(u or "")
    return int(m.group(1)) if m else 0


def v2ex_fetch_replies(tid, timeout=15):
    url = "https://www.v2ex.com/api/replies/show.json?topic_id=%s" % tid
    req = urllib.request.Request(url, headers={"User-Agent": UA,
                                               "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        raw = r.read()
    d = json.loads(raw.decode("utf-8", errors="ignore"))
    return d if isinstance(d, list) else []


def v2ex_clean(c):
    """回复正文转纯文本：V2EX 的 content 是纯文本，但可能带 &amp; 之类的实体。"""
    t = html.unescape(re.sub(r"<[^>]+>", " ", c or ""))
    return re.sub(r"\s+", " ", t).strip()[:V2EX_REPLY_CHARS]


def v2ex_block(tid, replies, total, title=""):
    """渲染成一段评论块。只用纯文本 + 裸 URL，不带任何 <a>，
    避免又把站外锚点塞进 calibre（那是之前整本退化成 PDF 的嫌疑项）。"""
    lis, shown = [], 0
    for r in replies:
        if shown >= V2EX_REPLY_SHOW:
            break
        txt = v2ex_clean(r.get("content") or r.get("content_rendered") or "")
        if len(txt) < 8 or _V2EX_NOISE.match(txt):
            continue
        who = (r.get("member") or {}).get("username") or "匿名"
        lis.append("<li><b>%s</b>：%s</li>"
                   % (html.escape(who), html.escape(txt, quote=False)))
        shown += 1
    if not lis:
        return "", shown
    if total > shown:
        tail = "<p>显示 %d 条中的 %d 条 · 完整讨论 https://www.v2ex.com/t/%s</p>" % (
            total, shown, tid)
    else:
        tail = "<p>完整讨论 https://www.v2ex.com/t/%s</p>" % tid
    blk = ('<!--v2ex-start--><hr/><p><b>评论 %d 条</b></p><ol>%s</ol>%s'
           '<!--v2ex-end-->' % (total, "".join(lis), tail))
    return blk, shown


def v2ex_inject(kept):
    """给本次归档里够门槛的主题补评论。幂等：靠 description 里的 <!--v2ex:cnt=N-->
    标记判断「上次抓到的回复数够不够」，跨运行也能免掉重复请求。"""
    cand = []
    for it in kept:
        tid = it.get("v2ex_id") or v2ex_topic_id(it.get("link"))
        if not tid:
            continue
        it["v2ex_id"] = tid
        m = _V2EX_MARK.search(it.get("description") or "")
        cnt = int(m.group(1)) if m else -1
        hint = max(it.get("v2ex_hint") or 0, cnt if cnt >= 0 else 0)
        if hint < V2EX_REPLY_MIN:
            continue          # 回复太少，不抓
        if cnt >= hint:
            continue          # 上次抓到的条数已覆盖当前锚点，没有新回复
        cand.append((it, tid))
    cand.sort(key=lambda x: (parse_time(x[0].get("pubDate"))
                             or datetime(1970, 1, 1, tzinfo=timezone.utc)),
              reverse=True)
    tried = ok = 0
    for it, tid in cand:
        if tried >= V2EX_REPLY_MAX:
            print("  ! 达到单轮请求上限 %d，剩余主题下一轮继续补" % V2EX_REPLY_MAX)
            break
        tried += 1
        try:
            replies = v2ex_fetch_replies(tid)
        except Exception as e:
            code = getattr(e, "code", None)
            print("  ! 评论抓取失败 topic=%s: %s" % (tid, e))
            if code in (403, 429):
                print("  ! 触发限流/拦截，本轮停止补评论（已补的保留）")
                break
            continue
        total = len(replies)
        base = _V2EX_MARK.sub("", _V2EX_BLK.sub("", it.get("description") or "")).rstrip()
        blk, shown = v2ex_block(tid, replies, total)
        if blk:
            it["description"] = "%s\n%s<!--v2ex:cnt=%d-->" % (base, blk, total)
            ok += 1
        elif base:
            it["description"] = "%s<!--v2ex:cnt=%d-->" % (base, total)
        time.sleep(0.4)
    print("  · 评论补抓 %d 个主题，成功 %d 个" % (tried, ok))
    return ok


def write_archive(path, name, items):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    now = email.utils.format_datetime(datetime.now(timezone.utc))
    parts = [
        '<?xml version="1.0" encoding="utf-8"?>',
        '<rss version="2.0" xmlns:atom="http://www.w3.org/2005/Atom">',
        "<channel>",
        "<title>%s · 24h 归档</title>" % name,
        "<link>https://github.com/nomad-earth/kindleear-rss-push</link>",
        "<description>由 feed-capture 每 2 小时采样并累积的去重归档，"
        "弥补源站 feed 只保留最近数十条的缺陷</description>",
        "<language>zh-cn</language>",
        "<lastBuildDate>%s</lastBuildDate>" % now,
        '<atom:link href="feeds/%s.xml" rel="self" type="application/rss+xml"/>' % name,
    ]
    for it in items:
        parts.append("<item>")
        parts.append("<title>%s</title>" % cdata_escape(it.get("title") or ""))
        _link = sanitize_url(it.get("link") or "") or (it.get("link") or "")
        parts.append("<link>%s</link>" % _link.replace("&", "&amp;"))
        parts.append('<guid isPermaLink="true">%s</guid>'
                     % _link.replace("&", "&amp;"))
        desc = sanitize_html_links(it.get("description") or "")
        parts.append("<description>%s</description>" % cdata_escape(desc))
        if it.get("pubDate"):
            parts.append("<pubDate>%s</pubDate>" % it["pubDate"])
        parts.append("</item>")
    parts += ["</channel>", "</rss>", ""]
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(parts))


def cdata_escape(s):
    return "<![CDATA[%s]]>" % s.replace("]]>", "]]&gt;")


def main():
    # --only name1,name2  只跑指定源（本机抓被机房 IP 封禁的站点时用）
    only = None
    if "--only" in sys.argv:
        only = sys.argv[sys.argv.index("--only") + 1].split(",")
    # --skip name1,name2  跳过指定源（如被机房 IP 封禁、只能本机抓的站点）
    skip = None
    if "--skip" in sys.argv:
        skip = sys.argv[sys.argv.index("--skip") + 1].split(",")
    # --all-active  把台账里所有 active 源都纳入 2 小时归档（台账 live_feed 列为准）
    all_active = "--all-active" in sys.argv
    os.makedirs(OUT_DIR, exist_ok=True)

    targets = list(SOURCES.items()) + list(SITE_SOURCES.items())
    # only 模式也要能挑台账里的源（否则 --only hindu,… 会被静默过滤掉，只跑老的白名单）
    if all_active or only:
        import csv as _csv
        reg = os.path.join(REPO_ROOT, "sources", "registry.tsv")
        have = {k for k, _ in targets}
        extra = []
        if os.path.exists(reg):
            for row in _csv.DictReader(open(reg, encoding="utf-8"), delimiter="\t"):
                if row.get("status") != "active":
                    continue
                # registry 的 id 带 custom: 前缀，SITE_SOURCES 的 key 不带；
                # 不剥前缀会把本机解析的源当成独立通用 RSS 源重复追加（拿 HTML 当 XML，假失败）
                if row["id"] in have or row["id"].split(":", 1)[-1] in have:
                    continue
                live = (row.get("live_feed") or "").strip()
                if not live or live.startswith("http://127.0.0.1"):
                    continue
                # 本机住宅 IP 专抓源（news.sznews.com 对机房 IP 整站 514/567）。
                # 2026-12-13 复测：Substack/Medium 从 Actions 直连均为 200，
                # 不再属于本类，已交回云端抓取。
                if row["id"].split(":", 1)[-1] in LOCAL_ONLY:
                    continue
                en = (row.get("name_en") or "").strip()
                cn = (row.get("name_cn") or "").strip()
                label = "%s（%s）" % (en, cn) if en and cn else (en or cn)
                # Substack / Medium：周更甚至月更，48h 窗口会把条目整批裁成空档，
                # cap 也要收紧（单篇 1.5 万字，60 条已经够厚）。
                # 台账 note 里写 jina 的源，强制登记走中转（自定义域名的 Medium 刊等）
                note = (row.get("note") or "")
                if "jina" in note.lower():
                    JINA_URLS.add(live)
                if _needs_jina(live):
                    cfg = {"url": live, "cap": 60, "keep_hours": 1440, "title": label}
                else:
                    cfg = {"url": live, "cap": 1200, "title": label}
                # 台账 note 里可以直接写 cap=40 keep_hours=720 覆盖默认值。
                # 台账是唯一权威，个别源的节奏差异不该硬编码在这里。
                for _k, _v in re.findall(r"(cap|keep_hours)=(\d+)", note):
                    cfg[_k] = int(_v)
                # Medium：会员文章的 feed 只给几百字摘要（content:encoded 为空），
                # 打上标记，免得在 Kindle 上看着像抓取失败。
                if "medium.com" in live or row["id"].startswith("medium_"):
                    cfg["member_stub"] = True
                extra.append((row["id"], cfg))
        print("本地台账追加 %d 个 active 源进入归档" % len(extra))
        targets += extra

        # only 模式只预取选中的源，别为 26 个源去拉 251 个 feed
        if only:
            targets = [(n, c) for n, c in targets if n in only]

        # 并发预取正文（串行 250 个源会把 10 分钟预算吃光）
        import concurrent.futures as _cf
        urls = []
        for _, cfg in targets:
            urls += cfg.get("urls") or [cfg["url"]]
        print("并发预取 %d 个 feed ..." % len(urls))
        def _pull(u):
            # 预取只给一次机会、超时压到 12 秒：2 小时一跑，失败下一轮自然补，
            # 不能让一个死链占住线程 90 秒。
            try:
                _RAW_CACHE[u] = _http_get(u, 12)
                return u, None
            except Exception as e:
                return u, e
        with _cf.ThreadPoolExecutor(max_workers=32) as ex:
            ok = 0
            for u, err in ex.map(_pull, urls):
                if not err:
                    ok += 1
        print("预取完成：成功 %d / %d" % (ok, len(urls)))

    now = datetime.now(timezone.utc)
    cutoff = now - timedelta(hours=KEEP_HOURS)
    summary = []

    for name, cfg in targets:
        if only and name not in only:
            continue
        if skip and name in skip:
            continue
        # 政策类源更新稀疏（一周一两篇），48h 窗口会把新条目整批裁掉，
        # 允许单个源在配置里放大自己的归档窗口。
        src_cutoff = now - timedelta(hours=cfg.get("keep_hours", KEEP_HOURS))
        url, cap, label = cfg["url"], cfg["cap"], cfg.get("title", name)
        urls = cfg.get("urls") or [url]     # 一个源可以由多个 feed 合并（见 v2ex_share）
        parser = cfg.get("parser")
        path = os.path.abspath(os.path.join(OUT_DIR, name + ".xml"))
        print("== %-14s <- %s" % (label, " + ".join(urls)))

        fetched, err = None, None
        for u in urls:
            got = None
            for attempt in range(FAIL_RETRY + 1):
                try:
                    body = http_get_cn(u) if cfg.get("cn_fetch") else http_get(u)
                    got = run_parser(PAGE_PARSERS[parser], body, cfg) if parser else parse_items(body)
                    break
                except Exception as e:
                    err = e
                    if attempt <= FAIL_RETRY:
                        time.sleep(3 * (attempt + 1))
            if got is None:
                print("  ! 子源抓取失败（已有其它子源时照常继续）: %s %s" % (u, err))
                continue
            fetched = (fetched or []) + got
        if fetched is None:
            print("  ! 抓取失败，本次不更新归档（保留旧档）: %s" % err)
            summary.append({"name": name, "label": label, "ok": False, "err": str(err)[:60]})
            continue

        archive = load_archive(path)

        # V2EX 的 link 带 #replyN 锚点：回复数一涨，同一个帖子就被当成新条目再归档一次
        # （实测 181 条里有 14 个主题重复）。这里统一归一化成 /t/<id>，
        # 并把历史遗留的同主题重复项就地合并。
        if name == "v2ex_share":
            arc2, seen = [], {}
            for it in archive:
                tid = v2ex_topic_id(it.get("link"))
                if not tid:
                    arc2.append(it)
                    continue
                it["v2ex_id"] = tid
                # 先把原始 link 里的 #replyN 读出来，归一化之后这个信息就没了
                _h0 = v2ex_reply_hint(it.get("link"))
                it["link"] = it["guid"] = "https://www.v2ex.com/t/%s" % tid
                m = _V2EX_MARK.search(it.get("description") or "")
                it["v2ex_cnt"] = int(m.group(1)) if m else -1
                it["v2ex_hint"] = max(_h0, it["v2ex_cnt"])
                if tid in seen:
                    i0 = seen[tid]
                    prev = arc2[i0]
                    # 留正文更长的那条（评论块也算长度，避免丢掉已抓到的评论）
                    if len(it.get("description") or "") > len(prev.get("description") or ""):
                        it["v2ex_cnt"] = max(it["v2ex_cnt"], prev.get("v2ex_cnt") or -1)
                        it["v2ex_hint"] = max(it["v2ex_hint"], prev.get("v2ex_hint") or 0)
                        arc2[i0] = it
                    continue
                seen[tid] = len(arc2)
                arc2.append(it)
            if len(arc2) != len(archive):
                print("  · link 归一化：同主题重复条目合并 %d 条" % (len(archive) - len(arc2)))
            archive = arc2

            # index.xml 与 share.xml 有大量同主题重叠，先按 topic id 去重，只留回复数大的那条
            dedup, n_in = {}, len(fetched)
            for it in fetched:
                raw = it.get("link") or ""
                tid = v2ex_topic_id(raw)
                if not tid:
                    continue
                it["v2ex_hint"] = v2ex_reply_hint(raw)
                it["v2ex_id"] = tid
                it["link"] = it["guid"] = "https://www.v2ex.com/t/%s" % tid
                prev = dedup.get(tid)
                if prev is None or it["v2ex_hint"] > prev["v2ex_hint"]:
                    dedup[tid] = it
            fetched = list(dedup.values())
            if len(fetched) != n_in:
                print("  · 两个子源重叠去重 %d 条（%d → %d）"
                      % (n_in - len(fetched), n_in, len(fetched)))

        # 小众软件论坛：posts.rss 一帖一楼一条 item，先按主题合并再谈评论
        if name == "appinn_forum":
            archive = appinn_merge(archive)
            fetched = appinn_merge(fetched)

        merged = {}
        for it in archive:
            if it.get("link"):
                merged[it["link"]] = it
        before_keys = set(merged.keys())

        # 深圳新闻：原站封机房 IP，只有这里（境内云主机）能拿到正文，
        # 所以必须在这一步把正文写进 description，别指望投递端再去抓页面。
        if parser == "sznews":
            rich = {k for k, v in merged.items()
                    if len(re.sub(r'<[^>]+>', '', v.get("description") or "")) >= SZNEWS_BODY_MIN}

            # 列表页有 1200+ 条，绝大多数已超出 48 小时归档窗口，
            # 只给窗口内的条目补正文，否则配额全浪费在过期稿上。
            def _in_window(it):
                try:
                    d = email.utils.parsedate_to_datetime(it.get("pubDate") or "")
                except (TypeError, ValueError):
                    return False
                if d is None:
                    return False
                if d.tzinfo is None:
                    d = d.replace(tzinfo=timezone.utc)
                return d >= cutoff

            n = 0
            for it in [x for x in fetched if _in_window(x)]:
                if not it.get("link") or it["link"] in rich:
                    continue
                if n >= SZNEWS_BODY_MAX:
                    break
                n += 1
                try:
                    body = sznews_body(it["link"])
                except Exception as e:
                    print("  ! 正文抓取失败 %s: %s" % (it["link"], e))
                    continue
                text = re.sub(r'<[^>]+>', '', body)
                if len(text) >= SZNEWS_BODY_MIN:
                    it["description"] = body
                else:
                    print("  ! 正文过短(%d字)，保留标题兜底 %s" % (len(text), it["link"]))
            print("  · 正文尝试 %d 篇，命中原站 %d 篇" % (n, len(rich)))

        # 中国气象局「重要天气」：站点在境内、海外出口时通时不通，正文在归档侧一次补齐，
        # 免得投递端再去抓。条数本来就少（一天一两篇），窗口内全补。
        if parser == "cma_zhongyao":
            n = 0
            # 本轮新抓到的条目还没并进 merged，只遍历 merged 会漏补（新稿永远空正文）
            _pmap = {}
            for _it in list(fetched) + list(merged.values()):
                if _it.get("link"):
                    _pmap.setdefault(_it["link"], _it)
            _pool = sorted([x for x in _pmap.values() if (x.get("pubDate") or "")],
                           key=lambda x: x.get("pubDate") or "", reverse=True)
            for it in _pool:
                if not it.get("link"):
                    continue
                try:
                    d = email.utils.parsedate_to_datetime(it["pubDate"])
                except (TypeError, ValueError):
                    d = None
                if d is not None and d.tzinfo is None:
                    d = d.replace(tzinfo=timezone.utc)
                if d is not None and d < src_cutoff:
                    continue
                if len(re.sub(r'<[^>]+>', '', it.get("description") or "")) >= 200:
                    continue
                if n >= 30:
                    break
                try:
                    body_html = cma_body(it["link"])
                except Exception as e:
                    print("  ! 正文抓取失败 %s: %s" % (it["link"], e))
                    continue
                n += 1
                if len(re.sub(r'<[^>]+>', '', body_html)) >= 100:
                    it["description"] = body_html
                else:
                    print("  ! 正文过短，保留标题 %s" % it["link"])
            print("  · 气象正文补抓 %d 篇" % n)

        # 界面：calibre 可读正文提取算法在其文章页上失败，归档侧直接补抓段落。
        if name == "jiemian":
            rich = {k for k, v in merged.items()
                    if len(re.sub(r'<[^>]+>', '', v.get("description") or "")) >= JIEMIAN_BODY_MIN}
            # 本次新抓到的优先，其次补旧归档里仍是坏链 img 的条目
            candidates = list(fetched) + [v for v in merged.values()
                                          if v.get("link") not in {x.get("link") for x in fetched}]
            n = 0
            for it in candidates:
                if not it.get("link") or it["link"] in rich:
                    continue
                if n >= JIEMIAN_BODY_MAX:
                    break
                n += 1
                try:
                    body = jiemian_body(it["link"])
                except Exception as e:
                    print("  ! 正文抓取失败 %s: %s" % (it["link"], e))
                    continue
                text = re.sub(r'<[^>]+>', '', body)
                if len(text) >= JIEMIAN_BODY_MIN:
                    it["description"] = body
                else:
                    # 快讯稿正文极短或抓取失败：用标题兜底，丢掉 RSS 里那张坏链 img
                    it["description"] = it["title"]
                    print("  ! 正文过短(%d字)，保留标题兜底 %s" % (len(text), it["link"]))
            print("  · 正文尝试 %d 篇，命中原站 %d 篇" % (n, len(rich)))

        new_cnt = 0
        for it in fetched:
            if not it.get("link"):
                continue
            # 已有更长的正文就别用本次抓到的标题覆盖掉
            old = merged.get(it["link"])
            if old and len(re.sub(r'<[^>]+>', '', old.get("description") or "")) \
                    > len(re.sub(r'<[^>]+>', '', it.get("description") or "")):
                it["description"] = old["description"]
            merged[it["link"]] = it          # 用最新一次抓到的内容覆盖（修标题/补正文）

        if name == "appinn_forum":
            # 合并后统一回落到归档里最早的 pubDate（= 发帖时间），
            # 否则一个回复就能把老帖顶到简报最上面
            orig = {x["link"]: x.get("pubDate") for x in archive if x.get("link")}
            for k, it in merged.items():
                if orig.get(k):
                    it["pubDate"] = orig[k]

        # 过滤掉过旧的
        kept = []
        for it in merged.values():
            dt = parse_time(it.get("pubDate"))
            if dt is None or dt >= src_cutoff:
                kept.append(it)

        kept.sort(key=lambda x: (parse_time(x.get("pubDate")) or now), reverse=True)
        kept = kept[:cap]
        # 只把真正会留在归档里的算“新增”（子源里过期的老帖不算，否则日志虚高）
        new_cnt = sum(1 for it in kept if it.get("link") not in before_keys)

        # Medium 会员文：feed 里 content:encoded 是空的，只剩 description 那几百字摘要。
        # 这类条目是「平台在给你看一点」，不是抓取故障，标出来。
        if cfg.get("member_stub"):
            n_stub = 0
            for it in kept:
                txt = re.sub(r'<[^>]+>', '', it.get("description") or "").strip()
                if len(txt) < 600 and "【会员文" not in txt:
                    it["description"] = (
                        "<p><b>【会员文·仅摘要】</b>Medium 对会员文章只放出这一段，"
                        "完整正文需要会员登录，原文链接见标题。</p>\n" + (it.get("description") or ""))
                    n_stub += 1
            if n_stub:
                print("  · 会员文摘要标记 %d 条" % n_stub)

        # V2EX 评论注入：放在窗口过滤之后，只给真正会进简报的条目补，别浪费配额。
        if name == "v2ex_share":
            v2ex_inject(kept)
        if name == "appinn_forum":
            appinn_enrich(kept)

        times = [parse_time(i.get("pubDate")) for i in kept]
        times = [t for t in times if t]
        span_h = ((max(times) - min(times)).total_seconds() / 3600) if times else 0.0
        span = ""
        if times:
            span = "覆盖 %s ~ %s（%.1f 小时 / 上限 %d 条）" % (
                min(times).astimezone().strftime("%m-%d %H:%M"),
                max(times).astimezone().strftime("%m-%d %H:%M"), span_h, cap)

        before = len(archive)
        write_archive(path, label, kept)
        summary.append({"name": name, "label": label, "ok": True,
                        "items": len(kept), "span_h": round(span_h, 1)})
        print("  本次抓到 %d 条，新增 %d 条；归档 %d → %d 条"
              % (len(fetched), new_cnt, before, len(kept)))
        print("  %s" % span)

    # 汇总一次，便于在 Actions 日志里一眼看到进度
    ok = [s for s in summary if s.get("ok")]
    total = sum(s["items"] for s in ok)
    try:
        import json as _json
        _st = {"at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
               "ok": sorted(x["label"] for x in ok),
               "fail": [{"label": x["label"], "err": x["err"]}
                        for x in summary if not x["ok"]]}
        with open(os.path.join(OUT_DIR, "_status.json"), "w", encoding="utf-8") as _f:
            _json.dump(_st, _f, ensure_ascii=False, indent=1)
    except Exception as _e:
        print("  ! 状态落盘失败: %s" % _e)
    print("\n---- 汇总 ---- %d 个归档源正常，合计 %d 条；失败 %d 个"
          % (len(ok), total, len(summary) - len(ok)))
    short = [s for s in ok if s["span_h"] < 22]
    if short:
        print("仍不足 22 小时（再跑几次会补齐）: "
              + ", ".join("%s(%.1fh)" % (s["label"], s["span_h"]) for s in short))
    sanitize_all_feeds()
    window_filter_all_feeds()
    return 0

def window_filter_all_feeds():
    """按 data/window_override.json 指定区间裁剪所有 feed（重发指定窗口时用）。

    calibre 的 oldest_article 只能给「往前多少天」，掐不住结束时间；
    要做到「12-02 06:00 → 12-03 06:00」这种区间，只能在 feed 层先裁干净。
    平时没有这个文件，本函数直接返回，不影响日常投递。
    """
    repo = REPO_ROOT
    cfg = os.path.join(repo, "data", "window_override.json")
    if not os.path.exists(cfg):
        return
    try:
        with open(cfg, encoding="utf-8") as f:
            ov = json.load(f)
        start, end = float(ov["start"]), float(ov["end"])
        # 安全阀：重发窗口只在生效当天有效，过期自动忽略，
        # 避免忘了删文件导致之后的日常投递一直卡在这个旧区间。
        # force=true 用于「补发历史区间」：这种窗口天然比 6 小时旧，必须放行。
        if not ov.get("force") and time.time() > end + 6 * 3600:
            print("override 已过期（end=%s），本次忽略" % end)
            return
    except Exception as e:
        print("! window_override 读取失败，跳过裁剪: %s" % e)
        return

    keep_total = drop_total = 0
    for fn in sorted(os.listdir(OUT_DIR)):
        if not fn.endswith(".xml"):
            continue
        path = os.path.join(OUT_DIR, fn)
        try:
            with open(path, encoding="utf-8") as f:
                raw = f.read()
        except Exception:
            continue
        blocks = re.findall(r"<item>.*?</item>", raw, re.S)
        if not blocks:
            continue
        kept = []
        for b in blocks:
            m = re.search(r"<pubDate>([^<]*)</pubDate>", b)
            t = None
            if m:
                try:
                    d = email.utils.parsedate_to_datetime(m.group(1).strip())
                    if d.tzinfo is None:
                        d = d.replace(tzinfo=timezone.utc)
                    t = d.timestamp()
                except Exception:
                    t = None
            if t is not None and start <= t <= end:
                kept.append(b)
                keep_total += 1
            else:
                drop_total += 1
        head = raw.split("<item>", 1)[0]
        tail = "</channel>\n</rss>\n"
        with open(path, "w", encoding="utf-8") as f:
            f.write(head + "".join(kept) + tail)
    print("== 指定窗口裁剪：保留 %d 条，丢弃 %d 条" % (keep_total, drop_total))


def sanitize_all_feeds():
    """兜底：把 OUT_DIR 里所有 feed 的 href 过一遍清洗，包括本次 --skip 的源。"""
    fixed = 0
    for fn in sorted(os.listdir(OUT_DIR)):
        if not fn.endswith(".xml"):
            continue
        path = os.path.join(OUT_DIR, fn)
        try:
            with open(path, encoding="utf-8") as f:
                raw = f.read()
        except Exception:
            continue
        new = sanitize_html_links(raw)
        if new != raw:
            with open(path, "w", encoding="utf-8") as f:
                f.write(new)
            fixed += 1
            print("  清洗链接：%s" % fn)
    print("== URL 清洗完成，改动 %d 个 feed" % fixed)
    return fixed


if __name__ == "__main__":
    sys.exit(main())
