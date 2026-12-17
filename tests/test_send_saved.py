#!/usr/bin/env python3
# -*- coding: utf-8 -*-
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from send_saved import build_message, find_files


class SendSavedTest(unittest.TestCase):
    def test_find_files_filters_suffix_and_excludes_sent(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / "a.epub").write_bytes(b"a")
            (root / "b.mobi").write_bytes(b"b")
            (root / "c.txt").write_text("ignore")
            files = find_files([str(root)], {"b.mobi"})
            self.assertEqual([p.name for p in files], ["a.epub"])

    def test_message_uses_exact_attachment_bytes(self):
        with tempfile.TemporaryDirectory() as d:
            epub = Path(d) / "daily.epub"
            payload = b"EPUB-test-bytes"
            epub.write_bytes(payload)
            cfg = {"sender": "from@example.com", "to": "kindle@example.com"}
            msg = build_message(cfg, epub, 1, 2, "2026-12-18")
            self.assertEqual(msg["To"], "kindle@example.com")
            self.assertIn("2026-12-18", msg["Subject"])
            attachment = next(part for part in msg.walk() if part.get_filename())
            self.assertEqual(attachment.get_payload(decode=True), payload)


if __name__ == "__main__":
    unittest.main()
