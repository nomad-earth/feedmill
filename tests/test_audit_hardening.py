#!/usr/bin/env python3
# -*- coding: utf-8 -*-
import email.message
import io
import os
import socket
import sys
import tempfile
import unittest
import urllib.error
import zipfile
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import capture_feed as cf
import capture_sent as cs


class FetchHardeningTest(unittest.TestCase):
    def test_only_explicit_permanent_http_status_is_negative_cached(self):
        def err(code):
            error = urllib.error.HTTPError(
                "https://example.com/feed", code, "status", {}, io.BytesIO(b""))
            self.addCleanup(error.close)
            return error

        for code in (400, 401, 404, 410):
            self.assertTrue(cf._is_permanent_http_error(err(code)), code)
        for code in (403, 408, 429, 500, 502, 503):
            self.assertFalse(cf._is_permanent_http_error(err(code)), code)

    def test_force_ipv4_restores_original_getaddrinfo(self):
        original = socket.getaddrinfo
        try:
            cf._force_ipv4(True)
            self.assertIsNot(socket.getaddrinfo, original)
            cf._force_ipv4(False)
            self.assertIs(socket.getaddrinfo, original)
        finally:
            cf._force_ipv4(False)

    def test_cn_jina_uses_dedicated_user_agent(self):
        captured = {}

        class FakeResponse:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self):
                return b"<html><a>ok</a></html>"

        def fake_urlopen(req, timeout=None):
            captured["user_agent"] = req.get_header("User-agent")
            return FakeResponse()

        with mock.patch.object(cf.urllib.request, "urlopen", side_effect=fake_urlopen):
            page = cf._cn_jina("https://example.com")
        self.assertIn("<a>", page)
        self.assertEqual(captured["user_agent"], "kindleear-feed-capture/1.0")

    def test_write_archive_escapes_xml_text_fields(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "feed.xml")
            items = [{
                "title": "Title & <raw>",
                "link": "https://example.com/?a=1&b=2",
                "description": "<p>body</p>",
                "pubDate": "Fri, 19 Dec 2026 00:00:00 +0800",
            }]
            cf.write_archive(path, "A&B: source", items)
            text = Path(path).read_text(encoding="utf-8")

        # XML 解析成功即说明属性/文本节点没有被 & 或尖括号破坏。
        import xml.etree.ElementTree as ET
        root = ET.fromstring(text)
        self.assertEqual(root.tag, "rss")
        self.assertIn("A&amp;B", text)
        self.assertIn("a=1&amp;b=2", text)


class CaptureSentFilenameTest(unittest.TestCase):
    def _epub_message(self, filename, payload=b"not-a-real-epub"):
        msg = email.message.EmailMessage()
        msg["Subject"] = "daily"
        msg.set_content("body")
        msg.add_attachment(
            payload,
            maintype="application",
            subtype="epub+zip",
            filename=filename,
        )
        return msg

    def test_fix_error_report_does_not_reference_undefined_fn(self):
        msg = self._epub_message("../../bad.epub")
        with mock.patch.object(cs, "fix_epub_bytes", side_effect=RuntimeError("boom")):
            reports = cs._fix_message(msg)
        self.assertEqual(reports[0]["status"], "error")
        self.assertEqual(reports[0]["file"], "../../bad.epub")
        self.assertIn("boom", reports[0]["error"])

    def test_original_backup_uses_basename_only(self):
        with tempfile.TemporaryDirectory() as d:
            msg = self._epub_message("../../evil.epub")
            with mock.patch.object(cs, "_SAVE_DIR", d), \
                 mock.patch.object(cs, "_stamp", return_value="stamp"), \
                 mock.patch.object(cs, "fix_epub_bytes",
                                   return_value=(b"fixed-bytes", {"status": "ok"})):
                reports = cs._fix_message(msg)
            backup = Path(d) / "orig-stamp-evil.epub"
            self.assertTrue(backup.exists())
            self.assertEqual(backup.read_bytes(), b"not-a-real-epub")
            self.assertEqual(reports[0]["file"], "../../evil.epub")
            self.assertFalse(Path(d, "..", "evil.epub").exists())


if __name__ == "__main__":
    unittest.main()
