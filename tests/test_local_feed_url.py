#!/usr/bin/env python3
# -*- coding: utf-8 -*-
import socket
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import auto_fulltext as af
import capture_sent as cs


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


class DockerHostDnsFallbackTest(unittest.TestCase):
    def test_only_docker_host_dns_failure_falls_back_to_loopback(self):
        calls = []

        def fake_getaddrinfo(host, port, family=0, type=0, proto=0, flags=0):
            calls.append(host)
            if host == "host.docker.internal":
                raise socket.gaierror(-2, "not found")
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", port))]

        with mock.patch.object(socket, "getaddrinfo", side_effect=fake_getaddrinfo):
            cs.install_local_archive_dns_fallback()
            result = socket.getaddrinfo("host.docker.internal", 8123)

        self.assertEqual(calls, ["host.docker.internal", "127.0.0.1"])
        self.assertEqual(result[0][4][0], "127.0.0.1")

    def test_other_dns_failures_are_not_rewritten(self):
        def fake_getaddrinfo(host, *args, **kwargs):
            raise socket.gaierror(-2, "not found")

        with mock.patch.object(socket, "getaddrinfo", side_effect=fake_getaddrinfo):
            cs.install_local_archive_dns_fallback()
            with self.assertRaises(socket.gaierror):
                socket.getaddrinfo("example.invalid", 8123)


if __name__ == "__main__":
    unittest.main()
