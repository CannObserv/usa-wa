# Commands: the caucus Committee-on-Committees proposals

The index lives in [COMMANDS.md](COMMANDS.md). This page covers Phase A of #647 (epic #640):
archiving each caucus's proposed committee officers, and every revision, before the session's
first day. The source audit is
[research/2026-12-01-committee-leadership-sources.md](research/2026-12-01-committee-leadership-sources.md)
(#643). Module reference: [MODULES-LEGISLATURE.md](MODULES-LEGISLATURE.md) § `caucus/`.

## The capture

```bash
python -m usa_wa_adapter_legislature.caucus.raw_harvest [--caucus sdc|src|hdc|hrc ...] \
    [--root PATH] [--pause-seconds S] [--dry-run]
```

Each caucus is its own source (`raw/usa_wa_caucus_<code>/`). Each document is discovered by its
shape, never by a filename, because the filenames change every cycle:

| Caucus | Route | Shape |
|---|---|---|
| SDC | on-site WordPress media library (`/wp-json/wp/v2/media`) | a PDF uploaded in the window whose filename or title has `committee`, `cmte` or `COC` |
| HDC | on-site RSS feed (`/feed/?paged=N`), walked back to the window's start. The REST API answers 403 | a post whose title has `chair` and either `elect` or `committee` |
| SRC, HRC | **Internet Archive only** (CDX over `<host>/wp-content/uploads/<yyyy>/<mm>/`, one query per month of the window, then the `id_` copy). The sites refuse automated clients, and we never impersonate a browser | an upload in the window's months with a committee token |

The window is 2026-11-01 through day one, 2027-01-11 (`CURRENT_CYCLE` in
`caucus/resources.py`). Requests send a generic `User-Agent` and wait 1.5 s between two calls to
one host (`USA_WA_CAUCUS_MIN_REQUEST_INTERVAL`).

**Every revision is its own resource:**
`coc:<biennium>:<first-seen date>:<sha256[:12]>:<document path>`. A digest the store already
holds for that document, from any route, writes nothing. A run with nothing new opens no run
manifest. SDC's PDFs are re-fetched each run, so a revision made in place is seen. An HDC post
and an Archive capture are each fetched once.

Exit codes:

- **`0`:** clean, **new revisions included**. A revision is expected news: it's logged as
  `caucus_coc_new_revision` and counted in `new_revisions`, never mailed.
- **`4`:** an operator condition, named per caucus in the summary.
  - **`unreadable`:** an index or document came back as an error or in a shape we can't read.
    A 429/502/503/504 or a timeout counts only after two retries, 30 s and 90 s apart, because the
    Internet Archive rate-limits and its CDX queries can take a minute.
  - **`vanished`:** discovery found nothing although the store holds what it found before.
  - **`cycle_closed`:** see below.
- **`1`:** a bug.
- **`2`:** an incomplete or refused `--from-file`.

## The daily re-check, and its end

`usa-wa-caucus-coc-recheck.timer` runs the capture bare, daily at 09:40 UTC (before the 10:17
backup). When its `OnFailure=` email arrives, act on what the summary line names:

- **`unreadable`:** check the page by hand.
  - A transient 5xx or timeout clears on the next run.
  - A changed shape (an HTML page where the feed was, a new CDX header) needs a fix in
    `caucus/discovery.py`, with a test from the new response.
  - HDC's or SDC's site starting to refuse us is the operator-file case below.
- **`vanished`:** the document that was there is gone from its index. That's usually a
  replacement under a new filename that fails the shape, or a retraction. Look at the site. The
  archived revisions stay put. Widen the shape if a replacement was missed.
- **`cycle_closed`:** it's past day one. **Disable the timer**
  (`sudo systemctl disable --now usa-wa-caucus-coc-recheck.timer`), or roll `CURRENT_CYCLE`
  to the next proposal season (November 2028) and re-audit the claims in `caucus/coverage.py`.

## The operator-supplied file

For SRC and HRC, until the Internet Archive captures their proposal. Also for any other caucus
whose site refuses us. A person downloads the document in a browser and hands it over:

```bash
python -m usa_wa_adapter_legislature.caucus.raw_harvest --caucus src \
    --from-file /path/to/proposal.pdf \
    --source-url https://src.wastateleg.org/wp-content/uploads/2026/12/<file>.pdf \
    [--sha256 <hex>] [--seen-on YYYY-MM-DD]
```

- **`--source-url`** is where the file came from. It must be on that caucus's site, or an
  Archive copy of a URL there. It sets the document path, so a later Archive capture of the same
  bytes is recognised and not archived twice.
- **`--seen-on`** dates the revision (default today): the day it was first seen published.
- **`--sha256`**, when the file came with a digest, is checked before anything is written.

The manifest entry carries `provenance: operator-supplied`. The local path is never recorded.
The generic path under it is `clearinghouse_core.rawstore.ingest_operator_file`.
