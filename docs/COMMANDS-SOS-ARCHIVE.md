# Commands — the SOS election results archive

The index lives in [COMMANDS.md](COMMANDS.md). The SOS *Washington State Election Results
Archive* is one workbook holding every legislative election from 1910 to 2006, audited in #585
([report](research/2026-11-20-sos-results-archive-audit.md)). #638 archives it as a raw source
(Phase A), and #140 builds on it. Module reference: [MODULES-SOS.md](MODULES-SOS.md).

## Raw harvest

A **closed archive, harvested on demand**. Its path carries the upload month
(`/sites/default/files/2026-04/…`), so the href is resolved from the landing page on every run,
as the page's only `.xlsx` link.

```bash
# Archive the workbook (one landing GET, one ~2.5 MB workbook GET)
uv run python -m usa_wa_adapter_sos.archive.raw_harvest
```

- **Where it writes:** `raw/usa_wa_sos_results_archive/`, resource `sos-results-archive:workbook`.
  **Load the env first** (`USA_WA_RAW_ROOT`), or run from the primary checkout. The
  `sos_results_archive_harvest_complete` line names the absolute store it wrote.
- **What it publishes:** nothing is parsed (#140 does that), but the next nightly's
  `stg_raw_fetches` gains one row for the workbook: that dataset discovers every slug under the
  raw root. Expected, not drift.
- **What the manifest entry keeps:** the resolved href as `url`, the response's `etag` and
  `last_modified`, and the `sheets` list. `latest.json` keeps only the sha, so the re-check
  reads the validators from the entry.
- **Integrity:** the body must open as a workbook. Its sheet list is read through
  `results/workbook.py`'s size-capped reader, and anything else is never archived.
- **Exit codes:** `0` archived, unchanged or not modified · `1` an outage, nothing written ·
  `2` config · **`4`** an operator condition (below). `--dry-run` writes nothing.
- **Pacing:** `USA_WA_SOS_SITE_MIN_REQUEST_INTERVAL` (default 1.0s) spaces the requests.

## Monthly re-check

`usa-wa-sos-results-archive-recheck.timer` (the 3rd, 09:00 UTC) runs the same harvest with
`--dry-run`. It is the repo's first **conditional** fetch:

- The stored validators go out as `If-None-Match` / `If-Modified-Since`.
- A quiet month is two requests, the landing page and a `304` with no body. The 304 was recorded
  on 2026-12-08: `docs/research/cassettes/638/`.
- The workbook is downloaded whole only when its href moved, or no validator was stored. A
  missing validator is a download, never an error.

When its `OnFailure=` email arrives, the summary line's `changes` or `error` says which exit 4:

- **`never_archived`:** no baseline yet. Run the real harvest above.
- **`new_edition`:** the bytes differ from the archived ones. Run the real harvest, then compare
  the new file with the #585 audit before #140 builds on it. Its claims in
  `usa_wa_adapter_sos/coverage.py` were measured on sha256 `6699e1c8…929f986`.
- **`moved`:** the landing page links a new href. Run the real harvest to record the new citation
  URL; `changes` also names `new_edition` if the bytes differ.
- **`validators_changed`:** same bytes, new `ETag`/`Last-Modified`. Run the real harvest so the
  next month sends the new ones, or every month re-downloads 2.5 MB and never sees a 304.
- **`error=unlocatable`:** the landing page links no `.xlsx`, or several. Look at the page.
  The resolver keys on the extension only, never the file's name, and won't guess.
- **`error=unreadable`:** the body is no workbook (a maintenance page served as 200). Nothing
  was archived. Retry by hand later.

Exit `1` is an outage, and next month's run retries. To re-check by hand:
`sudo systemctl start usa-wa-sos-results-archive-recheck.service`.
