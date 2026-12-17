# feedmill toolkit

A small, dependency-free companion toolkit for RSS/Atom → EPUB periodical pipelines.
It handles the part that sits *after* the book is built, and is stack-agnostic: any
reader that consumes EPUB can be plugged in.

- **EPUB sanitiser** — strips mobile viewport metas, external links, unsafe tags;
  repairs malformed pages; normalises language metadata and CSS so the file survives
  an e-reader conversion path.
- **Delivery window gate** — computes how far back to fetch from the last successful
  send instead of a hard-coded 24 h, with a 1 h overlap and a 6–36 h clamp.
- **Dedup ledger** — records the URLs that actually made it into the delivered book,
  so feeds that mangle their timestamps cannot push duplicates.
- **In-container patches** — small, fail-safe patches for upstream reader source trees
  (a KindleEar-style tree works out of the box)
  (article cap, TOC anchor + button, configurable window, cover handling). They edit
  anchor points and skip with a warning when an anchor is missing.

This repository ships the fetcher and the delivery patches, but no subscription data:
the registry, feed archive, mailbox address and credentials are supplied at runtime from
a private data directory (see "Running the production pipeline from this repo").

## Privacy rules

This repository is public: **no personal e-mail, name, host name, credentials or
subscription data may be committed.** The rule and its CI check live in
[`PRIVACY.md`](PRIVACY.md) and `tools/privacy_check.py`; the `privacy` workflow fails
the build when either the tree or the commit metadata breaks it.

## Quick start

```bash
python3 tools/make_fixture.py                     # build the sample EPUB
python3 scripts/demo_build.py \
    --input tests/fixtures/sample.epub \
    --output out/demo.epub
python3 -m unittest discover -s tests -v          # 15 tests, no network, no secrets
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
`KE_NOTES` (per-sentence annotation injection, off by default).

See `examples/pipeline-example.yml` for a GitHub Actions shape.

## Scope and honesty

- These are the same scripts a downstream deployment actually runs; the code is
  published as-is, with the fixture standing in for a real digest.
- The code here is the same code a downstream deployment runs. Subscription lists,
  the feed archive, mailbox address and tokens are injected at runtime from a private
  data directory; none of them live in this repository.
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
repository secrets (`SYNC_TOKEN`, `SYNC_REPO`).

Data that never lives here: subscription list (`sources/registry.json`,
`sources/registry.tsv`), per-pass source plans (`sources/capture-plan-*.txt`), archived
feeds (`feeds/`), the KindleEar database and its credentials, the dedup ledger,
covers, and logs. Set `KE_REPO_ROOT` / `KE_FEED_DIR` / `KE_SOURCES_JSON` to point the
scripts at that data directory.

`tools/emit_masks.py` emits `::add-mask::` for every source title and URL found in
those files, so Actions logs show `***` instead of the subscription list.
