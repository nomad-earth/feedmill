#!/usr/bin/env python3
# -*- coding: utf-8 -*-
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "issue_store.py"


class IssueStoreTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.data = Path(self.tmp.name)
        self.out = self.data / "github-output"
        self.env = dict(os.environ, KE_DATA_DIR=str(self.data),
                        GITHUB_OUTPUT=str(self.out))
        self.env.pop("SYNC_TOKEN", None)
        self.env.pop("SYNC_REPO", None)

    def tearDown(self):
        self.tmp.cleanup()

    def run_cli(self, *args):
        self.out.write_text("", encoding="utf-8")
        r = subprocess.run([sys.executable, str(SCRIPT), *args],
                            capture_output=True, text=True, env=self.env, timeout=30)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        values = {}
        for line in self.out.read_text().splitlines():
            if "=" in line:
                k, v = line.split("=", 1)
                values[k] = v
        return values

    def test_issue_locks_artifact_and_retries_same_issue(self):
        date = "2026-12-18"
        (self.data / "window_override.json").write_text(json.dumps({
            "start": 1.0, "end": 2.0, "days": 1.0
        }))

        values = self.run_cli("prepare", "--date", date, "--mode", "auto")
        self.assertEqual(values["action"], "build")
        self.assertEqual(values["tag"], "daily-2026-12-18")

        books = self.data / "books"
        books.mkdir()
        epub = books / "daily.epub"
        epub.write_bytes(b"EPUB" + b"0" * 200000)
        items = self.data / "last_build_items.jsonl"
        items.write_text(json.dumps({"url": "https://x/1"}) + "\n")

        self.run_cli("mark-built", "--date", date, "--files", str(epub))
        issue = json.loads((self.data / "issues" / f"{date}.json").read_text())
        self.assertTrue(issue["artifact"]["ready"])
        self.assertEqual(issue["artifact"]["epub_files"], ["daily.epub"])
        self.assertTrue((self.data / "issues" / f"{date}-items.jsonl").exists())

        values = self.run_cli("prepare", "--date", date, "--mode", "auto")
        self.assertEqual(values["action"], "resend")
        self.assertEqual(values["resend"], "true")

        self.run_cli("mark-send", "--date", date, "--status", "sent")
        values = self.run_cli("prepare", "--date", date, "--mode", "auto")
        self.assertEqual(values["action"], "repair")

        self.run_cli("mark-ledger", "--date", date, "--ok")
        values = self.run_cli("prepare", "--date", date, "--mode", "auto")
        self.assertEqual(values["action"], "skip")

        values = self.run_cli("prepare", "--date", date, "--mode", "resend")
        self.assertEqual(values["action"], "resend")

    def test_retry_keeps_locked_window_against_time_drift(self):
        date = "2026-12-19"
        override = self.data / "window_override.json"
        override.write_text(json.dumps({
            "start": 100.0, "end": 200.0, "days": 1.0
        }), encoding="utf-8")
        self.run_cli("prepare", "--date", date, "--mode", "auto")

        # A later sentinel recomputes the window from a newer wall clock.
        override.write_text(json.dumps({
            "start": 130.0, "end": 260.0, "days": 1.2
        }), encoding="utf-8")
        self.run_cli("prepare", "--date", date, "--mode", "auto")

        issue = json.loads((self.data / "issues" / f"{date}.json").read_text())
        self.assertEqual(issue["window"]["start"], 100.0)
        self.assertEqual(issue["window"]["end"], 200.0)
        locked = json.loads(override.read_text())
        self.assertEqual(locked["start"], 100.0)
        self.assertEqual(locked["end"], 200.0)

    def test_test_mode_does_not_require_existing_artifact(self):
        values = self.run_cli("prepare", "--date", "2026-12-18", "--mode", "test", "--test")
        self.assertEqual(values["action"], "build")

    def test_rebuild_overrides_locked_artifact_and_sent_status(self):
        """2027-01-02：成品被 Amazon 退件（E999）时必须能重建，不能锁死在 resend。"""
        date = "2027-01-02"
        (self.data / "window_override.json").write_text(json.dumps({
            "start": 10.0, "end": 20.0, "days": 1.0
        }), encoding="utf-8")
        self.run_cli("prepare", "--date", date, "--mode", "auto")

        books = self.data / "books"
        books.mkdir()
        epub = books / "daily.epub"
        epub.write_bytes(b"EPUB" + b"0" * 200000)
        self.run_cli("mark-built", "--date", date, "--files", str(epub))
        self.run_cli("mark-send", "--date", date, "--status", "sent")
        self.run_cli("mark-ledger", "--date", date, "--ok")

        # 常规路径：已送达且记账完成 → 跳过，不允许重出
        self.assertEqual(self.run_cli("prepare", "--date", date, "--mode", "auto")["action"], "skip")
        # 原样重发：复用既有成品（这正是坏成品锁死的那条路）
        self.assertEqual(self.run_cli("prepare", "--date", date, "--mode", "resend")["action"], "resend")
        # 重建：忽略 artifact 与 sent，重新出书，窗口仍沿用期号锁
        values = self.run_cli("prepare", "--date", date, "--mode", "rebuild")
        self.assertEqual(values["action"], "build")
        self.assertEqual(values["reuse"], "false")
        issue = json.loads((self.data / "issues" / f"{date}.json").read_text())
        self.assertEqual(issue["window"]["start"], 10.0)
        self.assertEqual(issue["window"]["end"], 20.0)

    def test_rebuild_request_file_flips_resend_into_rebuild(self):
        """私有仓 rebuild-request.json 指名某期 → 走 confirm=RESEND 也会被改判成重建。"""
        date = "2027-01-02"
        (self.data / "window_override.json").write_text(json.dumps({
            "start": 5.0, "end": 15.0, "days": 1.0
        }), encoding="utf-8")
        self.run_cli("prepare", "--date", date, "--mode", "auto")

        books = self.data / "books"
        books.mkdir()
        epub = books / "daily.epub"
        epub.write_bytes(b"EPUB" + b"0" * 200000)
        self.run_cli("mark-built", "--date", date, "--files", str(epub))
        self.run_cli("mark-send", "--date", date, "--status", "sent")
        self.run_cli("mark-ledger", "--date", date, "--ok")

        # 没有请求文件：重发通道仍是 resend（坏成品锁死的那条路）
        self.assertEqual(self.run_cli("prepare", "--date", date, "--mode", "resend")["action"], "resend")

        (self.data / "rebuild-request.json").write_text(json.dumps({
            "date": date, "reason": "E999 退件，成品不可复用"
        }), encoding="utf-8")
        values = self.run_cli("prepare", "--date", date, "--mode", "resend")
        self.assertEqual(values["action"], "build")
        self.assertEqual(values["reuse"], "false")

        # 只认请求文件里那一期，别的期号不受影响
        other = self.run_cli("prepare", "--date", "2027-01-03", "--mode", "auto")
        self.assertEqual(other["action"], "build")  # 新期本来就是 build
        issue = json.loads((self.data / "issues" / f"{date}.json").read_text())
        self.assertEqual(issue["window"]["start"], 5.0)
        self.assertEqual(issue["decision"]["reason"], "rebuild")


if __name__ == "__main__":
    unittest.main()
