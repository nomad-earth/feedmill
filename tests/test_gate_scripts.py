#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Behavioural tests for the delivery window gate and the dedup ledger.

Both scripts are executed as subprocesses, exactly like the pipeline runs them,
with KE_DATA_DIR pointing at a temporary directory.
"""
import gzip
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
SCRIPTS = os.path.join(ROOT, "scripts")


def _run(script, data_dir, extra_env=None):
    env = dict(os.environ)
    env["KE_DATA_DIR"] = data_dir
    env.pop("GITHUB_OUTPUT", None)
    if extra_env:
        env.update(extra_env)
    return subprocess.run([sys.executable, os.path.join(SCRIPTS, script)],
                          capture_output=True, text=True, env=env, timeout=60)


def _read_text(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


class WindowGateTest(unittest.TestCase):
    def test_no_history_falls_back_to_one_day(self):
        tmp = tempfile.mkdtemp()
        out_path = os.path.join(tmp, "gh_output")
        r = _run("window_gate.py", tmp, {"GITHUB_OUTPUT": out_path})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("days=1.0000", _read_text(out_path))

    def test_window_grows_with_gap_and_adds_overlap(self):
        tmp = tempfile.mkdtemp()
        epoch = time.time() - 25 * 3600          # last send 25h ago
        with open(os.path.join(tmp, "last_send.json"), "w", encoding="utf-8") as f:
            json.dump({"epoch": epoch}, f)
        out_path = os.path.join(tmp, "gh_output")
        r = _run("window_gate.py", tmp, {"GITHUB_OUTPUT": out_path})
        self.assertEqual(r.returncode, 0, r.stderr)
        days = float(_read_text(out_path).strip().split("=")[1])
        # 25h gap + 1h overlap = 26h = 1.0833d
        self.assertAlmostEqual(days, 26 / 24.0, places=2)

    def test_window_is_clamped_between_6_and_36_hours(self):
        tmp = tempfile.mkdtemp()
        with open(os.path.join(tmp, "last_send.json"), "w", encoding="utf-8") as f:
            json.dump({"epoch": time.time() - 200 * 3600}, f)
        out_path = os.path.join(tmp, "gh_output")
        r = _run("window_gate.py", tmp, {"GITHUB_OUTPUT": out_path})
        self.assertEqual(r.returncode, 0, r.stderr)
        days = float(_read_text(out_path).strip().split("=")[1])
        self.assertAlmostEqual(days, 36 / 24.0, places=2)

    def test_manifest_is_reset_each_run(self):
        tmp = tempfile.mkdtemp()
        manifest = os.path.join(tmp, "last_build_urls.txt")
        with open(manifest, "w", encoding="utf-8") as f:
            f.write("http://stale/1\n")
        r = _run("window_gate.py", tmp)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(_read_text(manifest), "")


class LedgerTest(unittest.TestCase):
    def test_ledger_absorbs_new_urls_and_moves_cursor(self):
        tmp = tempfile.mkdtemp()
        manifest = os.path.join(tmp, "last_build_urls.txt")
        with open(manifest, "w", encoding="utf-8") as f:
            f.write("http://a/1\nhttp://a/2\nnot-a-url\nhttp://a/1\n")
        r = _run("ledger_after.py", tmp)
        self.assertEqual(r.returncode, 0, r.stderr)
        ledger = json.load(gzip.open(os.path.join(tmp, "sent_urls.json.gz"), "rt",
                                    encoding="utf-8"))
        self.assertEqual(sorted(ledger), ["http://a/1", "http://a/2"])
        last = json.loads(_read_text(os.path.join(tmp, "last_send.json")))
        self.assertGreater(last["epoch"], 0)
        self.assertEqual(_read_text(manifest), "")

    def test_empty_manifest_still_advances_cursor(self):
        tmp = tempfile.mkdtemp()
        open(os.path.join(tmp, "last_build_urls.txt"), "w").close()
        r = _run("ledger_after.py", tmp)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(os.path.exists(os.path.join(tmp, "last_send.json")))
        self.assertFalse(os.path.exists(os.path.join(tmp, "sent_urls.json.gz")))

    def test_entries_older_than_keep_window_are_pruned(self):
        tmp = tempfile.mkdtemp()
        old = time.time() - 72 * 3600
        with gzip.open(os.path.join(tmp, "sent_urls.json.gz"), "wt",
                       encoding="utf-8") as f:
            json.dump({"http://old/1": old}, f)
        with open(os.path.join(tmp, "last_build_urls.txt"), "w", encoding="utf-8") as f:
            f.write("http://new/1\n")
        r = _run("ledger_after.py", tmp)
        self.assertEqual(r.returncode, 0, r.stderr)
        ledger = json.load(gzip.open(os.path.join(tmp, "sent_urls.json.gz"), "rt",
                                    encoding="utf-8"))
        self.assertEqual(sorted(ledger), ["http://new/1"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
