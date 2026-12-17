#!/usr/bin/env python3
# -*- coding: utf-8 -*-
import ast
import gzip
import json
import os
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"


class PatchContractTest(unittest.TestCase):
    def extract_populate_snippet(self):
        source = (SCRIPTS / "patch_window.py").read_text(encoding="utf-8")
        tree = ast.parse(source)
        for node in ast.walk(tree):
            if (isinstance(node, ast.Assign) and
                    any(isinstance(t, ast.Name) and t.id == "NEW_POPULATE"
                        for t in node.targets) and
                    isinstance(node.value, ast.Constant)):
                return node.value.value
        self.fail("NEW_POPULATE snippet not found")

    def test_populate_patch_filters_and_records_items(self):
        snippet = self.extract_populate_snippet()
        self.assertIn(".article_keys(", snippet)
        self.assertIn("last_build_items.jsonl", snippet)
        self.assertIn("last_build_meta.json", snippet)

        with tempfile.TemporaryDirectory() as d:
            ledger = Path(d) / "sent.json.gz"
            with gzip.open(ledger, "wt", encoding="utf-8") as f:
                json.dump({"http://old/1": 1}, f)

            old_env = {k: os.environ.get(k) for k in
                       ("KE_LEDGER_FILE", "KE_LEDGER_DIR", "KE_DEDUP_DIR")}
            os.environ.update({
                "KE_LEDGER_FILE": str(ledger),
                "KE_LEDGER_DIR": d,
                "KE_DEDUP_DIR": str(SCRIPTS),
            })
            try:
                class Article:
                    def __init__(self, url, title="Title", date=None):
                        self.url = url
                        self.title = title
                        self.date = date

                class Feed:
                    id = "feed-x"

                    def __init__(self):
                        self.articles = [Article("http://old/1"),
                                         Article("http://new/2", "New Two"),
                                         Article("http://new/3", "New Three")]

                    def parse_article(self, item):
                        pass

                ns = {}
                exec("def populate(self, entries, max_articles_per_feed):\n" + snippet, ns)
                feed = Feed()
                ns["populate"](feed, [], 10)

                self.assertEqual([a.url for a in feed.articles],
                                 ["http://new/2", "http://new/3"])
                self.assertEqual(
                    Path(d, "last_build_urls.txt").read_text().splitlines(),
                    ["http://new/2", "http://new/3"])
                records = [json.loads(x) for x in
                           Path(d, "last_build_items.jsonl").read_text().splitlines()]
                self.assertEqual([r["url"] for r in records],
                                 ["http://new/2", "http://new/3"])
                self.assertTrue(all(r["keys"] for r in records))
                meta = json.loads(Path(d, "last_build_meta.json").read_text())
                self.assertEqual(meta["feeds"], 1)
                self.assertEqual(meta["articles"], 2)
            finally:
                for key, value in old_env.items():
                    if value is None:
                        os.environ.pop(key, None)
                    else:
                        os.environ[key] = value


if __name__ == "__main__":
    unittest.main(verbosity=2)
