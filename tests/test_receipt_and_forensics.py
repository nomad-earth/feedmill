#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""回执与取证：一封一行、按册合并。

锁的是审计里的两条：
- C-1 前置：回执原来是 "w" 覆盖写，分册 3 封后只剩末封 → 判「发全没发全」必失败。
- G-11：取证每封信覆盖同一文件，只留末册 → 「只坏某一册」永远看不见。
"""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import capture_sent as cs  # noqa: E402


class ReceiptTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old = cs._SAVE_DIR
        cs._SAVE_DIR = os.path.join(self.tmp.name, "books")
        os.makedirs(cs._SAVE_DIR)

    def tearDown(self):
        cs._SAVE_DIR = self.old
        self.tmp.cleanup()

    def _rows(self):
        path = os.path.join(self.tmp.name, cs._RECEIPT_FILE)
        with open(path, encoding="utf-8") as f:
            return [json.loads(x) for x in f if x.strip()]

    def test_three_parts_are_appended_not_overwritten(self):
        for i in (1, 2, 3):
            cs._write_receipt(None, ["me@example.com"], "sendmail",
                              part_index=i, parts_total=3)
        rows = self._rows()
        self.assertEqual([r["part_index"] for r in rows], [1, 2, 3])
        self.assertEqual({r["parts_total"] for r in rows}, {3})
        self.assertEqual(rows[0]["to"], ["me@example.com"])

    def test_error_row_is_kept_for_verdict(self):
        cs._write_receipt(None, ["me@example.com"], "sendmail", part_index=2,
                          parts_total=3, error="SMTPDataError: 550 rejected")
        rows = self._rows()
        self.assertEqual(len(rows), 1)
        self.assertIn("550", rows[0]["error"])

    def test_single_part_defaults(self):
        cs._write_receipt(None, "me@example.com", "send_message")
        rows = self._rows()
        self.assertEqual((rows[0]["part_index"], rows[0]["parts_total"]), (1, 1))
        self.assertEqual(rows[0]["to"], ["me@example.com"])

    def test_to_addr_is_recipient_not_sender(self):
        # SMTP.send_message(msg, from_addr, to_addrs)：args[1] 才是收件人（D-3）
        self.assertEqual(cs._to_of(("from@x", "to@y"), {}), "to@y")
        self.assertEqual(cs._to_of((), {"to_addrs": ["to@y"]}), ["to@y"])
        self.assertIsNone(cs._to_of((), {}))


class ForensicsMergeTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old = cs._SAVE_DIR
        cs._SAVE_DIR = os.path.join(self.tmp.name, "books")
        os.makedirs(cs._SAVE_DIR)

    def tearDown(self):
        cs._SAVE_DIR = self.old
        self.tmp.cleanup()

    def _fx(self):
        with open(os.path.join(self.tmp.name, "epub-forensics.json"), encoding="utf-8") as f:
            return json.load(f)

    def test_each_part_keeps_its_own_report(self):
        for i in (1, 2, 3):
            cs._write_forensics([{"file": "a.epub", "part_index": i, "parts_total": 3,
                                  "split_lang": "zh", "status": "fixed",
                                  "bytes_after": 1000 * i, "part_spine": 10 + i}])
        fx = self._fx()
        self.assertEqual(fx["parts_total"], 3)
        self.assertEqual([r["part_index"] for r in fx["reports"]], [1, 2, 3])
        self.assertEqual([r["bytes_after"] for r in fx["reports"]], [1000, 2000, 3000])
        self.assertEqual([r["part_spine"] for r in fx["reports"]], [11, 12, 13])

    def test_retrying_same_part_does_not_duplicate(self):
        cs._write_forensics([{"part_index": 2, "parts_total": 3, "status": "fixed"}])
        cs._write_forensics([{"part_index": 2, "parts_total": 3, "status": "error"}])
        self.assertEqual(len(self._fx()["reports"]), 1)
        self.assertEqual(self._fx()["reports"][0]["status"], "error")

    def test_single_book_has_one_report(self):
        cs._write_forensics([{"file": "a.epub", "status": "fixed"}])
        fx = self._fx()
        self.assertEqual(fx["parts_total"], 1)
        self.assertEqual(len(fx["reports"]), 1)


class SplitReportTest(unittest.TestCase):
    """分册时每册报告必须带 part_index / parts_total / part_spine。

    真的书要 OPF 在 zip 根目录才会分册，fixture 是 OEBPS/ 结构，
    所以这里把 _split_epub 换成返回两册，专测报告装配这一段。
    """

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old_dir = cs._SAVE_DIR
        self.old_split = cs._split_epub
        cs._SAVE_DIR = os.path.join(self.tmp.name, "books")
        os.makedirs(cs._SAVE_DIR)
        fixture = Path(__file__).parent / "fixtures" / "sample.epub"
        blob = fixture.read_bytes()
        cs._split_epub = lambda data, max_pages=None: [
            (1, 1, 11, blob, "zh", 0.9),
            (2, 2, 13, blob, "en", 0.02),
        ]

    def tearDown(self):
        cs._split_epub = self.old_split
        cs._SAVE_DIR = self.old_dir
        self.tmp.cleanup()

    def _msg(self):
        from email.mime.multipart import MIMEMultipart
        from email.mime.application import MIMEApplication
        m = MIMEMultipart()
        a = MIMEApplication((Path(__file__).parent / "fixtures" / "sample.epub").read_bytes(),
                            _subtype="epub")
        a.add_header("Content-Disposition", "attachment", filename="每日资讯.epub")
        m.attach(a)
        m["Subject"] = "每日资讯"
        return m

    def test_each_bundle_carries_its_part_identity(self):
        bundles = cs._fix_and_split(self._msg())
        self.assertEqual(len(bundles), 2)
        reps = [b[1][0] for b in bundles]
        self.assertEqual([r["part_index"] for r in reps], [1, 2])
        self.assertEqual({r["parts_total"] for r in reps}, {2})
        self.assertEqual([r["split_lang"] for r in reps], ["zh", "en"])
        for r in reps:
            self.assertIn("part_spine", r)
            self.assertGreater(r["part_spine"], 0)
            self.assertEqual(r["spine_count_whole"], r["spine_count"])
        from email.header import decode_header, make_header
        subs = [str(make_header(decode_header(str(b[0].get("Subject"))))) for b in bundles]
        self.assertIn("（1/2）", subs[0])
        self.assertIn("（2/2）", subs[1])

    def test_saving_both_bundles_keeps_two_reports(self):
        bundles = cs._fix_and_split(self._msg())
        for m, reps in bundles:
            cs._save_message(m, reps, path="sendmail")
        with open(os.path.join(self.tmp.name, "epub-forensics.json"), encoding="utf-8") as f:
            fx = json.load(f)
        self.assertEqual(fx["parts_total"], 2)
        self.assertEqual([r["part_index"] for r in fx["reports"]], [1, 2])


if __name__ == "__main__":
    unittest.main()
