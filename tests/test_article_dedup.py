#!/usr/bin/env python3
# -*- coding: utf-8 -*-
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from article_dedup import (
    article_keys,
    merge_source_watermarks,
    normalize_title,
    normalize_url,
    source_report_identity,
    source_watermark_allows,
    title_fingerprint,
)


class ArticleDedupTest(unittest.TestCase):
    def test_tracking_params_fragment_and_host_normalized(self):
        a = normalize_url("https://www.Example.com/a/?utm_source=x&id=42#section")
        b = normalize_url("http://example.com/a?id=42&utm_medium=y")
        self.assertEqual(a, b)

    def test_redirect_wrapper_unwrapped(self):
        u = normalize_url("https://news.example/r?url=https%3A%2F%2Fsite.test%2Fp%3Fx%3D1%26utm_campaign%3Dz")
        self.assertEqual(u, "https://site.test/p?x=1")

    def test_title_fingerprint_stable_across_url_variants(self):
        fp1 = title_fingerprint("source-a", "Hello, World!", "2026-12-17T08:00:00+08:00")
        fp2 = title_fingerprint("source-a", "hello world", "2026-12-17T00:30:00Z")
        self.assertEqual(fp1, fp2)
        self.assertTrue(fp1.startswith("fp1:"))

    def test_different_day_or_source_not_same_fingerprint(self):
        fp1 = title_fingerprint("a", "Daily Report Title", "2026-12-17")
        fp2 = title_fingerprint("a", "Daily Report Title", "2026-12-18")
        fp3 = title_fingerprint("b", "Daily Report Title", "2026-12-17")
        self.assertNotEqual(fp1, fp2)
        self.assertNotEqual(fp1, fp3)

    def test_short_generic_title_has_no_fuzzy_key(self):
        self.assertEqual(normalize_title("OK!!"), "ok")
        self.assertEqual(title_fingerprint("a", "OK", "2026-12-17"), "")

    def test_article_keys_include_raw_normalized_and_fp(self):
        keys = article_keys(
            "https://a.test/p?utm_source=x", "A sufficiently long title",
            "feed-1", "2026-12-17")
        self.assertTrue(any(k.startswith("url1:") for k in keys))
        self.assertTrue(any(k.startswith("fp1:") for k in keys))
        self.assertIn("https://a.test/p?utm_source=x", keys)

    def test_repowatch_date_identity_and_watermark(self):
        url = "https://repowatch.top/reports/daily/2026-12-18"
        self.assertEqual(source_report_identity(url), ("repowatch.top", "2026-12-18"))
        watermarks = {"repowatch.top": {"last_sent_date": "2026-12-18"}}
        self.assertFalse(source_watermark_allows(url, watermarks=watermarks))
        self.assertTrue(source_watermark_allows(
            "https://repowatch.top/reports/daily/2026-12-19", watermarks=watermarks))
        # Unknown sources and malformed state fail open.
        self.assertTrue(source_watermark_allows("https://example.com/a", watermarks=watermarks))
        self.assertTrue(source_watermark_allows(url, watermarks={}))

    def test_watermark_merge_uses_max_included_report_date(self):
        merged = merge_source_watermarks(
            {"repowatch.top": {"last_sent_date": "2026-12-18", "updated_epoch": 1}},
            [
                {"url": "https://repowatch.top/reports/daily/2026-12-19"},
                {"url": "https://repowatch.top/reports/daily/2026-12-18"},
            ],
            now=123,
        )
        self.assertEqual(merged["repowatch.top"], {
            "last_sent_date": "2026-12-19",
            "updated_epoch": 123,
        })


if __name__ == "__main__":
    unittest.main()
