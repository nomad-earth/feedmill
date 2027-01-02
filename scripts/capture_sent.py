# -*- coding: utf-8 -*-
"""发信前拦截 KindleEar 的邮件：把 EPUB 改回可重排 + 留底 + 体检。

用法：挂载成 /patch_site/sitecustomize.py，并设 PYTHONPATH=/patch_site。
容器里所有 python3 进程启动时自动加载本文件，把
smtplib.SMTP.send_message / sendmail 包一层。

为什么要改：Amazon 的 Send to Kindle 收到 EPUB 后转 KFX，只有当书在 OPF 里声明
    <meta property="rendition:layout">pre-paginated</meta>
（或 spine 上带 properties="rendition:layout-pre-paginated"）时才按「固定版式」排版，
表现就是像 PDF：字号改不了、页面不能重排。把这类声明去掉、改成 reflowable，
Kindle 才会按普通电子书重排。

同时产出体检报告，写明这本书「改之前」的版式声明是什么，便于回溯。
报告写到 EBOOK_SAVE_DIR（/data/books，Actions 产物）和 /data（进 git 的 data/ 目录）。

任何异常都吞掉，绝不能影响投递本身。
"""
import io
import os
import re
import sys
import json
import time
import smtplib
import socket
import zipfile
import xml.etree.ElementTree as _ET
from html import unescape as html_unescape

_SAVE_DIR = os.environ.get("EBOOK_SAVE_DIR") or "/data/books"
_EPUB_EXT = (".epub",)
_EBOOK_EXT = (".epub", ".mobi", ".azw3", ".pdf", ".txt")


def install_local_archive_dns_fallback():
    """host.docker.internal 无法解析时，回退到 host 网络模式下的本机回环地址。

    能正常解析该主机名的环境（例如 Docker Desktop）完全走原逻辑；只有 DNS
    明确失败且主机名精确匹配时才改写，避免影响其他域名。
    """
    if os.environ.get("KE_LOCAL_ARCHIVE_DNS_FALLBACK", "1") == "0":
        return

    original_getaddrinfo = socket.getaddrinfo
    docker_host = "host.docker.internal"
    loopback_host = "127.0.0.1"

    def fallback_getaddrinfo(host, port, family=0, type=0, proto=0, flags=0):
        try:
            return original_getaddrinfo(host, port, family, type, proto, flags)
        except socket.gaierror:
            if host != docker_host:
                raise
            return original_getaddrinfo(
                loopback_host, port, family, type, proto, flags)

    socket.getaddrinfo = fallback_getaddrinfo


# ---------------------------------------------------------------- epub 归一化
META_PROP_DROP = [
    "rendition:orientation", "rendition:spread", "rendition:flow",
    "book-type", "orientation-lock", "original-resolution",
    "zero-gutter", "zero-margin", "region-mag", "primary-writing-mode",
    "cover-thumbnail",
]
META_NAME_DROP = [
    "fixed-layout", "orientation-lock", "original-resolution", "book-type",
    "zero-gutter", "zero-margin", "region-mag", "primary-writing-mode",
    "cover-thumbnail", "viewport",
]


def _strip_meta(text, prop=None, name=None):
    removed = 0
    key = "property" if prop else "name"
    val = prop or name
    pats = [
        r'<meta\s[^>]*%s="%s"[^>]*/\s*>' % (key, re.escape(val)),
        r'<meta\s[^>]*%s="%s"[^>]*>.*?</meta>' % (key, re.escape(val)),
    ]
    for p in pats:
        text, n = re.subn(p, "", text, flags=re.I | re.S)
        removed += n
    return text, removed


def _patch_opf(opf):
    f = {"layout_before": None, "meta_removed": 0, "spine_items_unpinned": 0,
         "spine_count": 0}
    m = re.search(r'<meta\s[^>]*property="rendition:layout"[^>]*>\s*([^<]*?)\s*</meta>',
                  opf, re.I | re.S)
    if m:
        f["layout_before"] = m.group(1)
        if m.group(1).lower() != "reflowable":
            opf = (opf[:m.start()]
                   + '<meta property="rendition:layout">reflowable</meta>'
                   + opf[m.end():])
            f["layout_forced"] = True
    for prop in META_PROP_DROP:
        opf, n = _strip_meta(opf, prop=prop)
        f["meta_removed"] += n
    for name in META_NAME_DROP:
        opf, n = _strip_meta(opf, name=name)
        f["meta_removed"] += n

    def _unpin(mm):
        attrs = mm.group(0)
        props = re.findall(r'properties="([^"]*)"', attrs, re.I)
        if props:
            kept = [p for p in props[0].split()
                    if p.lower() != "rendition:layout-pre-paginated"]
            f["spine_items_unpinned"] += 1
            if kept:
                attrs = re.sub(r'properties="[^"]*"',
                               'properties="%s"' % " ".join(kept), attrs, flags=re.I)
            else:
                attrs = re.sub(r'\s*properties="[^"]*"', "", attrs, flags=re.I)
        return attrs

    # EPUB2 里混进 EPUB3 专属标记，是 Amazon 退化成固定版式的头号已知原因
    # （2026-10-22 Meta 说明书首版即踩此坑）。声明 2.0 就一律清干净。
    if re.search(r'<package[^>]*version="2\.0"', opf, re.I):
        for bad in ('properties="nav"', "properties='nav'",
                    'properties="cover-image"', "properties='cover-image'"):
            if bad in opf:
                opf = opf.replace(bad, "")
                f["meta_removed"] += 1
        opf, n = re.subn(r'<meta\s[^>]*property="dcterms:modified"[^>]*>.*?</meta>',
                         "", opf, flags=re.I | re.S)
        f["meta_removed"] += n
        opf, n = re.subn(r'<meta\s[^>]*property="dcterms:modified"[^>]*/>', "", opf, flags=re.I)
        f["meta_removed"] += n
        if re.search(r'href="[^"]*nav\.xhtml"', opf, re.I):
            f["has_nav_xhtml"] = True

    opf = re.sub(r'<itemref\s[^>]*>', _unpin, opf, flags=re.I)
    f["spine_count"] = len(re.findall(r"<itemref\b", opf, re.I))
    if "rendition:layout" not in opf.lower() and \
            re.search(r'<package[^>]*version="3\.0"', opf, re.I):
        opf = re.sub(r"</metadata>",
                     '<meta property="rendition:layout">reflowable</meta></metadata>',
                     opf, count=1, flags=re.I)
        f["layout_added"] = True
    return opf, f


_EXT_A_RE = re.compile(r'<a\b([^>]*)>(.*?)</a>', re.I | re.S)


def _repair_minimal(html):
    """坏页兜底：只保文字、重包一层最简良构 XHTML。

    2026-12-09 还有一类坏页来自源站正文本身，例如某篇讲 LaTeX/OMML 的文章里
    直接出现 <m:omath/>、<m:omathpara xmlns:m="…"> 这种未声明前缀的标签，
    calibre 原样带进 xhtml → Amazon 解析失败整本退件（E999）。
    这一页的排版会丢，但文字一句不少。
    """
    body = html.split("<body", 1)[-1]
    text = re.sub(r"<[^>]+>", " ", body)
    text = text.replace("</body>", " ").replace("</html>", " ")
    text = html_unescape(text)
    text = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", text)
    text = re.sub(r"\s+", " ", text).strip()
    m = re.search(r"<title>(.*?)</title>", html, re.S)
    title = html_unescape(m.group(1).strip()) if m else "article"
    title = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", title)
    esc = lambda s: (s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;"))
    return ("<?xml version='1.0' encoding='utf-8'?>\n"
            '<html xmlns="http://www.w3.org/1999/xhtml"><head><title>%s</title>'
            '<link rel="stylesheet" type="text/css" href="../../stylesheet.css"/>'
            "</head><body><p>%s</p></body></html>") % (esc(title), esc(text))


def _scan_malformed(data, sample=5):
    """发信前最后一道体检：整本逐个 xhtml/opf/ncx 过一遍 XML 解析。

    2026-12-09 的 E999 退件就是坏页造成的。这里只统计，不改内容。
    """
    bad = []
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            for n in z.namelist():
                if n.lower().endswith((".xhtml", ".html", ".htm", ".opf", ".ncx")):
                    try:
                        _ET.fromstring(z.read(n))
                    except Exception:
                        bad.append(n)
    except Exception:
        return []
    return bad


_MIN_PAGE = ('<?xml version="1.0" encoding="utf-8"?>\n'
             '<html xmlns="http://www.w3.org/1999/xhtml"><head><title>missing</title>'
             '</head><body><p>本页原文结构异常，已省略排版。</p></body></html>')


def _force_clean(data):
    """发信前硬闸：把仍然坏着的 xhtml 页替换成最小良构页，保证整本 0 坏页。

    `_repair_minimal` 也有救不回来的页（源站 HTML 缺 body、正文里带二进制字符、
    或注释注入把结构弄坏）。这类页若原样留下，Amazon 仍会整本退件（E999）。
    这里用「删页保结构」换「不发坏书」：极少数页丢正文，但整本一定能被解析。
    返回 (新字节, 被替换的页数)。
    """
    try:
        zin = zipfile.ZipFile(io.BytesIO(data))
    except Exception:
        return data, 0
    bad = set()
    for n in zin.namelist():
        if n.lower().endswith((".xhtml", ".html", ".htm")):
            try:
                _ET.fromstring(zin.read(n))
            except Exception:
                bad.add(n)
    if not bad:
        return data, 0
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zout:
        zi = zipfile.ZipInfo("mimetype")
        zi.compress_type = zipfile.ZIP_STORED
        zout.writestr(zi, zin.read("mimetype"))
        for n in zin.namelist():
            if n == "mimetype":
                continue
            if n in bad:
                zout.writestr(n, _MIN_PAGE.encode("utf-8"),
                              compress_type=zipfile.ZIP_DEFLATED)
            else:
                zout.writestr(n, zin.read(n), compress_type=zipfile.ZIP_DEFLATED)
    return out.getvalue(), len(bad)


# Kindle 转换兼容（2026-12-09 E013）：Amazon 的 Send to Kindle 转换器不认
# EPUB3 的 <picture>/<template>/<details>/<dialog>、MathML，以及 flex/grid/position:fixed
# 布局，内容多时先报 E013（Incompatible Elements）、再报 E999。发信前把整本
# 降级成「纯 EPUB2 安全子集」：白名单外的标签一律删掉（文字保留），CSS 里的
# flex/grid/fixed 改成 block/static。
_KINDLE_KEEP = set("""
html head title link meta body style
p div span a br img hr h1 h2 h3 h4 h5 h6
ul ol li dl dt dd table caption thead tbody tfoot tr td th col colgroup
em strong i b u s strike center font small big sub sup
blockquote pre code samp kbd var tt cite q abbr acronym address dfn ins del
figure figcaption section article nav header footer aside main
form label map area
""".split())

_TAG_RE = re.compile(r"<(/?)([a-zA-Z][\w:.\-]*)([^>]*)>", re.S)


def _kindle_safe(html):
    """删掉白名单外的标签（含 MathML、picture/template、源站残留伪标签）。"""
    removed = 0

    def sub(m):
        nonlocal removed
        if m.group(2).lower() in _KINDLE_KEEP:
            return m.group(0)
        removed += 1
        return ""

    return _TAG_RE.sub(sub, html), removed


_CSS_FIX = (
    (r"display\s*:\s*(?:inline-)?(?:flex|grid)", "display:block"),
    (r"position\s*:\s*fixed", "position:static"),
    (r"(?<![-\w.])flex(?:-[a-z-]+)?\s*:\s*[^;}]+;?", ""),
    (r"white-space\s*:\s*(?:pre-wrap|pre-line|pre|nowrap)\b", "white-space:normal"),
    (r"display\s*:\s*table[a-z\-]*", "display:block"),
    (r"@page[^{]*\{[^}]*\};?", ""),
    (r"-webkit-[a-z\-]+\s*:\s*[^;}]+;?", ""),
)


def _fix_css(text):
    n = 0
    for pat, rep in _CSS_FIX:
        text, k = re.subn(pat, rep, text, flags=re.I)
        n += k
    return text, n


# ---------------------------------------------------------- CSS 瘦身（E999 修复）
# 2027-01-02 事故：每日资讯(2027-01-02_08-36).epub 被 Amazon 判
#   E999 - Send to Kindle Internal Error（退信 09:22 实收）。
# 归因（docs/playbooks/kindle-delivery-failure-atlas.md）：KindleEar 出书把页面里
# 出现过的所有 class 全量写进 stylesheet.css，其中约三分之二是从没被用过的死规则；
# 样式表 368KB / 3455 条规则时转换器内部崩 E999，同一册仅把样式表换掉就 Delivered。
# 已验证可通过区间：死规则 0 且整表 ≤ 209,605 字节。
#
# 公开仓这份脚本此前只有「flex/grid 改 block」的逐条降级，样式表体积一点没动 ——
# 也就是说 12-20 在私有仓验证过、且一直在私仓生效的 _slim_css 从来没进公开仓，
# 而每日投递跑的正是公开仓这一份。本次把私仓那版搬过来（同一阈值、同一策略）：
#   超过 48KB 才动手；只丢纯 .calibreN 逐元素规则（327KB 里约 3000/3449 条），
#   保留 .calibre_navbar 这类有语义的规则，再把 BASE_CSS 兜在最前面；
#   裁完仍超阈值就退回 BASE_CSS。
# 为什么不做「一律换成 BASE_CSS」：2026-12-20 试过整表替换，按钮条、字号层级、
# 分隔线全没了，读者一眼看出排版变粗糙（私仓 _slim_css 注释里记着这次返工）。
# 同时把瘦身前的字节/规则/死规则数写进体检报告，失败时可回溯、可自证。
CSS_SLIM_LIMIT = 48 * 1024

BASE_CSS = """body { margin: 0 0.35em; padding: 0; font-size: 1em; line-height: 1.5; }
p { margin: 0.35em 0; text-indent: 0; }
h1, h2, h3 { margin: 0.6em 0 0.3em; font-weight: bold; }
h2 { font-size: 1.1em; }
a { color: inherit; text-decoration: underline; }
div { margin: 0; padding: 0; }
img { max-width: 100%; height: auto; }
ul, ol { margin: 0.3em 0 0.3em 1.2em; }
hr { border: 0; border-top: 1px solid #999; margin: 0.6em 0; }
"""

BASE_CSS_BYTES = len(BASE_CSS.encode("utf-8"))

_SEL_RE = re.compile(r"([^{}]+)\{")
_CLS_RE = re.compile(r"\.([A-Za-z_][-\w]*)")


def _css_audit(css_text, used_classes):
    """数一份 CSS 的规则数/死规则数（死规则 = 选择器里的 class 书里根本没用过）。"""
    rules = 0
    dead = 0
    for sel in _SEL_RE.findall(css_text or ""):
        sel = sel.strip()
        if not sel or sel.startswith("@"):
            continue
        rules += 1
        cls = _CLS_RE.findall(sel)
        if cls and not any(c in used_classes for c in cls):
            dead += 1
    return rules, dead


def _slim_css(text):
    """超阈值的样式表：丢掉逐元素的 .calibreN 规则，保留其余语义规则。

    返回瘦身后的文本；不需要瘦身（≤ CSS_SLIM_LIMIT）时返回 None。
    策略与私仓 scripts/capture_sent.py 的 _slim_css 一致（2026-12-20 定案）。
    """
    try:
        if len(text.encode("utf-8")) <= CSS_SLIM_LIMIT:
            return None
    except Exception:
        return None
    try:
        rules = re.findall(r"([^{}]+)\{([^{}]*)\}", text)
        keep = []
        for sel, body in rules:
            sel = " ".join(sel.split())
            if not sel or sel.startswith("@"):
                continue
            # 纯 .calibreN / .calibreN .calibreM 这类逐元素规则丢掉
            if re.fullmatch(r"(?:\.calibre\d+)(?:\s+.calibre\d+)*", sel):
                continue
            keep.append(sel + "{" + " ".join(body.split()) + "}")
        slim = BASE_CSS + "\n" + "\n".join(keep)
        if len(slim.encode("utf-8")) > CSS_SLIM_LIMIT:
            return BASE_CSS
        return slim
    except Exception:
        return BASE_CSS


def _slim_css_entries(zin, names, new_data, used_classes):
    """对书里每个 .css 做瘦身，返回统计列表（写进体检报告）。"""
    stats = []
    for n in names:
        if not n.lower().endswith(".css"):
            continue
        try:
            s = zin.read(n).decode("utf-8", "replace")
        except Exception:
            continue
        rules, dead = _css_audit(s, used_classes)
        before = len(s.encode("utf-8"))
        slim = _slim_css(s)
        if slim:
            new_data[n] = slim.encode("utf-8")
        stats.append({"file": n,
                      "before_bytes": before,
                      "after_bytes": len(slim.encode("utf-8")) if slim else before,
                      "rules": rules,
                      "dead_rules": dead,
                      "slimmed": bool(slim)})
    return stats


def _strip_ext_links(html):
    """把指向站外的 <a> 去掉、保留可见文字。

    2026-10-22 做过 A/B：同一本书去掉外链后 Kindle 就能调字号，
    留着外链就固定版式。Amazon 官方没写这条，但实测可复现。
    站内锚点（#xxx）和 toc 里的相对链接一律保留，不影响目录跳转。
    """
    removed = 0

    def _sub(m):
        nonlocal removed
        attrs, inner = m.group(1), m.group(2)
        href = re.search(r'href="([^"]*)"', attrs, re.I)
        if href and re.match(r'(?i)^(https?:)?//', href.group(1).strip()):
            # 2026-12-09 事故：源站里存在交叉嵌套的锚点（<a> 跨过 </span> 或
            # <strong><a ...>文字</strong></a> 这类非法嵌套）。非贪婪匹配会从上一
            # 个 <a> 一路吃到后面的 </a>，把中间整段吞掉，结果留下悬空的
            # <a href="https://…"> 和孤立的 </span>，页面不再是良构 XML，
            # Amazon 转换器整本退件（E999）。凡是 inner 里还有 <a 的，说明这次
            # 匹配跨锚点了，一律不动，宁可留一个外链也不能弄坏 XML。
            if re.search(r'<a\b', inner, re.I):
                return m.group(0)
            removed += 1
            return inner
        return m.group(0)

    return _EXT_A_RE.sub(_sub, html), removed


# 语言声明纠偏（2026-12-13，E016 归因锁定）：STK 按 dc:language 选重排路径，
# 声明 zh 而正文几乎全拉丁字母的册会被判「不可重排」，整本按原版式投递（设备上像 PDF）。
LANG_CJK_THRESHOLD = 0.05
LANG_MIN_CHARS = 500
_CJK_RE = re.compile(r"[\u3400-\u4DBF\u4E00-\u9FFF\uF900-\uFAFF]")
_LATIN_RE = re.compile(r"[A-Za-z]")


def _text_profile(zin, infos):
    """统计正文汉字/拉丁字母数量，返回 (cjk, latin)。"""
    cjk = latin = 0
    for i in infos:
        n = i.filename
        if not n.lower().endswith((".xhtml", ".html", ".htm")):
            continue
        try:
            txt = zin.read(n).decode("utf-8", "replace")
        except Exception:
            continue
        txt = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", txt, flags=re.I | re.S)
        txt = re.sub(r"<[^>]+>", " ", txt)
        cjk += len(_CJK_RE.findall(txt))
        latin += len(_LATIN_RE.findall(txt))
    return cjk, latin


def _patch_language(opf, cjk, latin):
    """声明 zh* 且汉字占比 < 阈值时改 dc:language 为 en。返回 (opf, findings)。"""
    findings = {}
    lang_m = re.search(r'<dc:language(?:\s[^>]*)?>(.*?)</dc:language>', opf, re.I | re.S)
    if not lang_m:
        return opf, findings
    cur = (lang_m.group(1) or "").strip()
    findings["lang_before"] = cur
    total = cjk + latin
    if total < LANG_MIN_CHARS:
        findings["lang_reason"] = "text_too_short"
        return opf, findings
    ratio = float(cjk) / float(total)
    findings["cjk_ratio"] = round(ratio, 6)
    if cur.lower().startswith("zh") and ratio < LANG_CJK_THRESHOLD:
        opf = opf[:lang_m.start()] + lang_m.group(0).replace(lang_m.group(1), "en") + opf[lang_m.end():]
        findings["lang_after"] = "en"
        findings["lang_reason"] = "latin_dominant"
    else:
        findings["lang_after"] = cur
    return opf, findings


def fix_epub_bytes(data):
    """返回 (新字节, 报告)。失败原样返回。"""
    report = {"bytes_before": len(data or b"")}
    if not data or not data.startswith(b"PK"):
        report["status"] = "not_zip"
        return data, report
    try:
        zin = zipfile.ZipFile(io.BytesIO(data))
        infos = zin.infolist()
        names = [i.filename for i in infos]

        opf_path = None
        try:
            container = zin.read("META-INF/container.xml").decode("utf-8", "replace")
            mm = re.search(r'full-path="([^"]+)"', container)
            if mm:
                opf_path = mm.group(1)
        except KeyError:
            pass
        if not opf_path:
            cands = [n for n in names if n.lower().endswith(".opf")]
            opf_path = cands[0] if cands else None
        report["opf"] = opf_path
        if not opf_path:
            report["status"] = "no_opf"
            return data, report

        opf_raw = zin.read(opf_path).decode("utf-8", "replace")
        report["opf_head"] = opf_raw[:2500]
        report["package_tag"] = (re.search(r"<package[^>]*>", opf_raw, re.I) or [""])[0] if \
            re.search(r"<package[^>]*>", opf_raw, re.I) else ""
        opf, f = _patch_opf(opf_raw)
        report.update(f)
        try:
            _cjk, _latin = _text_profile(zin, infos)
            opf, _lf = _patch_language(opf, _cjk, _latin)
            report.update(_lf)
        except Exception as _e:
            report["lang_skipped"] = "%s: %s" % (type(_e).__name__, str(_e)[:60])

        new_data = {opf_path: opf.encode("utf-8")}
        viewport_fixed = 0
        links_removed = 0
        unsafe_tags = 0
        css_fixed = 0
        xml_reverted = 0
        rebuilt = 0
        used_classes = set()
        for i in infos:
            n = i.filename
            if n == opf_path or n.endswith("/"):
                continue
            if n.lower().endswith((".xhtml", ".html", ".htm")):
                try:
                    h = zin.read(n).decode("utf-8", "replace")
                    for attr in re.findall(r'class="([^"]*)"', h):
                        used_classes.update(attr.split())
                    h, k = re.subn(r'<meta\s[^>]*name="viewport"[^>]*/?\s*>', "", h, flags=re.I)
                    viewport_fixed += k
                    h, u = _kindle_safe(h)
                    unsafe_tags += u
                    h, m2 = _strip_ext_links(h)
                    links_removed += m2
                    enc = h.encode("utf-8")
                    try:
                        _ET.fromstring(enc)
                        if k or m2 or u:
                            new_data[n] = enc
                    except Exception:
                        # 改完或本来就坏：先尝试保文字重包，救不回来再退回原文
                        rep2 = _repair_minimal(h)
                        try:
                            _ET.fromstring(rep2.encode("utf-8"))
                            new_data[n] = rep2.encode("utf-8")
                            rebuilt += 1
                        except Exception:
                            xml_reverted += 1
                except Exception:
                    pass
        report["viewport_removed"] = viewport_fixed
        report["ext_links_removed"] = links_removed
        report["unsafe_tags_removed"] = unsafe_tags
        report["pages_rebuilt"] = rebuilt
        report["xml_reverted"] = xml_reverted
        report["items"] = len(infos)
        report["images"] = len([n for n in names
                                if n.lower().endswith((".jpg", ".jpeg", ".png", ".gif", ".svg"))])

        # CSS 整表降级（2027-01-02 E999 修复）：换成 BASE_CSS，死规则归零。
        # 原先的逐条 flex/grid→block 降级已被整表替换覆盖，css_fixed 保留为 0
        # 只是为了 demo_build 等调用方还能读到这个字段。
        try:
            css_stats = _slim_css_entries(zin, names, new_data, used_classes)
        except Exception as _e:
            css_stats = []
            report["css_error"] = "%s: %s" % (type(_e).__name__, str(_e)[:60])
        report["css_fixed"] = css_fixed
        report["css_entries"] = len(css_stats)
        report["css_files"] = [c["file"] for c in css_stats]
        report["css_bytes_before"] = sum(c["before_bytes"] for c in css_stats)
        report["css_bytes_after"] = sum(c["after_bytes"] for c in css_stats)
        report["css_rules_before"] = sum(c["rules"] for c in css_stats)
        report["css_dead_rules_before"] = sum(c["dead_rules"] for c in css_stats)
        report["css_slimmed_files"] = [c["file"] for c in css_stats if c["slimmed"]]
        report["css_classes_used"] = len(used_classes)

        out = io.BytesIO()
        with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zout:
            for i in infos:
                n = i.filename
                if n == "mimetype":
                    zi = zipfile.ZipInfo("mimetype")
                    zi.compress_type = zipfile.ZIP_STORED
                    zout.writestr(zi, zin.read("mimetype"))
                elif n in new_data:
                    zout.writestr(n, new_data[n], compress_type=zipfile.ZIP_DEFLATED)
                else:
                    try:
                        zout.writestr(n, zin.read(n), compress_type=zipfile.ZIP_DEFLATED)
                    except Exception:
                        info = zipfile.ZipInfo(n)
                        info.compress_type = zipfile.ZIP_DEFLATED
                        zout.writestr(info, b"")
        fixed = out.getvalue()
        # 逐句注释（2026-12-07）：接在 reflow 修复之后，同一份字节上做。
        # 2026-12-09 加固：注入前先扫一遍坏页，注入后若坏页变多，说明是注注入坏的，
        # 直接回退到注入前，绝不让注释把整本弄坏（全量补注时注入面会大很多）。
        # 2026-12-17 项目终止：用户决定逐句翻译 + 注释跳转（脚注弹窗）整条链路停用。
        # 默认不开；只有显式设 KE_NOTES=on 时才注入（留作回溯实验的唯一开关）。
        # 正文不再有任何译文，标题双语由既有逻辑保留、与此无关。
        _notes_on = os.environ.get("KE_NOTES", "off").strip().lower() == "on"
        if not _notes_on:
            report["notes_skipped"] = "disabled_by_decision_2026-12-17"
        else:
            try:
                _pre_bad = len(_scan_malformed(fixed))
            except Exception:
                _pre_bad = 0
            try:
                import notes_inject
                cand, _nrep = notes_inject.inject_with_report(fixed)
                _post_bad = len(_scan_malformed(cand))
                if _post_bad > _pre_bad:
                    report["notes_skipped"] = "注入引入坏页 %d>%d，已回退" % (_post_bad, _pre_bad)
                else:
                    fixed = cand
                    report["notes"] = _nrep
            except Exception as e:
                report["notes_skipped"] = "%s: %s" % (type(e).__name__, str(e)[:60])
        # 硬闸：还有坏页就替换成最小良构页，保证发出去的这本 0 坏页
        try:
            fixed, _forced = _force_clean(fixed)
            if _forced:
                report["pages_forced_minimal"] = _forced
        except Exception:
            pass
        report["bytes_after"] = len(fixed)
        report["status"] = "fixed"
        try:
            bad = _scan_malformed(fixed)
            report["malformed_pages"] = len(bad)
            report["malformed_sample"] = bad[:5]
        except Exception:
            pass
        return fixed, report
    except Exception as e:
        report["status"] = "error"
        report["error"] = "%s: %s" % (type(e).__name__, e)
        return data, report


# ---------------------------------------------------------------- 发信拦截
def _stamp():
    return time.strftime("%Y%m%d-%H%M%S")


def _is_epub(part):
    fn = (part.get_filename() or "").lower()
    if fn.endswith(".epub"):
        return True
    ct = (part.get_content_type() or "").lower()
    return ct in ("application/epub+zip", "application/epub")



# ---------- 分册（2026-12-09：E999 来自单本页片数过多；环状导航导致整机卡死） ----------
# -*- coding: utf-8 -*-
"""v2 分册：切册但不改阅读体验。

每册 = 一本完整的缩微书：
  目录页(ke_toc_k) -> 刊头菜单页(ke_home_k) -> 各源首页(feed_N/index_u*) -> 各文章页
每篇文章页底部按钮：<< | Prev | TOC | Sec | Main | Next | >>
所有链接只指向本册内实际存在的文件；册首/册尾按"书的边界"自然省略。

不改母本正文内容，只重写导航与目录/菜单/源首页的条目集合。
"""
import io, re, zipfile, posixpath, html as _html

SPLIT_MAX_PAGES = 1800
SPLIT_MIN_PARTS = 3
FOLD_MAX_PAGES = 1800

NAVBAR_RE = re.compile(r'<div class="calibre_navbar">.*?</div>', re.S)
# 源首页可能被 KindleEar 切成续页（feed_106/index_u595_split_000.html）。12-25 起
# 私有仓已认这种名字，公开仓没跟上：续页命不中就会被当成「不是源首页」，
# 它后面的文章全部不计入 total → 分册判断按偏低口径算 → 2260 页的书不分册 → E999。
FEED_IDX_RE = re.compile(r'^feed_(\d+)/(?:index_u\d+(?:_split_\d+)?|index)\.html$')
SPLIT_ART_RE = re.compile(r'^feed_(\d+)/article_(\d+)/index_u\d+_split_\d+\.html$')
ART_RE = re.compile(r'^feed_(\d+)/article_(\d+)/index_u\d+\.html$')
LI_ART_RE = re.compile(r'<li id="article_(\d+)"')


def _rel(page, target):
    return posixpath.relpath(target, posixpath.dirname(page) or ".")



def _tbl_to_paras(inner):
    rows = re.findall(r"<tr[^>]*>([\s\S]*?)</tr>", inner, re.I)
    lines = []
    for r in rows:
        cells = re.findall(r"<t[hd][^>]*>([\s\S]*?)</t[hd]>", r, re.I)
        vals = []
        for c in cells:
            t = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", c)).strip()
            if t:
                vals.append(t)
        if vals:
            lines.append(" ｜ ".join(vals))
    esc = lambda x: x.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    return "".join('<p class="ke_t">%s</p>' % esc(l) for l in lines)


def _flatten_tables(html):
    pat = re.compile(r"<table[^>]*>((?:(?!<table)[\s\S])*)</table>", re.I)
    for _ in range(12):
        html, n = pat.subn(lambda m: _tbl_to_paras(m.group(1)), html)
        if not n:
            break
    return html


def _break_long_runs(html):
    def fix(t):
        return re.sub(r"[A-Za-z0-9\-_.:/%?&=#\+~]{70,}",
                      lambda m: "\u200b".join(m.group(0)[i:i + 30] for i in range(0, len(m.group(0)), 30)), t)
    parts = re.split(r"(<[^>]+>)", html)
    return "".join(x if x.startswith("<") else fix(x) for x in parts)


def _sanitize_heavy(html):
    """消除 KFX 转换器判"不可重排"(E016)的结构：表格、code、nbsp 对齐、超长无断点串。"""
    html = _flatten_tables(html)
    html = re.sub(r"</?code[^>]*>", "", html, flags=re.I)
    html = html.replace("&nbsp;", " ").replace("\u00a0", " ")
    html = _break_long_runs(html)
    return html


def _unwrap_pre(html):
    """<pre> 长行会让 Amazon 判固定版式（像 PDF），折成可换行段落。"""
    def f(m):
        inner = re.sub(r"<[^>]+>", "", m.group(1))
        inner = _html.unescape(inner)
        lines = []
        for l in inner.split("\n"):
            l = re.sub(r"\s+", " ", l).strip()
            while len(l) > 90:
                cut = l.rfind(" ", 0, 90)
                if cut < 40:
                    cut = 90
                lines.append(l[:cut]); l = l[cut:].lstrip()
            if l:
                lines.append(l)
        esc = lambda x: x.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
        return '<p class="ke_pre">%s</p>' % "<br/>".join(esc(x) for x in lines)
    return re.sub(r"<pre[^>]*>(.*?)</pre>", f, html, flags=re.S | re.I)


def _ensure_navbar(html, bar):
    if NAVBAR_RE.search(html):
        return NAVBAR_RE.sub(lambda _m: bar, html)
    if "</body>" in html:
        return html.replace("</body>", bar + "</body>", 1)
    return html + bar


def _navbar_art(page, ctx):
    out = ['<div class="calibre_navbar"><hr class="calibre6"/>']
    sep = '<span> | </span>'
    if ctx.get("prev_feed"):
        out.append('<a href="%s">&lt;&lt;</a>%s' % (_rel(page, ctx["prev_feed"]), sep))
    if ctx.get("prev_art"):
        out.append('<a href="%s">Prev</a>%s' % (_rel(page, ctx["prev_art"]), sep))
    out.append('<a href="%s#toc_f%s_a%s">TOC</a>%s'
               % (_rel(page, ctx["toc"]), ctx["fnum"], ctx["aidx"], sep))
    out.append('<a href="%s#article_%s">Sec</a>%s'
               % (_rel(page, ctx["feed_index"]), ctx["aidx"], sep))
    out.append('<a href="%s#feed_%s">Main</a>' % (_rel(page, ctx["home"]), ctx["fnum"]))
    if ctx.get("next_art"):
        out.append('%s<a href="%s">Next</a>' % (sep, _rel(page, ctx["next_art"])))
    elif ctx.get("next_feed"):
        out.append('%s<a href="%s">Next</a>' % (sep, _rel(page, ctx["next_feed"])))
    if ctx.get("next_feed"):
        out.append('%s<a href="%s">&gt;&gt;</a>' % (sep, _rel(page, ctx["next_feed"])))
    out.append('<br class="calibre8"/></div>')
    return "".join(out)


def _navbar_feed(page, ctx):
    out = ['<div class="calibre_navbar">']
    sep = '<span> | </span>'
    if ctx.get("prev_feed"):
        out.append('<a href="%s">&lt;&lt;</a>%s' % (_rel(page, ctx["prev_feed"]), sep))
    out.append('<a href="%s#feed_%s">Main menu</a>' % (_rel(page, ctx["home"]), ctx["fnum"]))
    if ctx.get("next_feed"):
        out.append('%s<a href="%s">Next</a>' % (sep, _rel(page, ctx["next_feed"])))
    out.append('<hr class="calibre6"/></div>')
    return "".join(out)


def _filter_feed(html, keep):
    """源首页只留本册包含的文章条目（li id="article_N"）。"""
    starts = [m.start() for m in re.finditer(r'<li id="article_\d+"', html)]
    if not starts:
        return html
    end = html.find('</ul>', starts[0])
    if end < 0:
        return html
    head = html[:starts[0]]
    body = []
    for i, st in enumerate(starts):
        en = starts[i + 1] if i + 1 < len(starts) else end
        m = LI_ART_RE.match(html, st)
        if m and int(m.group(1)) in keep:
            body.append(html[st:en])
    return head + "".join(body) + html[end:]


def _toc_page(k, nparts, groups, stamp):
    style = ('<style type="text/css">li { list-style-type: none; padding-bottom: 8px }'
             'a { text-decoration: none }a:hover { color: red }</style>')
    lis = []
    for fnum, fname, arts in groups:
        lis.append('<li><a href="%s">%s</a> <ul>' % (fname[1], _html.escape(fname[2])))
        for aidx, ah, atitle in arts:
            lis.append('<li id="toc_f%s_a%s"><a href="%s">%s</a></li>'
                       % (fnum, aidx, _rel("ke_toc_%d.xhtml" % k, ah), _html.escape(atitle)))
        lis.append('</ul></li>')
    return ('<?xml version="1.0" encoding="utf-8"?>\n'
            '<html xmlns="http://www.w3.org/1999/xhtml"><head><title>Table of Contents</title>'
            '%s</head><body id="calibre_generated_inline_toc"><h2>Table of Contents</h2>'
            '<p style="font-size:small;color:#666">第 %d / %d 册　共 %d 篇</p><ul>%s</ul></body></html>'
            % (style, k, nparts, sum(len(a[2]) for a in groups), "".join(lis)))


def _home_page(k, nparts, groups, src_home_html, home_name, stamp):
    """刊头 + 本册源菜单，替换原首页的源列表。"""
    html = src_home_html
    starts = [m.start() for m in re.finditer(r'<li id="feed_\d+"', html)]
    if starts:
        end = html.find('</ul>', starts[0])
        if end > 0:
            head = html[:starts[0]]
            body, origins = [], []
            for i, st in enumerate(starts):
                en = starts[i + 1] if i + 1 < len(starts) else end
                m = re.match(r'<li id="feed_(\d+)"', html[st:st + 40])
                origin = html[st:en]
                if m and int(m.group(1)) in [g[0] for g in groups]:
                    body.append(origin)
                    origins.append(m.group(1))
            html = head + "".join(body) + html[end:]
    html = re.sub(r'<title>[^<]*</title>', '<title>KindleEar</title>', html, count=1)
    html = html.replace('<h1', '<h1 data-x="x"').replace('</h1>', '</h1>')
    # 册号：在原时间戳行后插一句
    html = re.sub(r'(<p class="calibre4">[^<]*</p>)',
                  r'\1<p class="calibre4">第 %d / %d 册</p>' % (k, nparts), html, count=1)
    return html


def _split_epub(data, max_pages=SPLIT_MAX_PAGES):
    try:
        zin = zipfile.ZipFile(io.BytesIO(data))
        names = zin.namelist()
        zmap = {n: zin.read(n) for n in names}
        cont = zmap.get("META-INF/container.xml", b"").decode("utf-8", "replace")
        mm = re.search(r'full-path="([^"]+)"', cont)
        opf_path = mm.group(1) if mm else None
        if not opf_path or opf_path not in zmap:
            return None
        if posixpath.dirname(opf_path):
            return None
        opf = zmap[opf_path].decode("utf-8", "replace")

        id2h = {}
        for m in re.finditer(r'<item\s[^>]*/>', opf):
            tag = m.group(0)
            mi, mh = re.search(r'id="([^"]+)"', tag), re.search(r'href="([^"]+)"', tag)
            if mi and mh:
                id2h[mi.group(1)] = mh.group(1)
        spine = [id2h[i] for i in re.findall(r'<itemref[^>]*idref="([^"]+)"', opf) if i in id2h]

        toc_src = [h for h in spine if h.startswith("contents_split")]
        home_src = [h for h in spine if re.match(r'^(?:index_u\d+|index)\.html$', h)]
        feed_order = []   # [(fnum, feed_index, [arts])]
        extra_by_feed = {}
        cur = None
        for h in spine:
            fm = FEED_IDX_RE.match(h)
            am = ART_RE.match(h)
            sm = SPLIT_ART_RE.match(h)
            if sm:
                extra_by_feed.setdefault(int(sm.group(1)), []).append(h)
                continue
            if fm:
                fnum = int(fm.group(1))
                if "_split_" in h and any(f[0] == fnum for f in feed_order):
                    # 同一源的续页：当成本源的附加页保留，续页上的文章仍归本源
                    extra_by_feed.setdefault(fnum, []).append(h)
                    cur = next(f for f in feed_order if f[0] == fnum)
                    continue
                cur = (fnum, h, [])
                feed_order.append(cur)
            elif am and cur and int(am.group(1)) == cur[0]:
                cur[2].append((int(am.group(2)), h))
        if not feed_order:
            return None
        total = sum(len(f[2]) for f in feed_order)

        # 每篇文章的全局序号 + 标题
        seq, meta = [], {}
        titles = {}
        for fnum, fh, arts in feed_order:
            for aidx, ah in arts:
                seq.append((fnum, fh, aidx, ah))
                s = zmap[ah].decode("utf-8", "replace")
                t = re.search(r"<title>(.*?)</title>", s, re.S)
                titles[(fnum, aidx, ah)] = _html.unescape(re.sub(r"\s+", " ", t.group(1)).strip()) if t else posixpath.basename(ah)
        if total <= max_pages:
            return None
        nparts = max(SPLIT_MIN_PARTS, (total + max_pages - 1) // max_pages)
        chunk = (total + nparts - 1) // nparts

        # 预降级所有正文页（不含导航重写）
        for n in list(zmap):
            if n.endswith((".xhtml", ".html")) and n != opf_path:
                s = zmap[n].decode("utf-8", "replace")
                s, _ = _kindle_safe(s)
                s, _ = _fix_css(s)
                s = _unwrap_pre(s)
                s = _sanitize_heavy(s)
                zmap[n] = s.encode("utf-8")
            elif n.endswith(".css"):
                s = zmap[n].decode("utf-8", "replace")
                s, _ = _fix_css(s)
                zmap[n] = s.encode("utf-8")
        base = dict(zmap)
        src_home = zmap[home_src[0]].decode("utf-8", "replace") if home_src else "<html><body></body></html>"

        css = [n for n in zmap if n.endswith(".css")]
        others = {n: zmap[n] for n in names if n.lower().endswith((".jpg", ".jpeg", ".png", ".gif", ".gif"))}
        stem_title = (re.search(r"<dc:title>(.*?)</dc:title>", opf, re.S) or [0, "每日资讯"])[1][:60]
        cm = re.search(r'<meta\s+name="cover"\s+content="([^"]+)"', opf, re.I)
        cover_href = id2h.get(cm.group(1)) if cm else None

        outs = []
        for k in range(nparts):
            zmap = dict(base)
            sl = seq[k * chunk:(k + 1) * chunk]
            if not sl:
                continue
            toc_name = "ke_toc_%d.xhtml" % (k + 1)
            home_name = "ke_home_%d.xhtml" % (k + 1)
            groups, gi = [], -1
            for fnum, fh, aidx, ah in sl:
                if not groups or groups[-1][0] != fnum:
                    groups.append((fnum, (fnum, fh, ""), []))
                    gi = len(groups) - 1
                groups[gi][2].append((aidx, ah, titles[(fnum, aidx, ah)]))
            # 源名从源首页 title 取
            groups = [(g[0], g[1], g[2]) for g in groups]
            for i, (fnum, (fn2, fh, _t), arts) in enumerate(groups):
                s = zmap[fh].decode("utf-8", "replace")
                tm = re.search(r"<title>(.*?)</title>", s, re.S)
                nm = _html.unescape(re.sub(r"\s+", " ", tm.group(1)).strip()) if tm else posixpath.basename(fh)
                groups[i] = (fnum, (fnum, fh, nm), arts)

            # 目录页
            zmap[toc_name] = _toc_page(k + 1, nparts, [(f, n, a) for f, n, a in groups], _stamp()).encode("utf-8")
            # 刊头页
            zmap[home_name] = _home_page(k + 1, nparts, groups, src_home, home_name, _stamp()).encode("utf-8")

            # 源首页过滤 + 导航
            for i, (fnum, (fn3, fh, nm), arts) in enumerate(groups):
                keep = set(a[0] for a in arts)
                s = _filter_feed(zmap[fh].decode("utf-8", "replace"), keep)
                ctx = {"home": home_name, "fnum": fnum,
                       "prev_feed": groups[i - 1][1][1] if i > 0 else None,
                       "next_feed": groups[i + 1][1][1] if i + 1 < len(groups) else None}
                s = _ensure_navbar(s, _navbar_feed(fh, ctx))
                zmap[fh] = s.encode("utf-8")

            # 文章页导航
            arts_flat = [(fnum, fh, aidx, ah) for fnum, (n2, fh, nm), arts in groups for aidx, ah, t in arts]
            for i, (fnum, fh, aidx, ah) in enumerate(arts_flat):
                prev = arts_flat[i - 1] if i > 0 else None
                nxt = arts_flat[i + 1] if i + 1 < len(arts_flat) else None
                ctx = {"home": home_name, "toc": toc_name, "feed_index": fh, "fnum": fnum, "aidx": aidx,
                       "prev_art": prev[3] if prev and prev[0] == fnum else None,
                       "prev_feed": prev[1] if prev and prev[0] != fnum else None,
                       "next_art": nxt[3] if nxt and nxt[0] == fnum else None,
                       "next_feed": nxt[1] if nxt and nxt[0] != fnum else None}
                s = zmap[ah].decode("utf-8", "replace")
                s = _ensure_navbar(s, _navbar_art(ah, ctx))
                zmap[ah] = s.encode("utf-8")

            # OPF
            man, refs = [], []
            man.append('\n<item id="toc" href="%s" media-type="application/xhtml+xml"/>' % toc_name)
            man.append('\n<item id="home" href="%s" media-type="application/xhtml+xml"/>' % home_name)
            refs.append('\n<itemref idref="toc"/>')
            refs.append('\n<itemref idref="home"/>')
            for i, (fnum, (n3, fh, nm), arts) in enumerate(groups):
                man.append('\n<item id="f%d" href="%s" media-type="application/xhtml+xml"/>' % (i, fh))
                refs.append('\n<itemref idref="f%d"/>' % i)
                for j, (aidx, ah, t) in enumerate(arts):
                    rid = "a%d_%d" % (i, j)
                    man.append('\n<item id="%s" href="%s" media-type="application/xhtml+xml"/>' % (rid, ah))
                    refs.append('\n<itemref idref="%s"/>' % rid)
                for j, xp in enumerate(extra_by_feed.get(fnum, [])):
                    rid = "x%d_%d" % (i, j)
                    man.append('\n<item id="%s" href="%s" media-type="application/xhtml+xml"/>' % (rid, xp))
                    refs.append('\n<itemref idref="%s"/>' % rid)
            for i, c in enumerate(css):
                man.append('\n<item id="c%d" href="%s" media-type="text/css"/>' % (i, c))
            cover_new = None
            for i, (n, b) in enumerate(others.items()):
                mt = "image/jpeg" if n.lower().endswith((".jpg", ".jpeg")) else \
                     ("image/png" if n.lower().endswith(".png") else "image/gif")
                man.append('\n<item id="i%d" href="%s" media-type="%s"/>' % (i, n, mt))
                if cover_href and n == cover_href:
                    cover_new = "i%d" % i
            man.append('\n<item id="ncx" href="toc.ncx" media-type="application/x-dtbncx+xml"/>')

            # 语言声明按「本册」判（2026-12-14）：分册按源顺序切块，英文源集中的那一册
            # （通常是第 2 册）几乎全拉丁字母。这里原先一律写 <dc:language>zh</dc:language>，
            # 把 fix_epub_bytes 在母本级做的纠偏结果直接丢弃 —— STK 于是对英文册按中文重排
            # 路径转换，判「不可重排」按固定版式投递（设备上像 PDF，E016）。
            # 现在按本册实际正文统计：汉字占比 < 5%（且总字符 ≥ 500）就声明 en，否则 zh。
            _t = []
            for _p in ([g[1][1] for g in groups] + [a[1] for g in groups for a in g[2]] +
                       [x for g in groups for x in extra_by_feed.get(g[0], [])]):
                if _p in zmap:
                    _s = zmap[_p].decode("utf-8", "replace")
                    _s = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", _s, flags=re.I | re.S)
                    _t.append(re.sub(r"<[^>]+>", " ", _s))
            _cjk = sum(len(_CJK_RE.findall(x)) for x in _t)
            _latin = sum(len(_LATIN_RE.findall(x)) for x in _t)
            _tot = _cjk + _latin
            part_ratio = (float(_cjk) / _tot) if _tot else 1.0
            part_lang = "en" if (_tot >= LANG_MIN_CHARS and part_ratio < LANG_CJK_THRESHOLD) else "zh"
            # 册的唯一标识只算一次，OPF 与 NCX 必须逐字相同：EPUB2 要求 NCX 的
            # dtb:uid 等于 dc:identifier。原先两处各自调 _stamp() 且一处带 urn:uuid:
            # 前缀、一处不带，S7 断言必挂（2027-01-02 分册第一次真跑就撞上了）。
            _uid = "urn:uuid:ke-split2-%s-%d" % (_stamp(), k + 1)
            newopf = ('<?xml version="1.0" encoding="utf-8"?>\n'
                      '<package xmlns="http://www.idpf.org/2007/opf" version="2.0" unique-identifier="uid">\n'
                      '<metadata xmlns:dc="http://purl.org/dc/elements/1.1/">'
                      '<dc:identifier id="uid">%s</dc:identifier>'
                      '<dc:title>%s 第 %d 册</dc:title><dc:language>%s</dc:language>'
                      '<dc:creator>KindleEar</dc:creator>%s</metadata>\n'
                      '<manifest>%s</manifest>\n<spine toc="ncx">%s</spine>\n</package>'
                      % (_uid, _html.escape(stem_title), k + 1, part_lang,
                         ('<meta name="cover" content="%s"/>' % cover_new) if cover_new else '',
                         "".join(man), "".join(refs)))

            # NCX 层级
            pts, po = [], 0
            for i, (fnum, (n4, fh, nm), arts) in enumerate(groups):
                po += 1
                sub, sp = [], po
                for aidx, ah, t in arts:
                    sp += 1
                    sub.append('<navPoint id="n%d_%d" playOrder="%d"><navLabel><text>%s</text></navLabel>'
                               '<content src="%s"/></navPoint>' % (i, aidx, sp, _html.escape(t), ah))
                po = sp
                pts.append('<navPoint id="n%d" playOrder="%d"><navLabel><text>%s</text></navLabel>'
                           '<content src="%s"/>%s</navPoint>' % (i, po - len(arts), _html.escape(nm), fh, "".join(sub)))
            newncx = ('<?xml version="1.0" encoding="utf-8"?>\n'
                      '<ncx xmlns="http://www.daisy.org/z3986/2005/ncx/" version="2005-1">'
                      '<head><meta name="dtb:uid" content="%s"/>'
                      '<meta name="dtb:depth" content="3"/></head>'
                      '<docTitle><text>第 %d 册</text></docTitle><navMap>%s</navMap></ncx>'
                      % (_uid, k + 1, "".join(pts))).encode("utf-8")

            tmap = dict(zmap)
            tmap[opf_path] = newopf.encode("utf-8")
            tmap["toc.ncx"] = newncx
            keep = (["META-INF/container.xml"] + [toc_name, home_name] +
                    [g[1][1] for g in groups] + [a[1] for g in groups for a in g[2]] +
                    [x for g in groups for x in extra_by_feed.get(g[0], [])] +
                    css + list(others) + [opf_path, "toc.ncx"])
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w") as w:
                zi = zipfile.ZipInfo("mimetype")
                zi.compress_type = zipfile.ZIP_STORED
                w.writestr(zi, b"application/epub+zip")
                for n in keep:
                    if n not in tmap:
                        continue
                    zj = zipfile.ZipInfo(n, date_time=(1980, 1, 1, 0, 0, 0))
                    zj.compress_type = zipfile.ZIP_DEFLATED
                    w.writestr(zj, tmap[n])
            blob, _forced = _force_clean(buf.getvalue())
            outs.append((k + 1, nparts, len(sl), blob, part_lang, round(part_ratio, 6)))
        return outs or None
    except Exception:
        import traceback; traceback.print_exc()
        return None


def _fix_and_split(msg):
    """修复 + 按需分册。返回 [(msg, reports)]。"""
    reports = _fix_message(msg)
    payload = None
    fname = ""
    for p in msg.walk():
        if p.is_multipart():
            continue
        if _is_epub(p):
            payload = p.get_payload(decode=True) or b""
            fname = p.get_filename() or "每日资讯.epub"
            part_obj = p
            break
    if not payload:
        return [(msg, reports)]
    parts = _split_epub(payload)
    if not parts:
        return [(msg, reports)]
    import email as _email, email.encoders as _enc
    outs = []
    stem = re.sub(r"\.epub$", "", fname, flags=re.I)
    for k, n, pages, blob, plang, pratio in parts:
        m2 = _email.message_from_bytes(msg.as_bytes())
        for p in m2.walk():
            if p.is_multipart() or not _is_epub(p):
                continue
            p.set_payload(blob)
            try:
                del p["Content-Transfer-Encoding"]
            except Exception:
                pass
            _enc.encode_base64(p)
            try:
                p.set_param("name", "%s_第%d册.epub" % (stem, k), header="Content-Type")
            except Exception:
                pass
            del p["Content-Disposition"]
            p.add_header("Content-Disposition", "attachment",
                         filename="%s_第%d册.epub" % (stem, k))
            break
        try:
            from email.header import Header as _Hdr, decode_header as _dhs
            raw = msg.get("Subject") or ""
            txt = ""
            for piece, enc in _dhs(raw):
                txt += piece.decode(enc or "utf-8", "replace") if isinstance(piece, bytes) else piece
            del m2["Subject"]
            m2["Subject"] = _Hdr("%s（%d/%d）" % (txt, k, len(parts)), "utf-8")
        except Exception:
            pass
        rep = dict(reports[0] if reports else {})
        # 母本的 items/spine_count 是全书口径；分册后必须标清口径，另补本册的
        # part_spine，否则「按册核取证」会被全书数字骗（审计 D-5 / G-11）。
        if "spine_count" in rep:
            rep["spine_count_whole"] = rep["spine_count"]
        if "items" in rep:
            rep["items_whole"] = rep["items"]
        rep["part_index"] = k
        rep["parts_total"] = len(parts)
        rep["split"] = "%d/%d pages=%d" % (k, len(parts), pages)
        rep["split_lang"] = plang
        rep["split_cjk_ratio"] = pratio
        rep["bytes_after"] = len(blob)
        try:
            with zipfile.ZipFile(io.BytesIO(blob)) as _z:
                _on = [n for n in _z.namelist() if n.lower().endswith(".opf")]
                if _on:
                    _ot = _z.read(_on[0]).decode("utf-8", "replace")
                    rep["part_spine"] = len(re.findall(r"<itemref\b", _ot, re.I))
        except Exception:
            pass
        outs.append((m2, [rep]))
    sys.stderr.write("[capture_sent] split into %d parts\n" % len(parts))
    sys.stderr.flush()
    return outs

def _fix_message(msg):
    reports = []
    import email.encoders
    for part in msg.walk():
        if part.is_multipart():
            continue
        if not _is_epub(part):
            continue
        original_name = part.get_filename() or "(no-name)"
        safe_name = os.path.basename(original_name)
        payload = part.get_payload(decode=True) or b""
        if not payload:
            continue
        try:
            fixed, rep = fix_epub_bytes(payload)
        except Exception as e:
            reports.append({"file": original_name, "status": "error", "error": str(e)})
            continue
        rep["file"] = original_name
        reports.append(rep)
        if fixed and fixed != payload:
            try:
                backup_name = "orig-%s-%s" % (_stamp(), safe_name)
                with open(os.path.join(_SAVE_DIR, backup_name), "wb") as fp:
                    fp.write(payload)
            except Exception:
                pass
            part.set_payload(fixed)
            try:
                del part["Content-Transfer-Encoding"]
            except Exception:
                pass
            email.encoders.encode_base64(part)
    return reports


def _write_forensics(reports, extra=None):
    """写本期取证。分册时**按册合并**，不再每封信覆盖掉前面几册（审计 G-11）。

    旧行为是每封信 "w" 覆盖同一路径，3 册发完只剩第 3 册的报告，
    于是「只有某一册坏了」这件事永远看不见。现在同一期内按 part_index 合并。
    """
    reports = [dict(r) for r in (reports or [])]
    idx, total = None, None
    for r in reports:
        if r.get("part_index"):
            idx = int(r["part_index"])
            total = int(r.get("parts_total") or 0) or None
            break
    if idx is None:
        idx, total = 1, 1
    for r in reports:
        r.setdefault("part_index", idx)
        r.setdefault("parts_total", total or idx)

    day = time.strftime("%F")
    main_path = os.path.join(_SAVE_DIR, "epub-forensics.json")
    merged = []
    try:
        with open(main_path, encoding="utf-8") as fp:
            old = json.load(fp)
        if old.get("day") == day and int(old.get("parts_total") or 0) == int(total or 0):
            merged = [r for r in (old.get("reports") or []) if r.get("part_index")]
    except Exception:
        merged = []
    merged = [r for r in merged if int(r.get("part_index") or 0) != idx]
    merged.extend(reports)
    merged.sort(key=lambda r: int(r.get("part_index") or 0))

    blob = {"time": time.strftime("%F %T"), "day": day,
            "parts_total": total, "reports": merged}
    if extra:
        for k, v in extra.items():
            if k not in ("part_index", "parts_total"):
                blob[k] = v
    for path in (main_path,
                 os.path.join(os.path.dirname(_SAVE_DIR), "epub-forensics.json")):
        try:
            with open(path, "w", encoding="utf-8") as fp:
                json.dump(blob, fp, ensure_ascii=False, indent=1)
        except Exception:
            pass
    try:
        lines = ["parts_total=%s reports=%d" % (total, len(merged))]
        for r in merged:
            lines.append("file=%s opf=%s status=%s layout_before=%s layout_forced=%s" % (
                r.get("file"), r.get("opf"), r.get("status"),
                r.get("layout_before"), r.get("layout_forced")))
            lines.append("spine=%s items=%s images=%s viewport_removed=%s meta_removed=%s"
                         % (r.get("spine_count"), r.get("items"), r.get("images"),
                            r.get("viewport_removed"), r.get("meta_removed")))
            lines.append("bytes %s -> %s   package=%s"
                         % (r.get("bytes_before"), r.get("bytes_after"), r.get("package_tag")))
        text = "\n".join(lines) + "\n"
        for path in (os.path.join(_SAVE_DIR, "epub-forensics.txt"),
                     os.path.join(os.path.dirname(_SAVE_DIR), "epub-forensics.txt")):
            try:
                with open(path, "w", encoding="utf-8") as fp:
                    fp.write(text)
            except Exception:
                pass
        sys.stderr.write("[capture_sent] " + text + "\n")
        sys.stderr.flush()
    except Exception:
        pass


def _diag_parts(msg):
    """记录这封信里到底有哪些 part，便于判断 KindleEar 走的是哪条发信路径。"""
    parts = []
    try:
        for part in msg.walk():
            fn = part.get_filename()
            ct = part.get_content_type()
            if fn or ct.startswith("application/"):
                parts.append({"ct": ct, "fn": fn})
    except Exception:
        pass
    return parts


def _save_message(msg, reports=None, path="send_message"):
    os.makedirs(_SAVE_DIR, exist_ok=True)
    ts = _stamp()
    raw = msg.as_bytes() if hasattr(msg, "as_bytes") else bytes(msg)
    with open(os.path.join(_SAVE_DIR, "sent-%s.eml" % ts), "wb") as f:
        f.write(raw)
    try:
        for part in msg.walk():
            fn = part.get_filename()
            if fn and fn.lower().endswith(_EBOOK_EXT):
                payload = part.get_payload(decode=True) or b""
                if payload:
                    with open(os.path.join(_SAVE_DIR, "%s-%s" % (ts, fn)), "wb") as f:
                        f.write(payload)
    except Exception:
        pass
    _write_forensics(reports, {"path": path, "parts": _diag_parts(msg)})


_last_data_reply = {}
_orig_data = smtplib.SMTP.data


def _data(self, msg):
    code, resp = _orig_data(self, msg)
    try:
        _last_data_reply["code"] = code
        _last_data_reply["resp"] = resp.decode("utf-8", "replace") if isinstance(resp, bytes) else str(resp)
    except Exception:
        pass
    return code, resp


smtplib.SMTP.data = _data


_RECEIPT_FILE = "delivery-receipt.jsonl"
_LEGACY_RECEIPT_FILE = "delivery-receipt.json"


def _receipt_dir():
    return (os.path.dirname(_SAVE_DIR) if _SAVE_DIR.endswith("/books") else _SAVE_DIR)


def _to_of(args, kwargs):
    """回执里该记的收件人。

    SMTP.send_message(self, msg, from_addr, to_addrs, ...) 的第 0 个位置参数是
    发件人、第 1 个才是收件人；旧代码取 args[:1] 把发件人记成了收件人（审计 D-3）。
    """
    to = kwargs.get("to_addrs")
    if to:
        return to
    if len(args) > 1:
        return args[1]
    return None


def _write_receipt(msg, to_addrs, path, error=None, part_index=1, parts_total=1):
    """把「这封信到底有没有被 SMTP 服务器收下」逐封追加到 /data/delivery-receipt.jsonl。

    2026-12-22（审计 C-1 的前置）：原来是 "w" 覆盖写，分册发 3 封信后文件里只剩
    第 3 封那一条，拿它判「3 册是否都送达」永远得到 1/3 → 天天判失败。改成追加。
    老格式 delivery-receipt.json 仍写一份（只留末封），过渡期给旧解析方用。
    """
    try:
        import hashlib
        if isinstance(to_addrs, str):
            to_list = [to_addrs]
        else:
            to_list = list(to_addrs or [])
        info = {"time": time.strftime("%F %T"), "path": path,
                "part_index": int(part_index), "parts_total": int(parts_total),
                "to": to_list}
        att = []
        if msg is not None:
            for part in msg.walk():
                fn = part.get_filename()
                if fn:
                    data = part.get_payload(decode=True) or b""
                    att.append({"name": fn, "bytes": len(data),
                                "sha256": hashlib.sha256(data).hexdigest()[:16]})
            info["subject"] = msg.get("Subject")
        info["attachments"] = att
        info["smtp_data_reply"] = _last_data_reply or None
        if error:
            info["error"] = error
        d = _receipt_dir()
        try:
            os.makedirs(d, exist_ok=True)
        except Exception:
            pass
        with open(os.path.join(d, _RECEIPT_FILE), "a", encoding="utf-8") as f:
            f.write(json.dumps(info, ensure_ascii=False) + "\n")
        with open(os.path.join(d, _LEGACY_RECEIPT_FILE), "w", encoding="utf-8") as f:
            json.dump(info, f, ensure_ascii=False, indent=1)
    except Exception:
        pass


_orig_send_message = smtplib.SMTP.send_message
_orig_sendmail = smtplib.SMTP.sendmail


def _send_message(self, msg, *args, **kwargs):
    try:
        os.makedirs(_SAVE_DIR, exist_ok=True)
        bundles = _fix_and_split(msg)
    except Exception:
        bundles = [(msg, [])]
    result = None
    to_addr = _to_of(args, kwargs)
    total = len(bundles)
    for idx, (m, reports) in enumerate(bundles, 1):
        try:
            _save_message(m, reports, path="send_message")
        except Exception:
            pass
        try:
            result = _orig_send_message(self, m, *args, **kwargs)
        except Exception as e:
            try:
                _write_receipt(m, to_addr, "send_message",
                               error="%s: %s" % (type(e).__name__, e),
                               part_index=idx, parts_total=total)
            except Exception:
                pass
            raise
        try:
            _write_receipt(m, to_addr, "send_message",
                           part_index=idx, parts_total=total)
        except Exception:
            pass
    return result


def _sendmail(self, from_addr, to_addrs, msg, *args, **kwargs):
    """KindleEar 常用这条路径（传的是已序列化的原始 MIME），解析后修复并按需分册。"""
    import email as _email
    bundles = None
    try:
        m = _email.message_from_bytes(msg if isinstance(msg, bytes)
                                      else msg.encode("utf-8", "replace"))
        bundles = _fix_and_split(m)
    except Exception:
        bundles = None
    if not bundles:
        # 2027-01-01：这条分支原来只在失败时写回执，成功就直接 return。
        # 结果是「信明明发出去了、回执文件却是空的」，紧接着的 delivery_verdict
        # 判 receipt-missing → 整轮记成失败、账本不写 → 下一个哨兵又发一封（重复轰炸）。
        # 只要 SMTP 收下了，就必须留一条成功回执。
        try:
            _result = _orig_sendmail(self, from_addr, to_addrs, msg, *args, **kwargs)
        except Exception as e:
            try:
                _write_receipt(None, to_addrs, "sendmail", error="%s: %s" % (type(e).__name__, e))
            except Exception:
                pass
            raise
        try:
            _write_receipt(locals().get("m"), to_addrs, "sendmail",
                           part_index=1, parts_total=1)
        except Exception:
            pass
        return _result
    result = None
    total = len(bundles)
    for idx, (m2, reports) in enumerate(bundles, 1):
        out = m2.as_bytes()
        try:
            _save_message(m2, reports, path="sendmail")
        except Exception:
            pass
        try:
            result = _orig_sendmail(self, from_addr, to_addrs, out, *args, **kwargs)
        except Exception as e:
            try:
                _write_receipt(m2, to_addrs, "sendmail",
                               error="%s: %s" % (type(e).__name__, e),
                               part_index=idx, parts_total=total)
            except Exception:
                pass
            raise
        try:
            _write_receipt(m2, to_addrs, "sendmail",
                           part_index=idx, parts_total=total)
        except Exception:
            pass
    return result


smtplib.SMTP.send_message = _send_message
smtplib.SMTP.sendmail = _sendmail

install_local_archive_dns_fallback()

sys.stderr.write("[capture_sent] loaded, save_dir=%s, epub_fix=on\n" % _SAVE_DIR)
sys.stderr.flush()

# ===== 2027-01-01 移植自私仓 scripts/capture_sent.py（同一份「源必入册」补丁）=====
# 为什么要搬：私仓投递只能跑在本机 self-hosted runner（GitHub 托管额度对私有仓按分钟计费，
# 12-16 已耗尽），于是「每天有没有书」被绑在了这台 Mac 醒着、Docker 起着之上。
# 占位逻辑本身只依赖 calibre 的 Article/FeedCollection，跟私仓数据无关，搬过来后
# 公开仓（公共仓库，Actions 分钟数免费）也能出带【今日无新增】的书，本机可以彻底退出投递链。

# ==================== 2026-12-19 路三补丁：源必入册 ====================
# 问题：calibre 的 FeedCollection 构造时执行 [f for f in feeds if len(f.articles) > 0]，
# 今天没新文章的源直接被丢掉，书里连小节都不留，用户分不清"源没内容"还是"源挂了"。
# 做法：保留空源，并给它塞一条占位文章（【今日无新增】源名（域名）＋抓取时刻＋源地址），
# 让每个订阅源在书里都有一节。任何异常都吞掉，绝不影响投递。
def _ke_install_no_new_patch():
    try:
        if os.environ.get("KE_NO_NEW_PATCH", "1") != "1":
            return
        import datetime as _dt
        from calibre.web.feeds import Article, FeedCollection
        if getattr(FeedCollection, "_ke_no_new", False):
            return
        _orig_init = FeedCollection.__init__

        def _make_stub(src):
            try:
                url = ""
                title = ""
                try:
                    url = getattr(src, "url", "") or ""
                    title = getattr(src, "title", "") or ""
                except Exception:
                    pass
                if not title:
                    # 定制 RSS 时 feed 对象自带 title 属性（可能叫 _title）
                    title = getattr(src, "_title", "") or "未知源"
                try:
                    dom = url.split("//")[-1].split("/")[0] if url else ""
                except Exception:
                    dom = ""
                # 2026-12-31：所有订阅源在书里都是 http://127.0.0.1:8123/<id>.xml（本机 feed 服务），
                # 直接取域名会让 157 个小节全印成「（127.0.0.1:8123）」，等于没信息。
                # 命中本地地址时改印订阅 id（归档文件名），那是用户认得的那个名字。
                if dom.startswith("127.") or dom.startswith("localhost") or dom.startswith("[::1]"):
                    try:
                        _b = url.split("?")[0].rstrip("/").rsplit("/", 1)[-1]
                        dom = _b[:-4] if _b.endswith(".xml") else _b
                    except Exception:
                        dom = ""
                _is_local = url.split("//")[-1].split("/")[0].startswith(("127.", "localhost", "[::1]"))
                now = _dt.datetime.now().strftime("%Y-%m-%d %H:%M")
                _src_line = ("本机归档 %s（原站正文由抓取端补齐）" % url) if _is_local else url
                body = ("<h3>【今日无新增】%s（%s）</h3>"
                        "<p>本源于 %s 完成抓取，窗口内没有新条目。</p>"
                        "<p>源地址：%s</p>"
                        "<p>保留这一节，是为了让你一眼看出这个源仍在正常抓取、"
                        "只是今天没有产出，而不是它从订阅里消失了。</p>") % (
                    title, dom, now, _src_line)
                # 2027-01-01：published 的类型要随宿主 calibre 走。
                # KindleEar 镜像里这套 calibre 是裁剪版，Article 明确要求 time.struct_time
                # （源码注释就是 `self.date = published #time.struct_time`），传 datetime 会
                # 在 dt_factory 里抛 TypeError，被下面的 except 吞掉 → 占位静默消失。
                # 标准 calibre 则要 datetime，所以两种都试一遍。
                # 2027-01-01：占位文章必须各有唯一 url。镜像的 Article.is_same_as() 只比 url
                # （url 为空才比 content），FeedCollection 会去重 —— 所有占位共用同一个兜底
                # url 时，275 个源里只剩第一个占位，其余小节又被清空。
                _slug = "".join(ch if ch.isalnum() or ch in "-_" else "-"
                                for ch in "%s-%s" % (dom or title, now))[:80]
                _kw = dict(id="ke-no-new-%s" % abs(hash(title + now)),
                           title="【今日无新增】%s（%s）" % (title, dom),
                           url=url or ("https://example.com/no-new/%s" % _slug),
                           author="",
                           summary="今日无新增")
                art = None
                try:
                    art = Article(published=_dt.datetime.now(), content=body, **_kw)
                except Exception:
                    art = None
                if art is None:
                    try:
                        import time as _time
                        art = Article(published=_time.localtime(), content=body, **_kw)
                    except Exception:
                        art = None
                if art is None:
                    return None
                art.downloaded = True
                return art
            except Exception:
                return None

        def _patched_init(self, feeds):
            _all = list(feeds or [])
            _fixed = []
            for _f in _all:
                try:
                    if len(getattr(_f, "articles", []) or []) == 0:
                        _stub = _make_stub(_f)
                        if _stub is not None:
                            try:
                                _f.articles.append(_stub)
                            except Exception:
                                pass
                except Exception:
                    pass
                # 有文章的、或成功塞了占位的，都留下
                try:
                    if len(getattr(_f, "articles", []) or []) > 0:
                        _fixed.append(_f)
                except Exception:
                    _fixed.append(_f)
            _orig_init(self, _fixed)

        FeedCollection.__init__ = _patched_init
        FeedCollection._ke_no_new = True
    except Exception:
        pass




# ===== 2027-01-01：安装时机修复 =====
# 事故：上面这个补丁在 sitecustomize 阶段就尝试 import calibre，但此时 calibre 还不在
# sys.path 上（要等 main.py 自己插 application/lib），而且 main.py 还要先把 default_log
# 塞进 builtins 才导得动 calibre。于是补丁静默失败，一整天 154 个 0 条更新源全部消失，
# 01-01 断言直接报 assert[D2]「154 个源 0 条，清单里 0 条【今日无新增】占位」。
# 修法：不赌时机，挂一个 __import__ 观察器，等 calibre.web.feeds 真被导进来的那一刻再装。
def _ke_no_new_hook_install():
    try:
        import builtins
        if getattr(builtins, "_ke_no_new_hook", False):
            return
        _orig_import = builtins.__import__
        _state = {"busy": False, "done": False}

        def _probe():
            try:
                from calibre.web.feeds import FeedCollection as _FC
            except Exception:
                return False
            if getattr(_FC, "_ke_no_new", False):
                return True
            _ke_install_no_new_patch()
            return bool(getattr(_FC, "_ke_no_new", False))

        def _imp(name, *args, **kwargs):
            mod = _orig_import(name, *args, **kwargs)
            if (not _state["done"] and not _state["busy"]
                    and isinstance(name, str) and name.startswith("calibre")):
                _state["busy"] = True
                try:
                    _state["done"] = _probe()
                except Exception:
                    pass
                finally:
                    _state["busy"] = False
            return mod

        builtins.__import__ = _imp
        builtins._ke_no_new_hook = True
        try:
            if "calibre.web.feeds" in sys.modules:
                _state["done"] = _probe()
        except Exception:
            pass
    except Exception:
        pass


try:
    _ke_install_no_new_patch()
except Exception:
    pass

try:
    _ke_no_new_hook_install()
except Exception:
    pass

