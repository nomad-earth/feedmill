#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""成品断言：NCX 结构、逐册取证、入书清单。

锁审计 §0-2（NCX 缺失 → Kindle 功能键目录空白）与 G-11（只留末册）。
"""
import contextlib
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import assert_rules as ar  # noqa: E402

OPF = """<?xml version="1.0" encoding="utf-8"?>
<package xmlns="http://www.idpf.org/2007/opf" version="2.0" unique-identifier="uid">
<metadata xmlns:dc="http://purl.org/dc/elements/1.1/">
<dc:identifier id="uid">{uid}</dc:identifier><dc:title>t</dc:title>
<dc:language>zh</dc:language></metadata>
<manifest><item id="c1" href="c1.xhtml" media-type="application/xhtml+xml"/>
{ncx_item}</manifest>
<spine{spine}>{itemrefs}</spine></package>"""

NCX_ITEM = '<item id="ncx" href="toc.ncx" media-type="application/x-dtbncx+xml"/>'

NCX = """<?xml version="1.0" encoding="utf-8"?>
<ncx xmlns="http://www.daisy.org/z3986/2005/ncx/" version="2005-1">
<head><meta name="dtb:uid" content="{uid}"/></head>
<docTitle><text>t</text></docTitle>
<navMap>{points}</navMap></ncx>"""

CONTAINER = """<?xml version="1.0"?>
<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">
<rootfiles><rootfile full-path="OEBPS/content.opf"
media-type="application/oebps-package+xml"/></rootfiles></container>"""


def make_epub(path, with_ncx_item=True, spine_toc=' toc="ncx"', ncx_file=True,
              navpoints=2, opf_uid="urn:uuid:AAA", ncx_uid="urn:uuid:AAA"):
    opf = OPF.format(uid=opf_uid,
                     ncx_item=NCX_ITEM if with_ncx_item else "",
                     spine=spine_toc,
                     itemrefs='<itemref idref="c1"/>')
    points = "".join(
        '<navPoint id="n%d" playOrder="%d"><navLabel><text>p%d</text></navLabel>'
        '<content src="c1.xhtml"/></navPoint>' % (i, i, i)
        for i in range(1, navpoints + 1))
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("mimetype", "application/epub+zip")
        z.writestr("META-INF/container.xml", CONTAINER)
        z.writestr("OEBPS/content.opf", opf)
        z.writestr("OEBPS/c1.xhtml", "<html><body><p>x</p></body></html>")
        if ncx_file:
            z.writestr("OEBPS/toc.ncx", NCX.format(uid=ncx_uid, points=points))


class EpubStructureTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.p = os.path.join(self.tmp.name, "a.epub")

    def tearDown(self):
        self.tmp.cleanup()

    def codes(self, **kw):
        make_epub(self.p, **kw)
        return [c for c, _, _ in ar.check_epub(self.p)]

    def test_good_epub_has_no_problem(self):
        make_epub(self.p)
        self.assertEqual(ar.check_epub(self.p), [])

    def test_missing_ncx_item(self):
        self.assertIn("S2", self.codes(with_ncx_item=False))

    def test_spine_without_toc_attribute(self):
        self.assertIn("S3", self.codes(spine_toc=""))

    def test_spine_toc_points_to_other_id(self):
        self.assertIn("S4", self.codes(spine_toc=' toc="other"'))

    def test_ncx_file_missing_from_zip(self):
        self.assertIn("S5", self.codes(ncx_file=False))

    def test_empty_navmap(self):
        self.assertIn("S6", self.codes(navpoints=0))

    def test_uid_mismatch(self):
        self.assertIn("S7", self.codes(ncx_uid="urn:uuid:BBB"))


class EvidenceTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.data = Path(self.tmp.name, "data")
        (self.data / "books").mkdir(parents=True)
        make_epub(str(self.data / "books" / "每日资讯_第1册.epub"))

    def tearDown(self):
        self.tmp.cleanup()

    def _write(self, obj):
        (self.data / "epub-forensics.json").write_text(
            json.dumps(obj, ensure_ascii=False), encoding="utf-8")

    def _write_items(self, titles):
        (self.data / "issues").mkdir(exist_ok=True)
        p = self.data / "issues" / "2026-12-22-items.jsonl"
        p.write_text("\n".join(json.dumps({"title": t}, ensure_ascii=False)
                               for t in titles) + "\n", encoding="utf-8")

    def test_parts_total_mismatch_is_error(self):
        self._write({"parts_total": 3, "reports": [{"part_index": 1}]})
        self._write_items(["真文章"])
        codes = [c for c, lv, _ in ar.check_evidence(str(self.data), "warn", 0)
                 if lv == "error"]
        self.assertIn("F1", codes)

    def test_missing_toc_field_is_warn_in_stage1(self):
        self._write({"parts_total": 1, "reports": [{"part_index": 1, "split_lang": "zh"}]})
        self._write_items(["真文章"])
        levels = {c: lv for c, lv, _ in ar.check_evidence(str(self.data), "warn", 0)}
        self.assertEqual(levels.get("F2"), "warn")

    def test_missing_toc_field_can_be_error(self):
        self._write({"parts_total": 1, "reports": [{"part_index": 1, "split_lang": "zh"}]})
        self._write_items(["真文章"])
        codes = [c for c, lv, _ in ar.check_evidence(str(self.data), "error", 0)
                 if lv == "error"]
        self.assertIn("F2", codes)

    def test_empty_items_is_error(self):
        self._write({"parts_total": 1, "reports": [{"part_index": 1, "split_lang": "zh",
                                                    "toc": {"missing": 0}}]})
        codes = [c for c, lv, _ in ar.check_evidence(str(self.data), "warn", 0)
                 if lv == "error"]
        self.assertIn("D1", codes)

    def test_placeholder_expected_but_absent(self):
        self._write({"parts_total": 1, "reports": [{"part_index": 1, "split_lang": "zh",
                                                    "toc": {"missing": 0}}]})
        self._write_items(["真文章"])
        codes = [c for c, _, _ in ar.check_evidence(str(self.data), "warn", 17)]
        self.assertIn("D2", codes)

    def test_main_fails_without_epub(self):
        empty = Path(self.tmp.name, "empty")
        empty.mkdir()
        self.assertEqual(ar.main(["--data-dir", str(empty)]), 1)


class DateScopeTest(unittest.TestCase):
    """2026-12-22 复核 P1/P2：清单与取证都必须只认本期。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.data = Path(self.tmp.name, "data")
        (self.data / "books").mkdir(parents=True)
        (self.data / "issues").mkdir()
        make_epub(str(self.data / "books" / "20261222-071547-每日资讯_第1册.epub"))

    def tearDown(self):
        self.tmp.cleanup()

    def _items(self, date, titles):
        p = self.data / "issues" / ("%s-items.jsonl" % date)
        p.write_text("\n".join(json.dumps({"title": t}, ensure_ascii=False)
                               for t in titles) + "\n", encoding="utf-8")

    def test_old_items_do_not_count_for_today(self):
        # 昨天 17 条占位，今天清单 0 条 → 必须报 D1，且不能因为历史占位把 D2 压住
        self._items("2026-12-21", ["【今日无新增】x"] * 17)
        self._items("2026-12-22", [])
        (self.data / "epub-forensics.json").write_text(json.dumps(
            {"day": "2026-12-22", "parts_total": 1,
             "reports": [{"part_index": 1, "split_lang": "zh"}]}), encoding="utf-8")
        res = ar.check_evidence(str(self.data), "warn", 0, date="2026-12-22")
        codes = [c for c, _lv, _m in res]
        self.assertIn("D1", codes)
        # 历史占位不该被算进本期
        self.assertNotIn("D2", codes)

    def test_today_placeholders_satisfy_d2(self):
        self._items("2026-12-22", ["【今日无新增】a", "【今日无新增】b"])
        (self.data / "epub-forensics.json").write_text(json.dumps(
            {"day": "2026-12-22", "parts_total": 1,
             "reports": [{"part_index": 1, "split_lang": "zh"}]}), encoding="utf-8")
        codes = [c for c, _lv, _m in ar.check_evidence(str(self.data), "warn", 2,
                                                       date="2026-12-22")]
        self.assertNotIn("D2", codes)

    def test_forensics_from_yesterday_is_error(self):
        self._items("2026-12-22", ["真文章"])
        (self.data / "epub-forensics.json").write_text(json.dumps(
            {"day": "2026-12-21", "parts_total": 3,
             "reports": [{"part_index": i, "split_lang": "zh"} for i in (1, 2, 3)]}),
            encoding="utf-8")
        codes = [c for c, lv, _m in ar.check_evidence(str(self.data), "warn", 0,
                                                      date="2026-12-22") if lv == "error"]
        self.assertIn("F5", codes)

    def test_status_json_zero_sources_feeds_d2(self):
        self._items("2026-12-22", ["真文章"])
        (self.data / "epub-forensics.json").write_text(json.dumps(
            {"day": "2026-12-22", "parts_total": 1,
             "reports": [{"part_index": 1, "split_lang": "zh"}]}), encoding="utf-8")
        codes = [c for c, _lv, _m in ar.check_evidence(str(self.data), "warn", 0,
                                                       date="2026-12-22",
                                                       zero_sources=5)]
        self.assertIn("D2", codes)

    def test_files_txt_wins_over_duplicate_copies(self):
        # 清单说只有 1 册；books 里还有一份 collect_books 拷来的原名副本
        (self.data / "issues" / "2026-12-22-files.txt").write_text(
            "20261222-071547-每日资讯_第1册.epub\norig-20261222-071500-每日资讯.epub\n",
            encoding="utf-8")
        make_epub(str(self.data / "books" / "每日资讯_第1册.epub"))
        files, _notes = ar.select_files(str(self.data / "books"), str(self.data),
                                        "2026-12-22")
        self.assertEqual([os.path.basename(f) for f in files],
                         ["20261222-071547-每日资讯_第1册.epub"])

    def test_files_txt_duplicates_are_deduped_by_content(self):
        # 清单自己把两份副本都列进来时，也要按内容兜一次去重（3 册不能按 6 册查）
        (self.data / "issues" / "2026-12-22-files.txt").write_text(
            "20261222-071547-每日资讯_第1册.epub\n每日资讯_第1册.epub\n", encoding="utf-8")
        make_epub(str(self.data / "books" / "每日资讯_第1册.epub"))
        shutil.copyfile(str(self.data / "books" / "每日资讯_第1册.epub"),
                        str(self.data / "books" / "20261222-071547-每日资讯_第1册.epub"))
        files, notes = ar.select_files(str(self.data / "books"), str(self.data),
                                       "2026-12-22")
        self.assertEqual(len(files), 1)
        self.assertTrue(any("重复成品" in n for n in notes), notes)

    def test_stale_status_json_skips_d2(self):
        # 状态文件是昨天的 → 不拿它判占位（否则抓取停一天就误报）
        self._items("2026-12-22", ["真文章"])
        (self.data / "epub-forensics.json").write_text(json.dumps(
            {"day": "2026-12-22", "parts_total": 1,
             "reports": [{"part_index": 1, "split_lang": "zh"}]}), encoding="utf-8")
        st = Path(self.tmp.name, "status.json")
        st.write_text(json.dumps({"date": "2026-12-21", "zero": ["a", "b"]}),
                      encoding="utf-8")
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            ar.main(["--data-dir", str(self.data), "--date", "2026-12-22",
                     "--status-json", str(st)])
        out = buf.getvalue()
        self.assertIn("跳过 D2", out)
        self.assertNotIn("【今日无新增】", out)

    def test_dedupe_by_content_without_files_txt(self):
        make_epub(str(self.data / "books" / "每日资讯_第1册.epub"))
        files, _notes = ar.select_files(str(self.data / "books"), str(self.data), "")
        names = sorted(os.path.basename(f) for f in files)
        # 时间戳副本与原名副本内容相同 → 只留一份
        self.assertEqual(len(names), 1)
        self.assertEqual(names[0], "每日资讯_第1册.epub")


if __name__ == "__main__":
    unittest.main()
