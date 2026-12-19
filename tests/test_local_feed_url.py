#!/usr/bin/env python3
# -*- coding: utf-8 -*-
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import auto_fulltext as af


class LocalFeedPathTest(unittest.TestCase):
    def test_maps_loopback_and_docker_host_names(self):
        with tempfile.TemporaryDirectory() as d:
            feed = Path(d) / "ithome.xml"
            feed.write_text(
                '<?xml version="1.0"?><rss><channel>'
                "<item><description>body</description></item>"
                "</channel></rss>",
                encoding="utf-8",
            )
            for host in ("127.0.0.1", "host.docker.internal"):
                with self.subTest(host=host):
                    path = af.local_feed_path(
                        f"http://{host}:8123/ithome.xml", d)
                    self.assertEqual(Path(path), feed)
                    with mock.patch.object(af, "FEEDS", d):
                        self.assertIsNotNone(af.load(
                            f"http://{host}:8123/ithome.xml"))

    def test_missing_local_file_returns_none(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertIsNone(
                af.local_feed_path(
                    "http://host.docker.internal:8123/missing.xml", d))

    def test_path_traversal_cannot_leave_feed_directory(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertIsNone(af.local_feed_path(
                "http://127.0.0.1:8123/../outside.xml", d))


if __name__ == "__main__":
    unittest.main()
