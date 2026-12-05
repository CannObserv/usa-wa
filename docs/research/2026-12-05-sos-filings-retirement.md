# SOS WhoFiled filings: retire or keep (#333)

The design pass the [09-23 triage](https://github.com/CannObserv/usa-wa/issues/333#issuecomment-5804782574)
asked for, before anything is deleted. It answers that triage's four questions and ends in a
recommendation. The sources are the repo at `origin/main` `da53fd88`, prod's own API, catalog and
journal, and power-map read through the GitHub API. Nothing here re-probed `eledataweb.votewa.gov`:
the 2026-12-04 nightly's journal already shows the three 500s. The live requests the recovery
routes would need are listed under [§ Recovery routes](#3-recovery-routes-for-2020). They ran
after the owner approved them on 2026-12-05, and the owner decided to retire the source.

## Verdict

**Retire the source** (the owner's decision, 2026-12-05). The harvest, its staging model, its key test and the published
`stg_sos_filings` dataset all go. The `usa_wa_sos` Source row and its two coverage claims stay,
because they record the retirement as a fact the API can serve.

- **The 500 is not an outage.** It is the retirement the source already declares. The feed
  serves 2008–2018 and is `absent` from 2020 on, a claim in `coverage.py` since
  2026-08-09 (audited 08-06) and served at `/api/v1/sources/usa_wa_sos/coverage`. The raw harvest asks only
  for 2020-on years, so it has never landed a byte and never can.
- **Nothing reads it, and nothing plans to.** #99, the one planned consumer, closed as not
  planned. #101 moved the House Position seat to the results source, and #140 lists the feed as
  "exhausted … not a seat source". `conformed/citations.py` names `stg_sos_filings` only to say
  it is not per-entity addressable. power-map does not pin it, and the API journal shows no
  fetch of it.
- **What it uniquely carried, the dataset never published.** The export has 30 columns.
  `stg_sos_filings` keeps 5 of them (ballot name, party, race, district, date), and
  `stg_sos_results` carries all five for every general-election candidate.
- **Removing it costs a delist, not a version bump.** Since #385, schema versions are
  per-dataset, so no other dataset's version or `contract_hash` moves. #314's precedent applies
  as written: the catalog entry stops appearing, and the four minted version directories stay.
- **Retiring it also ends a nightly cost:** three requests a night to a dead endpoint, three
  waived `ERROR` tracebacks in the journal, and an `ACCEPTED_OUTAGES` entry whose
  self-clearing can never fire.

## 1. What the source carries

`GET eledataweb.votewa.gov/Candidates/ExportToExcel?electionDate=<YYYY>11&countyCode=xx` serves
CSV, one row per filed candidate for every office on that general's ballot. The adapter's test
cassette (`whofiled_2016.yaml`, recorded 2026-07-17, HTTP 200) holds 380 rows for 2016 and these
30 columns:

| Group | Columns |
|---|---|
| Race | `ElectionId`, `RaceJurisdictionTypeID`/`Name`, `RaceJurisdictionID`/`Name`, `CountyDisplay`, `RaceID`, `RaceName`, `RaceLevel`, `IsPartisanOffice`, `TermLength`, `TermTypeID`, `TermFullLabel` |
| Candidate | `BallotID`, `BallotName`, `PartyName`, `IsWriteIn`, `DisplayOrder` |
| Contact | `MailingAddress`, `MailingCity`, `MailingState`, `MailingZipCode`, `Phone`, `Email`, `Website` |
| Candidacy | `FilingDate`, `IsFilingApproved`, `IsWithdrawn`, `WithdrawnDate`, `AttachmentID` |

**Unique to this source**, among what this deployment harvests:

- the **declared-candidate universe**: people who filed and withdrew, and people who appeared
  only on a primary ballot;
- the **SOS filing date**, withdrawal date and write-in flag;
- **contact detail**: mailing address, phone, email and website;
- **term labels**, such as an unexpired-term race;
- **every office class**, not just the legislature.

**What the dataset published.** `staging/sos.py` `filing_rows` keeps `BallotName`, `PartyName`,
`RaceName` and `RaceJurisdictionName`, plus the election date and provenance. None of the unique
columns above ever reached `stg_sos_filings`.

**Served span.** The feed serves 2008–2018. `coverage.py` declares the 2008 floor as the PDC
winner floor rather than a probed bound, and 2018 as the last general before SOS moved filings to
Power BI. 2016 returned 200 on 2026-07-17 (the cassette) and 201811 returned 200 on 2026-08-06
(the claim's audit). From 2020 the feed is `absent`: 202011 returned 500 on 2026-08-06.

### Why the harvest never landed anything

| When | What |
|---|---|
| 2026-07-17 | #100 builds the filings adapter. Its cassette records 2016. |
| 2026-08-09 | #180 declares the feed from the 2026-08-06 audit: `verified` 2008–2018, `absent` 2020 on. #169 caps the Postgres-tier `filings/harvest.py`'s `--to-year` at the claim's ceiling. |
| 2026-09-03 | #304 adds the raw-store harvest (`e1275de0`). It asks for the harvest biennium's general-election years and the lookahead year, with no cap. Its first run requests 202411 and 202511 and gets a 500 for each. |
| 2026-09-08 | #352 waives the "outage" in `ACCEPTED_OUTAGES`, to clear itself on recovery. |
| 2026-10-05 | #412 PR F (`88964d85`) deletes the Postgres harvest, and the last code that read the ceiling goes with it. |
| 2026-11-30 | 202611 joins the window, so a night has 3 errors. |

Every cohort the raw harvest has asked for is inside the declared `absent` span. The issue's own
probes (202311, 202408, 202411) are inside it too. The acceptance is meant to clear itself when
the feed recovers, but that can happen only if SOS reopens 2020-on on this export, which the
declared claim says it will not.

## 2. What covers it elsewhere

| Need | `usa_wa_sos_results` (harvested) | PDC `3h9x-7bvm` (harvested: winners only) | WhoFiled |
|---|---|---|---|
| Who was on the **general** ballot, per race, legislative | yes, 2008 on, with votes | winners only, as harvested | 2008–2018 |
| Who was on a **primary** ballot only | no: the harvest fetches the general's Legislative export only | in the dataset (`on_primary_election_ballot`, `primary_election_status`), not harvested | 2008–2018 |
| When a candidate declared | no | `declared` (2024 House winners: 2024-05-06, filing week), `registered` | `FilingDate`, 2008–2018 |
| Contact | no | `candidate_email`, committee address and phone | 2008–2018 |
| Withdrawn and write-in candidates | no | `active_candidate`; withdrawal and write-in flags not seen | 2008–2018 |
| Non-legislative offices | no | in the dataset, not harvested | 2008–2018 |

The PDC column list comes from the adapter's own cassette
(`campaign_finance_summary_house_2024.yaml`, recorded 2026-07-07). It shows the 98 seated 2024
House winners, every one of them carrying `candidate_email` and a `declared` date. The cassette
holds winners only. Probe P4 shows that the dataset also carries the rest: 266 State
Representative candidacies for 2024, 50 of them `Lost in primary`. Probe P3 defines `declared` as
"the date the candidate campaign declared their candidacy with the Secretary of State". That is
the SOS filing date, carried by PDC.

**So the 2020-on reclaim route, if one is ever wanted, is PDC, not SOS.** The dataset is already
in the deployment's transport and on the SoQL host the PDC adapter uses. Reaching non-winners
would mean widening the `$where`, not adding a source. No consumer wants it today, so no issue is
filed. See [For later issues](#for-later-issues).

## 3. Recovery routes for 2020+

| Route | Status | Live request it would take |
|---|---|---|
| The WhoFiled `ExportToExcel` itself | Retired for 2020 on (declared and observed). Not re-probed: the 12-04 journal shows the 500s. | none |
| The SOS Power BI report | Not recordable as a cassette. Never drive a browser at it (owner directive). Whether it has an export is unknown. | none |
| A data.wa.gov mirror of the SOS candidate filings | **None exists** (P1, P2) | **P1**, **P2** |
| PDC `3h9x-7bvm` as the candidacy route | **Confirmed**: it carries non-winners, and `declared` is the SOS declaration date (P3, P4) | **P3**, **P4** |
| The SOS helpdesk, (800) 448-4881 | Needs a human: the owner's option. Not needed for the recommendation. | none |

Proposed probes, each a single GET, recorded under `cassettes/333/` with one request per file, and
any body over 256 K listed in `OVERSIZE.tsv` by digest:

- **P1** `https://api.us.socrata.com/api/catalog/v1?domains=data.wa.gov&q=candidate&limit=100`:
  Socrata discovery. Does data.wa.gov carry any SOS candidate-filing dataset?
- **P2** `https://api.us.socrata.com/api/catalog/v1?domains=data.wa.gov&attribution=Secretary%20of%20State&limit=100`:
  everything attributed to SOS on data.wa.gov.
- **P3** `https://data.wa.gov/api/views/3h9x-7bvm.json`: the PDC dataset's column metadata, for
  the defined meaning of `declared`, `registered` and `on_primary_election_ballot`.
- **P4** `https://data.wa.gov/resource/3h9x-7bvm.json?$select=primary_election_status,count(*)&$where=office='STATE REPRESENTATIVE' AND election_year='2024'&$group=primary_election_status`:
  does the dataset hold primary losers and withdrawals for a year after 2020?

None of them can change the verdict. They decide only what [For later issues](#for-later-issues)
can claim about a reclaim route.

**Probe results** (2026-12-05 ~05:08Z, all HTTP 200, recorded in
[`cassettes/333/`](cassettes/333/)):

| Probe | Result |
|---|---|
| P1 | 38 datasets: 23 from PDC (campaign finance, lobbying, enforcement) and 15 Asotin County election-results sets. **No SOS candidate-filing dataset.** The body is 442,379 bytes, so it is not committed: see [`OVERSIZE.tsv`](cassettes/333/OVERSIZE.tsv). |
| P2 | One item: `bk3x-v4pt` *Statewide Elections Data*. It is an `href` link page (`backend: not_a_dataset`, 2010–2016), not data. Its links are voter participation, registration counts and the VRDB download form. **No filings.** |
| P3 | `3h9x-7bvm` *Campaign Finance Summary* (PDC). `declared`: "the date the candidate campaign declared their candidacy with the Secretary of State". `active_candidate` is false for withdrawn or discontinued campaigns. The ballot flags are "incomplete or missing" before 2024. |
| P4 | 2024 State Representative: 178 `Qualified for general`, **50 `Lost in primary`**, 1 `Not in primary`, 37 with no status. That is 266 candidacies in all, against the 98 winners the adapter harvests. |

**So no SOS route for 2020 on exists outside Power BI, and PDC already carries the candidacy
universe** (declared date, primary outcome, withdrawal, email) at the host the PDC adapter
reads.

## 4. The cost of retiring

**The catalog.** `docs/PIPELINE-PUBLICATION.md` § Publication and § Schema versions:

- **Delisting is the whole retraction** (#314). `catalog.json` is rebuilt from
  `PUBLISHED_DATASETS` on every run, so the entry stops appearing the next night. The four
  version directories (`v20260903T085702Z-992654` to `v20260925T080655Z-4b1d8e`) stay on disk and
  keep answering at their URLs. § Retention freezes a delisted dataset: it mints nothing and the
  pruner leaves its tree alone.
- **No major bump, of anything.** The triage reasoned from #314's catalog-wide 2.0.0, but #385
  (transition 2026-09-18) made versions per-dataset. `stg_sos_filings` simply stops appearing at
  2.0.0. No other dataset's `schema_version` or `contract_hash` moves, because none derives from
  it: its catalog `derived_from` is `[]`, and no model refs it.
- **Ordering.** The publisher refuses a run whose table is missing, so the dbt model and the
  `PUBLISHED_DATASETS` entry must leave in the same change. This is the hazard #314 names.
- **The first build's warn gate.** `stg_sos_filings_key` is the only warn-severity test in the
  `registrar_inputs` build (#661). Once it is gone, that build's `build_warnings` pass gates
  errors only. Nothing claims otherwise today, so no doc or test needs that correction.

**Subscribers.**

- **power-map** (`92c2ea52`, read-only). `scripts/pull_datasets.py` lands only the catalog
  entries its subscription wants. The subscription is the `usa_wa` tables pinned in
  `src/core/ingestion/mapping/models/sources.yml`: `persons`, `organizations`,
  `person_crosswalk`, `org_crosswalk`, `assignments`, `roles`, `org_lineage` and
  `role_periods`. GitHub code search for `stg_sos` or `sos_filings` in the repo finds nothing.
  A dataset that is subscribed but missing would fail the pull. This one is not subscribed, so
  its absence is invisible to PM.
- **Anyone else.** The `usa-wa.service` journal, retained from 2026-09-24, shows 215
  `/datasets/` requests and none for `stg_sos_filings`. The access log may not record every
  request: see Known limits.

**The `/sources` API.** `coverage_seed` reconciles the `usa_wa_sos` Source row and its two claims
every night. Nothing deletes a Source row, so dropping its provisioner would freeze the row
rather than remove it. Keep it: the `absent` claim is the fact coverage-as-data (#180) exists to
serve ("we have no 2020 filings" as an answer, not a silence). Re-word the claims' notes so they
say the harvest is retired.

## Recommendation

**Retire**, with this footprint (the pre-flight's list as corrected on 12-05):

1. **Adapter.** Delete `filings/` (transport, resources), the filings branch of `raw_harvest`
   and its `ACCEPTED_OUTAGES` entry, `parsing.parse_whofiled`, the filings tests and
   `whofiled_2016.yaml`.
   - Keep the `ACCEPTED_OUTAGES` mechanism, emptied: five modules cite it as the pattern.
   - Keep `coverage.py`'s filings claims and the `usa_wa_sos` provisioner, re-pointing its base
     URL off the deleted transport.
   - `ratelimit.py` stays, because results uses it.
2. **Pipeline.** Delete the `stg_sos_filings` model, its `schema.yml` entry, the key test,
   `filing_rows`/`FILING_SCHEMA` and the `PUBLISHED_DATASETS` entry, in one change, with tests.
   Fix the docstrings that cite it (`frames.py`, `citations.py`, the `publish.py` floors comment).
3. **Docs.** `MODULES-SOS.md`, `PIPELINE.md`, `PIPELINE-PUBLICATION.md`, `COMMANDS.md`,
   `ENVIRONMENT.md` (`USA_WA_SOS_MIN_REQUEST_INTERVAL` goes), the adapter README and the root
   README's slug.
   - `ARCHITECTURE.md` keeps its worked example of a second source on one target, marked
     retired: the lesson is in the shape, not the source.
   - The dated `docs/plans/` records stay as they are.
4. **power-map.** No action needed. The owner approved a courtesy notice on 2026-12-05.

**Keep** would mean leaving a harvest in place that cannot land anything, until SOS reopens an
export it moved to Power BI six years ago. The only way to keep the source and get data from it
is a one-off 2008–2018 backfill: 2008–2018 historical re-fetches that the network directive
forbids, for columns no consumer reads.

## For later issues

- **For a candidacy-universe issue, if one is ever filed:** the 2020-on route is PDC
  `3h9x-7bvm` (`declared`, `on_primary_election_ballot`, `primary_election_status`,
  `active_candidate`, `candidate_email`), reached by widening the PDC adapter's `$where`, not by
  SOS. P4 shows the non-winners are in it: 266 candidacies for 2024 State Representative, against
  the 98 winners the adapter harvests. Its ballot flags are incomplete before 2024 (P3). Primary-only candidates are also on the SOS
  results site as each primary's own export. That is the results transport, at a primary date.
- **For #140:** nothing changes. The source was already "exhausted … not a seat source" there.

**The raw store.** `raw/usa_wa_sos/` stays on the host: `latest.json` and 114 run manifests,
every entry an `err`, 472 K on 2026-12-05. It is the record of the failed runs.
`stg_raw_fetches` already ignores a source that never landed a wire, and the backup mirror ships it
like any slice, so no host step removes it.

## Known limits

- **The 2008–2018 span was not re-verified.** The last observations are 2026-07-17 (the 2016
  cassette) and 2026-08-06 (201811). The endpoint was not re-probed, per the directive, so the
  `verified` claim stays dated 2026-08-06.
- **The API journal goes back only to 2026-09-24**, and the uvicorn access log may not record
  every `/datasets/` request. Zero fetches is evidence, not proof, that nobody outside power-map
  reads the dataset.
- **power-map was read at one commit** (`92c2ea52`, 2026-12-05). A pin added later would have to
  name `stg_sos_filings`, which no longer appears in the catalog. The puller would then report it
  missing, which is loud, not silent.
