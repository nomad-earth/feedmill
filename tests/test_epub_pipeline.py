#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""End-to-end checks for the EPUB post-processing chain.

These tests run the same functions the production pipeline runs, on a fixture
that contains no private data. No network, no secrets, no KindleEar container.
"""
import io
import os
import sys
import unittest
import xml.etree.ElementTree as ET
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "scripts"))

FIXTURE = os.path.join(HERE, "fixtures", "sample.epub")

import capture_sent as cs  # noqa: E402


def _read_zip(data):
    return zipfile.ZipFile(io.BytesIO(data))


class FixtureSanityTest(unittest.TestCase):
    def test_fixture_is_wellformed_epub2(self):
        with open(FIXTURE, "rb") as f:
            raw = f.read()
        self.assertTrue(raw.startswith(b"PK"))
        z = _read_zip(raw)
        infos = z.infolist()
        self.assertEqual(infos[0].filename, "mimetype")
        self.assertEqual(infos[0].compress_type, zipfile.ZIP_STORED)
        self.assertEqual(z.read("mimetype").decode("ascii"), "application/epub+zip")
        container = z.read("META-INF/container.xml").decode("utf-8")
        self.assertIn("OEBPS/content.opf", container)


class PostProcessingTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with open(FIXTURE, "rb") as f:
            cls.raw = f.read()
        cls.out, cls.report = cs.fix_epub_bytes(cls.raw)

    def test_returns_new_bytes(self):
        self.assertNotEqual(self.out, self.raw, "sanitiser should rewrite the package")
        self.assertEqual(self.report.get("status"), "fixed")

    def test_output_is_still_a_valid_epub(self):
        z = _read_zip(self.out)
        infos = z.infolist()
        self.assertEqual(infos[0].filename, "mimetype")
        self.assertEqual(infos[0].compress_type, zipfile.ZIP_STORED)
        self.assertIsNone(z.testzip())

    def test_opf_parses_and_keeps_spine(self):
        z = _read_zip(self.out)
        opf = z.read("OEBPS/content.opf").decode("utf-8")
        root = ET.fromstring(opf)
        ns = "{http://www.idpf.org/2007/opf}"
        spine = root.find(ns + "spine")
        self.assertIsNotNone(spine)
        self.assertGreater(len(list(spine)), 0, "spine must not be emptied")

    def test_viewport_meta_removed(self):
        self.assertGreaterEqual(self.report.get("viewport_removed", 0), 1)
        z = _read_zip(self.out)
        head = z.read("OEBPS/chapter1.xhtml").decode("utf-8").split("</head>")[0]
        self.assertNotIn('name="viewport"', head)

    def test_external_link_removed(self):
        self.assertGreaterEqual(self.report.get("ext_links_removed", 0), 1)
        z = _read_zip(self.out)
        for name in z.namelist():
            if name.endswith(".xhtml"):
                body = z.read(name).decode("utf-8")
                self.assertNotIn('href="http://example.com/external"', body)

    def test_report_carries_byte_counts(self):
        self.assertEqual(self.report.get("bytes_before"), len(self.raw))
        self.assertEqual(self.report.get("bytes_after"), len(self.out))

    def test_non_zip_input_is_passed_through(self):
        out, report = cs.fix_epub_bytes(b"not a zip at all")
        self.assertEqual(out, b"not a zip at all")
        self.assertEqual(report.get("status"), "not_zip")


if __name__ == "__main__":
    unittest.main(verbosity=2)
