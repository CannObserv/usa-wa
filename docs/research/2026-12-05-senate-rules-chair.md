# The President of the Senate as chair of Senate Rules: a dated floor (#644)

A read-only audit of **since when, and on what evidence, the President of the Senate (the
Lieutenant Governor) chairs the Senate Committee on Rules**, so that #479's follow-up can
derive the ex-officio chair only for the sessions a source attests
([ARCHITECTURE.md § Audit before you build](../ARCHITECTURE.md#audit-before-you-build)). It
answers the [#644 pre-flight](https://github.com/CannObserv/usa-wa/issues/644#issuecomment-7438235225)
for epic #640. No production code and no published change came out of it.

It made **no request**. Everything below is read from the raw store and the nightly-built
`data/pipeline.duckdb` (read-only, built 2026-12-05 08:05Z):

- the 70 telephone-directory editions, 1929 to 2025-26 (`raw/usa_wa_legislature_directory`),
  read by text extraction (`pdftotext -layout`), with no production parser;
- `stg_directory_committee_officers`, the staged 1991-92 → 2025-26 rows (#678);
- the 2025 day-one Senate Journal, `legjournal:sj_25_001`, all three archived objects;
- the members PDF, `legroster:2025-06-05`, Presidents of the Senate and Presidents Pro
  Tempore (PDF pp. 155–157, printed pp. 149–151);
- #643's recording of the floor-journals index page
  ([`cassettes/643/leg_floor_journals_index.yaml`](cassettes/643/leg_floor_journals_index.yaml)),
  for the list of bound volumes and their sizes.

`[measured]` marks what those bytes show. `[stated]` marks what a source says about itself.
`[unverified]` marks a claim this audit did not check.

## Verdict

- **The floor is 1929, at the latest.** The oldest archived directory prints
  `Rules and Joint Rules—President, Chairman` [measured]. Nothing older is in the store. The
  sessions 1889–1927 are **unattested**: only the bound Senate Journals can date the rule
  before 1929, and none is archived (§ Before 1929).
- **The run is not continuous.** Four editions list Senate Rules with **no chair at all**,
  while every other committee in the same edition has one: **1947, 1949, 1951 and 1957**
  [measured]. The President was in office each time (Meyers, then Cherberg). A listing that
  names no chair attests nothing either way; those sessions are **not attested** and must not
  be derived.
- **Attested by a listing:** 1929–1943 (as `President, Chairman`), 1955, 1959–1990 (by
  surname or `Lt. Gov.`), and every biennium 1991-92 → 2025-26 (staged) [measured].
  Missing editions leave the 1931, 1945, 1953 and 1971 sessions without evidence (1991 has
  no edition either, but the 1992 edition attests its biennium).
- **Attested by rule text:** 2025-26 only. Senate Rule 50, adopted on day one of 2025 by
  Senate Resolution 8603: "The lieutenant governor shall be a voting member and the chair of
  the committee on rules" [measured, `sj_25_001`, identical in all three objects].
- **The words "ex officio" and "voting member" are late.** `Chairman (ex officio)` is printed
  once, in 1965. "Voting member" first appears in **1990** (`Lt. Gov. Pritchard is a voting
  member`), not in 1995 as the pre-flight had it, and recurs in 27 editions through 2025-26.
- **Vacancies and acting presidents (1909, 1911, 1919–20) cannot be checked offline.** No
  directory exists before 1929.

## Two kinds of evidence

| Kind | What it attests | Where | Per-entity citation |
|---|---|---|---|
| **Rule text** | the chair holds *by rule*, for the session that adopted the rules | the day-one Senate Journal (2025: Rule 50, under SR 8603); the bound Journals before that, unread | `legjournal:sj_25_001:<sha>` |
| **Listing** | *who an edition printed* as chair, for the edition's session | the telephone directories, 1929 → 2025-26 | a `stg_directory_committee_officers` row (`legdir:<edition>:<sha>`) from 1991-92; the edition's object before |

A listing is the stronger claim for a span: it names the holder, or the office, against a
dated edition. Rule text says the office holds the chair; it doesn't say who held the office
(the members PDF does). From 1991-92 on, every biennium has at least one listing, and 2025-26
has both kinds.

**Recommendation: a listing alone is enough to derive an ex-officio chair span for its
session.** It is the same evidence the published committee officers already rest on (#678's
`listed_only` tenures). A rule text alone, with no listing, is enough only together with the
members PDF's holder for that session.

## Per-session evidence

The directory's session is its printed year; an edition printed in the second year of a
biennium attests that biennium again. `President` = the office printed without a name.

| Session(s) | Holder (members PDF) | Directory prints | Kind |
|---|---|---|---|
| 1889–1927 | Laughton … Johnson (incl. Smith 1903, Ruth 1909, Paulhamus 1911, Carlyon 1919–20) | no edition | **unattested** (§ Before 1929) |
| 1929 | Gellatly | `Rules and Joint Rules—President, Chairman` | listing |
| 1931 | Gellatly | no edition | unattested |
| 1933, 1935, 1937, 1939, 1941, 1943 | Meyers | `Rules and Joint Rules—President, Chairman` | listing |
| 1945 | Meyers | no edition | unattested |
| **1947** | Meyers | `Rules and Joint Rules—Senators Bienz, Binzer, …` (15, no chair) | **no chair printed** |
| **1949** | Meyers | `Rules and Joint Rules (13)—Senators Parker, Binzer, …` (no chair; Parker, Pro Tem, listed first but untitled, and a plain member in his own entry) | **no chair printed** |
| **1951** | Meyers | `Rules and Joint Rules (13)—Senators Copeland, …` (no chair) | **no chair printed** |
| 1953 | Anderson | no edition | unattested |
| 1955 | Anderson | `Lieut. Gov. Anderson, Chairman` | listing |
| **1957** | Cherberg | `Rules and Joint Rules (14)—Senators Cowen, …` (no chair) | **no chair printed** |
| 1959 | Cherberg | `President Cherberg, Chairman` | listing |
| 1961 | Cherberg | `Cherberg, Lt. Governor, Chairman` | listing |
| 1963, 1967, 1969 | Cherberg | `Cherberg, Chairman` | listing |
| 1965 | Cherberg | `Cherberg, Chairman (ex officio)` | listing |
| 1967-69, 1971-73 | Cherberg | interim editions: no standing committees | — |
| 1971 | Cherberg | no regular-session edition | unattested |
| 1973 (and 1973-75) | Cherberg | `Rules (14)—Lt. Gov. Cherberg, Chairman` (the committee is plain `Rules` from here) | listing |
| 1975 (regular and extraordinary) | Cherberg | `RULES … Cherberg, Chm.` (table); `Rules (13)—Cherberg, Chairman` | listing |
| 1977, 1978, 1979, 1980, 1981, 1982, 1983, 1984 | Cherberg | `Cherberg, Chairman` (1984 OCR `Gherberg`) | listing |
| 1985, 1986, 1987, 1988 | Cherberg | `Cherberg, Chair` | listing |
| 1989 | Pritchard | `Pritchard, Chair` | listing |
| 1990 | Pritchard | `**Pritchard, Chair` / `** Lt. Gov. Pritchard is a voting member` | listing |
| 1991-92 → 1995-96 | Pritchard | staged `Pritchard \| Chair` (1992, 1993, 1995, 1996) | listing (staged) |
| 1997-98 | Owen | 1997: `**Owen, Chair` (stages as `size_mismatch`); 1998: staged `owen \| Chair` | listing |
| 1999-00, 2001-02 | Owen | staged `Owen \| Chair` | listing (staged) |
| 2003-04 | Owen | `Lt. Gov. Owen \| Chair` (stages `entry_unreadable`) | listing (staged) |
| 2005-06 → 2015-16 | Owen | staged `Lieutenant Governor \| Chair` (every edition 2005–2015) | listing (staged) |
| 2016 (online) | Owen | no chair; `Roach, Vice Chair`; "The Lt. Governor is a voting member of the Rules Committee" | membership only (2015-16 is attested by 2015) |
| 2017-18, 2019-20 | Habib | staged `Habib \| Chair` | listing (staged) |
| 2021-22, 2023-24 | Heck | staged `Heck \| Chair` | listing (staged) |
| 2025-26 | Heck | staged `Heck \| Chair`; Journal `Rules (17) -- Heck, Chair` | **listing + rule text** (Rule 50) |
| 2027-28 | Heck | no edition yet; the 2027 rules not yet adopted | unattested |

Every staged chair row above (30, 1992 → 2025-26) is refused at the conformed tier as
`presiding_officer` (`conformed/listed.py`, checked before the staged refusal), and the 2025
Journal's (`conformed/adopted.py`) likewise [traced]. Those are the rows a span would join.

## Delegation: the Pro Tem, and absent or vacant presidents

- **Today, by rule:** Rule 2 makes the President Pro Tempore the Rules *vice* chair, and
  gives the Pro Tem "all the powers and authority … of lieutenant governor acting as
  president" when the Lt. Governor can't preside; Rule 50 repeats the vice chair [measured,
  `sj_25_001`]. Nothing makes the Pro Tem the chair.
- **1909** (Hay becomes governor, Ruth elected President), **1911** (Paulhamus, President Pro
  Tem, is the table's President) and **1919–20** (Hart becomes governor; Carlyon acting, then
  elected) all fall before 1929. No directory exists for them [measured]: only the Journals
  could say who chaired Rules. Leave them unattested.

## The Senate Rules organization today

- **Org 209** (`usa_wa_legislature:209`, "Senate Committee on Rules") runs 1991-92 → 2027-28,
  and has **no `org_lineage` predecessor** [measured]. The 1929–1990 committee (`Rules and
  Joint Rules` until 1971, `Rules` from 1973) has no organization yet: the pre-1991 directory
  parse is #681's.
- `roles` holds `committee-member-role:209`, `committee-vice-chair-role:209` and
  `committee-ranking-member-role:209`, and **no `committee-chair-role:209`**, because every
  printed chair is refused [measured].

## Before 1929: the bound Senate Journals

Each bound volume prints the Senate's rules as adopted, and the standing-committee
appointments. #643's recording of the index lists one Senate volume per session from 1890-91
[measured]; **no 1889 volume is listed**. Each is one PDF, 29–59 MB, over the 256 K cassette
ceiling, so each would go in `cassettes/644/OVERSIZE.tsv` by digest.

| Volume | URL path | Size [stated] |
|---|---|---|
| 1890-91 | `/media/fajjocfg/1891senatejournal.pdf` | 40.46 MB |
| 1893 | `/media/odgd1y45/1893senatejournal.pdf` | 29.28 MB |
| 1895 | `/media/j3wnuosf/1895senatejournal.pdf` | 37.24 MB |
| 1897 | `/media/relhsdcp/1897senatejournal.pdf` | 37.08 MB |
| 1899 | `/media/b21mnmuu/1899senatejournal.pdf` | 34.19 MB |
| 1901 | `/media/asxfsbim/1901senatejournal.pdf` | 35.35 MB |
| 1903 | `/media/wm0cmplz/1903senatejournal.pdf` | 31.58 MB |
| 1905 | `/media/t0inqoxo/1905senatejournal.pdf` | 34.79 MB |
| 1907 | `/media/sphdm12p/1907senatejournal.pdf` | 49.70 MB |
| 1909 | `/media/5sdcci05/1909senatejournal.pdf` | 59.03 MB |
| 1911 | `/media/qgwf5aiv/1911-senate-journal.pdf` | 34.80 MB |
| 1913 | `/media/ba2hkhna/1913senatejournal.pdf` | 56.55 MB |
| 1915 | `/media/on4lsm4t/1915senatejournal.pdf` | 49.92 MB |
| 1917 | `/media/byehiw4u/1917senatejournal.pdf` | 39.15 MB |
| 1919 | `/media/1ebdaxfo/1919senatejournal.pdf` | 39.73 MB |
| 1920-21 | `/media/ellddsq0/1920-21senatejournal.pdf` | 38.13 MB |
| 1923 | `/media/belldffu/1923senatejournal.pdf` | 34.71 MB |
| 1925 | `/media/2dbdxr4s/1925senatejournal.pdf` | 47.47 MB |
| 1927 | `/media/nehiuhlp/1927senatejournal.pdf` | 45.42 MB |

**Not fetched.** Per the owner's directive, the specific volumes were put to the owner once
before any fetch (on #644). Until a Journal is read, 1889–1927 stays unattested.

## Corrections to the pre-flight

1. **Four editions print no Rules chair (1947, 1949, 1951, 1957).** The pre-flight expected a
   continuous 1929 → 1990 run of listings.
2. **The 1975 regular edition has a committee section.** Its Senate Rules table prints
   `Cherberg, Chm.` (printed p. 13, *Senate Standing Committees*), against #643's "no
   committee section in … 1975 (regular)".
3. **"Voting member" first appears in 1990**, not 1995.
4. **The 2016-online edition prints no Rules chair**, only that "the Lt. Governor is a voting
   member". It is membership evidence, not chair evidence (2015-16 is attested by 2015).
5. **No directory exists for 1909 or 1919–20:** the vacancy check is a Journal question.
6. **Org 209 has no `org_lineage` predecessors**, and begins 1991-92. "Org 209 and its
   predecessors" is org 209 alone today.
7. **There is no 1889 Senate Journal on the index.** The earliest volume is 1890-91.

## For #479

- **Fold the ex-officio chair in, for 1991-92 → 2025-26 only.** On org 209, one
  `committee-chair-role:209` (the shipped `<kind>-role:<org source id>` shape, minted as the
  other chair roles are), held by each President of the Senate for the bienniums of their
  table rows, with `membership_type` `ex_officio`. Every one of those 18 bienniums has a
  listing; 2025-26 also has Rule 50.
- **Join the refusals, don't re-parse.** The `presiding_officer` refusals in `listed.py`
  (30 rows, 1992 → 2025-26) and `adopted.py` (2025) are the per-session citations: cite the
  edition row, not the office.
- **Don't derive 2027-28** until the 2027 day-one Journal or a 2027 directory prints it.
- **Don't derive before 1991-92.** There is no organization to hold it (see § For #681).

## For #681

- The pre-1991 editions attest the chair for 1929, 1933–1943, 1955 and 1959–1990. When #681
  stages them and mints the pre-1991 Senate Rules organizations, keep **1947, 1949, 1951 and
  1957 as no-chair editions**: the President must not be derived there.
- The chair's printed forms: `President`, `Lieut. Gov. Anderson`, `President Cherberg`,
  `Cherberg, Lt. Governor`, `Lt. Gov. Cherberg`, `Cherberg, Chm.`, OCR `Gherberg`.

## Known limits

- **1889–1927 unread.** Only the bound Journals can date the rule's first appearance or a
  lapse before 1929 (§ Before 1929).
- **No Journal before 2025 was read**, so no session before 2025-26 has rule-text evidence.
  The 1947–1957 gaps could be a rules change or a printing choice; the Journals of those
  years would say which [unverified].
- **No secondary source** (a legislative manual, a Senate history) was consulted.
- **OCR:** the 1929–1960s editions are scans; every line quoted above was read in the
  extracted text, and each no-chair block was checked against the same edition's other
  committees, which do print a chair.
