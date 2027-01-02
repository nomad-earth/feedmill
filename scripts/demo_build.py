#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Run the post-processing chain over an EPUB and write the sanitised result.

This is the entry point used by CI and by the Docker image. It runs the same
`fix_epub_bytes()` that the daily pipeline runs right before delivery.

    python3 scripts/demo_build.py --input tests/fixtures/sample.epub --output out/demo.epub
"""
import argparse
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import capture_sent as cs  # noqa: E402


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--input", required=True, help="source EPUB file")
    ap.add_argument("--output", required=True, help="where to write the rebuilt EPUB")
    ap.add_argument("--report", default=None, help="optional path for the JSON report")
    args = ap.parse_args()

    with open(args.input, "rb") as f:
        raw = f.read()

    out, report = cs.fix_epub_bytes(raw)

    os.makedirs(os.path.dirname(os.path.abspath(args.output)), exist_ok=True)
    with open(args.output, "wb") as f:
        f.write(out)

    summary = {
        "input": args.input,
        "output": args.output,
        "status": report.get("status"),
        "bytes_before": report.get("bytes_before"),
        "bytes_after": report.get("bytes_after"),
        "viewport_removed": report.get("viewport_removed", 0),
        "ext_links_removed": report.get("ext_links_removed", 0),
        "unsafe_tags_removed": report.get("unsafe_tags_removed", 0),
        "css_fixed": report.get("css_fixed", 0),
        "css_files": report.get("css_files", []),
        "css_bytes_before": report.get("css_bytes_before", 0),
        "css_bytes_after": report.get("css_bytes_after", 0),
        "css_rules_before": report.get("css_rules_before", 0),
        "css_dead_rules_before": report.get("css_dead_rules_before", 0),
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    if args.report:
        with open(args.report, "w", encoding="utf-8") as f:
            json.dump(report, f, ensure_ascii=False, indent=1, default=str)
    return 0 if report.get("status") == "fixed" else 1


if __name__ == "__main__":
    sys.exit(main())
