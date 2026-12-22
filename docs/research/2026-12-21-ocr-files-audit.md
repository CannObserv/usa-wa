# The Code Reviser's file server: listings, digests and currency (#754)

This is a small, read-only audit of `lawfilesext.leg.wa.gov/Law/`, the file server of the
Office of the Code Reviser (OCR), housed in the Legislature. It was made for the RCW and WAC design
([`docs/specs/2026-12-21-rcw-wac-design.md`](../specs/2026-12-21-rcw-wac-design.md)), before
anything is built on the source
([ARCHITECTURE.md § Audit before you build](../ARCHITECTURE.md#audit-before-you-build)).
It extends #752's findings, which Observo gathered for CannObserv/observo#1087. It doesn't
repeat them.

**Audited 2026-12-21 21:11Z – 2026-12-22 02:03Z: 12 GETs, 11 answered 200 and `robots.txt` 404.** Every request went to `https://`
directly, so no `http` → `https` 301 was paid. They were at least 3 s apart, sent the generic
User-Agent `archival-fetcher/1.0` ([COMMANDS.md](../COMMANDS.md)), and followed no redirects.
Each was recorded with vcrpy, one request per file, under
[`cassettes/754/`](cassettes/754/) ([`LEDGER.tsv`](cassettes/754/LEDGER.tsv)). Nothing was over
the 256 K ceiling, and nothing was written to the raw store or a database. Scope, set by the
owner: one title listing, one chapter listing, one archive chapter file, both publish-info
files; then one current chapter file (the owner's D1, 2026-12-21); then, with the spec approved,
the five P1 fixtures, and the RCW root listing (§ The P1 fixtures).

| Recording | URL path under `/Law/` | Bytes |
|---|---|---|
| `rcw_publish_info` | `LawPublishInfo/RcwPublishInfo.xml` | 187 |
| `wac_publish_info` | `LawPublishInfo/WacPublishInfo.xml` | 144 |
| `rcw_title_15_listing` | `RCW/RCW  15  TITLE/` | 7,453 |
| `rcw_chapter_69_50_listing` | `RCW/RCW  69  TITLE/RCW  69 . 50  CHAPTER/` | 24,174 |
| `rcwarchive_2026_15_140` | `RCWArchive/2026/RCW  15 .140  CHAPTER.htm` | 6,081 |
| `rcw_chapter_15_140_file` | `RCW/RCW  15  TITLE/RCW  15 .140  CHAPTER/RCW  15 .140  CHAPTER.htm` | 9,686 |
| `robots_lawfilesext` | `/robots.txt` (404) | 1,245 |
| `rcw_title_15_file` | `RCW/RCW  15  TITLE/RCW  15   TITLE/RCW  15   TITLE.htm` | 26,515 |
| `rcw_chapter_69_50_file` | `RCW/RCW  69  TITLE/RCW  69 . 50  CHAPTER/RCW  69 . 50  CHAPTER.htm` | 102,478 |
| `wac_title_314_listing` | `WAC/WAC 314  TITLE/` | 6,286 |
| `wac_chapter_314_55_file` | `WAC/WAC 314  TITLE/WAC 314 - 55  CHAPTER/WAC 314 - 55  CHAPTER.htm` | 62,451 |
| `rcw_root_listing` | `RCW/` | 10,773 |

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
   - Each title holds one extra directory, `RCW  15   TITLE/`, holding the title's digest
     (§ The P1 fixtures).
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
   - The 69.50 digest is 102 KB. That was read later, as a fixture: its size is markup, not a
     table of dispositions (§ The P1 fixtures).
5. **The archive's chapter file is the same digest, frozen for the year.**
   - `RCWArchive/2026/…15 .140  CHAPTER.htm` (6 KB) has the same 13 sections and captions.
   - Its section links point to per-section **PDFs** under `RCWArchive/2026/pdf/`, beside a
     "Complete Chapter" PDF.
   - It was last modified 2026-12-15, after the RCW's 2026-12-09 currency date, so the 2026
     archive looks current.
   - Archive text history is PDF, as far as these links show.

## The P1 fixtures

These five GETs were made 23:50–23:51Z, once the owner had approved the spec, and the sixth,
the RCW root listing, on 2026-12-22 at 02:03Z with the owner's OK. They are the P1 parsers' test
fixtures. The pacing, User-Agent and recording were as above.

6. **`robots.txt` on `lawfilesext` is still 404**, as #643 recorded.
7. **The title file is the title's digest.**
   - `RCW  15   TITLE.htm` (26.5 KB) holds the title's caption (`Title 15 RCW AGRICULTURE AND
     MARKETING`) and every chapter with its caption.
   - So title captions cost one GET per title: 101 for the RCW and 228 for the WAC. P1's budget
     adds them.
8. **The 69.50 digest has a structure, but no dispositions.**
   - It holds 133 sections under 6 `ARTICLE I — DEFINITIONS` … `ARTICLE VI — MISCELLANEOUS`
     headings, then a trailing `NOTES:` block with a cross-reference (`Chapter 7.43 RCW`).
   - It has no table of repealed sections, so where the RCW records dispositions is still P3's
     question.
   - A parser takes headings and notes as structure, never as sections.
9. **The WAC directory names** have the same fixed-width shape as #752's: `WAC 314  TITLE`,
   `WAC 314 - 55  CHAPTER`, plus a title-level `WAC 314   TITLE/`. Title 314 lists 42
   chapters.
10. **The WAC digest carries its dispositions and their history.**
    - `WAC 314 - 55  CHAPTER.htm` (62 KB, `Last Update: 7/1/26`) lists its current sections,
      then a block headed `DISPOSITION OF SECTIONS FORMERLY CODIFIED IN THIS TITLE`.
    - Each former section in that block carries its full history note:
      `[Statutory Authority: RCW 69.50.342 and 69.50.345. WSR 16-11-110, § 314-55-081, filed
      5/18/16, effective 6/18/16. …] Repealed by WSR 18-22-055, filed 10/31/18, effective 12/1/18.`
    - Those rows are cites too, so **the P1 parser stops at that heading**. The spec already
      leaves them out of `code_sections`, counted, and kept in staging.
    - For the WAC, P3's dispositions and some of P4's authority and WSR links come from wires P1
      already fetches.
11. **The RCW root listing has 101 title directories and one that isn't a title.**
    - `RCW/` (10.8 KB) lists `RCW   1  TITLE` … `RCW  91  TITLE`, 101 in all, as #752 counted,
      plus an `Images/` directory. A parser keeps only entries that read as a title.
    - Lettered titles take the padding's last column: `RCW   9A TITLE`, `RCW  28A TITLE`, with
      one space before `TITLE` where numbered titles have two. So **a parser reads the number
      and letter from the text and never keys on the spacing** (ARCHITECTURE.md's rule).
    - Each entry has a date. They cluster: 71 of the 101 on 2026-10-22, 10 on 2026-12-14. What
      moves them is P1's refresh question (Known limits).

## What it means for the design

- **The P1 index is one digest GET per chapter, plus one per title.** It needs both
  publish-info files, the two code roots, each title's listing and digest, then each chapter's
  digest: about 2 + 2 + 329 + 329 + 5,615 ≈ **6,280 GETs**, with captions and no per-section
  requests.
- **Refresh is cheap:**
  - a daily conditional GET of the two publish-info files;
  - when one changes, the code's root and title listings, then the title and chapter digests
    whose directory dates moved.
  - Until directory dates are proven as a change signal (Known limits), it also sends a
    conditional GET for every other digest of that code.
- **Section text (P2) is one GET per section file.** The chapter listing's per-file dates tell
  us which files changed.

## Known limits

- **One WAC title listing and one WAC digest were read** (the fixtures). The WAC's coverage claims
  can be `verified` for that shape. Other WAC titles may differ.
- **The recording script is outside git**, as for #641 and #719. Everything it fetched is
  committed here.
- **Directory dates:** it's not shown whether a chapter directory's date moves when only a file
  inside it changes. P1's first two refreshes measure it (§ Refresh in the spec).
- **Unread:**
  - where the RCW records a repealed section, which is not in the 69.50 digest (P3's audit);
  - any section text (P2's audit).
- **Archive depth:** not measured. The years that `RCWArchive/` and `WACArchive/` hold are P5's
  question.
- **`robots.txt`** on `lawfilesext` is 404, re-checked 2026-12-21 (fixture 6).
