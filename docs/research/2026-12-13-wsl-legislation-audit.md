# WSL `LegislationService`: coverage, bill identity, call budget and sponsorship (#641)

This is a read-only audit of the Washington State Legislature's `LegislationService`, done before
anything is built on it
([ARCHITECTURE.md § Audit before you build](../ARCHITECTURE.md#audit-before-you-build)).
It is step 1 of #28 and the first child of epic #642's legislation domain. It answers the six
questions of [#641](https://github.com/CannObserv/usa-wa/issues/641), read with the
[corrections](https://github.com/CannObserv/usa-wa/issues/641#issuecomment-7681510432) posted
before the probe. It closes with a recommendation for #28's shape, with the owner's checkpoint
decisions of 2026-12-14 folded in and marked. No production code, and no
`coverage.py` claim, came out of it. The [claims](#coverageclaim-ready-statements) below are
written to be pasted in by the build.

**Audited 2026-12-13, 22:26–22:37Z.** The probe made 351 live requests, one paced client at the
0.5 s courtesy rate, and recorded each with vcrpy
([`cassettes/641/LEDGER.tsv`](cassettes/641/LEDGER.tsv)). It made no `?wsdl` GET: zeep bound to
the WSDLs #643 recorded. It made no raw-store or database write. It refetched none of #649's
26,436 `committee-exec-actions` wires: they were read offline.

## Verdict

- **Bill identity is structural: `(biennium, BillNumber)`, with one exception.** `BillId`
  (`SHB 1001`) names a version, not a bill. Within a biennium, one number is one measure for
  every legislation type except **initiatives**:
  - an initiative is filed in both chambers under one number (`HI 119` and `SI 119`), 26 times
    since 1991;
  - in 2019-20 and 2023-24, seven of those numbers are also a House bill's number
    (`HB 2109`, `HI 2109`, `SI 2109`). `GetLegislation(2023-24, 2109)` returns all five versions
    of both measures.

  Since 2025-26, WSL numbers initiatives `IL26-nnn` → `26nnn`, so the clash stops, but the history
  keeps it. **Recommendation:** two key namespaces, `bill:<biennium>:<number>` and
  `initiative:<biennium>:<number>`. **Owner decision (2026-12-14):** the bill keys stay
  structural, and the registry mints one ULID per version, `(biennium, BillId)`, the only ULID
  legislation needs (see [Recommendation for #28](#recommendation-for-28)).
- **A nightly full pull fits only as a bulk pull.** One call,
  `GetLegislationIntroducedSince(<biennium start>)`, returns every version of the biennium with
  its current status, prime sponsor and companions: 5,245 rows, 7.9 MB, 2.0 s. A per-bill pull
  needs about 8,770 calls (about 73 minutes at 0.5 s), against about 23 minutes of headroom under
  `usa-wa-pipeline.service`'s 1,800 s timeout. The per-bill rolling window breaks too: on
  2026-01-12, 2,249 bills were reintroduced in one day.
- **The backfill is about 166,800 calls, about 23.5 hours of wire time at 0.5 s**, over the 17
  closed bienniums: 6,200–11,700 calls (0.9–1.6 h) a biennium. The cost is per-number records and
  per-version sponsors, engrossed versions skipped. 2023-24 needs only about 4,600, because a
  recording already holds its records. **Owner decision (2026-12-14):** the backfill comes second to
  readiness for the session. It runs nightly, newest biennium first, from before 2027-01-11 and in
  quiet gaps during the session, over weeks. Every response lands in the raw store (#728), and a
  closed biennium is never asked for twice.
- **Sponsorship joins cleanly.** 839 sponsor rows across 7 bienniums gave **0 unmatched ids**:
  - person sponsors resolve through `person_crosswalk`;
  - committee sponsors resolve through `org_crosswalk`;
  - the two id spaces are disjoint (no shared value).

  Committees sponsor substitute versions. That holds in all 40 of 40 sampled in 2025-26, but in
  only 9 of 24 before 2023; the other 15 return an empty list.
- **Sponsorship settles in 24 hours (owner, 2026-12-14).** In WA, cosponsors may sign on for 24
  hours after a bill is introduced, and the list does not change after that. In session the build
  keeps two observations of each version's list: as first seen, and settled once the window has
  closed. The difference between the two is worth publishing. A closed biennium needs only the
  settled list. The rule is WA's, not a general one: it belongs in `usa-wa-common`, not the
  framework.
- **Full action history is recoverable per bill, but only from 2001-02.** Before that, both the
  date-range and per-bill operations return empty, not a fault. A status row carries no chamber
  and no upstream id.
- **Roll calls stay parked.** One call per bill number. The 2025-26 floor is 709 bills passed
  by the Legislature (each 2–4 roll calls, 13–27 KB). The ceiling is 3,757 numbers.

## Method

- **The operations probed:** `LegislationService`'s five in scope, plus `GetSponsors`,
  `GetRollCalls`, `GetLegislationPassedLegislature`, `GetPreFiledLegislationInfo` and
  `GetLegislativeBillListFeatureData`. For #719, also `AmendmentService.GetAmendments`.
- **The client:** raw SOAP 1.1 envelopes, not zeep calls. zeep collapses the three
  `GetLegislativeStatusChanges` overloads (`…ByBillNumber`, `…ByBillId`, `…ByDateRange`) into one
  name. Every POST passed the production limiter (`transport._WSL_LIMITER`).
- **The guards:** before each live call, the probe refused to start inside 07:50–08:35Z or
  09:15–09:35Z, or under `raw_backfill.pipeline_conflict`. It stopped at a hard cap of 420. The
  owner approved about 370.
- **The recorder:** one cassette per call, matched on `method, scheme, host, port, path`, with
  `decode_compressed_response=True`. Cookie and `set-cookie` headers were stripped. A cassette
  that exists replays (`record_mode='none'`), so all the analysis below reran without a request.
- **The samples:** drawn with a fixed seed (641) from the `ByYear` lists:
  - B: 30 bills in 2025-26 (the most-versioned, each legislation type, and three
    duplicate-row cases), plus 10 historical edge cases;
  - C: 172 per-version `GetSponsors` calls: 120 in 2025-26 (originals, substitutes, engrossed
    versions and every type), plus 10 in each of 1991-92, 1997-98, 2003-04, 2009-10, 2015-16 and
    2021-22;
  - D and F: per-bill history and roll calls, across the same eras.
- **The crosswalks:** the published `person_crosswalk` (`v20261209T080626Z-3944ae`) and
  `org_crosswalk`, in the `usa_wa_legislature` namespace.
- **No parse keys on an upstream string.** Versions are told apart by `SubstituteVersion` and
  `EngrossedVersion`, never the `BillId` prefix. A type is the `ShortLegislationType` code from
  `GetLegislationTypes`. A sponsor is a person or a committee according to which crosswalk
  resolves its `Id`.

**Where the bytes are.** There are 274 cassettes of 256 K or less under
[`cassettes/641/`](cassettes/641/). The 77 larger ones (the `ByYear` lists, the bulk calls and
the amendment years) are listed by digest in [`OVERSIZE.tsv`](cassettes/641/OVERSIZE.tsv), per
#643's convention. Their full recordings, and the probe scripts, are kept outside git at
`/home/exedev/usa-wa-research/641/` (131 MB), so the build can replay them rather than ask WSL
again. That copy is **not backed up**: the #434 backup covers the database and the raw-store
mirror only (see [Known limits](#known-limits)). #728 imports it into the raw store, which is
backed up nightly and which the harvests read.

## Q1: coverage floor per operation

| Operation | Floor | Below the floor | Measured |
|---|---|---|---|
| `GetLegislationTypes()` | (none) | (none) | 7 codes: `B` Bill, `CR`, `JM`, `JR`, `R`, `GA` Gubernatorial Appointment, `I` Initiative |
| `GetLegislationByYear(year)` | **1991** | 1990 and 1989 fault ("not a valid year") | 2 calls per biennium; 0.9–2.1 MB and 0.4–6.7 s each |
| `GetLegislation(biennium, billNumber)` | **1991-92** | 1989-90 and 1987-88 fault ("not a valid biennium") | median 0.10 s, 3 KB |
| `GetLegislativeStatusChangesByDateRange(biennium, begin, end)` | **2001-02** | 1999-00 and 1997-98 return **empty**, no fault | January of year 1: 1,574–3,495 rows. The whole 2025-26 biennium: 38,847 rows, 13.6 MB, **82 s** |
| `GetLegislativeStatusChangesByBillNumber(…)` | **2001-02** | 1995-96 and 1991-92 return empty | equals the date-range rows for that bill, exactly |
| `GetLegislationIntroducedSince(sinceDate)` | no upper bound | (none) | since 2026-12-01: 0 rows (prefiled bills are not "introduced"). Since 2025-01-01: 5,245 rows, 7.9 MB, 2.0 s. Since 2023-01-01: 10,046 rows across **two** bienniums, 15.1 MB, 2.7 s |
| `GetAmendments(year)` (#719) | **2003** | 2002 and 2001 return empty | see [For #719](#for-719) |
| `GetRollCalls(biennium, billNumber)` | **1991-92** or earlier | not probed below | 0.12 s, 13–27 KB |
| `GetPreFiledLegislationInfo()` | (none) | (none) | 151 bills prefiled for 2027-28 on 2026-12-13. `ByYear(2027)` was still empty |
| `GetLegislativeBillListFeatureData()` | (none) | (none) | **WSL fault:** a server-side SQL timeout after 30 s. Not retried |

Per-biennium counts. The `ByYear` lists repeat a bill in both years when it is reintroduced. The
2001-02 and 2003-04 bill-number counts match #649's independent measurement (4,654 and 4,730).

| Biennium | `ByYear` rows (yr 1 / yr 2) | Bill numbers | Versions (`BillId`) | `GetLegislation(…, 1001)` versions | Status changes, January of yr 1 | `GetAmendments` (yr 1 / yr 2) |
|---|---|---|---|---|---|---|
| 2025-26 | 3,359 / 3,941 | 3,757 | 5,012 | 1 | 2,844 | 2,217 / 1,841 |
| 2023-24 | 3,295 / 3,605 | 3,541 | 4,881 | 1 | 3,495 | 1,621 / 1,137 |
| 2021-22 | 2,253 / 2,934 | 2,743 | 3,738 | 1 | 1,869 | 1,963 / 1,411 |
| 2019-20 | 3,817 / 4,762 | 4,369 | 5,954 | 1 | 3,133 | 2,277 / 1,967 |
| 2017-18 | 3,654 / 4,730 | 4,340 | 5,773 | 1 | 2,249 | 1,222 / 1,685 |
| 2015-16 | 3,751 / 4,639 | 4,368 | 5,703 | 1 | 2,608 | 1,375 / 850 |
| 2013-14 | 3,281 / 4,253 | 4,064 | 5,377 | 2 | 1,574 | 1,248 / 841 |
| 2011-12 | 3,493 / 4,279 | 4,098 | 5,400 | 2 | 1,999 | 1,668 / 1,071 |
| 2009-10 | 4,045 / 4,937 | 4,781 | 6,371 | 2 | 2,490 | 1,929 / 1,477 |
| 2007-08 | 4,287 / 5,427 | 5,145 | 6,927 | 4 | 3,088 | 1,859 / 1,296 |
| 2005-06 | 4,104 / 5,397 | 5,098 | 6,750 | 1 | 1,676 | 1,616 / 1,225 |
| 2003-04 | 3,723 / 4,880 | 4,730 | 6,163 | 2 | 1,845 | 1,365 / 973 |
| 2001-02 | 3,742 / 4,772 | 4,654 | 5,882 | 2 | 1,871 | 0 / 0 |
| 1999-00 | 3,684 / 4,838 | 4,966 | 6,159 | 1 | 0 | not asked |
| 1997-98 | 3,854 / 4,575 | 4,695 | 6,176 | 1 | 0 | not asked |
| 1995-96 | 3,556 / 4,510 | 4,479 | 5,858 | 2 | not asked | not asked |
| 1993-94 | 3,460 / 4,115 | 4,391 | 5,604 | 1 | not asked | not asked |
| 1991-92 | 3,587 / 4,210 | 4,328 | 5,539 | 2 | not asked | not asked |

**The bill lists disagree, and only `GetLegislation` is a superset of both** (2025-26):

- **`ByYear(y1) ∪ ByYear(y2)`** holds exactly the 5,012 versions that have status history.
- **`IntroducedSince`** adds 340 versions (for example `SHB 1688`, beside `ESHB 1688`). All are
  `Active=false`, none carries a `Request`, none has status history, and each carries the
  `0001-01-01` sentinel described below. What they represent upstream was not established. It **lacks** 103
  Senate resolutions and 12
  gubernatorial appointments.
- **Per-number `GetLegislation`** returned versions that are missing from `ByYear` (for example
  `3SHB 1634`, `SHB 1688`) and others that are missing from `IntroducedSince` (`SR 8686`).

**Repeated `(biennium, BillId)` rows are upstream, and they are not always identical.**

- `SB 5007` (2001-02) appears twice, byte-identical, in both years' lists and in
  `GetLegislation`.
- The 2023-01-01 `IntroducedSince` call repeats 11 pairs, and **10 of the 11 differ**. One copy
  carries the version's `Request` (and `Active=true` when it is the current version). The extra
  copies are `Active=false` with no `Request`. For example, `ESHB 1688` comes once with
  `Active=true` and `H-1455.1`, and once inactive with no request.
- `GetLegislation` returns the same copies. `SB 5167` comes three times: once with `Z-0237.1`,
  twice without. `HB 1217` comes three times, differing only in `CurrentStatus.Status`.
- **The extra copies share one shape.** In the 2025-01-01 `IntroducedSince` call, 348 of 5,245
  rows are `Active=false` with no `Request`. Every one of them, and no other row, carries
  `CurrentStatus.ActionDate = 0001-01-01`, the .NET minimum date. That is 340 versions only that
  call returns, plus 8 repeat copies. Read that date as null.
- Status rows repeat too: 40 of the 38,847 in 2025-26 are byte-identical to another, one of
  them `HB 1217`'s (see `bill_actions` under [Recommendation for #28](#recommendation-for-28)).

So dedupe versions on the key, not the whole row: one row per `(biennium, BillId)`. Prefer
`Active=true`, then a row that carries a `Request`, then a row whose `CurrentStatus` date is
real. Among sentinel-only copies (`HB 1217`), take the first served, and take the version's
status from the status-history feed, never from a sentinel `CurrentStatus`. Count the conflicts,
and never fail on a repeat.

## Q2: bill identity

`LegislationInfo` carries `Biennium, BillId, BillNumber, SubstituteVersion, EngrossedVersion,
ShortLegislationType, OriginalAgency, Active`. Measured over all 18 bienniums' `ByYear` lists (no
request beyond Q1's):

1. **`BillId` is a version id.** A number carries up to 5 `BillId`s in one biennium (`HB`, `SHB`,
   `2SHB`, `E2SHB`, and so on). Across 1991-92 → 2025-26 the versions number 1.24 (1999-00) to 1.38 (2023-24) per bill.
   `SubstituteVersion` and `EngrossedVersion` encode the version in data, so nothing needs to
   parse the prefix.
2. **`(Biennium, BillId)` is the version key**, once repeats are collapsed by the rule above.
   The `ByYear` lists repeat only `SB 5007`, identically; `GetLegislation` and `IntroducedSince`
   repeat with conflicting `Active` and `Request` values. **`Biennium` never
   differs** from the biennium asked for: 0 rows in all 36 lists.
3. **`(Biennium, BillNumber)` is unique across agencies and types, except initiatives.**
   - Every `B`, `CR`, `JM`, `JR`, `R` and `GA` number belongs to exactly one type and one agency.
   - The 26 shared numbers are all type `I`: each is one initiative filed in both chambers
     (`HI n` and `SI n`).
   - Seven of the 26 are also a House bill's number: 1000 in 2019-20, and 2081, 2109, 2111,
     2113, 2117 and 2124 in 2023-24.
   - In 2025-26 the initiatives are `IL26-001` and `IL26-638` (`HI` and `SI` filings of each), with
     `BillNumber` 26001 and 26638, outside the bill ranges.
4. **Stable across the biennium's two years.** A bill reintroduced in year 2 keeps its number and
   its `BillId`. 2,288 of 2025-26's versions appear in both years' lists. The status feed records
   the reintroduction as an action ("By resolution, reintroduced…").
5. **No identity crosses bienniums.** The same proposal in a new biennium gets a new number, and
   nothing in `LegislationService` links the two. The only candidate is the drafting `Request`
   number (`H-0113.1`), and it is unverified. A cross-biennium "same proposal" link would be
   an adjudicated fact, not a key.
6. **Companions are within the biennium.** `Legislation.Companions` lists `(Biennium, BillId,
   Status)` of the other chamber's bill. 2,174 of the 10,046 versions in 2023-26 carry one. A
   companion is a link between two keys, never a merge.
7. **#649's wires join with no lookup.** Every one of the 3,265 `LegislationInfo` rows in the
   1,872 `committee-exec-actions:2025-26:*` wires has a `BillId` present in the `ByYear` lists,
   and a `BillNumber` equal to the resource id's tail.

## Q3: call budget

**Headroom.**
- `USA_WA_WSL_MIN_REQUEST_INTERVAL` is unset in `/etc/usa-wa/.env`, so the rate is 0.5 s.
- The nightly ran 3 min 22 s to 6 min 42 s from 12-09 to 12-13, against `TimeoutStartSec=1800`.
- That leaves about 23 minutes. Small calls answer in 0.10–0.14 s, so the limiter, not the
  latency, sets the pace: about 2 calls a second.

**Nightly shapes, current biennium:**

| Shape | Calls per night | Wire time | Fits? |
|---|---|---|---|
| Per bill: `GetLegislation` per number + `GetSponsors` per version | 3,757 + 5,012 ≈ **8,770** | about 73 min | **no** |
| Rolling per bill: every number the trailing status window names | up to **2,432** in a 3-day window (2,249 on 2026-01-12, the reintroduction day) | about 20 min at peak | no margin |
| **Bulk** (recommended): `IntroducedSince(biennium start)` + `ByYear(y1)` + `ByYear(y2)` + `StatusChangesByDateRange(trailing 7 days)` + `GetLegislation` for the list-only numbers + `GetSponsors` twice per version (first seen, then settled) | about 5 bulk calls, plus at most **292** new versions (2025-01-13, the busiest day), each asked twice | about 6 min at peak, under 30 s most nights | **yes** |

The bulk shape's largest pieces were measured: `IntroducedSince` returned 7.9 MB in 2.0 s at
the biennium's end, and `ByYear` 1.3–1.6 MB in 0.36–0.63 s per year. The trailing window was 0
rows over 12-10 → 12-13 (the interim). In session it carries a few thousand rows. A full
re-read of the biennium's status (82 s, 13.6 MB) fits the budget too, but it is the heaviest
single call measured, so keep it to a weekly or a gap reconcile.

**Three notes on the bulk shape's sponsor calls.**

- **The peak of 292 counts only versions with status history.** It is each version's first
  action date. The 340 versions without history (Q1) also appear on some night. All 340 at once
  would add about 2.8 min, which still fits.
- **Two asks per non-engrossed version, by the 24-hour rule (Q4).** The first, on the first night a
  version is seen, records its list as first seen. The second records the settled list, on the first
  nightly run at least two calendar days after `IntroducedDate`. That date carries no time of day
  (all 5,245 rows read `T00:00:00`), so the second day is the earliest point sure to be past the
  window. No ask after that, and no weekly re-ask. A busy night is at most 2 × 292 calls,
  about 5 min.
- **"First seen" is the first nightly read, not the moment of publication.** The 08:00Z run is
  midnight Pacific, so a version introduced during the day is read some hours into its window,
  and the cosponsors who signed in those hours are already in its first list. Reading closer to
  publication would need a daytime poll in session: one `IntroducedSince(today)` call, then
  `GetSponsors` per new version. **Open for #28.**

**Backfill, the 17 closed bienniums (1991-92 → 2023-24).** Computed from the counts and the
measured times; no backfill was run.

| Piece | Calls | Wire time at 0.5 s |
|---|---|---|
| `ByYear` lists | 34 | about 1 min (55 MB) |
| `GetLegislation` per bill number | 74,790 | about 10.4 h |
| `GetSponsors` per version, engrossed versions skipped (Q4) | 91,968 of 98,255 | about 12.8 h |
| Status history, 2001-02 → 2023-24, by date range | 12 whole-biennium calls (about 82 s and 13.6 MB each), or 288 monthly windows | about 16 min |
| **Total, roll calls excluded** | **≈ 166,800** | **≈ 23.5 h** |

For scale, #649's per-bill sweep took 2,367 s for 4,730 bills. The faster route to the records
would be a single `GetLegislationIntroducedSince(1991-01-01)`. Extrapolated, it is about 135 MB in
one response; it was not tried ([Known limits](#known-limits)).

**Order and pace (owner, 2026-12-14).** The backfill comes second to readiness for the session.
It runs nightly, newest biennium first, from before 2027-01-11. From 01-11 to 04-25 it keeps
running in the session's quiet gaps, never ahead of the current biennium's harvest.

- **2023-24 first, and mostly held.** The `IntroducedSince(2023-01-01)` recording carries 4,801
  of its version records (3,452 numbers). Only the 89 numbers it lacks need `GetLegislation`.
  With the 4,539 sponsor calls, that is about 4,600 calls, or 39 minutes.
- **Each older biennium is 6,200–11,700 calls (0.9–1.6 h).** In a 30-minute nightly slot that is
  2–4 nights a biennium, and about 47 slots for all 17. It needs its own unit and slot, outside
  `usa-wa-pipeline.service`'s 1,800 s timeout and clear of the 08:00Z and ~09:22Z runs.
- **Engrossed versions are not asked (owner, 2026-12-14: engrossing never changes the list).**
  They are 6% of the versions (6,287 of 98,255), about 53 minutes saved.
- **Nothing is asked twice.** Each response lands in the raw store as fetched (#728), which is
  backed up nightly. A resumed run skips every resource id the store already holds, as #649's
  did.

## Q4: sponsorship shape

`GetSponsors(biennium, billId)` is per **version**. It is not `SponsorService.GetSponsors(biennium)`,
the member roster already harvested as `sponsors:<biennium>`. Each `Sponsor` carries
`Id, Name, LongName, Agency, Acronym, Type (Primary|Secondary), Order, Phone, Email, FirstName,
LastName`.

| Sample | Calls | Rows | Person (`person_crosswalk`) | Committee (`org_crosswalk`) | Unmatched |
|---|---|---|---|---|---|
| 2025-26 | 112 calls, 110 answered | 542 | 491 | 51 | **0** |
| 1991-92, 1997-98, 2003-04, 2009-10, 2015-16, 2021-22 | 60 | 297 | 288 | 9 | **0** |

- **The id spaces are disjoint.** No value is both a member id in `person_crosswalk` and a
  committee id in `org_crosswalk`. A sponsor's kind can therefore be decided by which crosswalk
  resolves its `Id`, with no reading of names or blank first names.
- **Committee sponsors are the substitute versions' primary sponsor.** Examples: 456 Ways &
  Means, 31634 Appropriations, 31647 Community Safety.
  - 2025-26: 40 of 40 sampled substitutes name a committee.
  - 1991-92 → 2021-22: 9 of 24 do, and the other 15 return **an empty list**.

  The originals and other types (106 sampled) are all persons, apart from 5 appointments that
  return empty.
- **`Legislation.PrimeSponsorID` keeps the person on every version.** 2,854 of 2,857
  substitutes in 2023-26 carry their original's prime sponsor. `Legislation.Sponsor` is display
  text (`WM(Robinson)`): never parse it.
- **Prime sponsor, bulk, 2023-26** (from `IntroducedSince`, no extra call):
  - 9,245 of 10,046 versions have a `PrimeSponsorID` that `person_crosswalk` resolves.
  - 785 are blank, all `GA` appointments.
  - 16 are id `5592`, the initiatives' "People of the State of Washington", which is not a person.
  - **Unmatched member ids: 0.**
- **The 24-hour window is the owner's knowledge of WA practice, not measured here.** Each
  version was asked once, so the recordings cannot show a list changing inside the window. The
  first session's two observations per version will measure it.
- **Gaps:**
  - `GetSponsors` faults on the new initiative ids (`HI IL26-638`: "Input string was not in a
    correct format").
  - Appointments return an empty list.
  - Engrossed versions return **every row twice** (20 of 20 sampled). **The owner (2026-12-14):
    engrossing never changes the list, so engrossed versions are not asked.** An engrossed
    version takes the list of the version with its number and `SubstituteVersion` and
    `EngrossedVersion = 0`. Where that version is missing, ask the engrossed one and dedupe on
    `(Id, Type, Order)`.
  - `Order` is 1-based in 1991-92, 1997-98 and 2003-04, and 0-based in 2009-10, 2015-16,
    2021-22 and 2025-26 (all 172 calls). Treat it as a rank, never an index.

## Q5: action history

- **What a `LegislativeStatus` row carries:** `BillId` (the version), `HistoryLine` (free text),
  `ActionDate` (date only), `Status` (a padded, truncated code), and the flags
  `AmendedByOppositeBody`, `PartialVeto`, `Veto`, `AmendmentsExist`. Two things are missing:
  - **A chamber.** The only chamber signal is inside the `Status` and `HistoryLine` strings,
    which no key may parse. Derive the chamber from the version's `OriginalAgency` and from
    #649's committee actions, or leave it null.
  - **An upstream id or sequence number.** Two actions on one version on one day are ordered only
    by wire position.
- **Full history per bill, from 2001-02.** For three 2025-26 bills (49–75 actions each), the
  per-bill rows equal the date-range rows exactly, in both directions.
  - `…ByBillId` returns one version's subset: `SHB 1491` 17 and `2SHB 1491` 10, of 75.
  - Before 2001-02, both shapes return empty: 1995-96 HB 1010, 1991-92 HB 1001 and SB 5001.
  - **The history is complete, not a window,** for 2001-02 onward. Older bienniums have records
    and sponsors but no action history from this service.
- **The date range is applied loosely.** The 2025-01-01 → 2026-12-31 range returned two actions
  on `SGA 9061` dated 2024-08-30. The feed scopes by biennium first, so de-duplicate rather than
  trusting the window to partition.
- **#649's `committee-exec-actions` wires add the committee step** (hearing date, committee,
  recommendation, signers) for the bills on a reported-out list. They complement this feed and
  replace none of it.

## Q6: roll calls (size only)

- **Call shape:** `GetRollCalls(biennium, billNumber)`, one call per number. It returns every
  version's floor votes (`Agency, BillId, Motion, SequenceNumber, VoteDate`, the four tallies,
  and `Votes` with `MemberId`).
- **2025-26:** 10 bills from the 709 the Legislature passed. Each had 2–4 roll calls; the calls
  were 13–23 KB and took 0.12 s.
- **Historical (HB 1001 in six eras):** 0–4 roll calls each. 1991-92 answers, so the floor is
  1991-92 or earlier.
- **Calls per biennium:** at least the bills passed (709 in 2025-26) and at most the bill numbers
  (3,757). A closed-biennium backfill is about 74,800 calls (about 10.4 h). `MemberId` joins
  `person_crosswalk` like a sponsor id.
- **Recommendation: stay parked** until the votes domain, which is last in the owner's session
  order. When it opens, ask only for the numbers whose trailing status window shows a floor
  action.

## `CoverageClaim`-ready statements

`source_slug="usa_wa_legislature"` throughout, and `audited_at=2026-12-13`. The `dimension` names
are proposals for #28 to settle.

| dimension | range_start | range_end | status | notes |
|---|---|---|---|---|
| `legislation_list` | `1991-92` | open | verified | `GetLegislationByYear` answers from 1991; 1990 and 1989 fault. 2 calls per biennium. Lists only versions with status history: inactive versions are missing (2025-26: 340), so it is not the complete version set. |
| `legislation_record` | `1991-92` | open | verified | `GetLegislation(biennium, billNumber)` returns every version of the number, both measures where an initiative and a House bill share one. 1989-90 faults. |
| `legislation_bulk_since` | `2023-24` | open | verified | `GetLegislationIntroducedSince(date)` has no upper bound and spans bienniums (2023-01-01 → 10,046 rows). It lacks Senate resolutions and some appointments. Earlier since-dates were not tried. |
| `legislation_status_history` | `2001-02` | open | verified | The date-range and per-bill operations agree exactly. Complete per bill, not a window. |
| `legislation_status_history` | `1991-92` | `1999-00` | absent | Empty, not a fault, for 1997-98 and 1999-00 (date range) and for 1991-92 and 1995-96 (per bill). |
| `bill_sponsors` | `1991-92` | open | verified | Per-version `GetSponsors`: 172 sampled calls, 0 unmatched ids. Faults on `IL26-…` initiative ids. Engrossed versions duplicate every row. |
| `bill_committee_sponsors` | `2025-26` | open | verified | 40 of 40 sampled 2025-26 substitutes name the reporting committee. The start is a bound from the sample, not a measured edge. |
| `bill_committee_sponsors` | `1991-92` | `2023-24` | assumed | Served but incomplete: 9 of 24 sampled substitutes (1991-92 → 2021-22) name a committee, 15 are empty. 2023-24 was not sampled. `CoverageStatus` has no "partial", so the rate lives in these notes. |
| `roll_calls` | `1991-92` | open | verified | Sampled in 6 eras plus 10 bills of 2025-26. The floor below 1991-92 was not probed. |
| `amendments` (#719) | `2003` | open | verified | `GetAmendments(year)`. 2002 and 2001 return empty, no fault. |

## Recommendation for #28

**The owner's checkpoint (2026-12-14) settled identity, scope (gubernatorial appointments), the
sponsorship cycle and the backfill's order; those are marked.** The rest are proposals for #28:
the dataset contracts, the `bill_actions` ordinal, a daytime poll for new versions in session, and
a `bill_lineage` link.

1. **Identity: structural bill keys, and one registry ULID per version (owner, 2026-12-14).**
   - **Why structural for the bill:**
     - WSL's own `(biennium, number)` is unique, stable through both years, and the key every
       neighbour already carries (#649's resource ids, #719's `BillNumber`, the roll calls).
     - No cross-biennium identity exists to adjudicate, so a registry entry for the bill would
       only mirror the structural key.
     - A merge or rename lifecycle never happens to a bill.
   - **The keys:**
     - `bill:<biennium>:<number>` for types `B`, `CR`, `JM`, `JR`, `R` and `GA`;
     - `initiative:<biennium>:<number>` for type `I`, its House and Senate filings being two
       versions of one measure.
   - **The type → namespace map is a typed vocabulary over `GetLegislationTypes`' codes**,
     pinned by a test, not a string match.
   - **The version is the registered entity.** The registry mints one ULID per
     `(biennium, BillId)`, as #313 does for roles: a stable public handle, so that no published id
     is an upstream string. It is the only ULID legislation needs. `bill_key` stays structural,
     with no registry entry.
     - Mint after the Q1 dedupe, so a repeated row never mints twice. Every distinct version
       mints, the history-less ones (2025-26: 340) included.
     - About 3,700–6,900 a biennium, about 104,000 across 1991-92 → 2025-26.
     - The registry kind's name (for example `bill_version`) is #28's to settle.
   - **Gubernatorial appointments are in (owner, 2026-12-14).** A `GA` has its own lifecycle
     (Senate confirmation, no sponsors), but it is handled and shown like a bill all session. It
     takes a `bill:` key and a row in `bills`.
   - **Open:** whether a `bill_lineage` link (same request, next biennium) is wanted. It would be
     an adjudicated fact, not a key.
2. **Datasets and their keys:**
   - `bills`: `bill_key`. Biennium, number, type, original agency, active flag, and the latest
     version's titles.
   - `bill_versions`: `(biennium, bill_id)`, with the registry's `entity_id` and `bill_key`.
     `bill_id` is an opaque WSL id here, never parsed. Carries substitute and engrossed version, introduced date, `request`, the
     fiscal and requester flags, current status, and `prime_sponsor_entity_id` through
     `person_crosswalk` (with the WSL id beside it).
   - `bill_sponsorships`: `(biennium, bill_id, observation, sponsor_wsl_id, sponsor_type)`.
     `observation` is `first_seen` or `settled` (Q3, Q4), each carrying its fetch time from the
     raw manifest, so a reader can tell how far into the window the first list was read. A closed
     biennium carries `settled` only. `sponsor_kind`
     (`person` or `committee`) is decided by which crosswalk resolves the id; an id neither
     resolves is counted and refused, never dropped silently. Carries `rank` from `Order`.
   - `bill_actions`: **there is no upstream id.** Proposed key: `(biennium, bill_id, action_date,
     ordinal)`, where `ordinal` is the row's position within its `(bill_id, action_date)` as
     served. The ordinal carries real weight: in 2025-26, 21,037 of 38,847 rows (7,533 groups)
     share a `(bill_id, action_date)` with another row. 40 rows are byte-identical repeats of
     another. The wire cannot tell a double-served row from an action really taken twice in a
     day, so keep them and let the ordinal separate them, rather than drop them. The alternative,
     a content hash of the line, breaks when WSL edits a history line's text. **Open for #28.**
   - `bill_companions`: `(biennium, bill_id, companion_bill_id)`, a link and never a merge. Or a
     list column on `bill_versions`.
   - Roll calls are parked (Q6).
3. **The harvest window:**
   - **Nightly:** the bulk shape in Q3 (about 5 bulk calls, plus `GetSponsors` per non-engrossed
     version first seen and once settled, plus `GetLegislation` for the list-only numbers). A weekly
     full status re-read reconciles the trailing window. No weekly sponsor re-ask: the list settles
     in 24 hours.
   - **Backfill:** a resumable job like #649's, guarded off the nightly, in its own unit and
     slot. Owner, 2026-12-14: nightly from before 2027-01-11, newest biennium first, and in the
     session's quiet gaps from 01-11 to 04-25 (Q3). Within a biennium: the lists, the status
     ranges, the records, then the sponsors.
   - **Resource ids:** `legislation:<biennium>:<number>`, then `legislation-list:<year>`,
     `legislation-since:<date>`, `legislation-status:<biennium>:<begin>:<end>` and
     `bill-sponsors:<biennium>:<bill id>`. Each must clear `test_no_prefix_is_a_prefix_of_another`,
     and the per-bill sponsor prefix cannot start with `sponsors`. In session `bill-sponsors:` is
     fetched twice per version; the raw store keeps each fetch with its own `fetched_at`, and
     staging tells `first_seen` from `settled` by it.
   - **This audit's recordings seed the store.** #728 imports them into the raw store, so the
     build adopts every biennium's `ByYear` lists, both bulk `IntroducedSince` calls and the
     status ranges rather than asking for them again.
4. **The parser hazards:**
   - repeated `(biennium, BillId)` rows, some with conflicting `Active` and `Request` (Q1);
   - `CurrentStatus.ActionDate = 0001-01-01` on inactive, `Request`-less rows: a null, not a date;
   - doubled sponsor rows on engrossed versions, if one is ever asked (Q4);
   - the `GetSponsors` fault on `IL26-…` ids;
   - actions dated outside the window asked;
   - `Order` starting at 0 or 1;
   - no chamber on an action;
   - a `?wsdl` that zeep reads as one `GetLegislativeStatusChanges`. Vendor `LegislationService`
     per #563 and call the overloads by message name.

## For #28

- **The brief's operation names are wrong.** `GetLegislationStatusChanges` is
  `GetLegislativeStatusChanges` (three overloads), and `GetLegislation` takes `billNumber`, not
  `bill_id`.
- The prime sponsor needs no per-bill call: the bulk `IntroducedSince` row carries
  `PrimeSponsorID`. Per-version `GetSponsors` is needed only for cosponsors and committee
  sponsors.
- Gubernatorial appointments (`SGA 9xxx`) are in the `ByYear` lists, and they are in scope
  (owner, 2026-12-14). Expect no sponsors (785 blank `PrimeSponsorID`s, an empty `GetSponsors`)
  and a confirmation lifecycle rather than a bill's.
- Sponsorship is two observations per non-engrossed version in session and one for a closed
  biennium (Q3, Q4). Engrossed versions are never asked.
  The 24-hour window is a WA fact for `usa-wa-common`.

## For #719

- **Q1:** `GetAmendments(year)` answers from **2003**, and 2001–2002 are empty.
  - Per year, 2003 → 2026: 1,365 · 973 · 1,616 · 1,225 · 1,859 · 1,296 · 1,929 · 1,477 · 1,668 ·
    1,071 · 1,248 · 841 · 1,375 · 850 · 1,222 · 1,685 · 2,277 · 1,967 · 1,963 · 1,411 · 1,621 ·
    1,137 · 2,217 · 1,841.
  - One odd-year call covers the regular and the special sessions: 2003 holds `Regular` 1,283,
    `1st Special` 81 and `2nd Special` 1.
- **Q5:** one current-year call (2026) was **1,290,736 bytes in 4.95 s**. Across the 24 years,
  the median was 6.4 s and the maximum 13.4 s. It is the slowest of the per-year operations, so
  pace it as #719 plans.
- **Identity:**
  - `Name` repeats within a year (5 in 2025, 2 in 2026, 3 in 2003), so it is not a key alone.
  - Every amendment carries `BillNumber`, and every 2025–2026 `BillId` is among the legislation
    versions above, so an amendment joins `bill_key` with no name match.
- Recordings: `amd_get_amendments_<year>`, all in `OVERSIZE.tsv`, with the full bodies in the
  research store.

## For #67

- The committee meeting items (`CommitteeMeetingItem.BillId`) carry a **version** `BillId` and no
  number. Join them through `bill_versions` `(biennium, bill_id)` → `bill_key`, a lookup and not
  a parse of the prefix.
- #649's committee actions carry `BillNumber`, so they join `bill_key` directly. All 3,265 rows in
  2025-26 resolve.

## Known limits

- **`GetLegislativeBillListFeatureData` was not measured.** Its WSDL describes it as "a .net
  DataTable for the LegislativeBillList SharePoint Feature": it takes no parameters, and its
  response has no fixed schema. WSL faulted with a server-side SQL timeout after 30 s, and the
  probe does not retry. The documented list operations cover the same ground, so nothing should
  be built on it.
- **`IntroducedSince` with a date before 2023 was not tried.** The single-call backfill route, an
  estimated 135 MB, is unmeasured. If it is wanted, test a mid-size date (for example 2015-01-01)
  after 04-25.
- **The status floor's edge is between 1999-00 and 2001-02.** The date range was asked only for
  January of year 1 in each biennium; the per-bill shape only of 1991-92 and 1995-96.
- **The roll-call floor below 1991-92 was not probed.**
- **The amendment years before 2001 were not asked.**
- **Committee-sponsor completeness before 2023 rests on 24 substitutes in six bienniums.** The
  9-of-24 rate is a sample, not a census.
- **The sponsor match rates use the published crosswalks:** `person_crosswalk` of 2026-12-09 and
  `org_crosswalk` of 2026-09-24. A member or committee registered after those would read as
  unmatched.
- **The oversize recordings live only on this host until #728 lands,** at
  `/home/exedev/usa-wa-research/641/`, outside git and outside the #434 backup. If the host is
  lost first, `OVERSIZE.tsv`'s digests still verify a re-fetch, but the re-fetch costs the 77
  calls again (about 7 min, 130 MB).
- **"First seen" is measured at nightly resolution.** Whether a daytime poll is wanted in
  session is open (Q3).
- **No cassette went into the test tree** (#396). They earn a place there only when #28's
  transport calls these operations.
