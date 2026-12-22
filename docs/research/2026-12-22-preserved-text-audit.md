# Bill and amendment text on the Legislature's file server (#748)

What it would take to preserve the text of bills and amendments: how many files there are, how
big they are, how often they change, and what is inside them. Made for the design in
`docs/specs/` before anything is built
([ARCHITECTURE.md § Audit before you build](../ARCHITECTURE.md#audit-before-you-build)). It
extends [#719's audit](2026-12-18-wsl-amendments-audit.md) (Q6, Q7) and
[#754's](2026-12-21-ocr-files-audit.md), which cover the same server.

**Audited 2026-12-22, 21:07–21:10Z: 40 GETs to `lawfilesext.leg.wa.gov`, all answered 200.**
The owner approved up to 40, then asked for tests of 2027-28: **8 more GETs and 1 WSL call**,
22:07–22:10Z (findings 7 and 8). The GETs went through production's `ocrfiles` client and lock:
`https://` directly, at least 1.5 s apart, the generic User-Agent, no redirects, no retries.
Each is recorded with vcrpy, one request per file, under [`cassettes/748/`](cassettes/748/)
([`LEDGER.tsv`](cassettes/748/LEDGER.tsv)). Five were over the 256 K ceiling and are in
[`OVERSIZE.tsv`](cassettes/748/OVERSIZE.tsv), imported into the raw store as
`research:748:<name>`. Everything else here was read offline, from the document lists the raw
store already held.

- **32 directory listings:** every 2025-26 directory of the `Bills` and `Amendments` classes, as
  HTM and as PDF.
- **8 documents:** `HB 1217` as introduced, substituted, passed and enacted; the largest file
  listed; and one House bill each from 1991-92, 2003-04 and 2013-14.

## Verdict

- **The text is small.** All of 2025-26 is **363 MB** as HTM. All history is roughly **6.5 GB**,
  or a little over 1 GB compressed.
- **HTM is enough.** Every listed document has both formats. PDF is 2.7 times the bytes and
  twice the requests, for the same text.
- **Files are rewritten in place, bills as well as amendments,** and the server keeps no earlier
  copy. A copy not taken before a rewrite is lost.
- **WSL's document list is an exact change signal** for 2025-26: 10,456 of 10,456 dates agree
  with the file server's. One list call a night finds every change.
- **2027-28 is open now:** WSL lists 292 bill documents, and the files are there.
- **Ask whether a file changed by its date, not its `ETag`.** The server gives one file different
  `ETag`s.
- **There are at least five markup dialects.** Anything that reads the text has to handle each.

## Findings

### 1. Size

`[measured]` from the listings' byte counts, 2025-26, every file in the directories:

| Class | Files | HTM total | HTM mean | HTM median, main directories | PDF total | PDF mean |
|---|---|---|---|---|---|---|
| `Bills` | 6,533 | 270.3 MB | 41.4 KB | 14–18 KB | 776.4 MB | 118.8 KB |
| `Amendments` | 4,051 | 93.0 MB | 23.0 KB | House 8.8 KB, Senate 2.6 KB | 208.2 MB | 51.4 KB |
| **Both** | **10,584** | **363.3 MB** | | | **984.6 MB** | |

- **A few files hold much of the weight.** The largest 1% of HTM files are 37% of the bytes. They
  are operating-budget texts: `5167-S.SL.htm` is 4.7 MB. Only 118 HTM files pass 256 KB.
- **HTM compresses about 5 to 6 times** with gzip, on the 2013 and later bills and the 4.7 MB
  budget (3.9–6.2 times), and 2.8–6.3 times across all eleven samples.
- **All history, one format** `[estimate]`: about 51,000 amendments and 130,000 bill documents at
  2025-26's means is 1.2 + 5.4 ≈ **6.5 GB**, or 1.1–1.3 GB compressed. Older sizes are sampled
  three times only, so treat this as a scale, not a budget.

### 2. The files and the list agree

- Every one of the 10,456 documents WSL lists for 2025-26 has its file, in both formats.
- **128 files per format are not listed.** All are earlier copies of a resolution or memorial
  under a former file name. 125 are untitled (`4603-.htm`), and 3 carry an older title. Each has a
  listed file of the same number, and each is older than it.
- So **a document's URL changes when it gains a title.** A URL can't be part of its identity.
  Across the two `Bills` lists held, 424 of 11,301 file names aren't `Name` plus `.htm`, nearly
  all of them memorials and resolutions.
- **18 amendments of 1991-92 have a `#` in their file name** (`1028 #206.htm`), in the 14 amendment
  and 2 `Bills` lists held. `ocrfiles`' `https_url` leaves it raw, so a request would stop at the
  `#`. The path has to be percent-encoded first.
- **The dates agree exactly.** The listing prints standard time all year, and WSL prints Pacific
  wall-clock time. Once daylight saving is allowed for, all 10,456 HTM dates match to the minute.
  The one mismatch on record is #719's 2005 sample (listed 2005-04-23, served 2012-08-29), so
  this holds for the current biennium and isn't shown for old ones.

### 3. Files are rewritten

A list shows only a document's creation and its *last* change, so these counts are lower bounds.
2025-26 `[measured]`:

| Kind | Documents | Last changed more than a day after creation |
|---|---|---|
| Original bill | 3,416 | 3,168 (93%) |
| Substitute bill | 1,065 | 284 (27%) |
| As passed the Legislature | 710 | 236 (33%) |
| Session law | 691 | 12 (2%) |
| All other bill kinds | 523 | 8 |
| Amendments | 4,051 | 2,627 (65%) |

- **A bill is rewritten when it is introduced.** 500 of the 509 bill documents created before the
  2025 session opened were last changed on or after opening day. `HB 1217` was created
  2025-01-09, and its file now reads `Read first time 01/13/25. Referred to Committee on Housing.`
- **An amendment is rewritten when it is acted on.** The 2026 sample now prints
  `NOT CONSIDERED 03/12/2026`. The same words are in WSL's own `Description` for it
  (`AMD 1939 NOT CONSIDERED 03/12/2026`).
- **No earlier copy is recoverable.** Nothing here holds two copies of one document, so what a
  rewrite changes, beyond these lines, is inferred and not measured.
- **The closed biennium is quiet:** 1 of 10,456 documents has changed since 2026-05-01.
- **The busiest day** touched at least 548 documents (2026-03-13).

### 4. Identity

- (`biennium`, class, `Name`) is unique in every list held: 14 amendment lists and 2 `Bills` lists.
- **`BillId` links a document to its bill and does not identify it.** `1217` and `1217.E` are both
  `EHB 1217`, and `1819-S` and `1819-S.E` are both `ESHB 1819`. Up to five documents share one.
- **The link is nearly complete.** Unmatched against `bill_versions`: 6 of 6,405 (2025-26 bills),
  4 of 4,896 (2021-22 bills), and 122 of 40,999 amendment documents, 91 of them in 1991-92 with
  no `BillId`.

### 5. Markup

| Sample | Form | Added text | Struck text |
|---|---|---|---|
| Bill 1991-92 | Word "filtered" HTML, `windows-1252` | `<u>` | none in the sample |
| Bill 2003-04, 2013-14; amendment 2005 | Hand-tagged HTML, no charset | `<u>` | `<STRIKE>` inside `((…))` |
| Amendment 2015 | Word "filtered" HTML | `<u>` | none in the sample |
| Bill 2025-26 | `div`/`span` with inline CSS | `text-decoration:underline` | `line-through` inside `((…))` |
| Amendment 2026 | "PowerTools for Open XML", CSS classes in `<style>` | class with `underline` | class with `line-through` |

- **The 1991-92 file is not UTF-8.** Its bytes need its declared charset. Store the bytes as
  served and decode later.
- **HTM keeps what #766 needs:** added and struck text are marked in every era sampled.

### 6. One bill's life

- **`HB 1217` → substitute:** 5 of 240 text blocks differ. Four are the heading, and one changes a
  date in the body (`January 1, 2025` → `2026`).
- **As passed → session law:** the law's text is the same. The session law adds the chapter
  number, the effective date, the signatures and the filing date (`Chapter 209, Laws of 2025`).

### 7. 2027-28, before session

One WSL call and three listings, 2026-12-22 22:07Z:

- **WSL's `Bills` list for 2027-28 is open.** It names 292 documents, created 2026-12-07 to
  2026-12-22: 145 Senate bills, 137 House bills and 10 resolutions and memorials. The
  `Amendments` list was still refused at that morning's nightly, when there were no amendments.
- **List and server agree again:** 282 of 282 House and Senate bill files, with the same dates to
  the minute.
- **Prefiled files are already being rewritten.** 53 of the 292 were changed more than a day after
  creation. `HB 1000` was prefiled 12-07 and last changed 12-18.
- 6 of the 292 weren't in `bill_versions` yet: they were filed after that morning's nightly, or
  are a resolution.

### 8. The `ETag` is not stable

Five requests for one file, `HB 1000`, whose bytes and `Last-Modified` never changed:

| Sent | Answer |
|---|---|
| nothing | 200, `ETag "ee1c1bc1218fdd1:0"` |
| that `ETag` | **200, the whole file, `ETag "05ba9c0218fdd1:0"`** |
| the date (`If-Modified-Since`), twice | 304, no body and no `Last-Modified`, both times |
| both | **200, the whole file** |

- **One file carries at least two `ETag`s.** Two servers behind one address would explain it. That is
  an inference.
- **Sending both headers doesn't help,** because HTTP gives `If-None-Match` precedence.
- **So a conditional GET here should send only the date.** Asking by `ETag` is harmless to the data,
  since the bytes are compared by hash, but it can download a file that hasn't changed.
- The `ocrfiles` harvest sends both headers today, so its sweeps may do that too. Its two 304s so
  far were both for the small publish-info files.

## What it means for the design

- **Disk no longer rules out a local copy.** `/` has 6.9 GB free. The whole history compressed is
  1.1–1.3 GB; uncompressed it doesn't fit.
- **The nightly change check needs WSL's list and no request to the file server.** Then one GET
  per changed document.
- **A copy has to be taken before the rewrite.** For an amendment that is before its floor action.
  For a prefiled 2027-28 bill it is now: most will be rewritten when session opens on 2027-01-11.

## Known limits

- Only 2025-26 was listed in full. Older sizes, dates and unlisted files are not measured.
- Three older bills were read, from three bienniums. Other dialects may exist.
- The `ETag` finding rests on one document.
- No document was captured before and after a change, so no rewrite has been compared with what it replaced.
- The other classes (`Bill Reports`, `Digests` and the rest) were not looked at.
- The scripts are outside git, at `/home/exedev/usa-wa-research/748/scripts/`. They replay from
  the recordings.
