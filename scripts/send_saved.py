#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Send already-built ebook files without rebuilding them.

This is the retry path for an immutable daily issue.  SMTP credentials are
decrypted from the existing KindleEar database using its local secret key; no
new secret is introduced.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import smtplib
import sqlite3
import sys
import time
from email.message import EmailMessage
from email.utils import formataddr, formatdate, make_msgid
from pathlib import Path

EBOOK_SUFFIXES = {".epub", ".mobi", ".azw3"}


def ke_auth_code(txt: str, key: str, act: str = "decode") -> str:
    if not txt:
        return ""
    key = hashlib.md5((key or "").encode("utf-8")).hexdigest()
    key_a = hashlib.md5(key[:16].encode("utf-8")).hexdigest()
    key_b = hashlib.md5(key[16:].encode("utf-8")).hexdigest()
    crypt_key = key_a + hashlib.md5(key_a.encode("utf-8")).hexdigest()
    key_length = len(crypt_key)
    if act == "decode":
        try:
            txt = base64.urlsafe_b64decode(txt).decode("utf-8")
        except Exception:
            return ""
    else:
        txt = hashlib.md5((txt + key_b).encode("utf-8")).hexdigest()[:16] + txt

    box = list(range(256))
    rndkey = {i: ord(crypt_key[i % key_length]) for i in range(256)}
    j = 0
    for i in range(256):
        j = (j + box[i] + rndkey[i]) % 256
        box[i], box[j] = box[j], box[i]
    a = j = 0
    result = ""
    for i in range(len(txt)):
        a = (a + 1) % 256
        j = (j + box[a]) % 256
        box[a], box[j] = box[j], box[a]
        result += chr(ord(txt[i]) ^ box[(box[a] + box[j]) % 256])

    if act == "decode":
        prefix = result[:16]
        expected = hashlib.md5((result[16:] + key_b).encode("utf-8")).hexdigest()[:16]
        return result[16:] if prefix == expected else ""
    return base64.urlsafe_b64encode(result.encode("utf-8")).decode("utf-8")


def load_smtp_config(db_path: Path) -> dict:
    con = sqlite3.connect(str(db_path))
    try:
        row = con.execute(
            "select send_mail_service, base_config from keuser limit 1"
        ).fetchone()
    finally:
        con.close()
    if not row:
        raise RuntimeError("keuser row not found")
    service = json.loads(row[0] or "{}")
    base = json.loads(row[1] or "{}")
    password = ke_auth_code(service.get("password", ""), base.get("secret_key", ""))
    if not password:
        raise RuntimeError("SMTP password decode failed")
    sender = base.get("sender") or base.get("email") or service.get("username")
    to_addr = base.get("kindle_email")
    if not sender or not to_addr:
        raise RuntimeError("sender or kindle_email missing")
    return {
        "host": service["host"],
        "port": int(service.get("port") or 465),
        "username": service.get("username") or sender,
        "password": password,
        "sender": sender,
        "to": to_addr,
    }


def find_files(paths: list[str], exclude: set[str] | None = None) -> list[Path]:
    exclude = exclude or set()
    files: list[Path] = []
    for raw in paths:
        p = Path(raw)
        if p.is_dir():
            for child in sorted(p.iterdir()):
                if child.is_file() and child.suffix.lower() in EBOOK_SUFFIXES:
                    files.append(child)
        elif p.is_file():
            files.append(p)
    result = []
    seen = set()
    for p in files:
        if p.name in exclude or p.resolve() in seen:
            continue
        seen.add(p.resolve())
        result.append(p)
    return sorted(result, key=lambda x: x.name)


def build_message(cfg: dict, path: Path, index: int, total: int,
                  issue_date: str = "") -> EmailMessage:
    msg = EmailMessage()
    msg["From"] = formataddr(("KindleEar", cfg["sender"]))
    msg["To"] = cfg["to"]
    suffix = ("（%d/%d）" % (index, total)) if total > 1 else ""
    date_prefix = ("%s " % issue_date) if issue_date else ""
    msg["Subject"] = "%sDaily digest resend%s" % (date_prefix, suffix)
    msg["Date"] = formatdate(localtime=False)
    msg["Message-ID"] = make_msgid(domain="feedmill.invalid")
    msg.set_content("Archived daily issue attachment: %s" % path.name)
    ctype = "epub+zip" if path.suffix.lower() == ".epub" else "octet-stream"
    with open(path, "rb") as f:
        msg.add_attachment(f.read(), maintype="application", subtype=ctype,
                           filename=path.name)
    return msg


def main(argv=None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dir", help="Directory containing archived ebooks")
    parser.add_argument("--files", nargs="*", default=[], help="Explicit ebook files")
    parser.add_argument("--db", default=os.environ.get("KE_KINDLEEAR_DB", "data/kindleear.db"))
    parser.add_argument("--issue-date", default="")
    parser.add_argument("--exclude", nargs="*", default=[], help="Filenames already sent")
    parser.add_argument("--sleep", type=float, default=3.0)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)

    paths = list(args.files)
    if args.dir:
        paths.append(args.dir)
    files = find_files(paths, set(args.exclude))
    if not files:
        print("send_saved: no unsent ebook files")
        return 0

    print("send_saved: %d file(s): %s" %
          (len(files), ", ".join("%s(%dB)" % (p.name, p.stat().st_size) for p in files)))
    if args.dry_run:
        print("send_saved dry-run OK")
        return 0

    cfg = load_smtp_config(Path(args.db))
    print("send_saved: %s:%s -> %s" % (cfg["host"], cfg["port"], cfg["to"]))
    client = smtplib.SMTP_SSL(host=cfg["host"], port=cfg["port"], timeout=120)
    sent = []
    try:
        client.login(cfg["username"], cfg["password"])
        for i, path in enumerate(files, 1):
            msg = build_message(cfg, path, i, len(files), args.issue_date)
            client.send_message(msg)
            sent.append(path.name)
            print("send_saved: sent %d/%d %s" % (i, len(files), path.name))
            if i < len(files):
                time.sleep(args.sleep)
    finally:
        try:
            client.quit()
        except Exception:
            pass

    result_path = Path(os.environ.get("KE_DATA_DIR", "data")) / "resend-saved-result.json"
    result_path.parent.mkdir(parents=True, exist_ok=True)
    result_path.write_text(json.dumps({
        "at": time.time(), "issue_date": args.issue_date, "sent": sent,
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
