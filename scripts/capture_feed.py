#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
feed-capture: 解决「源站 feed 只保留最近 N 条」的通用做法
====================================================
原理：高频轮询 + 本地归档（与 FreshRSS / miniflux / Inoreader 等阅读器的做法一致）。
站点的 feed 通常只挂最近 60 条（高频源里这 60 条往往只覆盖约 3 小时），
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
import http.cookiejar
from urllib.parse import quote, urljoin, urlsplit, urlunsplit
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone

# ---- 配置 ----
# 收录标准：一次抓取覆盖不到 22 小时的源（用 scripts/probe_feeds.py 体检得出）
# cap = 单个源每天最多保留多少条，防止高流量源把 epub 撑爆
SOURCES = {}      # 云端白名单（sources/registry.json）。注意：它不是唯一权威。
                  # 唯一权威是 sources/registry.tsv 的 status 列，见 _apply_status_gate()。
                  # json 只提供 url/cap/keep_hours 抓取参数，且必须服从 tsv 的 active/dropped/paused。

KEEP_HOURS = 48        # 归档保留时长（比 24 小时窗口多留 24 小时，
                       # 防止某次采样失败时把当天内容提前剪掉）

# ---- 无 RSS 的站点：解析器与清单都在私有插件里（见文件末尾 _load_private_layers）----

# ---- 站点专用源与解析器：私有插件（公开仓不含，运行时由 KE_SITES_JSON / KE_PLUGINS 注入）----
SITE_SOURCES = {}
JIEMIAN_NAV = set()
PG_SKIP = set()
PAGE_PARSERS = {}
LOCAL_ONLY = set()


BODY_FILL_MAX = 200     # 单次最多补几篇正文（一轮抓不完就下一轮继续补）
BODY_FILL_MIN = 120     # 正文少于这个汉字数视为没抓到，保留标题兜底




JIEMIAN_BODY_MAX = 80      # 单次最多补几篇正文，防止一轮跑太久
JIEMIAN_BODY_MIN = 80      # 正文少于这个汉字数视为没抓到，保留标题兜底













POLICY_KW = ("社保", "社会保险", "医保", "医疗保险", "养老", "医疗", "户籍", "落户",
             "居住证", "灵活就业", "公积金", "异地就医", "参保", "工伤", "失业",
             "生育保险", "缴费", "退休", "劳动能力鉴定")

_POLICY_ITEM = re.compile(
    r'<li class="list-item">\s*<a[^>]*href="([^"]+)"[^>]*>\s*'
    r'<div class="text[^"]*">\s*(.*?)\s*</div>\s*'
    r'<div class="time[^"]*">\s*(20\d\d-\d\d-\d\d)\s*</div>', re.S)




NAV_JUNK = ("登录注册", "全部工具", "举报该产品", "还没有人点赞", "发布者", "发布日期",
            "今日热门", "产品管理面板")


def strip_tags(h):
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", h or "")).strip()






POLICY_EXCLUDE = ("公示名单", "拟聘", "招聘", "招录", "笔试", "面试", "成绩",
                  "招标", "中标", "采购", "成交公告", "惠民购", "抽奖",
                  "年度报表", "送达公告", "满意度调查", "征求意见", "拟聘人员")

_POLICY_A = re.compile(r'<a[^>]+href="([^"#]+)"[^>]*>(.*?)</a>', re.S)
_POLICY_DATE = re.compile(r'(20\d{2})[-/.年](\d{1,2})[-/.月](\d{1,2})')











# 数据目录根：默认取脚本所在仓库，运行时可用 KE_REPO_ROOT 指向私有数据副本
REPO_ROOT = os.environ.get("KE_REPO_ROOT") or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

FAIL_RETRY = 2         # 抓取失败重试次数
OUT_DIR = os.environ.get("KE_FEED_DIR") or os.path.join(REPO_ROOT, "feeds")

# 只能在本机住宅 IP 抓的源：云端（Actions）出口被封，抓了也是空档。
# 这些源的归档由本机采集脚本维护，--all-active 必须绕开它们（跳过名单见 sources/capture-skip.txt）。
UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120.0 Safari/537.36")


_RAW_CACHE = {}
_RAW_ERR = {}

# 同一轮里可以直接判定为“重试也不会变好”的 HTTP 状态。
# 403/408/425/429/5xx 可能是风控、限流或临时故障，不进这个负缓存。
_PERMANENT_HTTP_STATUS = frozenset({400, 401, 404, 410})

# 站点级 cookie 会话：有些站（如极客公园）首访返回 403 + Set-Cookie，
# 靠 cookie 握手放行；urllib 默认不存 cookie，所以退避重试也一直 403。
# 用全局 CookieJar（按域名隔离）让重试自动带上首访拿到的 cookie。
_COOKIE_JAR = http.cookiejar.CookieJar()
_OPENER = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(_COOKIE_JAR))


def _is_permanent_http_error(exc):
    return (isinstance(exc, urllib.error.HTTPError)
            and exc.code in _PERMANENT_HTTP_STATUS)


def http_get(url, timeout=30, force_jina=False):
    # force_jina 的源不能被预取阶段记下的「确定性失败」拦住：那份缓存是直连结果，
    # 而这次要走中转，两码事。
    if not force_jina:
        if url in _RAW_CACHE:
            return _RAW_CACHE[url]
        if url in _RAW_ERR:
            raise _RAW_ERR[url]
    body = _http_get(url, timeout, force_jina=force_jina)
    _RAW_CACHE[url] = body
    return body

# ---- 中国政府站取页：直连 + 两个境外中转兜底 ----
# Actions 出口是海外 IP，部分政务站会直接封掉
# （有的源就是这样，只能在 --skip 里摘出去）。所以这类源单独走这条腿：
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
    # Jina 会拦假浏览器 UA；这里与 _jina_get 一样使用专用抓取标识。
    req = urllib.request.Request("https://r.jina.ai/" + url, headers={
        "User-Agent": "kindleear-feed-capture/1.0",
        "Accept": "*/*",
        "X-Return-Format": "html",
        "X-Timeout": "30",
    })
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
    不掐掉 IPv6，urllib 会先撞上 [Errno 101] Network is unreachable——有一次就是这么挂的。"""
    if on and not _IPV4_ON[0]:
        _ORIG_GAI[0] = socket.getaddrinfo

        def gai(host, port, family=0, type=0, proto=0, flags=0):
            return _ORIG_GAI[0](host, port, socket.AF_INET, type, proto, flags)

        socket.getaddrinfo = gai
        _IPV4_ON[0] = True
    elif not on and _IPV4_ON[0]:
        socket.getaddrinfo = _ORIG_GAI[0]
        _ORIG_GAI[0] = None
        _IPV4_ON[0] = False


def http_get_cn(url, timeout=30):
    """政务站取页：直连 → jina → allorigins，任一成功即返回。"""
    errs = []
    _force_ipv4(True)
    try:
        for tag, fn in (("直连", _cn_direct), ("jina", _cn_jina),
                        ("allorigins", _cn_allorigins)):
            try:
                page = fn(url, timeout)
                if page and len(page) > 1500 and "<a" in page:
                    if tag != "直连":
                        print("      ↺ 取页通道回退：%s" % tag)
                    return page
                errs.append("%s 内容过短(%d 字节)" % (tag, len(page or "")))
            except Exception as e:
                errs.append("%s %s" % (tag, str(e)[:70]))
        raise RuntimeError("政务站取页失败：" + "；".join(errs))
    finally:
        _force_ipv4(False)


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


def _http_get(url, timeout=30, force_jina=False):
    """force_jina=True：命中 403/URLError 时直接走 r.jina.ai 中转（配置里 jina_fallback 开的源）。"""
    req = urllib.request.Request(url, headers={
        "User-Agent": UA,
        "Accept": "application/rss+xml, application/xml, text/xml, */*",
    })
    try:
        with _OPENER.open(req, timeout=timeout) as r:
            raw = r.read()
    except urllib.error.HTTPError as exc:
        if exc.code not in (403, 405, 406, 429):
            raise
        # 先退避，再换浏览器头重试一次：429 是限流，403 多是 UA 风控
        time.sleep(3 if exc.code == 429 else 1)
        req2 = urllib.request.Request(url, headers=BROWSER_HEADERS)
        try:
            # 走同一个 opener，自动带上首访种下的 cookie（极客公园这类握手墙靠它）
            with _OPENER.open(req2, timeout=timeout) as r:
                raw = r.read()
        except urllib.error.HTTPError:
            if not (force_jina or _needs_jina(url)):
                raise
            raw = _jina_get(url)
    except urllib.error.URLError:
        if not (force_jina or _needs_jina(url)):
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
        # 音视频/播客条目只有 <enclosure>，没有正文文本：记下类型，归档时写占位 + 链接
        for c in it:
            if c.tag.split("}")[-1] == "enclosure":
                d["enclosure"] = ("%s %s" % (c.get("type") or "", c.get("url") or "")).strip()
                break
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
        # 2027-01-01 修（旧期重复投递）：以前取 updated 优先。Atom 的 updated 会被
        # 站点反复改写（编辑旧文、重建站点、模板升级都会刷新），于是几周前的旧期
        # 会带着"今天"的时间回到窗口里被重发一次。published 才是首发时间，优先取它；
        # 只有完全没有 published 的源才退回 updated。
        # 实测证据：阮一峰 atom 第 425 期 published=2026-12-25T00:21:46Z，
        # 而 updated 被刷成 2026-12-31T08:12:58Z，导致 01-01 那本书又发了一次。
        d["pubDate"] = (entry.findtext(ns + "published")
                        or entry.findtext(ns + "updated") or "").strip()
        for le in entry.findall(ns + "link"):
            if (le.get("rel") or "") == "enclosure":
                d["enclosure"] = ("%s %s" % (le.get("type") or "", le.get("href") or "")).strip()
                break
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
    for fmt in ("%Y-%m-%dT%H:%M:%S%z", "%Y-%m-%dT%H:%M:%SZ", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S"):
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


# ---- 2026-12-21 全局去图：用户口径「所有订阅源都不带图片，我不看图」----
# 注意：正则必须「引号感知」，否则属性值里含 ">" 会把标签截断、把后面的 ]]> 吃掉，
# 整条 CDATA 结构就坏了（dgtle 的 title 里有未闭合 <img>，踩过一次）。
_NO_IMG = os.environ.get("KE_NO_IMAGES", "1") != "0"
_IMG_ATTR = r"""(?:[^>"']|"[^"]*"|'[^']*')*"""
_IMG_RE = re.compile(r"<img\b" + _IMG_ATTR + r">", re.I)
_FIG_OPEN_RE = re.compile(r"</?figure\b" + _IMG_ATTR + r">", re.I)
_PIC_RE = re.compile(r"</?picture\b" + _IMG_ATTR + r">", re.I)
_SRC_RE = re.compile(r"<source\b" + _IMG_ATTR + r">", re.I)
_IMG_PH_RE = re.compile(r"(［图］)(?:\s|&nbsp;)*(?:［图］)+")
# 只动 <description> 的 CDATA 块：title/channel 一律不碰（标题里的图不影响 EPUB 排版）
_DESC_CDATA_RE = re.compile(r"(<description><!\[CDATA\[)([\s\S]*?)(\]\]></description>)", re.I)
_TITLE_CDATA_RE = re.compile(r"(<title><!\[CDATA\[)([\s\S]*?)(\]\]></title>)", re.I)


def strip_images(html, placeholder="［图］"):
    """在 feed 层切断图片：<img> 换成「［图］」，figure/picture/source 只删标签不删内容。

    保守策略：绝不整块吞 <figure>…</figure>，避免图注里夹正文时被吃掉；
    也绝不匹配未闭合的 <img>（宁留一个坏标签，也不破坏 CDATA 边界）。
    KE_NO_IMAGES=0 可临时关掉（排查排版问题时用）。
    """
    if not html or not _NO_IMG:
        return html
    out = _PIC_RE.sub("", html)
    out = _SRC_RE.sub("", out)
    out = _FIG_OPEN_RE.sub("", out)
    out = _IMG_RE.sub(placeholder, out)
    return _IMG_PH_RE.sub(placeholder, out)


def strip_images_feed(raw):
    """整文件级去图：只处理 <description><![CDATA[…]]></description> 内部。"""
    if not raw or not _NO_IMG:
        return raw
    return _DESC_CDATA_RE.sub(
        lambda m: m.group(1) + strip_images(m.group(2)) + m.group(3), raw)


def xml_text(value):
    """转义 XML 文本节点和属性值；标题/正文仍由 CDATA 通道处理。"""
    return html.escape(str(value if value is not None else ""), quote=True)


# ---- V2EX 评论注入 ----
# V2EX 官方 RSS 只有「主题列表」，没有任何评论流（节点/用户/tab/index 全是首帖正文）；
# API 2.0 的 topics/:id/replies 仅对 PRO 开放（匿名直接 401）；但 V1 老接口仍匿名可用：
#   GET https://www.v2ex.com/api/replies/show.json?topic_id=N   一次返回全部回复（无分页）
# 所以评论只能在抓取端自己补进 <description>，不动 workflow。
# 2026-12-17 起：新主题首次入书保留全部非空回复；旧主题发送后的新增回复不追踪。
V2EX_REPLY_MIN = 1        # 1 = 至少有一条非空回复即渲染；0 条回复仍只保留首帖
V2EX_REPLY_SHOW = 0       # 0 = 不截断条数
V2EX_REPLY_CHARS = 0      # 0 = 不截断单条字数
V2EX_REPLY_MAX = 80       # 限速用单轮主题上限；未完成的下一轮继续，不代表抓全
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
# /t/<id>.json 默认只给前 20 楼；完整楼层 ID 在 post_stream.stream，
# 再用 /t/<id>/posts.json?post_ids[]=... 分批补齐。私有插件负责实际分页与完整性标记。
APPINN_REPLY_MIN = 1      # 1 = 至少有一条非空回复即渲染；0 条回复仍只保留首帖
APPINN_REPLY_SHOW = 0     # 0 = 不截断条数
APPINN_REPLY_CHARS = 0    # 0 = 不截断单条字数
APPINN_REPLY_MAX = 80     # 限速用单轮主题上限；未完成的下一轮继续，不代表抓全
APPINN_POST_BATCH = 20    # Discourse post_ids[] 每批楼层数
APPINN_POST_REQUEST_SLEEP = 0.35

# ---- Linux DO：第三方列表 + 官方主题 JSON 分页补全 ----
# 列表镜像只给摘要；完整分页/限流/账本跳过逻辑由私有插件注入。
LINUXDO_REPLY_MIN = 1
LINUXDO_REPLY_SHOW = 0
LINUXDO_REPLY_CHARS = 0
LINUXDO_REPLY_MAX = 160
LINUXDO_ENRICH_HOURS = 36
LINUXDO_PAGE_SIZE = 20
LINUXDO_PAGE_SLEEP = 0.35
LINUXDO_FETCH_TIMEOUT = 30
LINUXDO_JINA_FALLBACK = 1
COCOLOOP_REPLY_MIN = 1
COCOLOOP_REPLY_SHOW = 0
COCOLOOP_REPLY_CHARS = 0
COCOLOOP_REPLY_MAX = 80
COCOLOOP_POST_BATCH = 20
COCOLOOP_POST_REQUEST_SLEEP = 0.35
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
































_TOXIC_RE = re.compile(r"onerror\s*=|eval\s*\(\s*atob|<script\b|javascript:", re.I)
# 2026-12-21 虎嗅官方 feed 混进过一批占位稿（title=untitled + 几十字伪造正文）
_PLACEHOLDER_TITLES = {"untitled", "(无标题)", "无标题", "null", "undefined"}
# 多媒体条目（视频/图集/播客）没有可读正文，归档里写一条占位 + 原文链接，
# 免得 Kindle 上翻到只剩一个标题的空白条目。判断只看可观测证据，不猜：
#   1) enclosure 的 type 带 audio/video
#   2) link 落在已知视频/播客站
#   3) 原文描述里有图、剥图后正文为空 → 图集
_MEDIA_HOST_RE = re.compile(
    r"//(?:[\w-]+\.)?(bilibili\.com|b23\.tv|youtube\.com|youtu\.be|vimeo\.com|"
    r"xiaoyuzhoufm\.com|spotify\.com|podcasts\.apple\.com|music\.163\.com|"
    r"douyin\.com|tiktok\.com|instagram\.com)\b", re.I)
_MEDIA_STUB_MIN = 20      # 剥图后正文少于这个字数，才考虑写占位


def media_stub(it, orig_desc):
    """给无正文的多媒体条目生成占位描述；非多媒体返回空串（保持标题兜底原样）。"""
    link = (it.get("link") or "").strip()
    enc = (it.get("enclosure") or "").lower()
    kind = ""
    if "audio" in enc:
        kind = "音频节目"
    elif "video" in enc or _MEDIA_HOST_RE.search(link):
        kind = "视频"
    elif orig_desc and _IMG_RE.search(orig_desc):
        kind = "图集"
    if not kind:
        return ""
    tag = {"音频节目": "［音频］", "视频": "［视频］", "图集": "［图集］"}[kind]
    if link:
        return "%s本条目是%s，本站不转正文。原文链接：%s" % (tag, kind, link)
    return "%s本条目是%s，源未给出原文链接。" % (tag, kind)


def clean_title(t):
    """标题里夹 <img> 的一律切掉（dgtle 这类论坛源会把表情图塞进标题）。"""
    t = (t or "").strip()
    t = _IMG_RE.sub("", t)
    pos = t.lower().find("<img")
    if pos >= 0:
        t = t[:pos].rstrip()
    return t.strip()


def _filter_items(items, name):
    """拦掉疑似投毒/注入的条目（虎嗅官方 feed 出现过 onerror+eval(atob) 的 XSS 标题）。"""
    kept, dropped = [], 0
    for it in items:
        raw_title = it.get("title") or ""
        raw_desc = it.get("description") or ""
        if _TOXIC_RE.search(raw_title) or _TOXIC_RE.search(raw_desc):
            dropped += 1
            continue
        title = clean_title(raw_title)
        if not title:
            dropped += 1
            continue
        if title.lower() in _PLACEHOLDER_TITLES and len(strip_tags(raw_desc)) < 120:
            dropped += 1
            continue
        it["title"] = title
        kept.append(it)
    if dropped:
        print("[capture_feed] %s 剔除疑似注入/空标题条目 %d 条" % (name, dropped))
    return kept


def write_archive(path, name, items):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    items = _filter_items(items, name)
    now = email.utils.format_datetime(datetime.now(timezone.utc))
    site_url = os.environ.get("KE_FEED_SITE_URL") or "https://example.com/feeds"
    atom_href = quote("feeds/%s.xml" % name, safe="/")
    parts = [
        '<?xml version="1.0" encoding="utf-8"?>',
        '<rss version="2.0" xmlns:atom="http://www.w3.org/2005/Atom">',
        "<channel>",
        "<title>%s · 24h 归档</title>" % xml_text(name),
        "<link>%s</link>" % xml_text(site_url),
        "<description>由 feed-capture 每 2 小时采样并累积的去重归档，"
        "弥补源站 feed 只保留最近数十条的缺陷</description>",
        "<language>zh-cn</language>",
        "<lastBuildDate>%s</lastBuildDate>" % xml_text(now),
        '<atom:link href="%s" rel="self" type="application/rss+xml"/>' % atom_href,
    ]
    for it in items:
        parts.append("<item>")
        parts.append("<title>%s</title>" % cdata_escape(it.get("title") or ""))
        _link = sanitize_url(it.get("link") or "") or (it.get("link") or "")
        xml_link = xml_text(_link)
        parts.append("<link>%s</link>" % xml_link)
        parts.append('<guid isPermaLink="true">%s</guid>' % xml_link)
        orig_desc = it.get("description") or ""
        desc = strip_images(sanitize_html_links(orig_desc))
        if len(strip_tags(desc).strip()) < _MEDIA_STUB_MIN:
            stub = media_stub(it, orig_desc)
            if stub:
                desc = stub
        parts.append("<description>%s</description>" % cdata_escape(desc))
        if it.get("pubDate"):
            parts.append("<pubDate>%s</pubDate>" % xml_text(it["pubDate"]))
        parts.append("</item>")
    parts += ["</channel>", "</rss>", ""]
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(parts))


def cdata_escape(s):
    return "<![CDATA[%s]]>" % s.replace("]]>", "]]&gt;")


# ---- 私有插件加载：站点清单（数据）+ 站点专属解析器（代码）----
def _load_private_layers():
    global SOURCES, SITE_SOURCES, NAV_JUNK
    cfg = os.environ.get("KE_SOURCES_JSON") or os.path.join(REPO_ROOT, "sources", "registry.json")
    try:
        with open(cfg, encoding="utf-8") as fh:
            loaded = json.load(fh)
        if isinstance(loaded, dict):
            SOURCES = loaded
    except Exception as exc:
        print("[capture_feed] 源清单未加载：%s (%s)" % (cfg, exc))
    cfg = os.environ.get("KE_SITES_JSON") or os.path.join(REPO_ROOT, "sources", "sites.json")
    try:
        with open(cfg, encoding="utf-8") as fh:
            loaded = json.load(fh)
        if isinstance(loaded, dict):
            SITE_SOURCES = loaded
    except Exception as exc:
        print("[capture_feed] 站点清单未加载：%s (%s)" % (cfg, exc))
    plug = os.environ.get("KE_PLUGINS") or os.path.join(REPO_ROOT, "sources", "plugins.py")
    if os.path.exists(plug):
        try:
            exec(compile(open(plug, encoding="utf-8").read(), plug, "exec"), globals())
        except Exception as exc:
            print("[capture_feed] 站点插件加载失败：%s (%s)" % (plug, exc))
    # 插件可补充导航噪声词（站点专属），必须在 exec 之后合并
    NAV_JUNK = tuple(NAV_JUNK) + tuple(globals().get("NAV_JUNK_EXTRA") or ())


def _norm_id(k):
    """把 id 归一化后比较：剥掉 custom:/rsshub:/anyfeeder: 等前缀，连字符统一为下划线。
    历史原因同一源在不同文件里有两种写法（custom:shaanxi-zcjd vs shaanxi_zcjd），
    直接字符串比较会产生大量假冲突（曾误判 12 条为"台账盲区"）。"""
    return (k or "").split(":", 1)[-1].replace("-", "_").strip().lower()


def _is_local_url(u):
    """只在本机/容器内可达的地址。云端 Actions 一定解析不了。
    2026-12-22 之前这里只判了 http://127.0.0.1，漏掉 localhost / host.docker.internal / 0.0.0.0，
    导致写这些前缀的源在云端会白跑一遍再失败。"""
    u = (u or "").strip().lower()
    return u.startswith(("http://127.0.0.1", "http://localhost", "http://host.docker.internal",
                         "http://0.0.0.0", "https://127.0.0.1", "https://localhost"))


def _apply_status_gate():
    """状态闸门：registry.tsv 的 status 是唯一权威，json 层必须服从。

    修的是 2026-12-22 查出的真故障：fortune_magazine / huxiu / the_verge / navy_times /
    iol_za / rollingstone / times_of_malta / qbitai / toodaylab 在台账里已 dropped，
    但 registry.json 里还留着，默认档照抓照写 —— feeds 一直在更新。
    也就是说"在台账里撤源"对默认档不生效。现在凡是台账标 dropped/paused 的，
    一律从 json 层剔除，不再参与抓取；stats 会打印被剔除的名单，不允许静默。"""
    global SOURCES, SITE_SOURCES
    reg = os.path.join(REPO_ROOT, "sources", "registry.tsv")
    seen = {}
    if os.path.exists(reg):
        import csv as _csv
        with open(reg, encoding="utf-8") as fh:
            for row in _csv.DictReader(fh, delimiter="\t"):
                st = (row.get("status") or "").strip()
                if st:
                    seen.setdefault(_norm_id(row["id"]), set()).add(st)
    # 只有「该 id 在台账里没有任何 active 行」才闸掉；同名多行里只要有一行是 active 就放行，
    # 否则 huxiu（active + anyfeeder:huxiu dropped）这类会被误剔。
    gate = {n: "dropped/paused" for n, ss in seen.items() if "active" not in ss}
    removed = []
    for name in list(SOURCES):
        st = gate.get(_norm_id(name))
        if st:
            removed.append("%s(%s)" % (name, st)); SOURCES.pop(name)
    for name in list(SITE_SOURCES):
        st = gate.get(_norm_id(name))
        if st:
            removed.append("%s(%s)" % (name, st)); SITE_SOURCES.pop(name)
    if removed:
        print("[capture_feed] 状态闸门剔除 %d 个源（台账 dropped/paused，json 不许再顶着跑）：%s"
              % (len(removed), ", ".join(removed)))


_load_private_layers()
_apply_status_gate()


def merge_status_state(old, today, pass_states):
    """按源记录「今天最后一次观测到的状态」，恢复即出列；换日重置。

    2026-12-22 第四轮：`zero` 一开始取并集，能看见全天了，但**只增不减**——
    凌晨超时、后面档位又抓成功的源会一直留在 `zero` 里；等阶段 2 占位上线、
    断言转 `--rules error`，D2 就会按「zero>0 但 0 条占位」天天报红。
    现在改成按源记最后一次：本档观测到就覆盖，没观测到就沿用上一次。

    `pass_states`: {label: 本档是否有内容(ok 且 items>0)}。
    返回 (今天的 zero 列表, 按源状态字典)。
    """
    state = {}
    if isinstance(old, dict) and old.get("date") == today:
        prev = old.get("source_state")
        if isinstance(prev, dict):
            state.update({k: v for k, v in prev.items() if v in ("ok", "zero")})
        elif old.get("zero"):
            # 老格式只有累积 zero 列表，无从判断谁后来恢复了 → 一律按 zero 起步，
            # 下一档观测到就会掰回来。
            state.update({k: "zero" for k in old["zero"]})
    for label, has_items in (pass_states or {}).items():
        state[label] = "ok" if has_items else "zero"
    return sorted(k for k, v in state.items() if v == "zero"), state


def write_status(out_dir, summary, now=None):
    """把本档抓取结果落到 `_status.json`，`zero` 是「今天最后一次观测仍为 0 条」的源。

    2026-12-22：原来三档（full / light / hourly）覆盖写同一份文件，投递判定每小时读，
    读到的几乎总是最后一档小档——16:48 全量档那 59 个失败源 20 分钟后就没了。
    `pass_now` 保留「这一档实际看到什么」，`zero` + `source_state` 是当天的累积面。
    写盘走临时文件 + `os.replace`，避免并发档位读到半截 JSON。
    """
    import json as _json
    now = now or datetime.now(timezone.utc)
    today = now.astimezone(timezone(timedelta(hours=8))).strftime("%Y-%m-%d")
    pass_states = {x["label"]: bool(x.get("ok") and x.get("items")) for x in summary}
    path = os.path.join(out_dir, "_status.json")
    old = {}
    try:
        with open(path, encoding="utf-8") as fp:
            old = _json.load(fp)
    except Exception:
        old = {}
    zero, state = merge_status_state(old, today, pass_states)
    st = {"at": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
          # 2026-12-22：北京时间日期，给成品断言校验「这份状态是不是本期的」。
          # 只写 at（UTC）会在跨零点时判错，所以单独给 date。
          "date": today,
          "ok": sorted(x["label"] for x in summary if x.get("ok")),
          "zero": zero,
          "source_state": state,
          "pass_now": sorted(k for k, v in pass_states.items() if not v),
          "fail": [{"label": x["label"], "err": x["err"]}
                   for x in summary if not x["ok"]]}
    _tmp = path + ".tmp"
    with open(_tmp, "w", encoding="utf-8") as fp:
        _json.dump(st, fp, ensure_ascii=False, indent=1)
    os.replace(_tmp, path)
    return st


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
                if not live or _is_local_url(live):
                    continue
                # 仅住宅 IP 可抓的源（机房 IP 会被整站拒绝）。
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

        # 并发预取正文（串行 250 个源会把 10 分钟预算吃光）。
        # 政务专用通道不走通用预取：它需要 IPv4、中文请求头和多级中转，
        # 通用 _http_get 的结果/异常不能代表正式抓取路径。
        import concurrent.futures as _cf
        urls = []
        cn_urls = set()
        for _, cfg in targets:
            cfg_urls = cfg.get("urls") or [cfg["url"]]
            for u in cfg_urls:
                if cfg.get("cn_fetch"):
                    cn_urls.add(u)
                elif u not in urls:
                    urls.append(u)
        print("并发预取 %d 个普通 feed（跳过 %d 个政务专用通道）..."
              % (len(urls), len(cn_urls)))

        def _pull(u):
            # 预取只给一次机会、超时压到 12 秒：2 小时一跑，失败下一轮自然补，
            # 不能让一个死链占住线程 90 秒。是否负缓存由主线程按错误类型决定，
            # 避免多个工作线程同时写全局缓存。
            try:
                return u, _http_get(u, 12), None
            except Exception as e:
                return u, None, e

        with _cf.ThreadPoolExecutor(max_workers=32) as ex:
            ok = 0
            permanent_fail = 0
            for u, body, err in ex.map(_pull, urls):
                if err is None:
                    _RAW_CACHE[u] = body
                    ok += 1
                elif _is_permanent_http_error(err):
                    _RAW_ERR[u] = err
                    permanent_fail += 1
        print("预取完成：成功 %d / %d，确定性失败缓存 %d"
              % (ok, len(urls), permanent_fail))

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
                    body = (http_get_cn(u) if cfg.get("cn_fetch")
                            else http_get(u, force_jina=bool(cfg.get("jina_fallback"))))
                    got = run_parser(PAGE_PARSERS[parser], body, cfg) \
                    if (parser and PAGE_PARSERS.get(parser) and globals().get("run_parser")) else parse_items(body)
                    break
                except Exception as e:
                    err = e
                    if _is_permanent_http_error(e):
                        break
                    if attempt < FAIL_RETRY:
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
        if name == "cocoloop_forum":
            archive = cocoloop_merge(archive)
            fetched = cocoloop_merge(fetched)

        merged = {}
        for it in archive:
            if it.get("link"):
                merged[it["link"]] = it
        before_keys = set(merged.keys())

        # 仅住宅/境内 IP 可抓的源：机房 IP 拿不到正文，
        # 所以必须在这一步把正文写进 description，别指望投递端再去抓页面。
        _cfg0 = cfg or {}
        if _cfg0.get("body_fill") == "window_rich":
            _bf = globals().get((_cfg0.get("body_fn") or "") + "_body")
            rich = {k for k, v in merged.items()
                    if len(re.sub(r'<[^>]+>', '', v.get("description") or "")) >= BODY_FILL_MIN}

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
                if n >= BODY_FILL_MAX:
                    break
                n += 1
                try:
                    body = _bf(it["link"])
                except Exception as e:
                    print("  ! 正文抓取失败 %s: %s" % (it["link"], e))
                    continue
                text = re.sub(r'<[^>]+>', '', body)
                if len(text) >= BODY_FILL_MIN:
                    it["description"] = body
                else:
                    print("  ! 正文过短(%d字)，保留标题兜底 %s" % (len(text), it["link"]))
            print("  · 正文尝试 %d 篇，命中原站 %d 篇" % (n, len(rich)))

        # 稀疏源：站点在境内、海外出口时通时不通，正文在归档侧一次补齐，
        # 免得投递端再去抓。条数本来就少（一天一两篇），窗口内全补。
        if _cfg0.get("body_fill") == "window_all":
            _bf2 = globals().get((_cfg0.get("body_fn") or "") + "_body")
            n = 0
            # 先把归档里已有的长正文继承到本轮抓到的副本上：否则每轮都会把
            # 名额重新花在同一批「刚抓到、description 只有列表摘要」的新稿上，
            # 更早缺正文的条目永远轮不到（toodaylab 实测卡住 20 篇）。
            for _it in fetched:
                _old = merged.get(_it.get("link"))
                if _old and len(re.sub(r'<[^>]+>', '', _old.get("description") or "")) \
                        > len(re.sub(r'<[^>]+>', '', _it.get("description") or "")):
                    _it["description"] = _old["description"]
            # 本轮新抓到的条目还没并进 merged，只遍历 merged 会漏补（新稿永远空正文）
            _pmap = {}
            for _it in list(fetched) + list(merged.values()):
                if _it.get("link"):
                    _pmap.setdefault(_it["link"], _it)
            # 2026-12-21 修：原来按 pubDate 字符串排序，RFC822 里星期/月是英文缩写，
            # 排出来是「Sun… / Mon…」的字母序而不是时间序，导致补正文的名额被随机老稿吃掉，
            # 真正缺正文的新稿一直轮不到（toodaylab 25 篇新稿就这样被卡住）。
            # 摘要型源（CSDN 这类）：RSS 的 description 是 14–255 字摘要，沿用
            # 「≥200 字就当已有正文」会把长摘要稿永远挡在补正文门外（2026-12-21 CSDN 实测 6/20 被跳过）。
            # body_always=true 时把「已有正文」判据抬到 600 字（该源摘要上限 255，全文最短 1383）。
            _gate = int(_cfg0.get("body_gate") or (600 if _cfg0.get("body_always") else 200))
            _pool = sorted([x for x in _pmap.values()
                            if (x.get("pubDate") or "") and not x.get("enclosure")],
                           key=lambda x: parse_time(x.get("pubDate"))
                           or datetime.min.replace(tzinfo=timezone.utc), reverse=True)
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
                if len(re.sub(r'<[^>]+>', '', it.get("description") or "")) >= _gate:
                    continue
                if n >= 30:
                    break
                try:
                    body_html = _bf2(it["link"])
                except Exception as e:
                    print("  ! 正文抓取失败 %s: %s" % (it["link"], e))
                    continue
                n += 1
                if len(re.sub(r'<[^>]+>', '', body_html)) >= 100:
                    it["description"] = body_html
                else:
                    print("  ! 正文过短，保留标题 %s" % it["link"])
            print("  · 气象正文补抓 %d 篇" % n)

        # 可读正文提取在部分文章页会失败，归档侧直接补抓段落。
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
            if globals().get("v2ex_inject"):
                v2ex_inject(kept)
        if name == "appinn_forum":
            if globals().get("appinn_enrich"):
                appinn_enrich(kept)
        if name == "cocoloop_forum":
            if globals().get("cocoloop_enrich"):
                cocoloop_enrich(kept)
        if name == "linuxdo_latest":
            if globals().get("linuxdo_enrich"):
                linuxdo_enrich(kept)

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
        write_status(OUT_DIR, summary)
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
        # 2026-12-21 修正：这个文件是投递流水线每期自己生成的「期窗口锁」
        # （deliver.yml 第 196 行跑 window_gate.py 写入，第 219 行 git add -f 强制入库）。
        # 抓取端若无差别消费它，等于每 2 小时把归档裁回「上一期投递窗口」，
        # 白天抓到的新闻会被永久删掉（气象源 20 条被削成 1 条就是这因）。
        # 所以只认「强制重发」：字段名以 window_gate 写出的 forced 为准，
        # 兼容旧拼写 force；重发脚本也可以用 KE_WINDOW_FILTER=1 显式要求裁。
        force = bool(ov.get("forced") or ov.get("force")) \
            or os.environ.get("KE_WINDOW_FILTER", "") == "1"
        if not force:
            print("override 是日常期窗口锁（forced=false），本次不裁归档")
            return
        # 强制重发：窗口可能比 6 小时旧（补发历史区间），放行，不做过期拦截。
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
    """兜底：把 OUT_DIR 里所有 feed 的 href 与图片过一遍清洗，包括本次 --skip 的源。"""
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
        new = strip_images_feed(sanitize_html_links(raw))
        new = _TITLE_CDATA_RE.sub(
            lambda m: m.group(1) + clean_title(m.group(2)) + m.group(3), new)
        new = strip_images_feed(new)
        if new != raw:
            with open(path, "w", encoding="utf-8") as f:
                f.write(new)
            fixed += 1
            print("  清洗链接/去图：%s" % fn)
    print("== URL 清洗 / 去图完成，改动 %d 个 feed" % fixed)
    return fixed


if __name__ == "__main__":
    sys.exit(main())
