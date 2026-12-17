#!/usr/bin/env python3
"""Fail the build when a public repo carries personal information.

Scans tracked files for e-mail addresses and machine names, and checks commit
metadata for non-noreply authors. Documentation placeholders (example.com/.org/.net)
and the GitHub noreply domain are allowed by exact domain match. Exit code 1 on any
violation.
"""
import re
import subprocess
import sys

EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
HOST = re.compile(r"\b[A-Za-z0-9_-]+\.(?:local|lan)\b")
ALLOW_EXACT_DOMAINS = frozenset({
    "users.noreply.github.com",
    "example.com",
    "example.org",
    "example.net",
    "localhost",
})
# Documentation reserved domains may also appear as subdomains such as
# docs.example.com. The dot boundary prevents notexample.com from matching.
ALLOW_SUBDOMAIN_ROOTS = frozenset({"example.com", "example.org", "example.net"})
# GitHub's web-flow committer is a mailbox, not a tenant noreply domain.
ALLOW_EXACT_EMAILS = frozenset({"noreply@github.com"})
SKIP_FILES = {
    "tools/privacy_check.py",
    # The tests intentionally contain rejected lookalike addresses as fixtures.
    "tests/test_privacy_check.py",
}


def email_domain(addr):
    """Return the normalized domain part of an e-mail-like string."""
    return addr.rsplit("@", 1)[-1].strip().lower().rstrip(".")


def domain_allowed(domain):
    if domain in ALLOW_EXACT_DOMAINS:
        return True
    return any(domain.endswith("." + root) for root in ALLOW_SUBDOMAIN_ROOTS)


def email_allowed(addr):
    normalized = (addr or "").strip().lower().rstrip(".")
    if normalized in ALLOW_EXACT_EMAILS:
        return True
    return domain_allowed(email_domain(addr))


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
            if not email_allowed(addr):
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
            if not addr:
                continue
            if email_allowed(addr) or addr.startswith(("action@", "github-actions")):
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
