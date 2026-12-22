#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""状态文件累积语义：按源记「今天最后一次观测」，恢复即出列，换日重置。

锁两轮复核的 P2：
- 第四轮：`_status.json` 被 full/light/hourly 三档覆盖写 → 否则看不到全天；
- 第五轮：并集「只增不减」→ 凌晨失败、后面档位抓成功的源会一直留在 zero，
  阶段 2 占位上线、断言转 error 后会天天误报。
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


class MergeStatusStateTest(unittest.TestCase):
    def test_zero_source_recovers_and_leaves(self):
        old = {"date": "2026-12-22",
               "source_state": {"A": "zero", "B": "ok"}}
        zero, state = cf.merge_status_state(old, "2026-12-22", {"A": True})
        self.assertEqual(zero, [])            # A 恢复了，出列
        self.assertEqual(state["A"], "ok")

    def test_failure_then_success_leaves(self):
        old = {"date": "2026-12-22", "source_state": {"凌晨超时源": "zero"}}
        zero, _ = cf.merge_status_state(old, "2026-12-22", {"凌晨超时源": True})
        self.assertEqual(zero, [])

    def test_unobserved_source_carries_previous_state(self):
        old = {"date": "2026-12-22", "source_state": {"死源 403": "zero"}}
        zero, _ = cf.merge_status_state(old, "2026-12-22", {"另一个源": True})
        self.assertEqual(zero, ["死源 403"])   # 本档没观测它，沿用上一次

    def test_reset_on_new_day(self):
        old = {"date": "2026-12-21", "source_state": {"A": "zero"}}
        zero, state = cf.merge_status_state(old, "2026-12-22", {"B": True})
        self.assertEqual(zero, [])
        self.assertEqual(state, {"B": "ok"})

    def test_old_format_zero_list_seeds_state(self):
        old = {"date": "2026-12-22", "zero": ["A", "B"]}
        zero, state = cf.merge_status_state(old, "2026-12-22", {"A": True})
        self.assertEqual(zero, ["B"])
        self.assertEqual(state["A"], "ok")

    def test_missing_old_file(self):
        zero, state = cf.merge_status_state({}, "2026-12-22", {"X": False})
        self.assertEqual(zero, ["X"])
        self.assertEqual(state, {"X": "zero"})


class WriteStatusFileTest(unittest.TestCase):
    """落盘级别：真实文件读写，模拟一天内多档抓取。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = self.tmp.name
        self.path = Path(self.dir) / "_status.json"

    def tearDown(self):
        self.tmp.cleanup()

    def _read(self):
        return json.loads(self.path.read_text(encoding="utf-8"))

    def test_full_then_light_keeps_failures_and_drops_recovered(self):
        full = [
            {"label": "A（甲）", "ok": True, "items": 3},
            {"label": "联合早报（国际）", "ok": False, "items": 0, "err": "parse"},
            {"label": "B（乙）", "ok": True, "items": 0},
        ]
        cf.write_status(self.dir, full, now=_now(2026, 12, 22, 16, 48))
        first = self._read()
        self.assertEqual(first["date"], "2026-12-22")
        self.assertEqual(first["zero"], sorted(["联合早报（国际）", "B（乙）"]))

        # 轻量档：C 零条，B 这档抓到内容了
        light = [{"label": "C（丙）", "ok": True, "items": 0},
                 {"label": "B（乙）", "ok": True, "items": 4}]
        cf.write_status(self.dir, light, now=_now(2026, 12, 22, 18, 7))
        second = self._read()
        # 联合早报这档没跑 → 沿用 zero；B 恢复 → 出列；C 新进
        self.assertEqual(second["zero"], sorted(["联合早报（国际）", "C（丙）"]))
        self.assertEqual(second["source_state"]["B（乙）"], "ok")
        self.assertEqual(second["pass_now"], ["C（丙）"])
        self.assertEqual(second["ok"], ["B（乙）", "C（丙）"])

    def test_next_day_resets(self):
        cf.write_status(self.dir,
                        [{"label": "X（甲）", "ok": False, "items": 0, "err": "403"}],
                        now=_now(2026, 12, 22, 23, 30))
        cf.write_status(self.dir, [{"label": "Y（乙）", "ok": True, "items": 5}],
                        now=_now(2026, 12, 23, 0, 30))
        st = self._read()
        self.assertEqual(st["date"], "2026-12-23")
        self.assertEqual(st["zero"], [])

    def test_corrupt_old_file_does_not_crash(self):
        self.path.write_text("{ not json", encoding="utf-8")
        st = cf.write_status(self.dir, [{"label": "A（甲）", "ok": True, "items": 0}],
                            now=_now(2026, 12, 22, 9, 0))
        self.assertEqual(st["zero"], ["A（甲）"])

    def test_write_is_atomic_no_tmp_left(self):
        cf.write_status(self.dir, [{"label": "A（甲）", "ok": True, "items": 1}],
                        now=_now(2026, 12, 22, 9, 0))
        self.assertEqual(sorted(p.name for p in Path(self.dir).iterdir()),
                         ["_status.json"])


if __name__ == "__main__":
    unittest.main()
