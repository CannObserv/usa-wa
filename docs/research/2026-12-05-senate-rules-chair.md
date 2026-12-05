# The President of the Senate as chair of Senate Rules: a dated floor (#644)

A read-only audit of **since when, and on what evidence, the President of the Senate (the
Lieutenant Governor) chairs the Senate Committee on Rules**, so that #479's follow-up can
derive the ex-officio chair only for the sessions a source attests
([ARCHITECTURE.md § Audit before you build](../ARCHITECTURE.md#audit-before-you-build)). It
answers the [#644 pre-flight](https://github.com/CannObserv/usa-wa/issues/644#issuecomment-7438235225)
for epic #640. No production code and no published change came out of it.

It made **two requests**, on the owner's word (2026-12-05): the 1890-91 and 1909 bound Senate
Journals, once each, on the `leg.wa.gov` limiter (§ Before 1929). Everything else is read from
the raw store and the nightly-built `data/pipeline.duckdb` (read-only, built 2026-12-05 08:05Z):

- the 70 telephone-directory editions, 1929 to 2025-26 (`raw/usa_wa_legislature_directory`),
  read by text extraction (`pdftotext -layout`), with no production parser;
- `stg_directory_committee_officers`, the staged 1991-92 → 2025-26 rows (#678);
- the 2025 day-one Senate Journal, `legjournal:sj_25_001`, all three archived objects;
- the members PDF, `legroster:2025-06-05`, Presidents of the Senate and Presidents Pro
  Tempore (PDF pp. 155–157, printed pp. 149–151);
- #643's recording of the floor-journals index page
  ([`cassettes/643/leg_floor_journals_index.yaml`](cassettes/643/leg_floor_journals_index.yaml)),
  for the list of bound volumes and their sizes;
- the 1890-91 and 1909 bound Senate Journals, recorded by digest in
  [`cassettes/644/OVERSIZE.tsv`](cassettes/644/OVERSIZE.tsv) (each is over the 256 K ceiling).

`[measured]` marks what those bytes show. `[stated]` marks what a source says about itself.
`[unverified]` marks a claim this audit did not check.

## Verdict

- **The floor is 1909, at the latest, and after 1890-91.** The 1909 Journal's committee
  appointments print `Rules and Joint Rules—M. E. Hay (chairman)`, and Hay signs the
  committee's reports as its chairman [measured]. The 1890-91 Journal's print
  `Rules and Joint Rules.—Vestal, Thompson (G. T.), Austin`, and Senator Vestal signs as
  chairman [measured]: the President did not chair Rules then. The President's first session
  as chair lies in **1893–1909**, by appointment, not by any rule read here, and the sessions **1893–1907 and 1911–1927 are unread** (§ Before 1929).
  The oldest directory, 1929, prints `Rules and Joint Rules—President, Chairman` [measured].
- **The run is not continuous.** Four editions list Senate Rules with **no chair at all**,
  while every other committee in the same edition has one: **1947, 1949, 1951 and 1957**
  [measured]. The President was in office each time (Meyers, then Cherberg). A listing that
  names no chair attests nothing either way; those sessions are **not attested** and must not
  be derived.
- **Attested by a listing:** 1909 (the Journal's appointments), 1929–1943 (as `President, Chairman`), 1955, 1959–1990 (by
  surname or `Lt. Gov.`), and every biennium 1991-92 → 2025-26 (staged) [measured].
  Missing editions leave the 1931, 1945, 1953 and 1971 sessions without evidence (1991 has
  no edition either, but the 1992 edition attests its biennium).
- **Attested by rule text:** 2025-26 only. Senate Rule 50, adopted on day one of 2025 by
  Senate Resolution 8603: "The lieutenant governor shall be a voting member and the chair of
  the committee on rules" [measured, `sj_25_001`, identical in all three objects].
- **The words "ex officio" and "voting member" are late.** `Chairman (ex officio)` is printed
  once, in 1965. "Voting member" first appears in **1990** (`Lt. Gov. Pritchard is a voting
  member`), not in 1995 as the pre-flight had it, and recurs in 27 editions through 2025-26.
- **In 1909 the chair followed the presiding officer.** Senator Ruth, President Pro Tempore,
  presided from 1909-01-28 while Hay acted as governor in Governor Cosgrove's absence. Every
  Rules report Hay signs as chairman predates that; on 02-23 President Ruth appointed Senator
  Smith to the committee, and the volume's appendix (p. 1035) prints its chairman as
  `Hay-Ruth` [measured]. 1911 and 1919–20 are unread.

## Two kinds of evidence

| Kind | What it attests | Where | Per-entity citation |
|---|---|---|---|
| **Rule text** | the chair holds *by rule*, for the session that adopted the rules | the day-one Senate Journal (2025: Rule 50, under SR 8603); the 1909 rules name the committee but not its chair | `legjournal:sj_25_001:<sha>` |
| **Listing** | *who an edition printed* as chair, for the edition's session | the telephone directories, 1929 → 2025-26; the bound Journals' committee appointments (1890-91, 1909) | a `stg_directory_committee_officers` row (`legdir:<edition>:<sha>`) from 1991-92; the edition's object before; the Journal's digest |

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
| 1889 | Laughton | no Journal volume on the index | unattested |
| **1890-91** | Laughton | Journal p. 57: `Rules and Joint Rules.—Vestal, Thompson (G. T.), Austin`; report signed `S. VESTAL, Chairman Committee on Rules and Joint Rules.` | **listing: a senator chairs** |
| 1893–1907 | Luce … Coon (incl. Smith 1903) | no directory; Journals unread | unattested |
| 1909 | Hay (Ruth presiding from 01-28) | Journal p. 84: `Rules and Joint Rules—M. E. Hay (chairman)`; reports signed `M. E. HAY, Chairman Committee on Rules and Joint Rules.` (to 01-28); appendix p. 1035: `Rules and Joint Rules ...... Hay-Ruth` | listing (Journal) |
| 1911–1927 | Paulhamus … Johnson (incl. Carlyon 1919–20) | no directory; Journals unread | unattested |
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
- **1909:** Ruth, President Pro Tempore, presided from 1909-01-28 (the 18th day), while Hay
  acted as governor in Cosgrove's absence; a resolution that day paid Ruth "as presiding
  officer of this body for this session" [measured]. The Rules chair went with him: Hay's
  signatures as chairman all predate 01-28, Ruth appointed Senator Smith to the committee on
  02-23 (confirmed 02-25), and the appendix's room table prints the chairman `Hay-Ruth`
  (p. 1035) [measured]. Unlike today's Rule 2, the Pro Tem who presided also chaired Rules.
- **1911** (Paulhamus, President Pro Tem, is the table's President) and **1919–20** (Hart
  becomes governor; Carlyon acting, then elected) are unread. Leave them unattested.

## The Senate Rules organization today

- **Org 209** (`usa_wa_legislature:209`, "Senate Committee on Rules") runs 1991-92 → 2027-28,
  and has **no `org_lineage` predecessor** [measured]. The 1929–1990 committee (`Rules and
  Joint Rules` until 1971, `Rules` from 1973) has no organization yet: the pre-1991 directory
  parse is #681's.
- `roles` holds `committee-member-role:209`, `committee-vice-chair-role:209` and
  `committee-ranking-member-role:209`, and **no `committee-chair-role:209`**, because every
  printed chair is refused [measured].

## Before 1929: the bound Senate Journals

A bound volume prints the standing-committee appointments and, in most sessions, the
Senate's rules as adopted (1890-91 readopts "the rules of the first Senate" without
printing them). #643's recording of the index lists one Senate volume per session from 1890-91
[measured]; **no 1889 volume is listed**. Each is one PDF, 29–59 MB, over the 256 K cassette
ceiling, so each fetched volume goes in `cassettes/644/OVERSIZE.tsv` by digest.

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

**Fetched: 1890-91 and 1909 only** (round 1 of a bisection the owner approved on #644,
2026-12-05). Each was fetched once, on the `leg.wa.gov` limiter, with a generic
`User-Agent`; the bytes are kept outside the repo, and their digests are in
[`cassettes/644/OVERSIZE.tsv`](cassettes/644/OVERSIZE.tsv). They read as 42,428,319 and
61,895,337 bytes. The index's sizes above are binary megabytes (MiB).

- **1890-91 (926 pp.):** committees announced 1891-01-09 by President Pro Tem Wilson;
  Rules and Joint Rules is Vestal, Thompson (G. T.), Austin, and Vestal signs its report as
  chairman (p. 57; his report on the joint rules follows). The Senate readopted "the rules of
  the first Senate" (p. 51) without printing them, so the volume has no rule text [measured].
- **1909 (1,396 pp.):** committees appointed 1909-01-13 under Rule 6 ("The president shall
  appoint all special, joint and the hereinafter named standing committees"); Rules and
  Joint Rules is `M. E. Hay (chairman), Senators Ruth, Falconer, Knickerbocker, Metcalf`
  (p. 84). The rules (pp. 87–110) list the committee (No. 36, five members) and give it
  "charge of the daily calendar", but name no chair. The session-time grouping table prints
  Hay; the appendix's room table prints `Hay-Ruth` (p. 1035) [measured].

**Round 2 is not fetched.** The bisection's next volumes (1899, then 1895 or 1903) were not
approved in this pass; 1893–1907 and 1911–1927 stay unattested.

## Corrections to the pre-flight

1. **Four editions print no Rules chair (1947, 1949, 1951, 1957).** The pre-flight expected a
   continuous 1929 → 1990 run of listings.
2. **The 1975 regular edition has a committee section.** Its Senate Rules table prints
   `Cherberg, Chm.` (printed p. 13, *Senate Standing Committees*), against #643's "no
   committee section in … 1975 (regular)".
3. **"Voting member" first appears in 1990**, not 1995.
4. **The 2016-online edition prints no Rules chair**, only that "the Lt. Governor is a voting
   member". It is membership evidence, not chair evidence (2015-16 is attested by 2015).
5. **No directory exists for 1909 or 1919–20:** the vacancy check is a Journal question. The
   1909 Journal answers it for 1909 (Hay kept the chair); 1919–20 is unread.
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
- **Ruth's 1909 start.** The members PDF dates Hay's exit to "March 1909" (Cosgrove's death)
  and says Ruth was "elected President in 1909 to succeed President Hay". The 1909 Journal
  shows Ruth presiding, and chairing Rules, from 1909-01-28 as Pro Tem while Hay was acting
  governor [measured]. A span keyed on the PDF should cite the PDF's wording, not the
  Journal's dates; the two describe different events.

## For #681

- The 1909 Journal attests the chair for 1909, and the 1890-91 Journal attests a senator
  (Vestal) as chair. If #681 reaches the Journals, these are the first two.
- The pre-1991 editions attest the chair for 1929, 1933–1943, 1955 and 1959–1990. When #681
  stages them and mints the pre-1991 Senate Rules organizations, keep **1947, 1949, 1951 and
  1957 as no-chair editions**: the President must not be derived there.
- The chair's printed forms: `President`, `Lieut. Gov. Anderson`, `President Cherberg`,
  `Cherberg, Lt. Governor`, `Lt. Gov. Cherberg`, `Cherberg, Chm.`, OCR `Gherberg`.

## Known limits

- **1893–1907 and 1911–1927 unread.** Only the bound Journals can narrow the chair's first
  appearance below 1909, or find a lapse before 1929 (§ Before 1929). A bisection would
  assume no lapse between the volumes read.
- **Only 1890-91, 1909 and 2025 Journals were read**, and only 2025 has rule text naming the
  chair. The 1947–1957 gaps could be a rules change or a printing choice; the Journals of
  those years would say which [unverified].
- **The two Journals were read by `pdftotext -layout`** of their OCR text layer; each quoted
  line was checked in context (the signatures, the grouping table).
- **No secondary source** (a legislative manual, a Senate history) was consulted.
- **OCR:** the 1929–1960s editions are scans; every line quoted above was read in the
  extracted text, and each no-chair block was checked against the same edition's other
  committees, which do print a chair.
