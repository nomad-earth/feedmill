# feedmill toolkit

A small, dependency-free companion toolkit for RSS/Atom → EPUB periodical pipelines.
The EPUB post-processing and ledger tools work with EPUB files independently of the
reader; the included capture/delivery workflows are currently wired for a
KindleEar-compatible deployment.

- **EPUB sanitiser** — strips mobile viewport metas, external links, unsafe tags;
  repairs malformed pages; normalises language metadata and CSS so the file survives
  an e-reader conversion path.
- **Delivery window gate** — computes a fixed absolute window from the last successful
  send instead of a hard-coded 24 h, with a 12 h retry overlap and a 6–168 h clamp;
  overlap entries are suppressed by the ledger after a successful build.
- **Issue lock and archived retry** — each logical date has a `daily-YYYY-MM-DD`
  release, article manifest and checksum record. A failed or confirmed retry re-sends
  the archived EPUB instead of rebuilding a different selection.
- **Dedup ledger** — records raw URLs, normalized URLs and conservative
  source/title/date fingerprints left after in-book filtering, so tracking parameters
  and transient source failures do not cause duplicates or permanent gaps.
  Date-rolled sources such as RepoWatch additionally keep a per-source last-sent
  report date in `last_send.json`; failed sends do not advance that watermark, so
  missing days still present in the feed are caught up on the next successful issue.
- **In-container patches** — small, fail-safe patches for upstream reader source trees
  (a KindleEar-style tree works out of the box)
  (article cap, TOC anchor + button, configurable window, cover handling). They edit
  anchor points and skip with a warning when an anchor is missing.

This repository ships the fetcher and the delivery patches, but no subscription data:
the registry, feed archive, mailbox address and credentials are supplied at runtime from
a private data directory (see "Running the production pipeline from this repo").

## Privacy rules

This repository is public: **no personal e-mail, name, host name, credentials or
subscription data may be committed.** The full policy lives in
[`PRIVACY.md`](PRIVACY.md). The `privacy` workflow runs
`tools/privacy_check.py`, a narrow first-pass check that currently covers
allowlisted email domains, `.local`/`.lan` hostnames, and commit email metadata; it
is not a complete secret or subscription-data scanner.

## Quick start

```bash
python3 tools/make_fixture.py                     # build the sample EPUB
python3 scripts/demo_build.py \
    --input tests/fixtures/sample.epub \
    --output out/demo.epub
python3 -m unittest discover -s tests -v          # offline tests, no network/secrets
```

`demo_build.py` writes the rebuilt EPUB and prints a JSON report
(`status`, byte counts, how many viewport metas / external links were removed).

## Requirements

Python 3.9+ and the standard library. No third-party packages, no credentials.

## How it plugs into a pipeline

```bash
# 1. before building: decide the window
KE_DATA_DIR=./data python3 scripts/window_gate.py        # writes days=… to $GITHUB_OUTPUT

# 2. build the book with KindleEar (outside this repo), then sanitise it
python3 scripts/demo_build.py --input book.epub --output book.fixed.epub

# 3. after a confirmed send: advance the ledger
KE_DATA_DIR=./data python3 scripts/ledger_after.py
```

Environment knobs: `KE_DATA_DIR` (where `last_send.json` / `sent_urls.json.gz` /
`last_build_urls.txt` live, default `data`), `EBOOK_SAVE_DIR` (default `/data/books`),
`KE_OVERLAP_HOURS` / `KE_MAX_WINDOW_HOURS` (default `12` / `168`),
`KE_LEDGER_KEEP_HOURS` (default `720`, i.e. 30 days), `KE_REQUIRE_RECORD_MARKER=1` (fail closed when
the in-container article recorder did not run), and `KE_NOTES` (per-sentence annotation
injection, off by default).

See `examples/pipeline-example.yml` for a GitHub Actions shape.

## Scope and honesty

- The scripts and workflows here are the same code a downstream deployment runs,
  with synthetic fixtures standing in for real digests. Subscription lists, the feed
  archive, mailbox address and tokens are injected at runtime from a private data
  directory; none of them live in this repository.
- Site-specific parsers and the "no RSS, parse the list page" source table are loaded
  from `sources/plugins.py` / `sources/sites.json` at runtime. A bare checkout therefore
  runs the generic RSS/Atom path only, and the bundled example uses synthetic fixtures.
- The in-container patches target upstream code at runtime; upstream
  [KindleEar](https://github.com/cdhigh/KindleEar) is MIT licensed and is **not**
  vendored here.
- A public CI run of this repository proves the code builds and the tests pass. It
  is not a claim that any particular deployment is compliant with GitHub's terms.

## License

MIT — see `LICENSE`. Upstream KindleEar is MIT; see `NOTICE`.

## Running the production pipeline from this repo

`capture.yml` and `deliver.yml` execute **this repository's** scripts directly; the
private data repository is only a data source, cloned into `work/` with a token from
repository secrets (`SYNC_TOKEN`, `SYNC_REPO`). The delivery workflow supplies that
token through an ephemeral Git credential helper; it is not embedded in the clone URL
or written to `work/.git/config`.

Data that never lives here: subscription list (`sources/registry.json`,
`sources/registry.tsv`), per-pass source plans (`sources/capture-plan-*.txt`), archived
feeds (`feeds/`), the KindleEar database and its credentials, the dedup ledger,
covers, and logs. Set `KE_REPO_ROOT` / `KE_FEED_DIR` / `KE_SOURCES_JSON` to point the
scripts at that data directory.

`tools/emit_masks.py` emits `::add-mask::` for every source title, URL and mailbox
address found in those files, so the live Actions log display shows `***` instead of
those values. Masking does not rewrite log files saved to disk, so the workflow does
not upload `deliver.log` as a public artifact; its troubleshooting tail is written to
the private data repository.
