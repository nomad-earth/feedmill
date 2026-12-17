# -*- coding: utf-8 -*-
"""EPUB 归一化：把 calibre 生成的「固定版式」（pre-paginated）书改回「可重排」（reflowable）。

背景：Amazon 的 Send to Kindle 收到 EPUB 后转成 KFX。若 OPF 里带
    <meta property="rendition:layout">pre-paginated</meta>
或 spine 上带 properties="rendition:layout-pre-paginated"，Kindle 就按固定版式排版：
字号不能改、页面不能重排，读起来像 PDF。这正是每日简报在 Kindle 上的表现。

本模块在发信前就地改写附件（内存内完成，不落地临时文件）：
  1) rendition:layout 一律改成 reflowable；
  2) 删掉 rendition:orientation / rendition:spread / fixed-layout / book-type 等
     会把书钉成固定页的元数据；
  3) 删掉 spine itemref 上的 rendition:layout-pre-paginated；
  4) 删掉 XHTML 里的 <meta name="viewport">（宽度锁定会诱发固定版式）；
  5) 语言声明纠偏：统计正文汉字占比，若声明为中文(zh*)但汉字占比极低
     （英文为主的册），把 dc:language 改成 en。2026-12-12/13 实测：
     第 2 册（9.62M 字符里仅 1,674 个汉字）声明 zh 时 5/5 被判固定版式，
     同一文件仅改 dc:language=zh -> en 即恢复正常（T6）；第 1 册（0.6% 汉字）
     改 en 同样正常（T7）；第 3 册（22% 汉字）保持 zh 三轮均正常。

同时产出一份体检报告（fixed / findings），供投递后落盘回溯。
任何解析失败都返回原始字节，绝不因为修书而阻断投递。
"""
import io
import re
import zipfile

META_PROP_DROP = [
    "rendition:orientation",
    "rendition:spread",
    "rendition:flow",
    "book-type",
    "orientation-lock",
    "original-resolution",
    "zero-gutter",
    "zero-margin",
    "region-mag",
    "primary-writing-mode",
    "cover-thumbnail",
]
META_NAME_DROP = [
    "fixed-layout",
    "orientation-lock",
    "original-resolution",
    "book-type",
    "zero-gutter",
    "zero-margin",
    "region-mag",
    "primary-writing-mode",
    "cover-thumbnail",
    "viewport",
]

# 汉字占比低于该阈值即视为「英文为主」，声明 zh 的册会被纠偏成 en
LANG_CJK_THRESHOLD = 0.05
# 正文可用字符太少时不做语言判断，避免误伤短文/图册
LANG_MIN_CHARS = 500

_CJK_RE = re.compile(r"[\u3400-\u4DBF\u4E00-\u9FFF\uF900-\uFAFF]")
_LATIN_RE = re.compile(r"[A-Za-z]")


def _strip_meta(text, prop=None, name=None):
    """删掉指定 property/name 的 meta（自闭合与成对两种写法都处理）。"""
    removed = 0
    if prop:
        pats = [
            r'<meta\s[^>]*property="%s"[^>]*/\s*>' % re.escape(prop),
            r'<meta\s[^>]*property="%s"[^>]*>.*?</meta>' % re.escape(prop),
        ]
    else:
        pats = [
            r'<meta\s[^>]*name="%s"[^>]*/\s*>' % re.escape(name),
            r'<meta\s[^>]*name="%s"[^>]*>.*?</meta>' % re.escape(name),
        ]
    for p in pats:
        text, n = re.subn(p, "", text, flags=re.I | re.S)
        removed += n
    return text, removed


def _patch_opf(opf):
    findings = {"layout_before": None, "meta_removed": 0, "spine_items_unpinned": 0,
                "spine_count": 0}

    m = re.search(r'<meta\s[^>]*property="rendition:layout"[^>]*>\s*([^<]*?)\s*</meta>',
                  opf, re.I | re.S)
    if m:
        findings["layout_before"] = m.group(1)
        if m.group(1).lower() != "reflowable":
            opf = opf[:m.start()] + '<meta property="rendition:layout">reflowable</meta>' + opf[m.end():]
            findings["layout_forced"] = True

    for prop in META_PROP_DROP:
        opf, n = _strip_meta(opf, prop=prop)
        findings["meta_removed"] += n
    for name in META_NAME_DROP:
        opf, n = _strip_meta(opf, name=name)
        findings["meta_removed"] += n

    # spine itemref 上的固定版式标记
    def _unpin(mm):
        attrs = mm.group(0)
        props = re.findall(r'properties="([^"]*)"', attrs, re.I)
        if props:
            kept = [p for p in props[0].split() if p.lower() != "rendition:layout-pre-paginated"]
            findings["spine_items_unpinned"] += 1
            if kept:
                attrs = re.sub(r'properties="[^"]*"', 'properties="%s"' % " ".join(kept), attrs, flags=re.I)
            else:
                attrs = re.sub(r'\s*properties="[^"]*"', "", attrs, flags=re.I)
        return attrs
    opf = re.sub(r'<itemref\s[^>]*>', _unpin, opf, flags=re.I)
    findings["spine_count"] = len(re.findall(r"<itemref\b", opf, re.I))

    # 显式声明可重排（缺省也按可重排处理，写上是为了让转换器没有歧义）
    if "rendition:layout" not in opf.lower():
        opf = re.sub(r"</metadata>",
                     '<meta property="rendition:layout">reflowable</meta></metadata>',
                     opf, count=1, flags=re.I)
        findings["layout_added"] = True
    return opf, findings


def _patch_html(html):
    n = 0
    html, k = re.subn(r'<meta\s[^>]*name="viewport"[^>]*/?\s*>', "", html, flags=re.I)
    n += k
    return html, n


def _text_profile(zin, infos):
    """统计正文汉字/拉丁字母数量，返回 (cjk, latin)。"""
    cjk = latin = 0
    for i in infos:
        n = i.filename
        if not n.lower().endswith((".xhtml", ".html", ".htm")):
            continue
        try:
            raw = zin.read(n)
        except Exception:
            continue
        try:
            txt = raw.decode("utf-8", "replace")
        except Exception:
            continue
        txt = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", txt, flags=re.I | re.S)
        txt = re.sub(r"<[^>]+>", " ", txt)
        cjk += len(_CJK_RE.findall(txt))
        latin += len(_LATIN_RE.findall(txt))
    return cjk, latin


def _patch_language(opf, cjk, latin):
    """声明为中文、但正文以拉丁字母为主时，把 dc:language 纠偏成 en。

    返回 (opf, findings)。仅在能确定原有 zh 声明时才动手。
    """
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
    findings["text_chars"] = total
    if cur.lower().startswith("zh") and ratio < LANG_CJK_THRESHOLD:
        new_tag = lang_m.group(0).replace(lang_m.group(1), "en")
        opf = opf[:lang_m.start()] + new_tag + opf[lang_m.end():]
        findings["lang_after"] = "en"
        findings["lang_reason"] = "latin_dominant"
    else:
        findings["lang_after"] = cur
    return opf, findings


def fix_epub_bytes(data):
    """返回 (新的 epub 字节, 体检报告 dict)。失败时原样返回并标记 error。"""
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

        opf, findings = _patch_opf(zin.read(opf_path).decode("utf-8", "replace"))
        report.update(findings)

        cjk, latin = _text_profile(zin, infos)
        opf, lang_findings = _patch_language(opf, cjk, latin)
        report.update(lang_findings)

        new_data = {}
        new_data[opf_path] = opf.encode("utf-8")

        html_fixed = 0
        for i in infos:
            n = i.filename
            if n == opf_path or n.endswith("/"):
                continue
            if n.lower().endswith((".xhtml", ".html", ".htm")):
                try:
                    h, k = _patch_html(zin.read(n).decode("utf-8", "replace"))
                    if k:
                        new_data[n] = h.encode("utf-8")
                        html_fixed += k
                except Exception:
                    pass
        report["viewport_removed"] = html_fixed
        report["items"] = len(infos)
        report["images"] = len([n for n in names
                                if n.lower().endswith((".jpg", ".jpeg", ".png", ".gif", ".svg"))])

        if not new_data:
            report["status"] = "no_change"
            return data, report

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
                        # 目录项等不可读条目：按原信息补一个空条目，保持结构完整
                        info = zipfile.ZipInfo(n)
                        info.compress_type = zipfile.ZIP_DEFLATED
                        zout.writestr(info, b"")
        fixed = out.getvalue()
        report["bytes_after"] = len(fixed)
        report["status"] = "fixed"
        return fixed, report
    except Exception as e:  # 绝不阻断投递
        report["status"] = "error"
        report["error"] = "%s: %s" % (type(e).__name__, e)
        return data, report
