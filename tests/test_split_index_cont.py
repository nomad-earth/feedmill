"""分册必须认出「源首页被切成续页」的那种命名。

2027-01-02 那期被 Amazon 判 E999：全书 2288 页，远超已验证可通过的 2079 页档，
却没分册。原因是 KindleEar 把部分源首页切成了续页
（feed_106/index_u595_split_000.html），公开仓的 FEED_IDX_RE 只认
`index_uNNN.html`，续页命不中 → 那一源的 624 篇文章全部不计入 total
→ total 只算出 1510（实际 2134）→ 低于 SPLIT_MAX_PAGES=1800 → 不分册。

私有仓 12-25 就修了这条正则，公开仓没跟上（与样式表瘦身那次是同一种漂移）。
这里守住两点：
1. 续页名字要能被认成源首页；
2. 续页上的文章要计入 total，不能漏。
"""
import io
import posixpath
import sys
import unittest
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import capture_sent as cs  # noqa: E402


def _build_book(feed_specs, per_feed):
    """最小可分的 epub：OPF 在 zip 根（_split_epub 只认这种）。

    feed_specs: [(fnum, [index_href, ...])]，第一个 index_href 是本源首页。
    """
    pages = {}
    spine = []
    for fnum, idxs in feed_specs:
        for href in idxs:
            li = "".join('<li id="article_%d"><a href="article_%d/index_u%d.html">a%d</a></li>'
                         % (i, i, 1000 + i, i) for i in range(per_feed))
            pages[href] = ("<html><head><title>feed%d</title></head><body><ul>%s</ul></body></html>"
                           % (fnum, li)).encode("utf-8")
            spine.append(href)
        for i in range(per_feed):
            ah = "feed_%d/article_%d/index_u%d.html" % (fnum, i, 1000 + i)
            pages[ah] = ("<html><head><title>feed%d 第%d篇</title></head><body><p>正文 %s</p></body></html>"
                         % (fnum, i, "字" * 40)).encode("utf-8")
            spine.append(ah)

    man, refs = [], []
    for n, href in enumerate(spine):
        man.append('<item id="p%d" href="%s" media-type="application/xhtml+xml"/>' % (n, href))
        refs.append('<itemref idref="p%d"/>' % n)
    opf = ('<?xml version="1.0" encoding="utf-8"?>\n'
           '<package xmlns="http://www.idpf.org/2007/opf" version="2.0" unique-identifier="uid">\n'
           '<metadata xmlns:dc="http://purl.org/dc/elements/1.1/">'
           '<dc:identifier id="uid">urn:uuid:test</dc:identifier>'
           '<dc:title>测试</dc:title><dc:language>zh</dc:language></metadata>\n'
           '<manifest>%s</manifest>\n<spine>%s</spine>\n</package>' % ("".join(man), "".join(refs)))

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as w:
        zi = zipfile.ZipInfo("mimetype")
        zi.compress_type = zipfile.ZIP_STORED
        w.writestr(zi, b"application/epub+zip")
        w.writestr("META-INF/container.xml",
                   '<?xml version="1.0"?><container version="1.0" '
                   'xmlns="urn:oasis:names:tc:opendocument:xmlns:container"><rootfiles>'
                   '<rootfile full-path="content.opf" media-type="application/oebps-package+xml"/>'
                   '</rootfiles></container>')
        w.writestr("content.opf", opf)
        for n, b in pages.items():
            w.writestr(n, b)
    return buf.getvalue()


class SplitIndexContinuationTest(unittest.TestCase):
    def test_continuation_index_page_is_recognized(self):
        for h in ("feed_0/index_u595.html", "feed_0/index.html",
                  "feed_106/index_u595_split_000.html", "feed_106/index_u595_split_001.html"):
            self.assertIsNotNone(cs.FEED_IDX_RE.match(h), h)
        self.assertIsNone(cs.FEED_IDX_RE.match("feed_1/article_0/index_u1.html"))

    def test_continuation_articles_counted_and_book_still_splits(self):
        # 19 源 × 100 篇 = 1900 篇；feed_5 的首页只有续页命名
        specs = []
        for f in range(19):
            if f == 5:
                specs.append((f, ["feed_5/index_u7_split_000.html", "feed_5/index_u7_split_001.html"]))
            else:
                specs.append((f, ["feed_%d/index_u7.html" % f]))
        book = _build_book(specs, 100)
        parts = cs._split_epub(book)
        self.assertIsNotNone(parts, "续页文章漏算会让 total 掉到 1800 以下，书就不分册了")
        self.assertEqual(sum(p[2] for p in parts), 1900)
        for k, n, pages, blob, lang, ratio in parts:
            self.assertLessEqual(pages, cs.SPLIT_MAX_PAGES + 1)
            z = zipfile.ZipFile(io.BytesIO(blob))
            self.assertIn("META-INF/container.xml", z.namelist())

    def test_continuation_page_survives_in_the_part(self):
        specs = [(f, ["feed_5/index_u7_split_000.html", "feed_5/index_u7_split_001.html"]
                  if f == 5 else ["feed_%d/index_u7.html" % f]) for f in range(19)]
        book = _build_book(specs, 100)
        parts = cs._split_epub(book)
        keep = set()
        for _k, _n, _p, blob, _l, _r in parts:
            keep.update(zipfile.ZipFile(io.BytesIO(blob)).namelist())
        self.assertIn("feed_5/index_u7_split_000.html", keep)
        self.assertIn("feed_5/index_u7_split_001.html", keep)


if __name__ == "__main__":
    unittest.main()

class SplitPartUidTest(unittest.TestCase):
    """每册的 dtb:uid 必须与 dc:identifier 逐字相同（EPUB2 硬要求）。

    2027-01-02 分册第一次真跑，三册全部被 assert S7 判错——OPF 写 urn:uuid:…、NCX 写
    不带前缀的 ke-split2-…，且两处各调一次 _stamp()。投递已发出去，但 Action 判失败、
    记账被跳过。这条守住「分册产物必须自己过得去断言」。
    """

    def test_each_part_passes_structural_assert(self):
        import tempfile
        from scripts import assert_rules as ar
        specs = [(f, ["feed_%d/index_u7.html" % f]) for f in range(19)]
        book = _build_book(specs, 100)
        parts = cs._split_epub(book)
        self.assertIsNotNone(parts)
        tmp = tempfile.mkdtemp()
        for k, _n, _p, blob, _l, _r in parts:
            path = posixpath.join(tmp, "part%d.epub" % k)
            with open(path, "wb") as f:
                f.write(blob)
            issues = [i for i in ar.check_epub(path) if i[1] == "error"]
            self.assertEqual(issues, [], "第 %d 册断言报错：%r" % (k, issues))
