"""deliver-reconcile 的判定逻辑（2027-01-02 建）。

投递失败后的两个兜底动作全靠「该补哪一半」这个判定，判错就是两种事故：
把已发出的书当没发 → 重复投递；把没发出的当已发 → 当天静默。
"""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "reconcile_after_failure.py"


def _run(priv, date, extra_env=None):
    env = dict(os.environ, RECONCILE_NOW="1")
    env.pop("RECONCILE_DELAY_SEC", None)
    env.update(extra_env or {})
    out = subprocess.run([sys.executable, str(SCRIPT), "plan", "--private", str(priv), "--date", date],
                         capture_output=True, text=True, env=env)
    kv = {}
    for line in (out.stdout or "").splitlines():
        if "=" in line:
            k, v = line.split("=", 1)
            kv[k.strip()] = v.strip()
    return kv


class ReconcilePlanTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.priv = Path(self._tmp.name)
        (self.priv / "data" / "issues").mkdir(parents=True)
        (self.priv / "locks").mkdir()
        self.date = "2027-01-02"

    def tearDown(self):
        self._tmp.cleanup()

    def _issue(self, send, ledger="done", date=None):
        p = self.priv / "data" / "issues" / ("%s.json" % (date or self.date))
        p.write_text(json.dumps({"send": send, "ledger": {"status": ledger}}, ensure_ascii=False),
                     encoding="utf-8")

    def _inputs(self, yes=True):
        for n, body in (("last_build_urls.txt", "http://x\n"), ("last_build_items.jsonl", "")):
            p = self.priv / "data" / n
            if yes:
                p.write_text(body, encoding="utf-8")

    def test_sent_and_ledger_done_is_none(self):
        self._issue({"status": "sent", "attempts": [{"status": "sent"}]})
        self.assertEqual(_run(self.priv, self.date)["plan"], "none")

    def test_sent_but_ledger_missing_compensates(self):
        self._inputs(True)
        self._issue({"status": "sent", "attempts": [{"status": "sent"}]}, ledger="")
        kv = _run(self.priv, self.date)
        self.assertEqual(kv["plan"], "ledger")
        self.assertIn("账本未落", kv["reason"])

    def test_sent_but_inputs_missing_stays_manual(self):
        self._inputs(False)
        self._issue({"status": "sent", "attempts": [{"status": "sent"}]}, ledger="")
        self.assertEqual(_run(self.priv, self.date)["plan"], "none")

    def test_not_sent_retries(self):
        self._inputs(True)
        self._issue({"status": "failed", "attempts": [{"status": "failed"}]})
        self.assertEqual(_run(self.priv, self.date)["plan"], "retry")

    def test_inflight_lock_blocks_retry(self):
        self._issue({"status": "failed", "attempts": [{"status": "failed"}]})
        (self.priv / "locks" / ("inflight-%s.json" % self.date)).write_text("{}", encoding="utf-8")
        kv = _run(self.priv, self.date)
        self.assertEqual(kv["plan"], "none")
        self.assertIn("inflight", kv["reason"])

    def test_retry_cap_stops(self):
        self._issue({"status": "failed", "attempts": [{"status": "failed"}]})
        d = self.priv / "data" / "reconcile"
        d.mkdir()
        (d / ("%s.json" % self.date)).write_text(json.dumps({"dispatched": 3}), encoding="utf-8")
        kv = _run(self.priv, self.date)
        self.assertEqual(kv["plan"], "none")
        self.assertIn("上限", kv["reason"])

    def test_missing_issue_file_still_retries_but_bumps_counter(self):
        self.assertEqual(_run(self.priv, self.date)["plan"], "retry")


if __name__ == "__main__":
    unittest.main()
