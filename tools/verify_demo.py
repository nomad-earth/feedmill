#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Assert the rebuilt sample EPUB is a structure Kindle will accept."""
import argparse
import json
import sys
import zipfile


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--epub", required=True)
    ap.add_argument("--report", required=True)
    args = ap.parse_args()

    z = zipfile.ZipFile(args.epub)
    infos = z.infolist()
    problems = []
    if infos[0].filename != "mimetype":
        problems.append("mimetype is not the first entry: %s" % infos[0].filename)
    if infos[0].compress_type != zipfile.ZIP_STORED:
        problems.append("mimetype is compressed")
    if z.testzip() is not None:
        problems.append("zip CRC failure")
    if z.read("mimetype").decode("ascii") != "application/epub+zip":
        problems.append("bad mimetype payload")

    with open(args.report, encoding="utf-8") as f:
        rep = json.load(f)
    if rep.get("status") != "fixed":
        problems.append("sanitiser status=%r" % rep.get("status"))

    print("entries=%d status=%s viewport_removed=%s ext_links_removed=%s" % (
        len(infos), rep.get("status"), rep.get("viewport_removed"),
        rep.get("ext_links_removed")))
    if problems:
        for p in problems:
            print("FAIL:", p)
        return 1
    print("OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
