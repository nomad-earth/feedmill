#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Logical daily issue lock.

One Beijing calendar date maps to one immutable release tag and one article
manifest.  A failed send/retry reuses the built EPUB instead of rebuilding a
different selection.  State lives in the private data repository under
``data/issues/``; the public code contains no feed names or addresses.
"""
from __future__ import annotations

import argparse
import datetime as dt
import gzip
import hashlib
import json
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

DATA = Path(os.environ.get("KE_DATA_DIR", "data"))
ISSUES_DIR = DATA / "issues"
TAG_PREFIX = os.environ.get("KE_ISSUE_TAG_PREFIX", "daily")


def beijing_now() -> dt.datetime:
    return dt.datetime.now(dt.timezone(dt.timedelta(hours=8)))


def today() -> str:
    return beijing_now().strftime("%Y-%m-%d")


def issue_path(date_text: str) -> Path:
    return ISSUES_DIR / ("%s.json" % date_text)


def tag_for(date_text: str) -> str:
    return "%s-%s" % (TAG_PREFIX, date_text)


def load_issue(date_text: str) -> dict:
    p = issue_path(date_text)
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return data
    except Exception:
        pass
    return {
        "issue_date": date_text,
        "release_tag": tag_for(date_text),
        "created_at": time.time(),
        "created_iso": beijing_now().strftime("%Y-%m-%d %H:%M:%S"),
        "window": {},
        "artifact": {"ready": False, "epub_files": [], "sha256": {}},
        "send": {"status": "new", "sent_files": [], "attempts": []},
        "ledger": {"status": "pending"},
    }


def save_issue(issue: dict) -> None:
    ISSUES_DIR.mkdir(parents=True, exist_ok=True)
    issue["updated_at"] = time.time()
    issue["updated_iso"] = beijing_now().strftime("%Y-%m-%d %H:%M:%S")
    p = issue_path(issue["issue_date"])
    tmp = p.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(issue, ensure_ascii=False, indent=2, sort_keys=True),
                   encoding="utf-8")
    os.replace(tmp, p)


def write_outputs(values: dict) -> None:
    out = os.environ.get("GITHUB_OUTPUT")
    if not out:
        return
    with open(out, "a", encoding="utf-8") as f:
        for key, value in values.items():
            f.write("%s=%s\n" % (key, str(value).replace("\n", " ")))


def release_assets(date_text: str) -> list[dict]:
    """Best-effort check of the canonical release; never blocks local builds."""
    token = os.environ.get("SYNC_TOKEN", "")
    repo = os.environ.get("SYNC_REPO", "")
    if not token or not repo:
        return []
    url = "https://api.github.com/repos/%s/releases/tags/%s" % (repo, tag_for(date_text))
    req = urllib.request.Request(url, headers={
        "Authorization": "Bearer " + token,
        "Accept": "application/vnd.github+json",
        "User-Agent": "feedmill-issue-lock",
    })
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            body = json.load(r)
        assets = body.get("assets") or []
        return [{"name": a.get("name", ""), "size": a.get("size", 0),
                 "url": a.get("browser_download_url", "")}
                for a in assets if a.get("name")]
    except urllib.error.HTTPError as e:
        if e.code != 404:
            print("issue release check warning: HTTP %s" % e.code)
        return []
    except Exception as e:
        print("issue release check warning: %r" % e)
        return []


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def copy_manifest(date_text: str) -> tuple[str, str, int]:
    """Copy current build manifests into the immutable issue directory."""
    ISSUES_DIR.mkdir(parents=True, exist_ok=True)
    src_items = DATA / "last_build_items.jsonl"
    src_urls = DATA / "last_build_urls.txt"
    dst_items = ISSUES_DIR / ("%s-items.jsonl" % date_text)
    dst_urls = ISSUES_DIR / ("%s-urls.txt" % date_text)
    count = 0
    if src_items.exists():
        data = src_items.read_bytes()
        dst_items.write_bytes(data)
        count = sum(1 for line in data.decode("utf-8", "replace").splitlines() if line.strip())
    if src_urls.exists():
        dst_urls.write_bytes(src_urls.read_bytes())
    return str(dst_items), str(dst_urls), count


REBUILD_REQUEST = DATA / "rebuild-request.json"


def rebuild_requested(date_text: str):
    """私有仓里放一份 rebuild-request.json 指定某期「明确重建」，返回原因或 None。

    2027-01-02：成品本身被 Amazon 退件（E999）时，「原样重发」重发的是同一份坏字节，
    重发多少次都注定失败。workflow_dispatch 的 confirm=RESEND-<date> 是现成入口，
    但它只会走进 resend；这里用私有仓的一个请求文件把该期改判成重建，
    好处是不用改 deliver.yml（改 workflow 文件需要令牌带 workflow scope），
    到期即失效（只认与本文件 date 相同的那一期），不会误伤别的期号。
    """
    try:
        data = json.loads(REBUILD_REQUEST.read_text(encoding="utf-8"))
    except Exception:
        return None
    if not isinstance(data, dict):
        return None
    if str(data.get("date", "")).strip() != date_text:
        return None
    return str(data.get("reason", "") or "rebuild-request")


def cmd_prepare(args) -> int:
    date_text = args.date or today()
    issue_file_existed = issue_path(date_text).exists()
    issue = load_issue(date_text)
    mode = args.mode
    _rq = rebuild_requested(date_text)
    if _rq and mode != "test":
        print("rebuild-request: %s → 本期改判为重出成品（原 mode=%s）" % (_rq, mode))
        mode = "rebuild"
    issue["mode"] = mode

    override = DATA / "window_override.json"
    candidate_window = None
    if override.exists():
        try:
            candidate_window = json.loads(override.read_text(encoding="utf-8"))
        except Exception:
            candidate_window = None

    # 同一逻辑日期的失败重试必须复用首次窗口。window_gate 会按当前时间重算，
    # 若让它覆盖期号锁，晚些重试时窗口边界会向前漂移并漏掉前段候选。
    locked_window = issue.get("window") if issue_file_existed else None
    refresh_window = os.environ.get("KE_ISSUE_REFRESH_WINDOW", "") == "1"
    if locked_window and not refresh_window:
        issue["window"] = locked_window
        override.write_text(
            json.dumps(locked_window, ensure_ascii=False, sort_keys=True),
            encoding="utf-8")
    elif candidate_window:
        issue["window"] = candidate_window
    elif issue.get("window"):
        override.write_text(json.dumps(issue["window"], ensure_ascii=False, sort_keys=True),
                           encoding="utf-8")

    assets = release_assets(date_text)
    remote_epubs = [a for a in assets if a["name"].lower().endswith((".epub", ".mobi", ".azw3"))]
    if remote_epubs and not issue.get("artifact", {}).get("ready"):
        issue["artifact"]["ready"] = True
        issue["artifact"]["epub_files"] = [a["name"] for a in remote_epubs]
        issue["artifact"]["remote_assets"] = remote_epubs

    has_artifact = bool(issue.get("artifact", {}).get("ready") or remote_epubs)
    send_status = issue.get("send", {}).get("status", "new")
    ledger_done = issue.get("ledger", {}).get("status") == "done"
    explicit_resend = mode == "resend"
    explicit_rebuild = mode == "rebuild"

    action = "build"
    resend = "false"
    repair_ledger = "false"

    if args.test:
        action = "build"
    elif explicit_rebuild:
        # 2027-01-02：成品本身有问题时必须能重建。
        # 那天 Amazon 侧把整本判成 E999（样式表过大），而「原样重发」重发的是同一份坏字节，
        # 重发多少次都注定失败；旧逻辑里 has_artifact=True 一律走 resend，等于把坏成品锁死。
        # 因此新增 rebuild 模式：明确忽略既有 artifact 与 sent 状态，重新出书
        # （窗口沿用期号锁，不重新选题），产出覆盖同一 Release tag（上传用 --clobber）。
        action = "build"
    elif has_artifact:
        if explicit_resend:
            action = "resend"
            resend = "true"
        elif send_status == "sent" and ledger_done:
            # Gate should normally skip first; this is a second idempotency guard.
            action = "skip"
        elif send_status == "sent":
            action = "repair"
            repair_ledger = "true"
        else:
            action = "resend"
            resend = "true"

    issue["decision"] = {"action": action, "at": time.time(), "reason": mode}
    save_issue(issue)

    values = {
        "issue_date": date_text,
        "tag": issue["release_tag"],
        "action": action,
        "reuse": "true" if action in ("resend", "repair") else "false",
        "resend": resend,
        "repair_ledger": repair_ledger,
        "issue_file": str(issue_path(date_text)),
        "ledger_status": issue.get("ledger", {}).get("status", "pending"),
    }
    if issue.get("window", {}).get("days"):
        values["days"] = "%.4f" % float(issue["window"]["days"])
    write_outputs(values)
    print("issue %s: action=%s artifact=%s send=%s ledger=%s" % (
        date_text, action, has_artifact, send_status,
        issue.get("ledger", {}).get("status", "pending")))
    return 0


def cmd_mark_built(args) -> int:
    date_text = args.date or today()
    issue = load_issue(date_text)
    files = [Path(x) for x in (args.files or []) if x]
    if not files and args.since_epoch:
        cutoff = float(args.since_epoch)
        for pattern in ("*.epub", "*.mobi", "*.azw3"):
            for p in (DATA / "books").glob(pattern):
                try:
                    if p.stat().st_mtime >= cutoff:
                        files.append(p)
                except OSError:
                    pass
    files = sorted(set(p for p in files if p.exists() and p.stat().st_size > 100 * 1024))
    if not files:
        print("issue mark-built: no ebook files")
        save_issue(issue)
        return 0

    _, _, item_count = copy_manifest(date_text)
    issue["artifact"].update({
        "ready": True,
        "built_at": time.time(),
        "epub_files": [p.name for p in files],
        "sha256": {p.name: sha256_file(p) for p in files},
        "manifest_items": item_count,
    })
    issue["send"]["status"] = "built"
    save_issue(issue)
    (ISSUES_DIR / ("%s-files.txt" % date_text)).write_text(
        "\n".join(p.name for p in files) + "\n", encoding="utf-8")
    print("issue %s: locked %d ebook(s), %d manifest items" %
          (date_text, len(files), item_count))
    return 0


SENT_RE = __import__("re").compile(r'Sent "([^"]+\.(?:epub|mobi|azw3))"')


def cmd_mark_send(args) -> int:
    date_text = args.date or today()
    issue = load_issue(date_text)
    sent_files = []
    if args.log and Path(args.log).exists():
        text = Path(args.log).read_text(encoding="utf-8", errors="replace")
        sent_files = sorted(set(SENT_RE.findall(text)))
    status = args.status or ("sent" if sent_files else "failed")
    attempt = {
        "at": time.time(),
        "status": status,
        "sent_files": sent_files,
        "source": args.source or "build",
    }
    issue.setdefault("send", {}).setdefault("attempts", []).append(attempt)
    issue["send"]["status"] = status
    if sent_files:
        known = set(issue["send"].get("sent_files", []))
        known.update(sent_files)
        issue["send"]["sent_files"] = sorted(known)
    save_issue(issue)
    print("issue %s send status=%s files=%s" % (date_text, status, sent_files))
    return 0


def cmd_mark_ledger(args) -> int:
    date_text = args.date or today()
    issue = load_issue(date_text)
    issue["ledger"] = {
        "status": "done" if args.ok else "failed",
        "at": time.time(),
        "message": (args.message or "")[:2000],
    }
    save_issue(issue)
    print("issue %s ledger %s" % (date_text, issue["ledger"]["status"]))
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("prepare")
    p.add_argument("--date")
    p.add_argument("--mode", default="auto",
                   choices=["auto", "resend", "manual", "test", "rebuild"])
    p.add_argument("--test", action="store_true")
    p.set_defaults(func=cmd_prepare)

    p = sub.add_parser("mark-built")
    p.add_argument("--date")
    p.add_argument("--since-epoch")
    p.add_argument("--files", nargs="*")
    p.set_defaults(func=cmd_mark_built)

    p = sub.add_parser("mark-send")
    p.add_argument("--date")
    p.add_argument("--log")
    p.add_argument("--status", choices=["sent", "failed"])
    p.add_argument("--source")
    p.set_defaults(func=cmd_mark_send)

    p = sub.add_parser("mark-ledger")
    p.add_argument("--date")
    p.add_argument("--ok", action="store_true")
    p.add_argument("--message")
    p.set_defaults(func=cmd_mark_ledger)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
