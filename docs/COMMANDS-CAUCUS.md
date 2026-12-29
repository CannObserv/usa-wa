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
| HDC | on-site RSS feed (`/feed/?paged=N`), walked back to the window's start. The REST API answers 403. A slate sent only by email comes by [the operator-supplied email](#the-operator-supplied-email) | a post whose title has `chair` plus `committee`, or `chair` plus `elect` and no `caucus` (a caucus officer); or a slate, `committee` plus `leadership` (#704) |
| SRC, HRC | **Internet Archive only** (CDX over `<host>/wp-content/uploads/<yyyy>/<mm>/`, one query per month's folder, then the `id_` copy). The sites refuse automated clients, and we never impersonate a browser | an upload in the window's months with a committee token |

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
    A 429/502/503/504 or a timeout counts only after its retries: two for a caucus site (30 s
    and 90 s), one for the Internet Archive (60 s; a `Retry-After` wins, up to 120 s). For SRC
    and HRC a busy answer alone is not exit 4: see `stale`.
  - **`stale`:** the Internet Archive hasn't given a good answer for an SRC or HRC folder in too
    long: five days, or twelve for a closed month's folder.
  - **`vanished`:** discovery found nothing although the store holds what it found before.
  - **`cycle_closed`:** see below.
- **`1`:** a bug.
- **`2`:** an incomplete or refused `--from-file` or `--from-email`.

**The Internet Archive is asked less (#708).** In the first nine days (2026-12-01 to 12-09) 51 of
101 CDX requests failed, 43 of them with a 503 in about five seconds: the Archive shedding load.

- **Busy once, busy for the run.** When an Archive request ends busy (a 429/502/503/504 after its
  retry, or a timeout), the run sends the Archive nothing more. Folders it hadn't reached are
  `not_asked`. A 403 or 404 is an answer, not busy.

**Each upload folder stands on its own (#816),** one per caucus and month. Each is read, archived
and dated separately (`caucus/archive_turns.py`), so one that fails costs the others nothing.

- **Live folders are asked every run:** the current month's, and an earlier month's until two weeks
  after it ended. A closed folder is asked weekly, after the live ones, because the Archive can
  capture a file weeks after its upload.
- **Order:** the caucus asked least recently goes first, so neither goes unasked two runs in a row.
  Within a caucus, the folder asked least recently, then the current month.
- **The summary says what happened,** per caucus: `folders` (`read`, `busy`, `refused` or
  `not_asked`) and `days_unread`, the age of the oldest live folder's last good read.
- **It alerts at five days** (`ALERT_AFTER_DAYS`), or for a closed folder five days past its weekly
  turn: `stale`, exit `4`, and an ERROR,
  `caucus_coc_archive_stale`, that names the folder. Short of that a busy run exits `0` with
  `alert_deferred: true`. It then alerts every day until a good read.
- **The days come from the job's own finished runs** in the ledger (`clearinghouse_core.job_runs`).
  A `--dry-run`, or a run into another `--root`, is no good read: this store never got its finds. With the ledger off
  (`USA_WA_JOB_LEDGER=0`) or unreadable (`caucus_coc_history_unknown`), any unread folder alerts.
- **These alert at once:** any other failure (a 403, a listing that isn't JSON), SDC or HDC
  unreadable, and every `vanished`.
- **Every non-200 from the Archive is logged:** `caucus_archive_response` (status, attempt,
  `Retry-After`, the response headers minus cookies, elapsed ms), `caucus_archive_timeout`, and
  `caucus_archive_busy` when the run stops asking. Those tell whether a 503 is aimed at us or at
  everyone.

## The daily re-check, and its end

`usa-wa-caucus-coc-recheck.timer` runs the capture bare, daily at 09:40 UTC (before the 10:17
backup). When its `OnFailure=` email arrives, act on what the summary line names:

- **`unreadable`:** check the page by hand.
  - A transient 5xx or timeout clears on the next run.
  - A changed shape (an HTML page where the feed was, a new CDX header) needs a fix in
    `caucus/discovery.py`, with a test from the new response.
  - HDC's or SDC's site starting to refuse us is the operator-file case below.
- **`stale`:** the Archive hasn't answered for that SRC or HRC folder in days, so a proposal
  could be out unseen. Open the caucus's site in a browser, and hand over what's there by
  [`--from-file`](#the-operator-supplied-file). Then read the `caucus_archive_response` records: a
  `Retry-After` or a rate-limit header means slow down (`USA_WA_CAUCUS_MIN_REQUEST_INTERVAL`),
  never retry harder.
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

## The operator-supplied email

For a slate a caucus sends only as a media-list email through the legislature's GovDelivery
service (`updates.leg.wa.gov`), as House Democrats did on 2026-12-07 (#704). Its bulletin
archive needs a login (`docs/research/cassettes/704/`), so the owner's copy is the source:

```bash
python -m usa_wa_adapter_legislature.caucus.raw_harvest --caucus hdc \
    --from-email /path/outside/the/repo/slate.eml \
    --arc-key-file docs/research/cassettes/704/arc-20260327._domainkey.google.com.txt \
    [--seen-on YYYY-MM-DD] [--dry-run]
```

- **`--from-email`** is the original `.eml` as exported, never a rendering: a PDF adds pages
  produced at render time. Keep it outside the repo.
- **It is checked by its ARC chain, not DKIM.** The mailing list it came through stripped the
  legislature's own signature. Each Google hop sealed what it saw, and the first recorded
  `dkim=pass` for `updates.leg.wa.gov`. Refused, exit `2`, nothing written, unless:
  - the chain verifies, every seal by a trusted sealer (`google.com`) under one selector;
  - the first hop recorded a DKIM pass on `leg.wa.gov`;
  - the first hop's body hash equals the body's (a footer a later hop sealed in fails here);
  - the signed `From` is on `leg.wa.gov`, and the last seal signs `From`, `Subject`, `Date`
    and `Message-ID`;
  - the body links to `--caucus`'s site and to no other caucus's. The list headers can't say
    which caucus sent it: the mailing list replaces them.
- **`--arc-key-file`** is the sealer's DKIM TXT record, looked up once and recorded
  (`KEYS.tsv` there gives its digest and date). The job never touches DNS, so the archived
  bytes still verify after Google rotates the key. A message sealed under a new selector needs
  its key recorded first: one lookup, on the owner's OK.
- **`--seen-on`** defaults to the day the message was sent.

**What is archived** is the message reduced to the `ARC-*` headers, the headers the last seal
signs and the MIME structure headers, as `message/rfc822`, re-verified before it is written.
The trace headers (`Delivered-To`, `Received`, …) go, and the individual recipient with them.
The list address and the subscriber tokens stay in the object, because the signatures cover
them: the object is private (the raw store and the #434 backup), and no manifest or log
carries them.

**The manifest entry** is `provenance: operator-supplied` and `stage: proposed`: a slate names
projected officers, confirmed by the chamber's vote on day one and subject to change until
then. It records the subject, the date, the sender's domain, the first hop's DKIM domain and
selector, the ARC sealer, key and key digest, and the GovDelivery account the body names. The
`Message-ID` is per recipient, so only its digest is recorded: the `url` is
`urn:usa-wa:message-id-sha256:<hex>` and the document path `email/<first 16 hex>`. An export of
the same message again writes nothing. The daily re-check counts it in `held`, never as
`vanished`. The generic path under it is `clearinghouse_core.rawstore.ingest_operator_bytes`.

