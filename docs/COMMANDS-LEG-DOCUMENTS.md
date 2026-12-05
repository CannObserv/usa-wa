# Commands: the telephone directories and day-one journals

The index lives in [COMMANDS.md](COMMANDS.md). This page covers Phase A of #648 (epic #640):
archiving the Legislature's telephone directories (1929–2025-26) and the day-one daily journals,
every edition and every issue, as frozen documents. The source audit is
[research/2026-12-01-committee-leadership-sources.md](research/2026-12-01-committee-leadership-sources.md)
(#643). Module reference: [MODULES-LEGISLATURE.md](MODULES-LEGISLATURE.md) § `leg_documents/`.

## The capture

```bash
python -m usa_wa_adapter_legislature.leg_documents.raw_harvest [--feed directory|journal ...] \
    [--journal-year YYYY ...] [--url URL ...] [--refetch] [--root PATH] [--pause-seconds S] [--dry-run]
```

Each feed is its own source. Every href is found by its shape, never hard-coded, because each
upload mints a new media key (`/media/<key>/<file>.pdf`):

| Feed | Source | Discovered from | Shape |
|---|---|---|---|
| `directory` | `usa_wa_legislature_directory` | `leg.wa.gov/legislators/legislator-directories/` | a media PDF whose name starts with a year and has `directory`, never `pictorial`. Not `telephone`: two editions misspell it |
| `journal` | `usa_wa_legislature_journal` | `…/daily-journals/{house,senate}-daily-journals/` → `…/<year>/` | `[hs]j_<yy>_001.pdf` for that year. Years: the odd ones from 2025 through this year (`--journal-year` overrides) |

**Every edition and issue is its own resource:** `legdir:<stem>:<sha256[:12]>` and
`legjournal:<stem>:<sha256[:12]>`, where the stem is the file's name without its key. A re-issue
is a new resource, never an overwrite. The index page's link text is recorded as `label`, never
keyed on.

**Conditional on the href.** `leg.wa.gov` serves no `ETag` or `Last-Modified`, so a run GETs
the index pages and only the hrefs the store hasn't recorded. A quiet run is five index GETs (two more each biennium from 2027)
and writes nothing. Held bytes under a new key are recorded once under their resource
(`rekeyed`). `--refetch` GETs every href and compares digests, to audit for bytes replaced in
place. Requests share the roster harvest's `leg.wa.gov` limiter
(`USA_WA_LEG_MIN_REQUEST_INTERVAL`, 1 s) and send a generic `User-Agent`.

Exit codes:

- **`0`:** clean, **new editions and issues included** (logged as `leg_documents_new_resource`,
  never mailed). A year whose day one isn't posted yet is `pending`, also `0`.
- **`4`:** an operator condition, named per feed in the summary.
  - **`unreadable`:** an index page or a document came back as an error, or not in its shape
    (an index with no directory link, a body that isn't a PDF).
  - **`vanished`:** discovery found nothing although the store holds what it found before.
- **`1`:** a bug.
- **`2`:** a `--url` no selected feed takes.

## Earlier issues the index no longer lists

The index lists only a journal's newest issue, but the site still serves the earlier ones at
their old keys. `--url` fetches one of those like any other href (`route: stated-url`). It must
have a feed's shape, on `leg.wa.gov`. The 2025 day one had five issues, and #648 archived the
three the index had dropped:

```bash
python -m usa_wa_adapter_legislature.leg_documents.raw_harvest --feed journal \
    --url https://leg.wa.gov/media/uvyisxpn/sj_25_001.pdf \
    --url https://leg.wa.gov/media/ul1cpizc/sj_25_001.pdf \
    --url https://leg.wa.gov/media/xlacubwd/hj_25_001.pdf
```

A document the site no longer serves at all goes through
`clearinghouse_core.rawstore.ingest_operator_file` (#647), wrapped the way
`caucus.raw_harvest.ingest_caucus_file` wraps it. This module has no `--from-file` yet.

## The nightly journal capture (#695)

The nightly pipeline chain (`scripts/pipeline-nightly.sh`) runs the capture with
`--feed journal` as its last harvest, before the first dbt build. So a day-one Journal posted
today is read tonight, and the President of the Senate it names opens the new biennium's span
(`stg_journal_presiding_officers` → `conformed/presidents.py`; owner, 2026-12-05). A quiet
night costs the journal feed's index and year pages (4 GETs, 6 from 2027) and writes nothing;
a new issue is one more GET. The 2025 day one's first issue is dated about 1.2 days after the
session opened, so expect the 2027 Journal's President in the nightly of 2027-01-13 or 01-14.

- **No `ETag`:** #648 measured none on GET or HEAD, so the href is the change signal (a
  re-issue mints a new media key). The transport logs `leg_documents_validator_seen` if one
  ever appears: grep the nightly's journal for it before building a conditional GET.
- **A replacement in place** (the same key, new bytes) is invisible to the nightly; `--refetch`
  is the audit.
- **A failure** is contained like every harvest's (the build still runs) and counted: the
  nightly exits 1 and its email names the stage. Act on the summary as for the monthly run.
- **To capture by hand** (the nightly missed a day, or to see a day-one issue sooner):
  `python -m usa_wa_adapter_legislature.leg_documents.raw_harvest --feed journal`; the next
  nightly builds from it.

## The monthly re-check

`usa-wa-leg-documents-recheck.timer` runs the capture bare on the 2nd at 09:00 UTC. That's not
the 1st, when the roster re-check runs: the shared limiter only spaces requests within one
process. When its `OnFailure=` email arrives, act on what the summary line names:

- **`unreadable`:** check the page by hand. A transient 5xx clears on the next run, which
  fetches only what this one missed. A changed shape needs a fix in
  `leg_documents/discovery.py`, with a test from the new page.
- **A new directory edition** arrives silently (exit 0, `leg_documents_new_resource` in the
  journal). The coverage claims in `leg_documents/coverage.py` stay at the audited 2025-26
  until a re-audit raises them (#650's parse).
- **`vanished`:** the documents that were there are gone from their index: a redesign, or the
  series moved. The archived editions stay put. Find the new page and update the feed's
  `index_urls` in `leg_documents/coverage.py`.
