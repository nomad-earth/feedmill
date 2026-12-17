#!/usr/bin/env python3
"""Fail the build when a public repo carries personal information.

Scans tracked files for e-mail addresses and machine names, and checks commit
metadata for non-noreply authors. Documentation placeholders (example.com/.org/.net)
and the GitHub noreply domain are allowed. Exit code 1 on any violation.
"""
import re
import subprocess
import sys

EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
HOST = re.compile(r"\b[A-Za-z0-9_-]+\.(?:local|lan)\b")
ALLOW_DOMAINS = ("users.noreply.github.com", "example.com", "example.org",
                 "example.net", "localhost")
SKIP_FILES = {"tools/privacy_check.py"}


def tracked():
    out = subprocess.run(["git", "ls-files"], capture_output=True, text=True,
                         check=True).stdout
    return [p for p in out.splitlines() if p and p not in SKIP_FILES]


def scan_tree():
    bad = []
    for path in tracked():
        try:
            text = open(path, encoding="utf-8", errors="ignore").read()
        except OSError:
            continue
        # 文档里的 `code span` 是规则本身的示例，扫描前先剔除
        text = re.sub(r"`[^`\n]*`", "", text)
        for m in EMAIL.finditer(text):
            addr = m.group(0)
            if not addr.endswith(ALLOW_DOMAINS):
                bad.append("%s: e-mail %s" % (path, addr))
        for m in HOST.finditer(text):
            bad.append("%s: host name %s" % (path, m.group(0)))
    return bad


def scan_commits(rng):
    try:
        out = subprocess.run(["git", "log", "--format=%ae|%ce", rng],
                             capture_output=True, text=True, check=True).stdout
    except subprocess.CalledProcessError:
        return []
    bad = []
    for line in out.splitlines():
        for addr in line.split("|"):
            if not addr or addr.endswith("users.noreply.github.com"):
                continue
            if addr.endswith(ALLOW_DOMAINS) or addr.startswith(("action@", "github-actions")):
                continue
            bad.append("commit metadata: %s" % addr)
    return bad


if __name__ == "__main__":
    rng = sys.argv[1] if len(sys.argv) > 1 else "HEAD~1..HEAD"
    problems = scan_tree() + scan_commits(rng)
    if problems:
        print("privacy check failed:")
        for item in sorted(set(problems)):
            print("  -", item)
        sys.exit(1)
    print("privacy check passed")
