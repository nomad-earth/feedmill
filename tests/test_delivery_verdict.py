#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""送达判定：整批才通过，证据不全一律不通过。

锁 C-1：分册 3 封只成 2 封时，旧 grep 判据与「全成」字面一样；这里必须判失败。
锁「没有证据也算通过」：回执缺失、jsonl 为空 → 判失败（除非日志里确实有 Sent 行，
那是过渡期的 legacy 兜底）。
"""
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import delivery_verdict as dv  # noqa: E402


def row(i, total, error=None):
    r = {"time": "2026-12-22 07:15:00", "path": "sendmail", "part_index": i,
         "parts_total": total, "to": ["me@example.com"], "attachments": []}
    if error:
        r["error"] = error
    return r


class JudgeTest(unittest.TestCase):
    def test_all_parts_ok(self):
        ok, sent, total, reason = dv.judge([row(1, 3), row(2, 3), row(3, 3)])
        self.assertTrue(ok, reason)
        self.assertEqual((sent, total), (3, 3))

    def test_two_of_three_is_failure(self):
        ok, sent, total, reason = dv.judge([row(1, 3), row(2, 3)])
        self.assertFalse(ok)
        self.assertEqual((sent, total), (2, 3))
        self.assertIn("3", reason)

    def test_any_error_is_failure(self):
        ok, _, _, reason = dv.judge([row(1, 3), row(2, 3, error="SMTPDataError: 550"),
                                     row(3, 3)])
        self.assertFalse(ok)
        self.assertIn("550", reason)

    def test_no_receipt_is_failure(self):
        ok, sent, total, _ = dv.judge([])
        self.assertFalse(ok)
        self.assertEqual((sent, total), (0, 0))

    def test_single_part_ok(self):
        self.assertTrue(dv.judge([row(1, 1)])[0])

    def test_later_success_overrides_earlier_error(self):
        # 2026-12-22 修 P3：同一册先失败、重试成功 → 以最后一条为准
        ok, sent, total, reason = dv.judge(
            [row(1, 2, error="SMTPDataError: 451"), row(1, 2), row(2, 2)])
        self.assertTrue(ok, reason)
        self.assertEqual((sent, total), (2, 2))


class CliTest(unittest.TestCase):
    def _run(self, data_dir, log_text=None, require=0):
        os.environ.pop("GITHUB_OUTPUT", None)
        old = os.getcwd()
        with tempfile.TemporaryDirectory() as d:
            if log_text is not None:
                Path(d, "deliver.log").write_text(log_text, encoding="utf-8")
            os.chdir(d)
            try:
                return dv.main(["--data-dir", data_dir, "--require", str(require)])
            finally:
                os.chdir(old)

    def test_receipt_mode_pass(self):
        with tempfile.TemporaryDirectory() as d:
            Path(d, dv.RECEIPT).write_text(
                "\n".join(__import__("json").dumps(x) for x in
                          [row(1, 2), row(2, 2)]) + "\n", encoding="utf-8")
            self.assertEqual(self._run(d), 0)

    def test_require_mismatch_fails(self):
        with tempfile.TemporaryDirectory() as d:
            Path(d, dv.RECEIPT).write_text(
                __import__("json").dumps(row(1, 1)) + "\n", encoding="utf-8")
            self.assertEqual(self._run(d, require=3), 1)

    def test_legacy_log_fallback_without_jsonl(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(self._run(d, 'Sent "每日资讯.epub" (14.6 MB)\n'), 0)

    def test_no_evidence_fails(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(self._run(d, "nothing here\n"), 1)

    def test_require_receipt_rejects_legacy_fallback(self):
        # 2026-12-22 修 P2：公开仓唯一「没有 jsonl」的场景就是 capture_sent 没加载成功，
        # 那时日志里一定有母本的 Sent 行 → 不加这个开关，C-1 的洞会被 legacy 重新打开。
        old = os.getcwd()
        with tempfile.TemporaryDirectory() as d:
            Path(d, "deliver.log").write_text('Sent "每日资讯.epub" (14.6 MB)\n',
                                              encoding="utf-8")
            os.chdir(d)
            try:
                os.environ.pop("GITHUB_OUTPUT", None)
                self.assertEqual(dv.main(["--data-dir", d, "--log", "deliver.log",
                                          "--require-receipt"]), 1)
            finally:
                os.chdir(old)


if __name__ == "__main__":
    unittest.main()
