# Statute and code: the RCW and WAC in this service (#754)

**Status:** design. The owner's checkpoint decisions (2026-12-21) are in § Decisions. Approval of
the whole spec is pending. **Issues:** #754 (this design), #752 (source findings), #748 (text
preservation), CannObserv/observo#1087 (the first consumer) · **Epic:** #642 · **Builds on:**
[the OCR file-server audit](../research/2026-12-21-ocr-files-audit.md), #643's `robots.txt`
recordings, #28 and #719 (bills and amendments) · **Supersedes:** the MVP design's RCW plan
([2026-05-25](2026-05-25-usa-wa-mvp-design.md) P1b, `usa-wa-adapter-rcw`, open question 5).

## Intent

Washington publishes its law in two codified corpora:

- the **Revised Code of Washington (RCW)**, the statutes;
- the **Washington Administrative Code (WAC)**, the rules agencies adopt under those statutes.

Both are maintained by the **Office of the Code Reviser (OCR)**, which is housed in the
Legislature, and served from its file server, `lawfilesext.leg.wa.gov/Law/`.

There are two reasons to bring them in now:

- **A consumer is asking.** Observo formats RCW and WAC citations in meeting transcripts. To
  split a run of digits correctly, it needs the list of real sections: title 15 has both
  chapter 15.14 and chapter 15.140, and chapter 69.50 has both 69.50.401 and
  69.50.4011–.4018.
- **Statutes are the other half of legislation.** Bills and amendments change RCW sections,
  and WAC rules are adopted under RCW authority. This service already publishes bills (#28) and
  amendments (#719), and plans to preserve their text (#748).

The RCW and WAC are **semi-structured text**: implicit internal structure (subsections,
history notes, statutory authority lines) and links between documents (cross-references,
session laws, the bills behind them). The long-term goal is to ingest the raw documents and
make that structure explicit through a pipeline of transformations. Downstream of that, a
**separate project** can build a git repository that gives one navigable view of the law and its
history.

The first goal of that text work is **a history of the law by date** (owner, 2026-12-21). The
MVP itself is smaller: a section index that meets Observo's need.

## Decisions (owner, 2026-12-21)

- **Naming:** the RCW is `statute`, and the WAC is `code`. Identifiers carry the distinction:
  `statute_sections` beside `code_sections`, and so on.
- **Layering:** one subpackage of `usa-wa-adapter-legislature`, named for the office:
  `ocrfiles` (§ Layering).
- **D1:** the MVP carries captions. One recorded GET showed that the current chapter file is its
  digest, so captions cost no extra requests.
- **D2:** the MVP contract and structural keys below are agreed. Status (repealed and the
  rest) waits for P3.
- **D3:** how deep archive history goes is P5's question, decided in its issue.
- **D4:** the WSR (Washington State Register, rulemaking) is a separate workstream, with an
  issue of its own.
- **Text:** the git corpus is a separate project that consumes this service's outputs. Its first
  goal is a history of the law by date. Text reaches it through a **manifest dataset**, with the
  bytes stored once (approach A in § Approaches).

## Goals, non-goals, anti-goals

**Goals**

- An index of the current RCW and WAC that Observo can use in place of a checked-in list.
- Preserved, normalized section text, with one version per code publication. From it, a history
  of each section by date.
- The text's implicit links made explicit: citations, session laws, bills, statutory authority
  and rulemaking filings.
- Outputs a separate git project can consume without asking this service anything else.

**Non-goals**

- Building the git repository here.
- Fetching anything from `app.leg.wa.gov`.
- Interpreting the law (what a section means). Only its structure is made explicit.
- The WSR, in this workstream.

**Anti-goals.** Each of these would be a failure even if the code worked:

- **Merging identities.** A recodified section is a new section with a lineage link, never the
  old one renamed.
- **A parser keyed on exact upstream text.** The listings pad their numbers to a fixed width.
  Parse the numbers, never the spacing.
- **Pressure on the Legislature's servers during session.** Bulk fetches respect § Timing.
- **Text history we can't trace.** Every text version is traceable to the bytes it came from.

## Phases

| Phase | What | Needs | Fetches |
|---|---|---|---|
| **P1, MVP** | The index: `statute_*` and `code_*` titles, chapters, sections with captions, and publications | the audit (done) | about 6,280 GETs once, then a probe each day |
| **P2** | Section text: preserved raw, normalized, and published as a versions manifest | P1, #748's storage decision | one GET per section file once (sized from P1), then only changed files |
| **P3** | Status and lineage: repealed, expired, decodified, recodified, renumbered | P2 (the text's notes), a small audit | a few, for the audit |
| **P4** | Links from the text: citations, history notes → session laws → bills, WAC → RCW authority, WAC → WSR filing | P2 | WSL `SessionLawService` calls (sized in P4) |
| **P5** | Archive history: annual snapshots before P2's first harvest. Depth is decided there (D3) | P2 | historical, so never in session |
| **P6** | Bill and amendment branches: what a pending bill would change in a section | P2, #748's bill text | none of its own |
| **P7** | WAC → the adopting agency (organizations) | P1, a small audit | a few |
| **WSR** | The Register: issues, filings (CR-101/102/103) | P4's filing links | its own design |

The text moves ahead of status and links because P3 and P4 read it.

## Entities and identity

**The hierarchy.** It is code → title → chapter → section for each code:

| Code | Title | Chapter | Section | Cited as |
|---|---|---|---|---|
| statute (RCW) | `69`, `9A`, `28B`, `70A` | `69.50`, `15.140`, `43.20A` | `69.50.204`, `69.50.4011` | `RCW 69.50.204` · `Chapter 69.50 RCW` |
| code (WAC) | `314`, `246` | `314-55` | `314-55-083` | `WAC 314-55-083` · `Chapter 314-55 WAC` |

**Keys are structural** (D2). A key is the code's citation prefix plus the cite as the digest
prints it, with whitespace removed:

```
rcw:69                rcw:69.50              rcw:69.50.4011
wac:314               wac:314-55             wac:314-55-083
```

- **The cite is text, never a number.**
  - `15.14` and `15.140` are different chapters, and `.401` and `.4011` different sections.
  - Leading zeros stay (`rcw:15.04`, `.010`).
  - Letters stay, upper case as cited (`rcw:9A.04.010`, `rcw:43.20A`).
  - **Separators stay as well.** Title 62A, the Uniform Commercial Code, keeps that code's own
    numbers: section `rcw:62A.1-101` of chapter `rcw:62A.1` (#761, 2026-12-23). Never
    split a section key on `.` alone, and keep the hyphen in any URL or file name built from it.
- **A tolerant shape check:** a run of digits with optional letters per part. A cite that
  doesn't fit is counted and reported, never dropped silently (CR 57). A row that is no section
  by its shape (an editorial line, a blank row) is counted apart and warns nothing (#761,
  2026-12-26).
- **The prefix is the citation's, not the dataset's.** The datasets are named `statute_*` and
  `code_*`, and the keys read `rcw:` and `wac:`, because that is how people cite them.
- **Not registered.**
  - Unlike `bill_version`, a section needs no registry entry. The cite is its identity in
    law, and nothing upstream renames a section in place.
  - A renumbering creates a new section by law, and P3 links the old and the new.
  - If the Code Reviser ever reuses a cite after a repeal, P3's dated records tell the two apart.
    P1 shows only the current one.

**In P1, a recodified section shows up as a new key, and the old key disappears.** Absence is
retraction, as elsewhere in the catalog. The publish gate's shrink window holds a mass
disappearance (a broken parse) apart from the real churn of a code publication. This was
accepted at D2.

**P3's records are lineage, never merges.** They follow the `org_lineage` shape (#447):

- `statute_section_dispositions`: one row per section that left the code, with the kind
  (`repealed`, `expired`, `decodified`, `recodified`), the session law that did it, its
  effective date and the evidence.
- `statute_section_lineage`: from-key → to-key, with the kind (`recodified`, `renumbered`) and
  the effective date. The git project turns these rows into `git mv`.
- A `code_*` pair beside each.

## History

- **Currency.** The OCR publishes each code to a currency date:
  `LawPublishInfo/RcwPublishInfo.xml` and `WacPublishInfo.xml`, about 190 B each, with an `ETag`
  and a `Last-Modified`.
  - RCW: `December 9, 2026`.
  - WAC: `November 18, 2026`, issue `26-24`.

  A currency date is the snapshot boundary in every phase. It is the commit boundary for the git
  project.
- **Snapshots, not a change log.** Each publication is a snapshot:
  - P1 republishes the index when a currency date moves.
  - P2 publishes text versions with the span of currency dates each was current in.

  A change log is derived from consecutive snapshots, so it is never a second source of truth.
- **Depth.**
  - P1 and P2 start at their first harvest and accumulate forward.
  - `statute_publications` keeps every currency date ever observed, from every recorded
    publish-info wire, not only the newest.
  - Going further back (`RCWArchive/<year>`, `WACArchive/<year>`) is P5, decided there (D3).
  - As far as the audit shows, the archive holds a frozen digest per chapter per year and its
    section text only as PDF, so archive text history is lossy.

## Sources and robots posture

All in one place. The fetch rules in the last column bind every phase.

| Host | `robots.txt` | Used for | Posture |
|---|---|---|---|
| `lawfilesext.leg.wa.gov` (the OCR file server) | 404 (#643; re-checked 2026-12-21) | P1 listings, digests, publish-info; P2 section files; P5 archives; #748's bill and amendment text | **Fetch.** `https://` directly; at most 1 request a second; a generic User-Agent; conditional GETs where the server sends validators; every test request recorded |
| `app.leg.wa.gov` (browse pages) | `Disallow: /` (#643) | nothing | **Never fetch.** Every link in a chapter digest points here, so a parser reads the text and never follows a link |
| `wslwebservices.leg.wa.gov` (WSL SOAP) | `Disallow: /` (#643) | P4: `SessionLawService` (session law → bill). `RcwCiteAffectedService` as a cross-check only | **The published SOAP API, as production already uses it.** It publishes a support policy, "not … legally binding" ([12-01 note](../research/2026-12-01-committee-leadership-sources.md), line 67). It goes through the WSL limiter. `RcwCiteAffectedService` costs one call per cite, so it is never a bulk source |
| `leg.wa.gov` | 404 (#643) | nothing here | none |

**What each OCR path gives** ([audit](../research/2026-12-21-ocr-files-audit.md), #752):

| Path under `/Law/` | Gives | Used by |
|---|---|---|
| `LawPublishInfo/{Rcw,Wac}PublishInfo.xml` | currency date (+ WSR issue for WAC) | P1 |
| `RCW/`, `WAC/` | title directories: 101 RCW, 228 WAC | P1 |
| `RCW/<title>/` | chapter directories, each with a modified date | P1 |
| `RCW/<title>/<title>/<title>.htm` | **the title digest:** title caption, every chapter with its caption | P1 |
| `RCW/<title>/<chapter>/<chapter>.htm` | **the chapter digest:** chapter caption, every section's number and caption | P1 |
| `RCW/<title>/<chapter>/` | one file per section with modified date and size, plus `*999` article markers that are **not** sections | P2 |
| `RCW/<title>/<chapter>/<section>.htm` | the section text | P2 |
| `RCWArchive/<year>/`, `WACArchive/<year>/` | a frozen digest per chapter per year; section text as PDF | P5 |

## Layering

**A subpackage: `usa_wa_adapter_legislature.ocrfiles`.** It has the layout of every source
([ARCHITECTURE.md](../ARCHITECTURE.md#one-package-per-target-many-sources-inside)):

```
usa_wa_adapter_legislature/ocrfiles/
  transport.py     # httpx client: https only, GENERIC_USER_AGENT, ocrfiles_limiter(), conditional GET
  resources.py     # pure: resource-id prefixes + builders, per code
  listing.py       # pure: IIS directory listing -> entries (name, modified, size); numbers, never spacing
  digest.py        # pure: chapter digest -> chapter caption + (ordinal, cite, caption) rows
  publish_info.py  # pure: publish-info XML -> currency date (+ WSR issue)
  coverage.py      # two Source slugs + their CoverageClaims
  provisioning.py  # get-or-create both Source rows; added to coverage_seed.PROVISIONERS
  raw_harvest.py   # Phase A: the refresh and the paced backfill, through record_fetch
```

The pipeline gets staging models over the pure parsers, through `parsing.py`, then the
conformed `statute_*` and `code_*` models. The publisher writes the datasets.

**Why not a new adapter.** #748 will also fetch from this host, and one limiter for the host has
to be reachable from both. No adapter may import a peer. Inside one adapter, sharing is already
the house pattern: `leg_documents` waits on the roster's `leg_limiter` (#236, #648). So:

- **One host limiter.** `ocrfiles.transport.ocrfiles_limiter()`, with the knob
  `USA_WA_OCRFILES_MIN_REQUEST_INTERVAL` (default 1.0 s).
  - #748's text harvest imports that limiter, and the transport's client, from the same package.
  - A value below 1.0 s is clamped to 1.0 s outside the test seam. The owner's ceiling is one
    request a second to this host.
- **One User-Agent.** `caucus.transport.GENERIC_USER_AGENT` (`archival-fetcher/1.0`), as
  `leg_documents` already imports it.
- **`https` only.** WSL's wire URLs for this host are `http://`, and each one costs a 301. The
  transport rewrites the scheme before it sends, so a fetch is one request (#748's
  measurement).
- **One job on the host at a time.** The limiter is in-process, so two units on the same night
  would double the rate. The `ocrfiles` units and #748's run on different schedules, as the
  `leg.wa.gov` units do today. If they ever have to share a night, one lock serializes them
  (left to the builder).
- **What "OCR" means.** The module docstring says OCR here is the Office of the Code Reviser,
  not optical character recognition. #748 may extract text from PDFs, and the two must not be
  confused.

**Two Source slugs,** one per feed: `usa_wa_ocr_statute` and `usa_wa_ocr_code`. They differ in
cadence (the RCW changes a few times a year, the WAC with each twice-monthly WSR issue) and in
coverage. Resource ids carry the code, so keys never collide across sources:

| Resource | Statute | Code |
|---|---|---|
| publish-info | `rcw-publish` | `wac-publish` |
| root listing | `rcw-root` | `wac-root` |
| title listing | `rcw-title:<title>` | `wac-title:<title>` |
| title digest | `rcw-title-digest:<title>` | `wac-title-digest:<title>` |
| chapter digest | `rcw-digest:<chapter>` | `wac-digest:<chapter>` |
| chapter listing (P2) | `rcw-chapter:<chapter>` | `wac-chapter:<chapter>` |
| section file (P2) | `rcw-section:<cite>` | `wac-section:<cite>` |

## P1: the MVP index

### Dataset contracts

Eight datasets, conformed tier, each at schema `1.0.0`. They are unpartitioned: the
`statute_`/`code_` split already divides them.

**`statute_sections`** / **`code_sections`**: one row per section listed in the current code.

| Column | Type | Meaning |
|---|---|---|
| `section_key` | text, key | `rcw:69.50.4011` / `wac:314-55-083` |
| `chapter_key` | text | `rcw:69.50` |
| `title_key` | text | `rcw:69` |
| `cite` | text | `69.50.4011`, `62A.1-101`, as the digest prints it |
| `caption` | text | `Definitions.` (one space for each run of whitespace, and the `—` kept) |
| `ordinal` | integer | its place in the chapter digest, from 1. Legal order, which no numeric sort gives (`.401` < `.4011` < `.402`) |
| `currency_date` | date | the currency date of the complete snapshot this row belongs to (§ Snapshots) |
| `wire_currency_date` | date | the currency date of the publication whose digest wire this row was read from: `currency_date`, except on a chapter that fell back to an older wire (§ How the gates apply; owner, 2026-12-22) |
| `source_url` | text | the chapter digest's `lawfilesext` URL: a citation |

**Only current sections are listed.** If a digest's list also shows a section as `Repealed.`,
`Expired.`, `Decodified.` or `Recodified as …`, that row is left out of `*_sections`. It is
counted, and staging keeps it for P3. Observo's list of real cites, the row counts and the
`min_rows` floors all depend on this. This follows from D2; the spec makes the call.

**`statute_chapters`** / **`code_chapters`**

| Column | Type | Meaning |
|---|---|---|
| `chapter_key` | text, key | `rcw:15.140` |
| `title_key` | text | `rcw:15` |
| `chapter` | text | `15.140` |
| `caption` | text | `HEMP PRODUCTION`, as printed |
| `section_count` | integer | rows in `*_sections` for this chapter |
| `digest_modified` | timestamp | the digest's HTTP `Last-Modified`, UTC (exact, unlike the listing's local-time text) |
| `currency_date` | date | as above |
| `wire_currency_date` | date | as above |
| `source_url` | text | the digest's URL |
| `wire_sha256` | text | the raw object the row was read from (PR B review: `resource_id` resolves to the newest wire, which an older snapshot didn't read) |

A chapter that is still listed but has no current sections (every section repealed, say) is
published with `section_count` 0. It doesn't count as a failed parse.

**`statute_titles`** / **`code_titles`**

| Column | Type | Meaning |
|---|---|---|
| `title_key` | text, key | `rcw:9A` |
| `title` | text | `9A` |
| `caption` | text | the title's name, from the title's digest (`AGRICULTURE AND MARKETING`) |
| `chapter_count` | integer | rows in `*_chapters` for this title |
| `currency_date` | date | as above |
| `source_url` | text | the title digest's URL |
| `wire_sha256` | text | as on chapters |

A section's wire is its chapter's (`chapter_key` → `wire_sha256`). A title's `caption`,
`source_url` and `wire_sha256` are null when its listing names no title digest, or the
digest answered 404 in two runs. Every dataset also carries `source` and `resource_id`, the raw
resource a row was read from, as the catalog's other conformed datasets do (#313).

**`statute_publications`** / **`code_publications`**: one row per currency date ever observed.

| Column | Type | Meaning |
|---|---|---|
| `currency_date` | date, key | the publication |
| `wsr_issue` | text | `code_publications` only: `26-24` |
| `first_seen` | timestamp | the first recorded fetch that showed it |
| `last_modified` | timestamp | the publish-info file's HTTP `Last-Modified` at that fetch |

**How the gates apply.** These are the publisher's standing gates, unchanged:

- `min_rows` is set from the first measured counts, less a margin, by the builder.
- The 10% shrink window holds a broken parse.
- **Parse failures never delete a chapter, and never hold the rest of the nightly** (the spec's
  call). A failed nightly build aborts every publish, bills and legislators included, and one
  odd WAC chapter must not cost those.
  - Staging uses each chapter's **newest wire that parses**. The raw store keeps the earlier
    ones.
  - A newest wire that doesn't parse is anything the parser can't read as a digest: no chapter
    caption and no rows of any kind. It is counted, and it degrades the nightly after publish,
    so `OnFailure=` emails.
  - **A chapter that has never parsed** (one that first appears after the backfill in a shape the
    parser can't read, say) is left out of the snapshot. It is counted, and it degrades the
    nightly after publish. It never fails the build, and it doesn't hold the snapshot
    incomplete.
  - **The build fails only when a chapter in the previous published snapshot has no parseable
    wire left.** That can happen only if the raw store lost its wires. It is the CR 57 case:
    absence would silently delete facts. As built (#761 PR D), a conformed-tier dbt test
    compares the catalog's last `*_chapters` with the staged snapshot. A chapter that left for
    another reason never fails the build. It warns for a night if its title's digest stopped
    naming it, its whole title left, or its title's digest can't say; one that its title's
    listing and digest both stopped naming is counted. A snapshot older than the published one
    warns too, and so does a published chapter whose page came back with no rows.
  - **A chapter page cut short** (no closing `</html>`) reads as a shorter chapter, so it counts
    as one that doesn't parse (#761 PR D).
  - **A chapter answered 404, or left out of its title's listing, whose title's digest lists it
    as current** falls back the same way, and warns (#761 PR D). A `Repealed.` row, or one that fits no shape, doesn't count: an old
    page must not publish repealed law.
  - A chapter whose digest hasn't been fetched yet is not a failure. It is outside the snapshot
    (§ Snapshots).
- **The P1 datasets enter `PUBLISHED_DATASETS` only once the backfill's first snapshot is
  complete.** So the backfill nights publish nothing for them.

### Snapshots

The WAC republishes twice a month, so a currency date can move partway through the backfill
or a refresh. **A published version is always one complete snapshot at a single currency
date** (the spec's call).

- **When a wire belongs to a snapshot.** Each digest wire, title or chapter, belongs to the
  newest publish-info wire fetched before it.
- **When a snapshot is complete.** A code's snapshot at currency date D is complete once every
  title and every chapter listed after D's publish-info wire has a digest wire fetched after it,
  or one confirmed unchanged after it.
  - **Until directory dates are proven** (§ Harvest and refresh), only a 304 or a re-fetch
    confirms a digest unchanged.
  - Once the two-refresh check proves them for a code, a listing date that hasn't moved
    confirms it too.
  - Chapters that have never parsed are excluded (§ Dataset contracts).
- **Which chapters are in the code.** A chapter its title's digest doesn't name is **not in the
  code**: a leftover (operator, 2026-12-22, #761 PR C). The file server keeps the directory of
  a chapter that left, so the listing alone would hold the snapshot for a 404, or publish an
  old page as current law. On 2026-12-22 the RCW listed seven: 35.66, 42.17A, 42.62, 47.29,
  77.110, 82.48A and 82.70.
  - A leftover isn't asked for, isn't built and doesn't warn. It is counted: `leftover` in the
    harvest's summary, and `status = 'leftover'` in staging.
  - **So is a chapter its title's digest says left.** A WAC title's page ends in "DISPOSITION OF
    CHAPTERS FORMERLY CODIFIED IN THIS TITLE", where each repealed chapter has a heading of its
    own (`Chapter 98-08`). A chapter headed there, and named nowhere above it, is a leftover.
    Measured 2026-12-24: 133 of the WAC's listed chapters, in 44 titles; the first 58 asked for
    were all 404s. With 460-33A, which its title's page names nowhere, the WAC lists 134.
    - Named above it, in a row that read or not, the chapter is in the code: 162-28, 220-120 and
      388-71 are numbers used again.
    - The heading decides even where the chapter's directory is newer than the page (eight, by
      up to 66 minutes).
    - Titles 98, 170 and 465 have no current chapter. A page that lists none is believed only
      where it heads every listed chapter; otherwise its current list may be what's missing.
  - The listing still decides where the title digest is missing, unreadable, older than the
    publication, another title's, or cut short (every digest held ends in `</html>`). Where one is
    held and can't decide, or a title's listing names chapters and no digest,
    `ocr_titles_undecided` warns.
  - A page's silence about a chapter decides only where its current list names another listed
    chapter, and the chapter's directory is no newer than the title digest's: the server may
    write a new chapter first. All seven above were months older.
  - Otherwise a chapter named anywhere on the title digest's page counts as named, even in a
    retired row or one the parser can't read. So a chapter the digest names and the server 404s
    warns: `fell-back` where the digest lists it as current and an older page is held (§ How the
    gates apply), else `absent`.
  - A chapter the digest lists as current and the title's listing doesn't name has no file to
    ask for. It holds nothing incomplete, falls back to a page held, and warns (#761 PR D).
  - Measured on every RCW digest (2026-12-22) and every WAC title digest (2026-12-24).
    Re-measure once the WAC's chapter digests are all held.
- **What builds.** The conformed models build each code from its newest complete snapshot. The
  previous snapshot stands until the next one completes.
- **A move mid-way.** When the currency date moves mid-backfill, the backfill re-lists and
  re-fetches what moved before it declares the snapshot complete.
- **What `currency_date` means** on every row: the snapshot's currency date. P2 assigns
  `first_currency_date` the same way, so a git commit never mixes two publications.
- **A chapter that fell back** keeps its newest wire that parses, from an older publication,
  and says so: `wire_currency_date` on its chapter and section rows names that publication
  (owner, 2026-12-22, #761 PR B).

### Harvest and refresh

- **The backfill, once.** A paced job (`ocrfiles-backfill`, on its own timer, like the
  legislation backfill) runs in this order:
  1. both codes' publish-info and root listings;
  2. every title listing and title digest;
  3. every chapter digest.

  It is resumable, records every fetch with `record_fetch`, and stops at a per-run request cap.
  Its timer is disabled once every chapter has an ok wire.
- **The refresh, each night.** It is a stage of the nightly harvest:
  - a conditional GET of each publish-info file, which is usually a 304;
  - when a currency date or `ETag` moves: that code's root and title listings, then the digest of
    every title and every chapter that is new or whose directory date moved;
  - **until directory dates are proven:** a conditional GET for every other title and chapter
    digest of that code, which is what completes the snapshot (§ Snapshots);
  - a title or chapter that disappears is retracted by absence;
  - **the WAC's work goes before the RCW's** (#792): its next publication can come in seven days, and
    a sweep takes six nights;
  - both codes are probed every night, though the WAC's updates have a calendar
    ([audit](../research/2026-12-29-wsr-calendar-audit.md)): one can come a week early. The calendar
    raises an alarm when one is a week late.
- **Checking the directory dates.** It isn't yet shown whether a directory's date moves when only
  a file inside it changes. So the conditional sweep above runs at every currency change, and
  its results are compared with the listing dates:
  - If the first **two** currency changes find no changed digest that the listing dates missed,
    the dates are proven for that code. The sweep stops, and an unmoved listing date confirms a
    digest unchanged.
  - If either finds one, the refresh stays sweep-based for that code. For the WAC that is about
    3,060 conditional GETs per issue (228 titles and about 2,830 chapters).
  - Either way, the result goes in a coverage claim.
- **Validators and 304s** (the spec's call). Each fetch stores its response's `ETag` and
  `Last-Modified` in the raw store's existing entry `extra`, so `clearinghouse_core` doesn't
  change.
  - A 304 is recorded as a `skipped` entry with `extra={"not_modified": true, …}`, which
    keeps the previous body as the newest ok wire.
  - The harvest's landed-vs-attempted outage count treats a 304 as landed. Two 304s are a quiet
    day, not an outage.
  - `digest_modified` and `*_publications.last_modified` read these headers.
- **Coverage claims.** Each slug declares `index` and `currency`, both `verified` at the audit
  date. The fixtures confirmed both codes' shapes (audit, fixtures 9–10).

## Network budget and timing

**P1's backfill.** The owner approved this budget on 2026-12-22. Any other bulk fetch needs its
own approval.

| Step | Statute | Code | Total |
|---|---|---|---|
| publish-info | 1 | 1 | 2 |
| root listing | 1 | 1 | 2 |
| title listings | 101 | 228 | 329 |
| title digests | 101 | 228 | 329 |
| chapter digests | ~2,785 | ~2,830 | ~5,615 |
| **Total** | **~2,989** | **~3,288** | **~6,277** |

- That is about 1 h 45 min at 1 request a second. With a cap of 1,600 requests a run, it takes
  four nights.
- Each digest is about 10 KB, about 60 MB in all, into the raw store.

**Recurring.**

- **Each day:** 2 conditional GETs.
- **Per RCW publication** (a few a year): about 102 listings, plus the title and chapter
  digests that changed.
- **Per WAC issue** (24 a year): about 229 listings, plus the title and chapter digests that
  changed.
- **Until directory dates are proven** (at least the first two changes of each code): add a
  conditional GET for every other digest, about 2,890 for the RCW and 3,060 for the WAC
  (§ Harvest and refresh).

**The calendar** (session mode, owner 2026-12-11):

- **Session: 2027-01-11 → 04-25. No historical fetches.**
  - P1 and P2 fetch current state, which session doesn't forbid.
  - P5's archive fetches are historical, so they never run in session.
- **The freeze: 2027-01-08 → 01-14. No history-changing publish.**
  - The P1 datasets' **first publish** never lands in that window.
  - After the first publish, a routine currency refresh publishes as usual: it changes the current
    state of new datasets, not history. In the freeze itself the refresh lists a moved code
    and asks for no digest (`HOLDS`, #792), so no sweep ends inside it, and the section-text harvest
    still learns what to copy.
- **P1's backfill:** approved 2026-12-22 for **2026-12-28 → 01-07**, if the P1 build has
  shipped by then. Otherwise after 01-14.
- **P2's bulk text fetch:** about one GET per section, the count measured by P1. It runs **after
  2027-04-25** unless the owner says otherwise. During session, `lawfilesext` serves the
  public every bill document, and tens of thousands of extra requests there aren't worth the
  months they would save.
  - **The WAC's, now** (owner, 2026-12-29, #762): the WAC changes twice a month and each
    publication overwrites the last, so every one missed is lost. It starts before the session, and
    each publication's changes are fetched through it: current state, not history.
  - **The RCW's, straight after it** (owner, 2026-12-29): under the same daily cap, ending about the
    day the session opens. Its pages print the effective dates the index lacks.

## P2: text and the versions manifest

**The harvest.** For each chapter that is new or changed:

1. its chapter listing (`rcw-chapter:<chapter>`);
2. every section file whose listing entry is new or has a newer date (`rcw-section:<cite>`).

The first run fetches them all. Article markers (`*999`) are skipped.

**Built for both codes** (#762, `section_text/`; audit:
[2026-12-29](../research/2026-12-29-section-text-audit.md)). Two rules the audit added:

- a listed date is read at the UTC offset in force when the listing was asked for;
- until directory dates are proven, every chapter is listed once a publication, changed or not.

Normalization and the versions datasets are still to build. The RCW's files were audited the same
day: one file per cite holds every version in force, with the effective dates the index lacks. So
one page can be several texts, which normalization has to split.

**The bytes.**

- Section HTML lands in the **text store** (`text/`, content-addressed and compressed), not in
  `raw/`. The nightly backup job copies it to the text bucket. Listings stay in the raw store.
- That is **#748's decision** (owner, 2026-12-22;
  [design](2026-12-22-preserved-text-design.md)), so all preserved text has one home: bills,
  amendments and sections.

**Normalization** is one pure, versioned function, `normalizer_version`:

- It turns raw section HTML into UTF-8 plain text.
- It keeps paragraph and subsection breaks and the trailing notes, and interprets nothing.
- Its output is content-addressed beside the raw bytes, and written by one writer (#357).
- A new normalizer version re-derives every text, never in place.

**`statute_section_versions`** / **`code_section_versions`**: one row per section per
**unbroken run of publications** with the same normalized text. A text that comes back (A → B
→ A) gets a second row, so **at most one row covers a section on any date**. Only the current
normalizer's rows are published. A new normalizer version re-mints the dataset as a version bump
(#385), never two versions side by side (the spec's call).

| Column | Meaning |
|---|---|
| `section_key` | as P1. Key: (`section_key`, `first_currency_date`) |
| `text_sha256` | the normalized text's address |
| `raw_sha256` | the raw HTML it came from |
| `normalizer_version` | which normalizer made it |
| `first_currency_date` | the first publication this text was current in |
| `last_currency_date` | the last one. Null while current |
| `text_uri`, `raw_uri` | where the bytes are, in #748's form |
| `text_bytes` | size |

**What the git project consumes.** This is the contract this service promises it:

- **Commits:** one per row of `*_publications`, in currency-date order.
- **The tree at date D:** every `*_section_versions` row whose first-to-last span covers D, at
  the path `<code>/<title>/<chapter>/<cite>`, holding that row's text.
- **Moves:** P3's lineage rows become `git mv`.
- **Commit messages:** P4's links (the session laws and bills behind a change) fill them.
- **History:** it starts at P2's first complete snapshot. Publications before it have no text,
  and the git project skips them. `*_publications` keeps them as the record of currency.
  P5 may extend the history backward.

**Dependency on #748.** `raw_uri` and `text_uri` take #748's form, decided 2026-12-22:
`gs://co-gcs-usa-wa-text/text/<source>/objects/<aa>/<sha256>`
([design § For later issues](2026-12-22-preserved-text-design.md#for-later-issues)). An outside
consumer reads the bucket with read-only access, so the fallback to approach B (§ Approaches) isn't
needed. P2's build waits for #748's text store and upload.

## Later phases

- **P3, status and lineage.**
  - **The WAC's dispositions are already in P1's wires.** Each WAC chapter digest ends in
    `DISPOSITION OF SECTIONS FORMERLY CODIFIED IN THIS TITLE`, and each former section there has
    its history note and `Repealed by WSR …` (audit, fixture 10).
  - **The RCW's are not in the chapter digest:** 69.50's has none. P3 starts with a small
    recorded audit of where the RCW records them (a section stub, the title digest, or the
    archive), using one known repealed or recodified section.
  - Then:
  - `*_section_dispositions` and `*_section_lineage` (§ Entities), built from the digests'
    disposition tables and the P2 text's notes;
  - never merges.
- **P4, links from the text.** Sections normally end in notes; those are the sources.
  - An RCW section ends in its **history note** (`[2019 c 158 s 2.]`). That gives
    `statute_section_session_laws`: section → session law (year, chapter, section). WSL's
    `SessionLawService` then gives session law → bill, joining `bill_versions` (#28).
  - A WAC section ends in its **statutory authority** and **WSR filing** notes. They give
    `code_section_authorities` (WAC section → RCW section or chapter) and `code_section_filings`
    (WAC section → WSR filing number, for the WSR workstream).
  - Cross-references in the text (`RCW 69.50.101`, `chapter 15.140 RCW`) give
    `statute_citations` and `code_citations`, with character spans.
  - These note formats are expected from the published codes, but no section text was read in
    the audit. P4 starts by measuring them on P2's text.
- **P5, archive history.** `RCWArchive/<year>` and `WACArchive/<year>` hold yearly digests, and
  section text as PDF.
  - The issue decides the depth (D3) and whether lossy PDF text is worth a git history before
    P2's start.
  - Its fetches are historical, so they never run 01-11 → 04-25.
- **P6, bill and amendment branches.** The amendatory sections of a bill's text (#748) shown
  as proposed section text: a "what would this bill change" view, and the git project's
  branches. It is the hardest phase, and research comes first.
- **P7, WAC → agency.** Each WAC title's adopting agency, joined to `organizations` through the
  registry. Its source (title captions or headings) needs a small audit.
- **WSR (D4).** The Register's issues and filings: its own workstream and design, linked to
  WAC sections through P4's `code_section_filings`.

## Approaches considered

**Layering**

1. **A subpackage of the legislature adapter: chosen.** It shares one limiter with #748 by
   import, and `leg_documents` already shares a host limiter this way.
2. **A new adapter, `usa-wa-adapter-rcw`, as the 2026-05-25 MVP design planned.** Sharing a
   limiter with #748 would need a peer import, which is forbidden, or a host-keyed limiter
   registry in Layer 1. The registry would be in-process too, so it would buy no real sharing
   between units.

**Identity**

1. **Structural keys: chosen (D2).** The cite is the legal identity, and a renumbering is a new
   cite by law.
2. **Registered kinds, as `bill_version` is.** That costs a registrar pass and a crosswalk for
   no identity the cite doesn't already give, and it would tempt merging a renumbered section
   into its predecessor.

**Delivering text to the git project**

- **A. A manifest dataset, with the bytes stored once: chosen.** One storage plan for all
  preserved text, shared with #748. The consumer needs read access to that store.
- **B. Text inline in a dataset partitioned by title.** It needs nothing but the catalog. But
  it costs hundreds of MB of multi-line CSV, a second home for preserved text, and frequent
  re-mints of large WAC files. It is the fallback if #748's store proves awkward for a consumer.
- **C. This service builds the git repository.** Rejected: it would be a second writer outside
  the publication contract, and the owner placed the repository in a separate project.

## Who is told

- **Observo:**
  - It hears the P1 dataset names, keys, columns and currency once this spec is approved, so
    its v1 list can match the shape and later be replaced by the dataset.
  - It is told again when P1 first publishes.
  - Each post needs the owner's consent.
- **power-map:** not notified, since no PM consumer has asked. The owner can decide otherwise.
- **#748:** the `ocrfiles` transport, limiter and knob are its to import (§ For #748).

## For #748

- **Import `ocrfiles.transport`** (its client and `ocrfiles_limiter()`). Don't build a second
  limiter for `lawfilesext`.
- **Rewrite `http://` to `https://`** before sending. The transport does this, which halves
  #719's measured cost.
- **Schedule apart** from the `ocrfiles` units. The limiter is in-process.
- **P2's section text follows #748's storage decision** (GCS directly, or the raw store
  mirrored to GCS), so decide it for sections too.
- **Validators exist on this host's files** (`ETag`, `Last-Modified`), at least on the
  publish-info files, the chapter digests and the archive files. Use conditional GETs.

## For #752

- **Confirmed:** the publish-info currency dates and the WAC issue, the padded directory names,
  title 15's two chapters, and 69.50's 133 sections.
- **Added:**
  - The chapter file is the chapter's digest, with captions. So a section index with captions
    costs one GET per chapter, the same as #752's estimate. Title captions add one GET per title.
  - Chapter listings carry six `*999` article markers in 69.50, which are not sections.
  - Every digest link points to `app.leg.wa.gov`.

## P1's fixtures (recorded)

The owner approved the first five GETs with the spec, and they were recorded on 2026-12-21
(audit, findings 6–10). They are under `docs/research/cassettes/754/`, and the build copies
them into the package's test cassettes rather than asking again.

1. `lawfilesext`'s `robots.txt`: still 404;
2. a WAC title listing (title 314);
3. a WAC chapter digest (314-55), with its dispositions block;
4. the 69.50 digest: article headings and a `NOTES:` block, no dispositions;
5. a title digest (title 15): the title's caption and its chapters;
6. the RCW root listing (`RCW/`), recorded on 2026-12-22 with the owner's OK: 101 title
   directories plus an `Images/` directory that is not a title, and lettered titles padded
   differently (`RCW   9A TITLE`; audit, finding 11).

With the six earlier recordings, the P1 parsers have a fixture for every wire they read. The
WAC root listing has the same shape and is not recorded; P1's first harvest fetches it anyway.

## Left to the builder

- **Names:** module and staging-model names inside the layout above.
- **Numbers:** the per-run request cap, the retry and backoff values (the caucus transport's
  pattern), and the `min_rows` floors.
- **Whether a staging table is published.** The default is not.
- **The lock** that serializes the `ocrfiles` jobs and #748's, should they ever share a night.

## Known limits

- **One WAC title and one WAC digest were read.** Other WAC titles may differ. The build
  counts any digest its parser can't read (§ Dataset contracts).
- **Directory dates:** unproven as a change signal. The first two refreshes measure them.
- **Section text and its notes are unread, and so is wherever the RCW records a repealed
  section.** P2, P3 and P4 each start by measuring them.
- **Archive depth and format** (beyond one 2026 chapter file) are P5's audit.
- **The listing's local times** carry no zone. P1 publishes the digests' HTTP `Last-Modified`
  (UTC) instead, and uses listing dates only to detect change.
