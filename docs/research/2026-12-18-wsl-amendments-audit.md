# WSL `AmendmentService`: identity, lifecycle, sponsor join and text size (#719)

This is a read-only audit of the Washington State Legislature's `AmendmentService`, done before
anything is built on it
([ARCHITECTURE.md § Audit before you build](../ARCHITECTURE.md#audit-before-you-build)).
It is step 1 of #719, session-mode domain 5 of epic #642. It answers the six questions in
[#719](https://github.com/CannObserv/usa-wa/issues/719), and a seventh the owner added at the
[checkpoint](https://github.com/CannObserv/usa-wa/issues/719#issuecomment-7845489938) (Q7:
is `LegislativeDocumentService` a second path?), read with the
[pre-flight](https://github.com/CannObserv/usa-wa/issues/719#issuecomment-7818619369) and the
[corrections](https://github.com/CannObserv/usa-wa/issues/719#issuecomment-7845387080) posted
before the build. #641 already measured Q1 and Q5
([its For #719](2026-12-13-wsl-legislation-audit.md#for-719)); they are reconciled here, not
re-measured.

**Audited 2026-12-18, offline.** Q1–Q5 read the 24 `research:641:amd_get_amendments_<year>`
recordings that #728 imported into the raw store (2003 → 2026, 36,134 rows). That took 0 WSL
calls. The joins read the prod `data/pipeline.duckdb` of the 12-18 nightly, read-only.
Q6 made **12 requests to `lawfilesext.leg.wa.gov`**, 15:42–15:43Z: six GETs, 3 s apart, each
answered by a redirect from `http://` to `https://`
([`cassettes/719/LEDGER.tsv`](cassettes/719/LEDGER.tsv)). Q7 made **7 WSL calls**, 17:16Z,
through the production limiter under #641's guards. Every request was recorded with vcrpy.
The only raw-store write is the #728 import of Q7's four oversize bodies
(`research:719:<name>`, [`cassettes/719/OVERSIZE.tsv`](cassettes/719/OVERSIZE.tsv)). There were
no database writes. **All 19 requests sent `usa-wa-research/1.0 (+…/issues/719)` as their
User-Agent**, #641's harness value, against
[COMMANDS.md § VCR cassettes](../COMMANDS.md)' generic-agent rule. The scripts now send a
generic one.

## Verdict

- **The key is structural: `(year, name, floor_number, ordinal)`.** `Name` alone repeats, but
  after 13 exact duplicate rows collapse, `(year, Name, FloorNumber)` is unique for every row
  except 42 conference-report pairs. For those, `ordinal` separates the two chambers' rows. The
  registry needs no new kind (see [D1](#d1-identity)).
- **A row is one floor offering's current state, not a history.** It has one `FloorAction`, one
  `FloorActionDate` and no list. The vocabulary is open: 30 trimmed values, one of them
  free text. Publish it trimmed and opaque. Whether a row changes in place between reads needs two
  live reads of a session year, so it waits for 2027.
- **The sponsor joins without a fuzzy match.**
  - **Floor amendments with a chamber:** 29,217 of 29,227 resolve to one member. The member's
    `last_name`, or `<last_name>, <first initial>.`, is built from our own columns. The 10
    refusals are 2007–08 House "Sullivan": two Sullivans sat in the House then, and the wire
    uses the bare name for one of them.
  - **Committees:** 2,152 of 2,677 resolve by `(biennium, name)`. 525 are ambiguous, because
    both chambers have a `Transportation` committee. The wire's chamber is null on those rows,
    but the document list's `Type` gives it (Q7): in 2025-26 it decides all 366
    committee-sponsored rows, the 66 ambiguous ones included.
- **The bill join is complete**, given #28's backfill: 36,128 of 36,134 rows join
  `bill_versions` on `(biennium, BillId)`. The 6 misses are 2021's `HR 4602`, a resolution.
  It is never introduced:
  - WSL's `ByYear` lists skip the number.
  - Its 6 floor amendments target pages 15–26 and none has a floor action.
  - 2021-22's bill-document list (`research:719:ldoc_all_2021-22_bills`, 12-19, one call)
    holds an untitled original text, `4602-.htm`, created 01-27. That is two days before
    `HR 4605` renewed the temporary House rules (also `HR 4600` and `4608`); permanent rules
    came as `HR 4610` on 02-25. So a rules draft is likely, though nothing names it.
  - 2025's unlisted `HR 4606` has the same shape: untitled, created 54 minutes before
    `EHR 4607`, the permanent rules.
  - The list also explains 2021's other gap. `HR 4604` is "Black history month", created 7
    minutes after `HR 4603` of the same title: a duplicate, never introduced.

  Unlisted numbers are a WSL trait, and the pipeline loses none of them: the `ByYear` lists
  skip 32 House resolution numbers in 1993–2026, and `bill_versions` has the same 32 gaps.
  An engrossed resolution (`EHR`) is not a gap. 2025-26's document list holds an
  original-bill text for 5 such numbers, all resolutions: `HCR 4408`, `HR 4606`, `SR 8612`,
  `SR 8647` and `SR 8671`. A text or amendment can therefore name a number with no version
  (for #748).
- **The nightly reads the current year only** (owner, 12-18, D3). An odd year's rows do change
  in the even year, but almost all of it is January housekeeping: 467 of 492 such rows become
  `NOT CONSIDERED`, in volume only in 2017-18 and 2023-24. The published odd year keeps the
  action it had on 12-31 (see [Known limits](#known-limits)).
- **Text: the URLs are citations, and the text is preserved too** (owner, 12-18). One
  amendment's text is 8–22 KB as HTM and 5–30 KB as PDF. Bill text joins it. Moving the bytes
  to GCS and referencing them is a plan of its own (Q6, Q7), outside this build.
- **`LegislativeDocumentService` is a second path, but to the documents, not the lifecycle**
  (Q7). Its `Amendments` class answers from **1991-92**, 12 years below `GetAmendments`, and in
  2025-26 it names exactly the same 4,051 documents. Its action and sponsor are free text only.
  Its structured `Type` gives each amendment's chamber, and its create and modify dates are what
  a text archive needs.

## Method

- **The rows.** Each recording is a SOAP envelope. Each `Amendment` element's children were read
  as text. An absent element and an empty one both count as null, and values are trimmed. No
  `xsi:nil` occurs. Counts after the exact-duplicate collapse are marked "after collapse".
- **The joins.** The joins used these tables in the prod `pipeline.duckdb` of the 12-18 nightly,
  read-only:
  - `stg_wsl_sponsors`: 2,965 rows, 1991-92 → 2027-28;
  - `stg_wsl_committees`;
  - `person_crosswalk`: 4,662 keys;
  - `org_crosswalk`: 220 keys;
  - `bill_versions`: 103,856 keys.

  The year maps to its biennium (2025 and 2026 → `2025-26`).
- **No parse keys on an upstream string.** `Name`'s tokens (`AMH`, `CONF`, `ENGR`) and the
  `HOUSE`/`SENATE` words in a conference row's `FloorAction` are counted here, to describe the
  data. No proposed rule reads them.
- **The scripts** are outside git, at `/home/exedev/usa-wa-research/719/scripts/`. They replay
  from the raw store and the cassettes.
- **The recordings** are under [`cassettes/719/`](cassettes/719/), one request each:
  - Q6's 12. `<year>_<format>_redirect.yaml` holds the 301, and `<year>_<format>.yaml` the
    document. The two-request cassettes the script replays are kept beside the scripts.
  - Q7's three class lists. Its four document lists are over the 256 K ceiling: they are in
    `OVERSIZE.tsv` and imported into the raw store.

## Q1: coverage floor (from #641)

The same 24 recordings give #641's per-year counts exactly: 1,365 in 2003 → 1,841 in 2026,
36,134 in all. One odd-year call covers the regular session and every special session: 2013 holds
`Regular`, `1st`, `2nd` and `3rd Special`. `LegislativeSession`'s year always equals the call's
year. 2001 and 2002 answer empty, with no fault.

## Q2: identity

| Candidate key | Repeating groups | Rows in them |
|---|---|---|
| `(year, Name)` | 66 | 132 |
| `(year, Name, FloorNumber)` | 55 | 110 |
| `(year, Name, FloorNumber)` after collapse | **42** | **84**, all `AMC … CONF` |
| `(year, Agency, FloorNumber)` | 87 | 7,069: `FloorNumber` 0 repeats |
| `(year, HtmUrl)` | 71 | 146 |

- **13 rows are exact duplicates** of another row in the same call, after nulls are normalised:
  3 in 2005, 3 in 2011, 4 in 2012 and 1 in 2014 (committee rows), and 1 each in 2008 and 2022
  (floor rows). They carry nothing, so they collapse.
- **The 42 residual pairs are conference reports.** One `Name`, `FloorNumber` 0 and `Agency` null.
  Each chamber's action is a row of its own (`HOUSE ADOPTED` and `SENATE ADOPTED`), and in 7
  pairs one side has no action yet. The chamber is only in `FloorAction`'s text. **`ordinal`** is
  the row's 1-based place in its `(year, Name, FloorNumber)` group, sorted by
  `(floor_action_date, floor_action)` with nulls last. It is 1 for every other row.
  - Not the wire's order: the wire is sorted by `FloorNumber` descending in all three years
    checked (2003, 2015, 2026), and every pair ties at 0.
  - Not the chamber word: that would be a parse of an upstream string.
- **A floor `Name` can repeat with a new `FloorNumber`.** This happens 11 times after collapse:
  an amendment withdrawn and offered again under a new number. The sponsor can differ, as with
  2003's `2147-S AMH SCHU MORR 7`, which Cox and Schual-Berke each offered. So the floor number is
  part of the key, and a `Name` is not one amendment's identity.
- **The year belongs in the key, not the biennium.** Two names occur in both years of a
  biennium. `4018 AMS AG S2814.1` has `FloorNumber` 0 in 2003 and again in 2004.
- **`FloorNumber` is assigned when an amendment is filed, not when it is acted on.** 3,851 floor
  rows hold a number and no action. Floor rows with 0 are engrossing amendments: 536 of 569 are
  `ENGR` by their `Name`, and 530 are `ADOPTED AND ENGROSSED`.
  - Whether a number can change between reads is unmeasured. Q3's two 2027 reads measure it with
    the snapshot question.
- **Registered or structural?** Every key column is an upstream value, so the key is structural.
  Nothing yet refers to an amendment from elsewhere: roll calls are parked, and #67's
  `DoPassWithAmendments` is a committee-action flag. Registering would add a registrar pass and a
  `registry_coverage` gate for about 36,100 entities, and 1,800–2,300 more a year. See
  [D1](#d1-identity).

## Q3: lifecycle

`FloorAction` after trimming, across all 24 years after collapse (36,121 rows):

| Value | Rows | | Value | Rows |
|---|---|---|---|---|
| `ADOPTED` | 11,394 | | `SCOPE AND OBJECT` | 164 |
| `NOT ADOPTED` | 6,251 | | `LAID ON TABLE` | 121 |
| null | 5,070 | | `RULED BEYOND SCOPE` | 37 |
| `WITHDRAWN` | 4,323 | | `SCOPED` | 36 |
| `NOT CONSIDERED` | 3,864 | | `SENATE ADOPTED` | 35 |
| `FAILED` | 1,256 | | `HOUSE ADOPTED` | 31 |
| `ADOPTED AS AMENDED` | 1,158 | | `ADOPTED WITH AMENDMENTS` | 7 |
| `PULLED` | 809 | | 12 others | 1–3 each |
| `OUT OF ORDER` | 795 | | | |
| `ADOPTED AND ENGROSSED` | 753 | | | |

- **The vocabulary is open.** `ADOPTED AND ENGROSSED` arrives with and without a trailing space
  (438 and 316 rows before trimming), there is one `Adopted`, and one value is free text
  (`ADOPTED AND ENGROSSED IN PART WITH AMD #312 & #349`). A closed outcome enum would need a
  mapping keyed on these strings. So publish `floor_action` trimmed and opaque, and let a dbt
  `warn` list values never seen before.
- **`FloorActionDate`** uses `0001-01-01T00:00:00` for none. That is 5,327 rows after collapse:
  5,068 with no action, and 259 with an action and no date. It carries a time of day in 2007–2015
  (5,555 rows), and midnight otherwise. So it is a timestamp, null for the sentinel.
- **`Type`** is `Floor` (29,691) or `Committee` (6,443). `Agency` is null on every `Committee`
  row and on 463 `Floor` rows. `Agency` is the chamber of the floor where the amendment was
  offered.
- **Snapshot or history?** One row has one current action. The question is whether WSL rewrites
  the row in place as the action changes, or adds a row for each action. That needs two reads of a
  live year. A closed year must not be fetched again to test it. **The first chance is 2027**: the
  nightly keeps every year-call's wire, so two consecutive in-session nights answer it from the
  raw store. Until then the dataset is a nightly snapshot, and the history is the raw store's
  sequence of wires.
- **A row changes after its year ends, but only in an odd year.** 492 rows of odd-year calls
  carry an action dated in the next year (2017: 216, 2023: 260, 2007: 10, and 6 others). No
  even-year row does. These are odd-year bills acted on in the second year of the biennium, and
  the odd year's call reports them.

## Q4: the sponsor join

`SponsorName` is null on 4,217 rows after collapse (3,887 `Committee`, 330 `Floor`). That is the
wire having no sponsor, not a refusal. On the other rows, the chamber decides which crosswalk is
asked.

**People** (the 29,227 rows with an `Agency`). The candidates are `stg_wsl_sponsors` rows of the
same `(biennium, agency)`. A row matches when `SponsorName` equals one of two forms, both built
from our own columns:

- `last_name`;
- `last_name + ", " + first_name[0] + "."`, the wire's form for a namesake in the same chamber
  (`Wilson, L.`, `Hunt, S.`, `Sheldon, T.`).

| Outcome | Rows |
|---|---|
| one member | **29,217** |
| ambiguous (refused) | **10**: 2007–08 House `Sullivan` (Pat Sullivan and Brian Sullivan; the wire writes Brian as `Sullivan, B.`) |
| no member (refused) | **0** |

All 29,217 resolved member ids are in `person_crosswalk`, none tombstoned. With `last_name`
alone, 338 of these rows go unmatched. The second form is what closes them.

**Committees** (the 2,677 rows with no `Agency` that carry a `SponsorName`: 2,545 `Committee` and
132 `Floor`). Every one names a committee, never a person. The candidates are
`stg_wsl_committees` rows of the same biennium, either chamber, matched on `name` exactly.

| Outcome | Rows |
|---|---|
| one committee | **2,152**, every one in `org_crosswalk`, none tombstoned |
| ambiguous (refused) | **525**: the name exists in both chambers that biennium (`Transportation` in every biennium from 2005-06; `Ways & Means` in 2009-10 and 2011-12; `Housing` from 2023-24; 2 more in 2025-26) |
| no committee (refused) | **0** |

The committee's chamber is in the `Name` token (`AMH`/`AMS`) and in the URL path
(`/Amendments/House/`), but either is a parse of an upstream string. So the 525 stay refused and
counted. **Multi-sponsor amendments** are not one row with several names. Two senators offering one draft
file two `Name`s under one `FloorNumber`: in 2009, `1244-S.E AMS BENT JONE 026` (Benton) and
`… HOLJ JONE 026` (Holmquist) share drafter `JONE 026` and floor number 534.

## Q5: call budget (from #641) and the nightly's shape

- **One year-call:** 2026's was 1,290,736 bytes in 4.95 s. Across the 24 years the median was
  6.4 s and the maximum 13.4 s, inside the 30 s read bound (#669).
- **The nightly reads the current year only** (owner, D3): one call a night, about 5–14 s of
  wire plus the limiter's 0.5 s pace.
- **A night that answers 0 rows is a valid answer.** 2027 probably answers empty until the session
  opens on 01-11 [unverified]. 2001–2002 already answer empty with no fault.

## Q6: text

Six documents (an HTM and a PDF in each of 2005, 2015 and 2026), one `Floor` amendment per year:

| Year | HTM | PDF |
|---|---|---|
| 2005 | 19,103 B | 29,970 B |
| 2015 | 21,980 B | 14,008 B |
| 2026 | 8,250 B | 4,599 B |

- Each wire URL is `http://` and redirects (301) to the same path on `https://`.
- 36,119 rows have `DocumentExists=true`. The 15 with `false` have no URLs, and one more row
  (2006 `1458-S3 AMS SHED S5751.1`) has an `HtmUrl` but no `PdfUrl`.
- **At 15–20 KB a document, an archive is about 0.5–0.7 GB per format.** Building it is 36,119
  more requests, and 1,800–2,300 a year after that.
- **Owner, 12-18:** `htm_url` and `pdf_url` are published as citations to the source documents.
  The text is also preserved, as bill text will be. That's a sizeable amount, so moving the bytes
  to GCS and referencing them there needs its own plan. A sample of six is a size estimate, not a
  distribution: the plan measures the distribution.

## Q7: `LegislativeDocumentService`, a second path

#719 listed it as "possibly a second path" [unverified]. Its WSDL (recorded by #643) has four
operations: `GetDocumentClasses(biennium)`, `GetDocuments(biennium, namedLike)`,
`GetDocumentsByClass(biennium, documentClass, namedLike)` and
`GetAllDocumentsByClass(biennium, documentClass)`. A `LegislativeDocument` carries `Name`,
`ShortFriendlyName`, `LongFriendlyName`, `Biennium`, `Description`, `Type`, `Class`, `BillId`,
`HtmUrl`, `HtmCreateDate`, `HtmLastModifiedDate`, `PdfUrl`, `PdfCreateDate` and
`PdfLastModifiedDate`.

| Call | Bytes | Time | Result |
|---|---|---|---|
| `GetDocumentClasses(2025-26)` | 812 | 0.15 s | `Amendments`, `Bill Reports`, `Bills`, `Conference Reports`, `Digests`, `Initiatives`, `Reports`, `Workroom Reports` |
| `GetDocumentClasses(2001-02)` | 696 | 0.18 s | `Amendments`, `Bill Reports`, `Bills`, `Digests`, `Initiatives`, `Reports` |
| `GetDocumentClasses(1991-92)` | 648 | 0.13 s | `Amendments`, `Bill Reports`, `Bills`, `Digests`, `Initiatives` |
| `GetAllDocumentsByClass(2025-26, Amendments)` | 3,713,048 | 9.17 s | 4,051 documents (House 2,874, Senate 1,177) |
| `GetAllDocumentsByClass(2001-02, Amendments)` | 2,148,321 | 1.20 s | 2,459 documents; 17 without a `BillId` |
| `GetAllDocumentsByClass(1991-92, Amendments)` | 2,074,315 | 1.03 s | 2,432 documents; 91 without a `BillId` |
| `GetAllDocumentsByClass(2025-26, Bills)` | 4,805,348 | 1.03 s | 6,405 documents in 13 `Type`s (bills, session laws, passed-legislature, resolutions, memorials) |

- **Against `GetAmendments`, 2025-26:** the 4,051 document names are exactly the 4,051 distinct
  `Name`s of the 4,058 rows, with none on only one side. `BillId` and `HtmUrl` agree on every
  row. It is one document per `Name`, so a re-offered or conference-pair amendment is one
  document.
- **The lifecycle is free text.** `Description` reads `AMD 2615 ADOPTED 03/09/2026` or
  `CMT AMD NOT CONSIDERED 04/27/2025` in 2025-26, `0017 WITHDRAWN 3/12/01` in 2001-02, and
  `WITHDRAWN 3-20-91  145` in 1991-92. The sponsor appears only inside `ShortFriendlyName`
  (`House amd to orig by Rep. Schmidt (MCCB 034)`). Reading either would key a parse on upstream
  strings. So the documents are no substitute for `GetAmendments`, and before 2003 they give
  identity, bill, chamber and text, but no action or sponsor.
- **`Type` is the chamber** (`House`/`Senate`) on every amendment, committee and conference rows
  included. `Agency` is null on those. In 2025-26, `Type` agrees with every non-null `Agency`
  (2,648 House, 959 Senate). It also decides the committee sponsor: all 366 committee-sponsored
  rows resolve to one committee by `(biennium, chamber, name)`, against 300 by `(biennium, name)`
  alone. The 459 refusals in 2005-06 → 2023-24 were re-measured on 2026-12-19, after
  `--documents-history` landed those lists: all of them resolve, and `chamber` is set on
  36,104 of 36,121 rows.
- **For a text archive**, the lists are the index. They cover one call per class per biennium,
  every URL, and the create and modify dates of both formats, which is change detection without
  re-fetching a body. Every 1991-92 and 2001-02 document has a 2006-07 modify date (a bulk
  conversion), but its create date is the authoring date. Bill text's volume (6,405 documents in 2025-26,
  each likely far larger than an amendment) is the plan's to measure.

## `CoverageClaim`-ready statements

`source_slug="usa_wa_legislature"`, `audited_at=2026-12-18`.

| dimension | range_start | range_end | status | notes |
|---|---|---|---|---|
| `amendments` | `2003` | open | verified | `GetAmendments(year)`: every year 2003 → 2026 answered (36,134 rows). One odd-year call covers the regular and special sessions. |
| `amendments` | `2001` | `2002` | absent | Empty, not a fault (#641). Earlier years were not asked. |
| `amendment_documents` | `1991-92` | open | verified | `LegislativeDocumentService.GetAllDocumentsByClass(biennium, "Amendments")`: 1991-92, 2001-02 and 2025-26 answered; one document per amendment `Name`, with chamber, `BillId`, URLs and dates; action and sponsor are free text. The bienniums between were not asked. |
| `bill_documents` | `2025-26` | open | verified | The same operation's `Bills` class: 6,405 documents in 2025-26. Other bienniums were not asked (`GetDocumentClasses` lists `Bills` for 1991-92 and 2001-02). |

## Recommendation for the build (owner checkpoint)

**Owner, 2026-12-18:**

| Decision | Outcome |
|---|---|
| D1 | agreed |
| D2 | agreed |
| D3 | **current year only**: no 2028 read in 2027, and no 2027 read in 2028 |
| D4 | **before 01-08** |
| Q6 | URLs as citations; the text is preserved too, in GCS, under its own plan with bill text |
| Q7 | asked: answered above |

### D1. Identity

**Recommend structural: `(year, name, floor_number, ordinal)`, no registry kind.** The key
columns are the wire's own, plus `ordinal` for the 42 conference pairs. If a consumer later needs
to refer to an amendment, a registry kind can mint from this key then. Like `bill_version`, that
needs no migration.

Alternative: register `amendment` as #28 did `bill_version`. The natural key would be
`usa_wa_legislature:<year>:<name>:<floor_number>:<ordinal>`, with a singleton registrar pass and an
`unregistered_amendments` gate. It costs the registrar about 36,100 mints once, and a ULID per
offering rather than per document.

### D2. The `amendments` dataset contract (1.0.0, conformed, one file per biennium)

| Column | Notes |
|---|---|
| `biennium` | The partition. From `year`. |
| `year`, `name`, `floor_number`, `ordinal` | The key (D1). `floor_number` 0 = none assigned. |
| `bill_id`, `bill_number` | As the wire gives them. |
| `bill_key`, `bill_version_entity_id` | Through `bill_versions` on `(biennium, bill_id)`; null when no version matches (6 rows, counted). |
| `legislative_session` | As the wire gives it. |
| `amendment_type` | The wire's `Type` (`Floor`/`Committee`), trimmed; a dbt `warn` lists new values. |
| `agency` | The floor's chamber; null on committee amendments. |
| `sponsor_name` | As the wire gives it. |
| `sponsor_kind` | Enum `person`/`committee`, decided by which candidate set matched. Null when there's no sponsor or the match was refused. |
| `sponsor_wsl_id`, `sponsor_entity_id` | The member or committee id, and its ULID through the matching crosswalk. |
| `sponsor_resolution` | Enum `resolved`/`ambiguous`/`unmatched`/`none`: the refusal count, per row. |
| `description`, `drafter` | As the wire gives them. |
| `floor_action` | Trimmed and opaque (Q3). |
| `floor_action_date` | A UTC timestamp; null for the `0001-01-01` sentinel. |
| `document_exists`, `htm_url`, `pdf_url` | Citations only (Q6). |
| `source`, `resource_id` | Provenance: `amendments:<year>`. |

### D3. The nightly stage

As decided: the stage reads `amendments:<current year>` through the paced transport, and records
0 rows as a valid answer. The 24 closed years are adopted from the
research recordings and are never asked for again.

### D4. Publication

As decided: publish 2003–2026 before 2027-01-08. A power-map notice goes for consent first.

## Known limits

- **Not measured offline:** whether a row changes in place (snapshot or history), and whether a
  `FloorNumber` or `Name` changes between reads. Both wait for two 2027 in-session reads, taken
  from the raw store.
- **The odd year's January housekeeping is not published** (D3). In 2017-18 and 2023-24, 202
  and 260 of an odd year's rows took a January `NOT CONSIDERED` in the even year, and a
  current-year nightly never sees it. The published 2027 rows keep their 12-31 action. 2025's
  rows are final, because they were recorded on 2026-12-13.
- **The 525 ambiguous committee sponsors** stay refused unless the document list's `Type` is
  joined (Q7). That costs one call per biennium.
- **Q7 asked three bienniums of 18.** The `Amendments` class between them, and the `Bills` class
  outside 2025-26, are inferred from `GetDocumentClasses`, not fetched.
- **19 requests named the project in their User-Agent** (Method). They can't be re-sent; the
  scripts now send a generic agent.
- **The Q6 sample is six documents.** It is a size estimate, not a distribution.
- **The next biennium's document list faults in the rollover window** (found building, live,
  2026-12-18): `GetAllDocumentsByClass("2027-28", "Amendments")` answers `Invalid Input ... You
  have not submitted a valid biennium`, while `GetAmendments(2027)` answers 0 rows. The nightly
  accepts that fault only while the year has no amendment and no list was ever held, read
  from its counters (`documents_unpublished`). When WSL opens 2027-28 to the service was not
  measured.
- **The probe scripts are outside git and not backed up**, as for #641. Everything they read is in
  the raw store (backed up) or committed here.
