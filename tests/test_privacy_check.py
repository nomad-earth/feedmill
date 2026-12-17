#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Tests for the public-repo privacy scanner allowlist matching."""
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "tools"))

import privacy_check  # noqa: E402


class EmailAllowlistTest(unittest.TestCase):
    def test_exact_allowed_domains(self):
        for addr in (
            "288526317+nomad-earth@users.noreply.github.com",
            "noreply@github.com",
            "doc@example.com",
            "doc@example.org",
            "doc@example.net",
        ):
            with self.subTest(addr=addr):
                self.assertTrue(privacy_check.email_allowed(addr))

    def test_reserved_documentation_subdomains_are_allowed(self):
        self.assertTrue(privacy_check.email_allowed("doc@docs.example.com"))

    def test_lookalike_domains_are_rejected(self):
        for addr in (
            "doc@notexample.com",
            "doc@evil-example.com",
            "doc@example.com.evil.test",
            "doc@not-allowed.invalid",
        ):
            with self.subTest(addr=addr):
                self.assertFalse(privacy_check.email_allowed(addr))

    def test_github_noreply_must_be_exact_domain(self):
        self.assertFalse(
            privacy_check.email_allowed("bot@evilusers.noreply.github.com")
        )


if __name__ == "__main__":
    unittest.main(verbosity=2)
