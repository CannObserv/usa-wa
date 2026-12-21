# The Code Reviser's file server: listings, digests and currency (#754)

This is a small, read-only audit of `lawfilesext.leg.wa.gov/Law/`, the file server of the
Office of the Code Reviser (OCR), housed in the Legislature. It was made for the RCW and WAC design
([`docs/specs/2026-12-21-rcw-wac-design.md`](../specs/2026-12-21-rcw-wac-design.md)), before
anything is built on the source
([ARCHITECTURE.md § Audit before you build](../ARCHITECTURE.md#audit-before-you-build)).
It extends #752's findings, which Observo gathered for CannObserv/observo#1087. It doesn't
repeat them.

**Audited 2026-12-21, 21:11–22:23Z: 6 GETs, all 200.** Every request went to `https://`
directly, so no `http` → `https` 301 was paid. They were at least 3 s apart, sent the generic
User-Agent `archival-fetcher/1.0` ([COMMANDS.md](../COMMANDS.md)), and followed no redirects.
Each was recorded with vcrpy, one request per file, under
[`cassettes/754/`](cassettes/754/) ([`LEDGER.tsv`](cassettes/754/LEDGER.tsv)). Nothing was over
the 256 K ceiling, and nothing was written to the raw store or a database. Scope, set by the
owner: one title listing, one chapter listing, one archive chapter file, both publish-info
files, and (at the owner's D1, 2026-12-21) one current chapter file.

| Recording | URL path under `/Law/` | Bytes |
|---|---|---|
| `rcw_publish_info` | `LawPublishInfo/RcwPublishInfo.xml` | 187 |
| `wac_publish_info` | `LawPublishInfo/WacPublishInfo.xml` | 144 |
| `rcw_title_15_listing` | `RCW/RCW  15  TITLE/` | 7,453 |
| `rcw_chapter_69_50_listing` | `RCW/RCW  69  TITLE/RCW  69 . 50  CHAPTER/` | 24,174 |
| `rcwarchive_2026_15_140` | `RCWArchive/2026/RCW  15 .140  CHAPTER.htm` | 6,081 |
| `rcw_chapter_15_140_file` | `RCW/RCW  15  TITLE/RCW  15 .140  CHAPTER/RCW  15 .140  CHAPTER.htm` | 9,686 |

## Findings

1. **The publish-info files are a free change probe.** Each is under 200 B and carries an
   `ETag` and a `Last-Modified`, so a conditional GET costs a 304.
   - RCW: `<CurrencyDate>December 9, 2026</CurrencyDate>`, plus a
     `<RequestedCurrencyDate>September 1, 2023</RequestedCurrencyDate>` whose meaning is not
     stated. Record it raw; don't build on it.
   - WAC: `<CurrencyDate>November 18, 2026</CurrencyDate>` and `<Issue>26-24</Issue>`, the
     Washington State Register (WSR) issue the code is current through.
   - The dates are prose (`December 9, 2026`), so parse them tolerantly.
2. **Directory names are fixed-width and padded.** Examples: `RCW  15  TITLE`,
   `RCW  15 . 14  CHAPTER`, `RCW  15 .140  CHAPTER`, `RCW  69 . 50 .4011.htm`.
   - The number fields are right-aligned. A parser reads the numbers, never the spacing
     (ARCHITECTURE: never key a parser on an exact upstream string).
   - Title 15 lists both `15.14` and `15.140`, as #752 said.
   - Each title holds one extra directory, `RCW  15   TITLE/`, for title-level files. It went
     unread.
3. **A listing carries a modified date and a size per entry, but no captions.**
   - The 69.50 listing names **139 section files**: the 133 sections (`.4011`–`.4018`
     among them), plus **6 article markers**, `.100999`, `.200999`, `.300999`, `.400999`,
     `.499999` and `.600999`, each about 190 B. **The markers are not sections.** A
     listing parser must drop them, or it inflates the count.
   - 133 matches the digest count #752 gave.
   - Most files are dated 2024-07-12. The sections a 2025 law changed are dated 2025-08-20
     (`.101`, `.208`). So per-file dates track changes. Whether a directory's own date moves
     when only a file inside it changes is not shown: Known limits.
4. **The chapter file is the chapter's digest.**
   - `RCW  15 .140  CHAPTER.htm` (9.7 KB) lists the chapter's caption (`HEMP PRODUCTION`) and
     every section with its number and caption: 13 sections, the same 13 as the archive's.
   - It carries an `ETag` and a `Last-Modified` (2024-07-12).
   - **Every link in it points to `app.leg.wa.gov`** (`default.aspx?cite=…`), which `robots.txt`
     disallows. A parser reads numbers and captions from the text and never follows a link.
   - The 69.50 digest is 102 KB, ten times the size its 133 rows would need, so it holds more:
     probably notes and a table of where repealed sections went. It went unread.
5. **The archive's chapter file is the same digest, frozen for the year.**
   - `RCWArchive/2026/…15 .140  CHAPTER.htm` (6 KB) has the same 13 sections and captions.
   - Its section links point to per-section **PDFs** under `RCWArchive/2026/pdf/`, beside a
     "Complete Chapter" PDF.
   - It was last modified 2026-12-15, after the RCW's 2026-12-09 currency date, so the 2026
     archive looks current.
   - Archive text history is PDF, as far as these links show.

## What it means for the design

- **The P1 index is one digest GET per chapter.** It needs the two code roots, each title's
  listing, then each chapter's digest: about 2 + 329 + 5,615 ≈ **5,950 GETs**, with captions and
  no per-section requests.
- **Refresh is cheap:**
  - a daily conditional GET of the two publish-info files;
  - when one changes, the code's root and title listings, then the digests whose chapter
    directory dates moved.
- **Section text (P2) is one GET per section file.** The chapter listing's per-file dates tell
  us which files changed.

## Known limits

- **No WAC listing or digest was read.** The WAC shape (`WAC 314 - 55  CHAPTER/`) is #752's. The P1
  build records one WAC title listing and one WAC digest first, and its WAC coverage claims stay
  `assumed` until it does.
- **The recording script is outside git**, as for #641 and #719. Everything it fetched is
  committed here.
- **Directory dates:** it's not shown whether a chapter directory's date moves when only a file
  inside it changes. P1's first two refreshes measure it (§ Refresh in the spec).
- **Unread:**
  - the 102 KB 69.50 digest (P3's audit);
  - the title-level `RCW  15   TITLE/` files (P1 records one before it fills a title caption);
  - any section text (P2's audit).
- **Archive depth:** not measured. The years that `RCWArchive/` and `WACArchive/` hold are P5's
  question.
- **`robots.txt`** on `lawfilesext` was 404 when #643 recorded it. It wasn't re-fetched here.
  The P1 build re-checks it with its first recorded requests.
