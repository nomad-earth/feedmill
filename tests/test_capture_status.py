#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""状态文件累积语义：同一天多档抓取取并集，换日重置。

锁第三轮复核的 P2：`_status.json` 被 full/light/hourly 三档覆盖写，
投递判定读到的几乎总是最后一档小档，全量档里的失败源 20 分钟就没了。
"""
import json
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import capture_feed as cf  # noqa: E402

CST = timezone(timedelta(hours=8))


def _now(y, m, d, hh, mm):
    return datetime(y, m, d, hh, mm, tzinfo=CST)


class MergeStatusZeroTest(unittest.TestCase):
    def test_union_within_same_day(self):
        old = {"date": "2026-12-22", "zero": ["A", "B"]}
        self.assertEqual(cf.merge_status_zero(old, "2026-12-22", {"C"}),
                         ["A", "B", "C"])

    def test_reset_on_new_day(self):
        old = {"date": "2026-12-21", "zero": ["A", "B"]}
        self.assertEqual(cf.merge_status_zero(old, "2026-12-22", {"C"}), ["C"])

    def test_missing_or_old_format(self):
        self.assertEqual(cf.merge_status_zero({}, "2026-12-22", {"X"}), ["X"])
        # 老格式没有 date → 无法确认是今天，按换日处理（宁可少报也不误报）
        self.assertEqual(cf.merge_status_zero({"zero": ["Y"]}, "2026-12-22", set()), [])

    def test_union_is_deduped(self):
        old = {"date": "2026-12-22", "zero": ["A"]}
        self.assertEqual(cf.merge_status_zero(old, "2026-12-22", {"A", "B"}),
                         ["A", "B"])


class WriteStatusFileTest(unittest.TestCase):
    """落盘级别：模拟 full → light 两次抓取，末档覆盖后 zero 仍含全量档的失败源。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = self.tmp.name
        self.path = Path(self.dir) / "_status.json"

    def tearDown(self):
        self.tmp.cleanup()

    def test_full_then_light_keeps_full_pass_failures(self):
        full = [
            {"label": "A（甲）", "ok": True, "items": 3},
            {"label": "联合早报（国际）", "ok": False, "items": 0, "err": "parse"},
            {"label": "B（乙）", "ok": True, "items": 0},
        ]
        cf.write_status(self.dir, full, now=_now(2026, 12, 22, 16, 48))
        first = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual(first["date"], "2026-12-22")
        self.assertEqual(first["zero"], sorted(["联合早报（国际）", "B（乙）"]))

        light = [{"label": "C（丙）", "ok": True, "items": 0}]
        cf.write_status(self.dir, light, now=_now(2026, 12, 22, 18, 7))
        second = json.loads(self.path.read_text(encoding="utf-8"))
        # 累积面保留全量档的两个源，末档那个也在
        self.assertEqual(second["zero"], sorted(["联合早报（国际）", "B（乙）", "C（丙）"]))
        # 本档视角只剩这一次的
        self.assertEqual(second["pass_now"], ["C（丙）"])
        self.assertEqual(second["ok"], ["C（丙）"])

    def test_next_day_resets(self):
        cf.write_status(self.dir,
                        [{"label": "X（甲）", "ok": False, "items": 0, "err": "403"}],
                        now=_now(2026, 12, 22, 23, 30))
        cf.write_status(self.dir, [{"label": "Y（乙）", "ok": True, "items": 5}],
                        now=_now(2026, 12, 23, 0, 30))
        st = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual(st["date"], "2026-12-23")
        self.assertEqual(st["zero"], [])

    def test_corrupt_old_file_does_not_crash(self):
        self.path.write_text("{ not json", encoding="utf-8")
        st = cf.write_status(self.dir, [{"label": "A（甲）", "ok": True, "items": 0}],
                            now=_now(2026, 12, 22, 9, 0))
        self.assertEqual(st["zero"], ["A（甲）"])


if __name__ == "__main__":
    unittest.main()
