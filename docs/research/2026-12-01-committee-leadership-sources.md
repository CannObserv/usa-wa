# Committee leadership sources: chair, vice chair, ranking member (#643)

A read-only audit of every source that names Washington's **committee officers** (chair, vice
chair, ranking minority member and their variants), current and historical, done before anything
is built on them
([ARCHITECTURE.md § Audit before you build](../ARCHITECTURE.md#audit-before-you-build)). It
answers the [#643 pre-flight](https://github.com/CannObserv/usa-wa/issues/643#issuecomment-7296542657)
as corrected on the issue, for epic #640. No production code and no published change came out of
it.

Every request it made to a WSL service, the WSL website, a caucus site or the Internet Archive
is recorded under [`cassettes/643/`](cassettes/643/) (§ Evidence). `[measured]` marks a number
taken from those recordings, or from the nightly-built `data/pipeline.duckdb` (read-only, built
2026-11-30). `[stated]` marks what a source says about itself. `[unverified]` marks a claim this
audit did not check.

## Verdict

- **There are three usable sources, not one, and they attest different stages.**
  - **The Legislature's telephone directories** (70 editions, 1929–2025-26) are the historical
    backbone. Each names the chair of every standing committee, and from 1935 on the vice chairs,
    from 1977 on the ranking minority members. They are one cheap fetch per edition
    (115 MB in all), with no robots restriction.
  - **WSL `CommitteeActionService`** carries each signer's committee title, keyed by the WSL
    member id, on every committee report from 2003-04 on. Each report is dated, and nothing else
    dates a mid-session change. It joins `persons` without a name: 144 of 144 signers and 9 of 9
    committees in the sample.
  - **The day-one Journals** record adoption itself:
    - the Senate *votes* the committee assignments ("the proposed standing committee
      assignments were adopted");
    - the House *announces* the Speaker's appointments.

    Both print the full officer list.
- **The caucus Committee on Committees documents are proposals, and a weak source.**
  - The URLs can't be derived: no two years share a filename.
  - Two of the four caucus sites refuse automated clients (403, and a Cloudflare challenge).
  - The documents change between proposal and adoption. The Senate Democrats' November 2024
    proposal named Shewmake chair of Agriculture; the January 2025 revision and the adopted list
    name Chapman.
  - They are the only source for the **proposed** stage. Recommend them for v1 only if the owner
    wants a published `-elect` family; otherwise, as audit evidence.
- **The WSL website is current-only.** Its committee pages name every officer with explicit
  titles and carry the WSL committee id. They switch to the new session's committees before the
  vote, as an empty shell that states "not official until adopted by the Senate". The old
  `app.leg.wa.gov/Rosters` pages are gone (404). The site is useful as a nightly freshness check,
  not as history.
- **No other WSL operation carries a committee role.** Six non-vendored WSDLs were checked. The
  only role-bearing type is `CommitteeActionService`'s `Signature`.
- **Names join by surname within chamber and year, and the refusal rate is low but not zero.**
  - 5.0% of member-years share a surname with another member of the same chamber and year
    (12.5% in the 1930s House). 0.29% still collide with the first initial added: 25
    member-years, named in § Names.
  - The sources print an initial or a first name exactly where a collision exists
    (`Wilson, C.`, `Hunt, V`, `Olsen (Olaf)`).
  - Measured joins: 2025 House Journal 284/286, 2025 Senate Journal 139/141, 1963 Senate
    directory 299/299. Every miss has a named cause, and no row was fuzzy-matched.
- **The role shape: the owner chose A + C (2026-12-01).** Committee officers become *roles* on
  the committee org, not a membership attribute, because the title changes mid-term on one
  membership. Those roles get a proposed (`-elect`) stage from the caucus documents
  (§ Recommendation).

## Sources at a glance

| Source | Coverage floor | Gaps | Titles used | Lifecycle stage attested | Join, and its refusal rate | Cost | Robots / terms |
|---|---|---|---|---|---|---|---|
| **Telephone directories** (`leg.wa.gov/media/<hash>/<year>-telephone-directory.pdf`) | chair 1929, vice chair 1935, ranking 1977 [measured] | No edition for 1931, 1945, 1953, 1991 or 1994. No committee section in 1967-69 or 1975 (regular). No ranking in 1979–80. House section of 1979–80 not found | `Chairman`/`Vice Chairman` → `Chair`/`Vice Chair` (`Chairwoman` in 1977). `Ranking Minority Member` (1977), `Ranking Republican Member` (1985), `Ranking Member` (Senate, 2025). `*`…`******` legends vary by edition | adopted (published after the session opens; one snapshot per edition) | surname within chamber + year, initial or first name when printed. 1963 Senate 299/299 [measured]; structural 0.29% | 70 GETs, 115 MB total; hashed URLs come from one index page | `leg.wa.gov` serves no robots.txt (404) |
| **WSL `CommitteeActionService.GetCommitteeExecutiveActionsByBill`** | 2003-04 [measured] | 1999-00 and 2001-02 return no actions, even for bills listed as do-pass. Officers who never sign a report (Senate Rules, the Lt. Governor) never appear | `Chair`, `Vice Chair[, Operating\|Capital\|Finance\|Operating & Revenue]`, `Ranking [Minority] Member[, …]`, `Assistant Ranking [Minority] Member[, …]`, `Member` | **mid-session, dated** (`HearingDate` per report): observations, not effective dates | **WSL member id** → `person_crosswalk` (`usa_wa_legislature:<id>`): 144/144. Committee `Id` → `org_crosswalk`: 9/9 [measured] | one SOAP call per bill with committee action; order 10³ per biennium [estimate], 2–13 KB each | `wslwebservices` robots.txt `Disallow: /`; the service publishes a support policy ("not … legally binding") [stated]. Production already uses it |
| **Day-one Journals** (`leg.wa.gov/media/<hash>/sj_YY_001.pdf`, `hj_YY_001.pdf`; bound volumes per year) | bound volumes from 1889/1890; committee lists read in by 1923 (House sample) [measured] | Bound volumes skip non-session years. Only 2025 and 1923 sampled | as the directories; 2025 Senate `Vice Chair, K-12`; 1923 `chairman` | **adopted** (Senate vote under Rule 41; House announcement under Rule 1(H)) | as the directories. 2025 House 284/286, Senate 139/141 [measured] | daily journal 0.5–0.9 MB; bound volumes 7–60 MB each, **9.5 GB** for 242 volumes | as the directories. `sj_25_001` was issued twice (2025-01-15, 2025-01-20) |
| **WSL website committee pages** (`leg.wa.gov/about-the-legislature/committees/<chamber>/<code>/`) | current session only. IA holds the new site from 2024-12-10, the old SharePoint `MembersStaff.aspx` 2005–2024 for the House (the Senate's not found under `Senate/Committees/WM/`), `app.leg.wa.gov/Rosters` 2015–2025 | No history on-site. The old Rosters pages return 404 now | explicit per row: `Chair`, `Vice Chair`, `Vice Chair, Operating`, `Ranking Minority Member`, `Assistant Ranking Minority Member` (House); `Ranking Member, Capital` (Senate). Old site: `*`/`**` | adopted, current. A shell before adoption: "not official until adopted by the Senate" (IA, 2025-01-12) | **WSL committee id** in the schedule link (`committeeschedules#/House/31634`); members by "Last, First (Party)", no member id | ~40 pages × 80 KB | `leg.wa.gov`: none. `app.leg.wa.gov` robots.txt `Disallow: /` |
| **Senate Democratic caucus** (`senatedemocrats.wa.gov/wp-content/uploads/<yyyy>/<mm>/<name>.pdf`) | 2015 (on-site and IA) | No 2016, 2018, 2019, 2020, 2026. Filenames change every year | `Chair`, `Vice Chair[/Housing\|/Operating…]`, `Ranking`, `asst. ranking`, `(ranking)` | **proposed** (Nov–Dec); January revisions | surnames, initial on ties; chamber + caucus + biennium list | ≤ 260 KB each | robots allows all |
| **Senate Republican caucus** (`src.wastateleg.org/wp-content/uploads/…`) | 2019 (IA) | only 2019 and 2025-26 found | `*` (2019), `, Ranking` (2025) | proposed | surnames | small | **403, Cloudflare JS challenge** to automated clients: IA only |
| **House Democratic caucus** (`housedemocrats.wa.gov/tmp/<yyyy>/<mm>/…pdf`, then blog posts) | 2013 (on-site) | PDFs for 2013, 2015, 2017, 2021-22 only; 2019, 2023 and 2025 are per-member press releases | `Chair`, `Vice Chair`, `vice-chair` | proposed ("elected by the caucus") | surnames | small | robots: only a `Slurp` rule |
| **House Republican caucus** (`houserepublicans.wa.gov/wp-content/uploads/…`) | 2019 (IA) | 2019 and 2021-22 only | `(R)` = **Ranking**, `(AR)` = Assistant Ranking | proposed | surnames | small | **403** to automated clients (robots.txt itself 403): IA only |

Not usable, and why:
- **WSL `GetCommitteeMembers` / `GetActiveCommitteeMembers`:** no title field. `Member` carries
  `Party, District, Phone, Email, FirstName, LastName` plus the inherited `Id, Name, LongName,
  Agency, Acronym` (vendored WSDL).
- **The members PDF:** chamber officers only (#479).
- **The pictorial directories:** 40–75 MB scans, no committee section sampled.
- **`app.leg.wa.gov/Rosters/CommitteeMembersBy*`:** 404 since the redesign; IA snapshots in
  2015 and 2025 (the 2025 ones as `ExportToExcel`).

## The lifecycle: proposed → adopted → mid-session

| Stage | When | What attests it | Measured instance |
|---|---|---|---|
| **proposed** | Nov–Dec before the session; revised up to the week before | each caucus's Committee on Committees document; House Democrats' press releases ("elected by the House Democratic Caucus to serve as Chair") | SDC 2027 created 2026-11-23, modified 11-24. SDC 2025: 2024-11-20, revised 2025-01-08 ("January changes"). SRC 2025-26: 2024-12-12. HRC 2021-22 "FINAL": 2020-12-23. SDC 2023 issued twice (2022-11-30, 2022-12-01) |
| **adopted** | day one of the odd-year session | **Senate:** Rule 41, "The president shall appoint all … standing committees … The appointment … shall be confirmed by the senate". 2025: "On motion of Senator Riccelli, the proposed standing committee assignments were adopted", then the list "as of 01/13/2025". **House:** Rule 1(H), "The speaker, in open session, shall appoint committee chairs as selected by the majority party caucus". 2025: `ANNOUNCEMENTS / COMMITTEE APPOINTMENT(S)`, no vote | `sj_25_001`, `hj_25_001` [measured] |
| **published** | weeks after adoption | the directory edition ("2025-26 Telephone Directory & Committee Assignments"); the website's member lists | the 2025-26 directory is byte-identical between IA (2025-04-13) and today [measured]: never revised |
| **mid-session** | any day | `CommitteeActionService` signatures, dated by `HearingDate`; the website's current state; Journal announcements [unverified]; mid-biennium directory editions (`1977-79 (1978)`, `2005 … rev`) | 2021 Senate Ways & Means signers include `Vice Chair, Operating & Revenue`; 2025's are `Vice Chair, Operating`, `…, Capital`, `…, Finance` |

Proposals do not survive unchanged. In 2025 the Senate Democrats' Agriculture chair changed
between the November proposal (Shewmake) and the January revision (Chapman, after Nguyen's
departure). The adopted list matches the revision. The proposal is evidence of intent only. It's
the counterpart of #600's `state_senator_elect`, but less reliable: an election certifies a
member-elect, and nothing certifies a caucus proposal.

## WSL `CommitteeActionService`: the dated source

The service has 17 operations. The by-committee ones (`GetDoPassByCommittee`, …) return
`LegislationInfo` only, which makes them bill lists. `GetCommitteeExecutiveActionsByBill(biennium,
billNumber)` returns `CommitteeAction` → `CommitteeRecommendations` → `Signatures[]`, and each
`Signature` is `MemberId, Name, Position, PositionSort`. SB 5167 (2025-26), Senate Ways & Means,
2025-03-27, `DPS` majority report [measured]:

```
18265 Robinson   Chair
15809 Stanford   Vice Chair, Operating
20732 Trudeau    Vice Chair, Capital
23902 Frame      Vice Chair, Finance
...
(DNP minority report) 29101 Gildon  Ranking Member, Operating
                      34047 Torres  Assistant Ranking Member, Operating
                      31535 Dozier  Assistant Ranking Member, Capital
```

- **The floor is 2003-04** [measured, sampled]. Before it, the sample is four bienniums and
  six bills, every one with empty actions:
  - 1991-92 and 1997-98: HB 1001 and SB 5001 only, which may simply have had no action;
  - 1999-00 and 2001-02: one House Judiciary bill each (HB 1046, HB 1305), which
    `GetDoPassByCommittee` lists as do-pass.

  A build confirms the floor over a whole biennium before it claims it.
  Titled signatures appear for both chambers from 2003-04 (the House) and 2005-06 (the
  Senate). The two 2003-04 Senate reports sampled carry only two `Member` signers each, which
  is partial or genuine [unverified].
- **It observes; it doesn't appoint.** A title appears only when its holder signs a report, so
  the evidence is dated sightings: first and last seen per title per biennium. A chair absent
  from every executive session is invisible, and so is a committee that reports no bills
  (Senate Rules).
- **Titles name the minority's officers whichever report they sign.** The minority's ranking
  members sign `DNP` or `w/oRec` reports, so both caucuses' officers appear.

## Telephone directories: the historical backbone

There are 70 editions on `leg.wa.gov/legislators/legislator-directories/`, all fetched and
measured [measured, keyword presence per edition, not parsed rows]:

| Period | Chair | Vice chair | Ranking | Notes |
|---|---|---|---|---|
| 1929, 1933 | yes | none | none | `Rules and Joint Rules—President, Chairman` |
| 1935–1965 (no edition for 1945, 1953) | yes | yes | none | `Chairman` / `Vice Chairman`; first names in parentheses on ties (`Hall (Oliver)`) |
| 1967-69 | — | — | — | no committee section |
| 1967, 1969, 1971-73, 1973, 1973-75 | yes | yes | none | |
| 1975 | — | — | — | the regular edition has no committee section; `1975 Ex S` has one |
| 1977, 1978 | yes | yes | **yes** | `Ranking Minority Member` inline; `Chairwoman` / `Vice Chairwoman` |
| 1979, 1980 | Senate only | yes | none | the tied 1979–80 House's section not found [unverified] |
| 1981–2025-26 (no edition for 1991, 1994, 2024) | yes | yes | yes | ranking by legend: `#`, `*`, `**`, up to `******` (2025 Senate: Ranking Member, Operating / Capital, and the Assistant ranks) |

- **The text layer is OCR before about 2005, and noisy.** For example `A.eronautles`, `Mlze`,
  `•craswell`, `VIce`, and the 1999 legend itself: `* - I<anking Minority Member`,
  `*-Ranking tV1illtlril!l Mt'nlhcr`. A parser can't read the legend to learn what each star
  means. The mapping is per edition, curated once.
- **The grammar changes.**
  - Before 1985: `Committee (N)-A, Chairman; B, C, …` (commas between members).
  - From 1985: semicolons.
  - 1963 nests sub-chairs: `Dore (Chairman, Committee on Appropriations)`.
  - Each edition also has a by-member section ("Senate Individual Committees") that a parser
    can cross-check against.

## Names: the join, and what it refuses

- **No member id is printed** in the directories, the Journals or the caucus documents. Each
  row is a surname, plus an initial or a parenthesised first name only when two members of the
  chamber share the surname.
- **The join is a lookup:** `(chamber, biennium, surname[, initial])` against that biennium's
  member list. The list is `stg_roster_members` unioned with `stg_wsl_sponsors`; the 2025 House
  shows why both are needed (below).
- **A key with two candidates is refused and named, never fuzzy-matched.**

Measured:
- **2025 House day-one Journal:** 286 rows, 284 joined.
  - `Caldier` is in the 2025 roster, but the 2025-26 WSL sponsor list blanks her (a departed
    member's stub). The join set must therefore include the roster.
  - One row was this audit's parser splitting `Ortiz-Self` across a line break.
- **2025 Senate day-one Journal:** 141 rows, 139 joined.
  - `Heck` is the Lieutenant Governor, not a senator. That's a correct refusal; route it to the
    President of the Senate (#644).
  - One `Wilson, C.` row lost its initial in this audit's parser.
- **1963 Senate directory:** 299 name rows, all joined against the 1961 ∪ 1963 roster (Senate
  terms are four years, so one roster `year` holds only half the chamber).
- **The collision rate, across 8,588 roster member-years 1889–2025:**
  - 426 (5.0%) share a surname within their chamber and year; the worst decade is the 1930s
    House, at 12.5%.
  - 25 member-years (0.29%) still collide with the first initial. These are the names a join
    must refuse unless the source prints more:

    > 1897 House Edwards (J. M. / John O.) · 1911 House Christensen (William P. / Walter T.) ·
    > 1913 House Arnold (W. E. / William A.) · 1925 House Johnson (Levy / Lee H.) · 1933 House
    > Wilson (J. Ivan / James W. / John N.) · 1939 House Miller (Fred / Frank O.), Hurley
    > (Joseph E. / John R.) · 1941 and 1945 House Miller (Fred / Floyd C.) · 1943 House
    > Fairchild (Art T. / Archie H.) · 1949 House Miller (C. C. / Clyde J.) · 1971 Senate Ridder
    > (Ruthe / Robert C.)

    The directories disambiguate some of these with a first name (`Olsen (Olaf)`-style), which
    the parser may use. A bare initial is not enough for them.
- **CAS needs no names.** Its member ids joined 144 of 144 signers, and its committee ids 9 of
  9 committees, across 2003–2025 samples. Through `org_crosswalk` it also inherits #447's
  lineage.

## Parser hazards

- **`(R)` collides with the party suffix.** In HRC documents it means **Ranking** (`Stokesbary
  (R)`, legend `R = Ranking, AR = Assistant Ranking`). Elsewhere `(R)` and `(D)` are party
  (2025 House Journal: `Reeves, Chair (D)`).
- **Star legends are per edition and per chamber.** In 2025 the Senate's `**` means "Ranking
  Member, Operating", while the House's `**` means "Asst. Ranking Minority Member".
- **Officer qualifiers are open-ended:**
  - `Vice Chair, K-12` / `Vice Chair, Early Learning`;
  - `Vice Chair/Housing` / `Vice Chair/Local Government` (SDC 2027);
  - `Vice Chair, Operating & Revenue` (2021).

  Read them as a free `qualifier`, never against a fixed list.
- **Heading typography in caucus documents** uses `–`, `-` and `—`, with and without `new
  size:` (the brief's observation, re-measured).
- **The Lt. Governor appears in four forms:** `President`, a surname (`Cherberg`, `Heck`),
  `Lt. Gov. Owen`, or the bare title `Lieutenant Governor` (2013). None of them joins a senator.
- **Blank slots:** the SDC November 2024 proposal prints `_______, Ranking` for minority seats
  not yet named.
- **The brief's 2027 counts, corrected:** 14 `Chair` (Rules: `Lt. Governor`), **19** vice-chair
  rows (not 14), and 64 `Member`.
  - Early Learning and Transportation have two vice chairs each.
  - Housing & Local Government has two qualified vice chairs.
  - Ways & Means has three.
  - `Wilson, C.` appears 4 times. The file was created 2026-11-23 and modified 2026-11-24.

## Recommendation (v1)

**Sources, in this order:**
1. **The directories:** the history, one edition per year, adopted stage.
2. **The day-one Journals:** the current biennium's adoption, with its date, from `sj_YY_001` /
   `hj_YY_001`. The bound volumes cost 9.5 GB and are left for a later, targeted pre-1929 pass.
3. **`CommitteeActionService`:** dated mid-session sightings from 2003-04 on, joined by id. It
   cross-checks every directory row it overlaps, and it is the only evidence of a mid-term
   change.

The website stays a nightly freshness check for the current biennium. The caucus documents
are kept only if the owner wants the proposed stage.

**The coverage a v1 can claim** [measured, subject to the parse]:
- **Chair:** 1929–2025-26, in 68 of the 70 editions. Missing: no edition for 1931, 1945, 1953,
  1991 or 1994; no committee section in 1967-69 or 1975 (regular); the 1979–80 House
  unconfirmed.
  The Journals can fill the years without an edition; 1923 shows the lists are read in.
- **Vice chair:** from 1935. **Ranking minority member:** 1977–78 and 1981 on.
- **Dated mid-session observations:** 2003-04 on.
- **The join:** about 99.7% of name rows structurally, with the 0.29% refused and named
  (above). Every refusal is a row someone resolves, never a guess.

**The role shape: the owner's decision, 2026-12-01: "go with A + C".** Officer roles on the
committee org (A), with a proposed stage from the caucus documents (C). B is declined. The three
options as they were put:

- **A. Officer roles on the committee org (recommended; chosen).**
  - What: new `role_type`s `committee_chair`, `committee_vice_chair`,
    `committee_ranking_member`, `committee_assistant_ranking_member`, keyed structurally
    (`committee-chair-role:<committee id>`), with the source's qualifier (`Operating`, `K-12`) in
    `roles.qualifier`. Assignments are spans like `committee_member`, with `start_basis`
    `dated` (the Journal's day one) or `observed` (a CAS sighting).
  - Why: it fits ONTOLOGY.md § "Adding a fact", rule 4: a title changes over a membership's
    life ("a value that varies over time on one key is not a column"). The 2025 Senate
    vice-chair split is one example.
  - Cost: a `roles.role_type` `accepted_values` change, so a minor contract bump.
- **B. A `title` attribute on the `committee_member` assignment (declined).**
  - Why it's simpler: no new roles.
  - Why it's worse: a mid-session change would have to split the membership span, which
    misstates tenure, and the multi-vice-chair committees need a list-valued attribute.
- **C. A or B, plus a proposed stage (chosen, with A).**
  - What: `committee_chair_elect`-style roles from the caucus documents, following #600's
    `state_senator_elect`.
  - Against it, for v1: the proposals are revised before adoption (2025), two of the four caucus
    sites block automated fetches, URLs can't be derived, and only 2–7 bienniums per caucus
    survive. If the owner wants it, start with the Senate Democrats (2015 on, on-site), and
    expect the other three to be IA-only or missing.

**What A + C asks of the build.** These are the audit's constraints for the issue that builds
it, not a design:

- **The proposed stage ends at adoption, whatever happens to it.** A proposed role closes on
  day one of the session, when the Senate's vote or the House announcement attests the adopted
  role. That's #600's shape, where `state_senator_elect` precedes the seat. A proposal that
  isn't adopted closes the same way. Its absence from the adopted list is the evidence, so no
  "rejected" outcome is invented.
- **There are several proposals per cycle.** SDC issued two for 2023 (2022-11-30, 2022-12-01)
  and two for 2025 (2024-11-20, then the 2025-01-08 "January changes"). Each is a dated
  revision in `raw/`, and the latest before day one stands for the stage. Never merge them.
- **Coverage is mostly forward capture.** Past proposals survive for only 2–7 bienniums per
  caucus (the table above). The stage pays off from 2027-28 on, if each caucus document is
  archived when it is published. SDC's 2027 proposal is live today.
- **Two caucus sites refuse automated clients.**
  - SRC answers with a Cloudflare challenge; HRC answers 403.
  - Their documents come through the Internet Archive or as an operator-supplied file with
    its digest, the #219 raw-store pattern. Never by impersonating a browser to get past the
    block.
  - The House Democrats publish per-member press releases after 2021, not a roster, so their
    proposed stage is a set of releases to enumerate. One release names one chair.
- **Not every slot names a member.** Blank minority slots (`_______, Ranking`) create no role.
  `Lt. Governor | Chair` on Senate Rules goes to the President of the Senate (#644), never to
  a senator.
- **Name joins use the member-elect list.** Proposals precede the session, so a proposed role
  joins against the `-elect` members (#600's 2027-28 `sponsors` wire) as well as the returning
  ones, with the same refusal rule.

A later issue builds it. Its Phase A archives each source into `raw/` like the roster PDF
(#219), and these cassettes stay as the audit's evidence.

## Evidence

- **[`cassettes/643/`](cassettes/643/):** 79 vcrpy cassettes, 4.0 MB, one request each. Every
  one replays offline under `record_mode='none'` with sockets refused [measured, 79/79]. They
  are:
  - 23 `CommitteeActionService` calls;
  - 6 WSDLs (`Amendment`, `CommitteeAction`, `Legislation`, `LegislativeDocument`,
    `RcwCiteAffected`, `SessionLaw`) and the WSL services index;
  - 9 robots.txt files;
  - 12 Internet Archive CDX queries, and 4 IA `id_` copies;
  - the website's committee pages (2), the directory and journal index pages, and 2 Rosters 404s;
  - caucus sites: SDC ×7, HDC ×9 (PDFs, posts and their redirects), and HRC's and SRC's
    403s (one each). Their documents found through the Internet Archive are among the 4 `id_`
    copies above.
- **[`cassettes/643/OVERSIZE.tsv`](cassettes/643/OVERSIZE.tsv):** 81 responses whose cassette
  would pass the 256 K ceiling: the 70 directories, the journals, and the larger caucus PDFs.
  Each row gives the URL, status, byte count, SHA-256 and fetch time; the cassettes themselves
  were not committed. A re-fetch is compared by digest. Re-fetches the same day matched on all
  11 duplicate URLs.
- **Recorder settings:** the legislature conftest's keys for SOAP (`method, scheme, host, port,
  path`; body matching off, so one operation per file); `query` added for GETs;
  `record_mode='once'`; `decode_compressed_response=True`; `Cookie`, `Authorization` and every
  `*set-cookie*` response header stripped, including IA's `x-archive-orig-set-cookie`. A 5xx
  from IA was deleted and re-fetched, never kept.

## For later issues

**For #644:** the President of the Senate chairs Rules in every directory edition sampled:
1929 `Rules and Joint Rules—President, Chairman`, 1963 Cherberg, 1985 Cherberg, 1995
Pritchard, 2003 `Lt. Gov. Owen`, 2013 `Lieutenant Governor`, 2020 Habib, 2025-26 Heck. The 2025
Senate Rules 2 and 50 make the President pro tempore the vice chair, and Rule 50 makes the
Lt. Governor "a voting member and the chair". `CommitteeActionService` never attests it, because
Rules signs no reports. Posted on #644.

**For #479:** the members PDF needs no officer section for committees. The directories carry
it from 1929, and the 2025 day-one Journals print the adopted list.

**For the cassette policy:** the seven WSL test cassettes still carry a `Set-Cookie` response
header. They're harmless (session cookies), but the stripping rule here should apply to them at
their next re-record.

## Known limits

- **Directory coverage is keyword presence per edition, not parsed rows.** A build's parse
  turns it into counts; the numbers above bound what it can claim.
- **The 1979–80 House section** of the directories was not found, and was not searched for
  beyond keywords.
- **Journals:** only 2025 (both chambers, day one) and 1923 (House) were sampled. Pre-1929
  coverage, Senate practice before 2025, and mid-session announcements are [unverified].
- **`CommitteeActionService`:** 23 calls across 2003–2025. The 2003-04 Senate's partial
  signatures and the per-biennium call count are [unverified].
- **Pictorial directories** (1951–2025, 40–75 MB each) were not sampled.
- **The HDC press-release era** (2019, 2023, 2025) was not enumerated post by post.
- **This audit's own parsers** produced the two artifacts named in § Names. A build's parser is
  held to its own tests.
- **Privacy:** until switched midway, the recorder's `User-Agent` named this repository's
  issue URL, so the external sites saw it. Later requests sent a generic agent string.
