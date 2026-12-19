#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Stable article identity helpers for the delivery ledger.

The production ledger historically stored the raw article URL only.  The same
post can arrive with different tracking parameters, fragments, mobile hosts or
wrapper redirect URLs, so we also keep a conservative source/title/date
fingerprint.  Everything here is dependency-free and shared by the KindleEar
in-process patch and the post-send ledger writer.
"""
from __future__ import annotations

import hashlib
import re
import time
from datetime import datetime, timezone
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

TRACK_PREFIXES = ("utm_",)
TRACK_KEYS = {
    "ref", "ref_src", "ref_url", "referrer", "spm", "from", "isappinstalled",
    "fbclid", "gclid", "yclid", "mc_cid", "mc_eid", "_hsenc", "_hsmi",
    "cmpid", "campaign_id", "campaign", "source", "share_source", "share_medium",
    "share_campaignid", "shareid", "wxshare_count", "scene", "clicktime",
}
REDIRECT_KEYS = ("url", "target", "u", "next", "redirect", "redirect_uri", "to")
_TITLE_RE = re.compile(r"[0-9a-z\u4e00-\u9fff]+", re.IGNORECASE)
_DATE_RE = re.compile(r"(20\d{2})[-/](\d{1,2})[-/](\d{1,2})")


def _clean_query(query: str) -> str:
    pairs = []
    for key, value in parse_qsl(query, keep_blank_values=True):
        low = key.lower()
        if low in TRACK_KEYS or any(low.startswith(p) for p in TRACK_PREFIXES):
            continue
        pairs.append((key, value))
    pairs.sort(key=lambda kv: (kv[0], kv[1]))
    return urlencode(pairs, doseq=True)


def _unwrap_redirect(url: str) -> str:
    """Unwrap common feed redirectors when they expose a plain target URL."""
    try:
        parts = urlsplit(url)
        query = dict(parse_qsl(parts.query, keep_blank_values=True))
        for key in REDIRECT_KEYS:
            target = query.get(key)
            if target and target.startswith(("http://", "https://")):
                return target
    except Exception:
        pass
    return url


def normalize_url(url: str) -> str:
    """Return a canonical URL identity.  Never raises for odd feed values."""
    raw = (url or "").strip()
    if not raw.lower().startswith(("http://", "https://")):
        return ""
    raw = _unwrap_redirect(raw)
    try:
        p = urlsplit(raw)
        host = (p.hostname or "").lower()
        if host.startswith("www."):
            host = host[4:]
        if p.port and not ((p.scheme == "http" and p.port == 80) or
                           (p.scheme == "https" and p.port == 443)):
            host = "%s:%s" % (host, p.port)
        path = re.sub(r"/+$", "", p.path or "/")
        query = _clean_query(p.query)
        # Feed mirrors commonly differ only in http/https; treat them as one article.
        scheme = "https" if p.scheme.lower() in ("http", "https") else p.scheme.lower()
        return urlunsplit((scheme, host, path, query, ""))
    except Exception:
        return raw


def normalize_title(title: str) -> str:
    """Keep letters/digits/CJK runs; drop punctuation and whitespace differences."""
    if not title:
        return ""
    return "".join(m.group(0).lower() for m in _TITLE_RE.finditer(title))


def source_identity(source: object = "", title: object = "", url: object = "") -> str:
    value = ""
    for candidate in (source, getattr(source, "id", None) if not isinstance(source, str) else None,
                      getattr(source, "feed_id", None), getattr(source, "title", None),
                      title, url):
        if candidate:
            value = str(candidate)
            break
    canonical = normalize_url(value) if isinstance(value, str) and value.startswith("http") else ""
    if canonical:
        return canonical
    return normalize_title(str(value))[:120]


def date_bucket(value: object) -> str:
    """Return YYYY-MM-DD when a date/string can be interpreted, otherwise ''."""
    if value is None:
        return ""
    if isinstance(value, datetime):
        d = value
        if d.tzinfo is None:
            d = d.replace(tzinfo=timezone.utc)
        return d.astimezone(timezone.utc).strftime("%Y-%m-%d")
    text = str(value)
    m = _DATE_RE.search(text)
    if m:
        y, mo, da = (int(x) for x in m.groups())
        try:
            return datetime(y, mo, da, tzinfo=timezone.utc).strftime("%Y-%m-%d")
        except ValueError:
            return ""
    return ""


def title_fingerprint(source: object, title: str, date_value: object = None) -> str:
    src = source_identity(source)
    norm_title = normalize_title(title)
    # Very short generic titles are too collision-prone for fuzzy matching.
    if not src or len(norm_title) < 8:
        return ""
    day = date_bucket(date_value)
    basis = "|".join(("v1", src, norm_title, day))
    return "fp1:" + hashlib.sha256(basis.encode("utf-8")).hexdigest()[:32]


REPORT_DATE_PATH_RE = re.compile(r"/reports/(?:daily|weekly|monthly)/(\d{4}-\d{2}-\d{2})(?:/|$)", re.I)


def source_report_identity(url: str = "", title: str = "") -> tuple[str, str]:
    """Return (source_key, report_date) for feeds whose real issue date is in URL.

    RepoWatch items have no RSS pubDate, but each daily page has a stable URL like
    ``/reports/daily/2026-12-18``.  The generic ledger already suppresses sent URLs;
    this date identity lets a source-specific watermark survive ledger pruning.
    Unknown sources return ``("", "")`` and callers must fail open.
    """
    raw = (url or "").strip()
    if not raw.lower().startswith(("http://", "https://")):
        return "", ""
    try:
        parts = urlsplit(raw)
        host = (parts.hostname or "").lower()
        path = parts.path or ""
    except Exception:
        return "", ""

    if host in {"repowatch.top", "www.repowatch.top"}:
        m = REPORT_DATE_PATH_RE.search(path)
        day = m.group(1) if m else date_bucket(path)
        if day:
            return "repowatch.top", day
    return "", ""


def source_watermark_allows(url: str = "", title: str = "",
                            watermarks: object = None) -> bool:
    """Filter one article against a source's last successfully sent report date.

    Fail open for unknown sources, missing dates and malformed state: the ordinary
    URL/fingerprint ledger remains the fallback and a parsing bug must not drop news.
    """
    source, day = source_report_identity(url, title)
    if not source or not day or not isinstance(watermarks, dict):
        return True
    state = watermarks.get(source)
    if not isinstance(state, dict):
        return True
    last = str(state.get("last_sent_date") or "")
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", last):
        return True
    return day > last


def merge_source_watermarks(watermarks: object, items: list[dict],
                            now: float | None = None) -> dict:
    """Advance per-source report dates using articles actually put in a sent issue."""
    result = dict(watermarks) if isinstance(watermarks, dict) else {}
    timestamp = time.time() if now is None else now
    for item in items or []:
        if not isinstance(item, dict):
            continue
        source, day = source_report_identity(
            str(item.get("url") or ""), str(item.get("title") or ""))
        if not source or not day:
            continue
        current = result.get(source)
        current_date = ""
        if isinstance(current, dict):
            current_date = str(current.get("last_sent_date") or "")
        if day > current_date:
            result[source] = {
                "last_sent_date": day,
                "updated_epoch": timestamp,
            }
    return result


def article_keys(url: str = "", title: str = "", source: object = "",
                 date_value: object = None) -> list[str]:
    """All ledger identities for one article, strongest/stablest first."""
    keys: list[str] = []
    raw = (url or "").strip()
    if raw.startswith(("http://", "https://")):
        keys.append(raw)
        canonical = normalize_url(raw)
        if canonical:
            key = "url1:" + canonical
            if key not in keys:
                keys.append(key)
    fp = title_fingerprint(source, title, date_value)
    if fp:
        keys.append(fp)
    # De-duplicate while preserving order.
    seen = set()
    result = []
    for key in keys:
        if key and key not in seen:
            seen.add(key)
            result.append(key)
    return result
