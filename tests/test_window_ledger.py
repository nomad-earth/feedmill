#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Offline tests for fixed windows, URL/title ledger and record markers."""
import gzip
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"


def run_script(name, data_dir, env_extra=None, check=True):
    env = dict(os.environ, KE_DATA_DIR=str(data_dir))
    env.pop("GITHUB_OUTPUT", None)
    out = Path(data_dir) / "gh-output"
    out.unlink(missing_ok=True)
    env["GITHUB_OUTPUT"] = str(out)
    if env_extra:
        env.update(env_extra)
    r = subprocess.run([sys.executable, str(SCRIPTS / name)],
                       capture_output=True, text=True, env=env, timeout=60)
    if check:
        assert r.returncode == 0, r.stdout + r.stderr
    return r, out.read_text() if out.exists() else ""


class WindowGateTest(unittest.TestCase):
    def test_window_rules_and_absolute_override(self):
        with tempfile.TemporaryDirectory() as d:
            _, output = run_script("window_gate.py", d)
            self.assertIn("days=1.0000", output)
            override = json.loads((Path(d) / "window_override.json").read_text())
            self.assertLess(override["start"], override["end"])

            (Path(d) / "last_send.json").write_text(
                json.dumps({"epoch": time.time() - 25 * 3600}))
            _, output = run_script("window_gate.py", d)
            days = float(output.split("days=")[1].splitlines()[0])
            self.assertAlmostEqual(days, 37 / 24, places=2)

            (Path(d) / "last_send.json").write_text(
                json.dumps({"epoch": time.time() - 200 * 3600}))
            _, output = run_script("window_gate.py", d)
            days = float(output.split("days=")[1].splitlines()[0])
            self.assertAlmostEqual(days, 168 / 24, places=2)

            _, output = run_script("window_gate.py", d, {
                "KE_OVERLAP_HOURS": "0", "KE_MAX_WINDOW_HOURS": "36"})
            days = float(output.split("days=")[1].splitlines()[0])
            self.assertAlmostEqual(days, 36 / 24, places=2)

            _, output = run_script("window_gate.py", d, {"KE_FORCE_DAYS": "1.0"})
            self.assertIn("days=1.0000", output)

    def test_manifest_reset(self):
        with tempfile.TemporaryDirectory() as d:
            Path(d, "last_build_urls.txt").write_text("http://stale/1\n")
            Path(d, "last_build_items.jsonl").write_text("{}\n")
            run_script("window_gate.py", d)
            self.assertEqual(Path(d, "last_build_urls.txt").read_text(), "")
            self.assertEqual(Path(d, "last_build_items.jsonl").read_text(), "")


class LedgerTest(unittest.TestCase):
    def test_ledger_lifecycle_adds_normalized_url(self):
        with tempfile.TemporaryDirectory() as d:
            Path(d, "last_build_urls.txt").write_text(
                "http://a/1?utm_source=x\nhttp://a/2\nnot-url\nhttp://a/2\n")
            run_script("ledger_after.py", d)
            with gzip.open(Path(d) / "sent_urls.json.gz", "rt", encoding="utf-8") as f:
                saved = json.load(f)
            self.assertIn("http://a/2", saved)
            self.assertIn("url1:https://a/1", saved)
            self.assertTrue(json.loads(Path(d, "last_send.json").read_text()))
            self.assertEqual(Path(d, "last_build_urls.txt").read_text(), "")

            with gzip.open(Path(d) / "sent_urls.json.gz", "wt", encoding="utf-8") as f:
                json.dump({"http://old/1": time.time() - 800 * 3600,
                           "http://recent/1": time.time() - 200 * 3600}, f)
            Path(d, "last_build_urls.txt").write_text("http://new/1\n")
            run_script("ledger_after.py", d)
            with gzip.open(Path(d) / "sent_urls.json.gz", "rt", encoding="utf-8") as f:
                saved = json.load(f)
            self.assertIn("http://new/1", saved)
            self.assertIn("http://recent/1", saved)
            self.assertNotIn("http://old/1", saved)

    def test_title_fingerprint_from_jsonl(self):
        with tempfile.TemporaryDirectory() as d:
            Path(d, "last_build_items.jsonl").write_text(json.dumps({
                "url": "https://example.com/post?utm_campaign=morning",
                "title": "Same Stable Title",
                "source": "source-x",
                "date": "2026-12-17T01:00:00Z",
            }) + "\n", encoding="utf-8")
            run_script("ledger_after.py", d)
            with gzip.open(Path(d) / "sent_urls.json.gz", "rt", encoding="utf-8") as f:
                saved = json.load(f)
            self.assertTrue(any(k.startswith("fp1:") for k in saved))

    def test_repowatch_date_watermark_advances_only_to_included_date(self):
        with tempfile.TemporaryDirectory() as d:
            Path(d, "last_send.json").write_text(json.dumps({
                "epoch": time.time() - 86400,
                "source_watermarks": {
                    "repowatch.top": {"last_sent_date": "2026-12-17"}
                },
                "kept": True,
            }), encoding="utf-8")
            Path(d, "last_build_items.jsonl").write_text("\n".join([
                json.dumps({
                    "url": "https://repowatch.top/reports/daily/2026-12-18",
                    "title": "RepoWatch 2026-12-18",
                    "source": "custom:363",
                }),
                json.dumps({
                    "url": "https://repowatch.top/reports/daily/2026-12-19",
                    "title": "RepoWatch 2026-12-19",
                    "source": "custom:363",
                }),
            ]) + "\n", encoding="utf-8")
            run_script("ledger_after.py", d)
            cursor = json.loads(Path(d, "last_send.json").read_text(encoding="utf-8"))
            self.assertTrue(cursor["kept"])
            self.assertEqual(
                cursor["source_watermarks"]["repowatch.top"]["last_sent_date"],
                "2026-12-19")

    def test_empty_manifest_without_marker_advances_by_default(self):
        with tempfile.TemporaryDirectory() as d:
            Path(d, "last_build_urls.txt").write_text("")
            r, _ = run_script("ledger_after.py", d)
            self.assertEqual(r.returncode, 0)
            self.assertTrue(Path(d, "last_send.json").exists())

    def test_required_marker_fail_closed_then_accepts_meta(self):
        with tempfile.TemporaryDirectory() as d:
            Path(d, "last_build_urls.txt").write_text("")
            r, _ = run_script("ledger_after.py", d,
                              {"KE_REQUIRE_RECORD_MARKER": "1"}, check=False)
            self.assertEqual(r.returncode, 3)
            self.assertFalse(Path(d, "last_send.json").exists())

            Path(d, "last_build_meta.json").write_text(json.dumps({"feeds": 1, "articles": 0}))
            r, _ = run_script("ledger_after.py", d,
                              {"KE_REQUIRE_RECORD_MARKER": "1"})
            self.assertEqual(r.returncode, 0)
            self.assertTrue(Path(d, "last_send.json").exists())


if __name__ == "__main__":
    unittest.main(verbosity=2)
