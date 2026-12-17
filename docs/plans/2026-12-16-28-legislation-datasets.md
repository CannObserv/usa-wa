# Plan: WSL legislation datasets (#28)

Epic #642, legislation domain. Branch `28-legislation`, from `dbcf2e5c`.
**Brief:** [#641's audit](../research/2026-12-13-wsl-legislation-audit.md) (§ Verdict, § Q3,
§ Recommendation for #28, § For #28, § Known limits), the
[12-16 pre-flight](https://github.com/CannObserv/usa-wa/issues/28#issuecomment-7786358447), and
the owner's 2026-12-14 decisions. These override the 2026-09-23 issue body.
**Corrections** to the brief, posted before this plan:
[#28 comment 7786891209](https://github.com/CannObserv/usa-wa/issues/28#issuecomment-7786891209).
They are referred to below as C1–C10.

**Dates:**
- PR A (harvest and backfill) must be running on prod before **2027-01-08**.
- PR B publishes either before 01-08 or after 01-14 (the freeze, `project_session_mode_2027`).
- The session runs 2027-01-11 → 04-25.

## Problem

Legislation is the mission's core, and none of it is harvested. The audit found:

- **Identity:** structural `bill:` and `initiative:` keys for the bill, and one registry ULID per
  version `(biennium, BillId)`.
- **The nightly can afford** only a bulk pull.
- **The backfill:** about 171,700 calls, about 23.9 h of wire at 0.5 s, 2025-26 included (C1).
- **Sponsorship settles in 24 h.** It is observed twice in session and once for a closed
  biennium. Engrossed versions are never asked.

## Decisions for the owner (checkpoint)

Each decision has a recommendation, in **bold**. The settled 12-14 decisions are not reopened.

**Owner, 2026-12-16:**

| Decision | Outcome |
|---|---|
| D1 | agreed |
| D1b | **S2**: one dataset, one `data-<biennium>.csv` resource per biennium, unchanged files hard-linked into each new version. S1 is rejected: "current" moves every biennium, and labels must be stable. Gzip is split out to #739. PR B aims to publish before 01-08 anyway: the freeze is not assumed |
| D2 | agreed |
| D3 | agreed, with new-legislation monitoring added (below) |
| D4 | agreed, follow-up #740 |
| D5 | agreed |
| D6 | agreed |
| D7 | agreed, newest first: 2025-26, then 2023-24, then down to 1991-92 |

### D1. Dataset contracts

Five datasets, conformed tier, each at `1.0.0`, with a `FieldDoc` on every column and enums
where the vocabulary is closed. Every row carries `source` and `resource_id`.

| Dataset | Key | Columns (beyond the key) |
|---|---|---|
| `bills` | `bill_key` | `namespace` (enum `bill`/`initiative`), `biennium`, `bill_number`, `legislation_type` (a `GetLegislationTypes` code), `original_agency` (null for an initiative filed in both chambers), `active` (any version active), `current_bill_id` (the `Active=true` version), `short_description`, `long_description`, `legal_title` (from that version), `first_introduced_date` |
| `bill_versions` | `(biennium, bill_id)` | `entity_id` (the registry ULID), `bill_key`, `bill_number`, `substitute_version`, `engrossed_version`, `legislation_type`, `original_agency`, `active`, `introduced_date` (null for the `0001-01-01` sentinel), `request`, `state_fiscal_note`, `local_fiscal_note`, `appropriations`, `requested_by_governor`/`_budget_committee`/`_department`/`_other`, `short_description`, `long_description`, `legal_title`, `current_status`, `current_status_date` (from the status feed, never a sentinel `CurrentStatus`), `prime_sponsor_wsl_id`, `prime_sponsor_entity_id` (through `person_crosswalk`; null for `5592` and for blank), `sponsor_list_bill_id` (the version whose sponsor list this one takes: itself, or for an engrossed version its un-engrossed sibling, Q4) |
| `bill_sponsorships` | `(biennium, bill_id, observation, sponsor_wsl_id, sponsor_type)` | `observation` (enum `first_seen`/`settled`), `observed_at` (the wire's `fetched_at`), `sponsor_kind` (enum `person`/`committee`, decided by which crosswalk resolves the id), `sponsor_entity_id`, `sponsor_type` (enum `primary`/`secondary`), `rank` (from `Order`, read as a rank, never an index) |
| `bill_actions` | `(biennium, bill_id, action_date, ordinal)` (see D2) | `bill_key`, `history_line`, `status_code` (trimmed; opaque), `amended_by_opposite_body`, `partial_veto`, `veto`, `amendments_exist` |
| `bill_companions` | `(biennium, bill_id, companion_bill_id)` | `companion_status`. A link, never a merge |

- **`bill_actions` has no `chamber` column.** The wire carries none (Q5), and a derived one
  would have to parse strings. Leave it out rather than publish a guess.
- **A sponsor id that neither crosswalk resolves is refused, never dropped.** It is counted, and
  a dbt `warn` names it. The audit measured 0 such ids.
- **Roll calls stay parked** (Q6).
- **The legislation staging models are not published.** They are the lineage surface, and at
  this size (D1b) a published copy would double the bytes. Every conformed row already carries
  `source` and `resource_id`.

### D1b. Size strategy (new, C7)

Measured from the held 2025-26 wires as CSV: a version row is about 410 B and an action row about
200 B. A whole-dataset mint after the full backfill is **about 240 MB**. Nothing prunes (#396),
`/` has 8.8 GB free, and the session re-mints the current biennium nightly. Whole-dataset mints
would write about 25 GB by 04-25.

| Option | Disk to 04-25 | Cost |
|---|---|---|
| **S1: each dataset split into current and `_history`** (10 datasets). Current = the filing biennium. `_history` = closed bienniums, each added only once its backfill is complete, so it mints when a biennium completes and never in session otherwise | about 2.3 GB (about 0.7 GB if `_history` takes completed bienniums weekly) | no publisher change; consumers union two datasets |
| S2: one dataset, a `data-<biennium>.csv` resource per biennium, unchanged partitions hard-linked into the new version | under 1 GB | publisher change: multi-resource datapackage, skip-if-unchanged, the shrink gate and the serving load all assume one `data.csv` (#357) |
| S3: gzip the new datasets' CSV | about 3 GB with no split, about 0.3 GB with S1 | a serialisation contract change; power-map's puller must read `.csv.gz` |

**Recommend S1, with `_history` taking completed bienniums weekly.** It needs no publisher
change before 01-08, and the history mints stop once the backfill ends. S2 becomes a follow-up
if consumers object to the union.

### D2. The `bill_actions` ordinal

There is no upstream id, and 21,037 of 2025-26's 38,847 rows share a `(bill_id, action_date)`
with another row.

- **The key:** `(biennium, bill_id, action_date, ordinal)`. `ordinal` is the row's 1-based
  position among the rows of its `(bill_id, action_date)`, **in the wire that is authoritative
  for that date**.
- **The authoritative wire** for a date is the newest status wire (by `fetched_at`) whose
  `[begin, end]` covers that date. A newer covering wire replaces the day's group wholesale, so a
  day's ordinals all come from one read.
- **A row dated outside its wire's window** (Q5: the window is applied loosely) is used only when
  no wire covers its date.
- **Byte-identical repeats are kept**, separated by the ordinal (the audit's reasoning).
- **Rejected: a content hash of the line.** It breaks when WSL edits the text of a history line.

**Recommend as above.** The residual risk is that WSL reorders one day's rows between reads. A
dbt test counts ordinals that moved between consecutive full re-reads, so the risk is measured,
not assumed.

### D3. The daytime poll in session

**Recommend: none in PR A or B, and decide by about 01-25 on measurement.**

- The prefile list (C6) gives the day-one bills a December `first_seen`, which covers the
  heaviest introduction day.
- After two session weeks, the share of versions whose `first_seen` and `settled` lists differ
  shows what the nightly resolution loses.
- **Owner, 12-16: monitoring for new legislation as well.** The poll must also catch
  legislation introduced throughout the session, and most of all in the run-up to the house of
  origin cutoff (about mid-session, set by the session calendar). So the cadence varies over the
  session: sparse early, dense before the cutoff, sparse after. The cutoff dates are a WA
  calendar fact for `usa-wa-common`, which does not model them yet. That poll is the same
  follow-up as below, decided by about 01-25.
- If the share is material, the poll is a small follow-up: `IntroducedSince(today)` plus
  `GetSponsors` per new version, hourly 16:00–01:00Z on session days, in its own unit.
  That unit is another host write.

### D4. `bill_lineage`

**Owner: not in #28; follow-up #740.** The only candidate link, the drafting `Request` number, is
unverified (Q2.5). A same-proposal link would be an adjudicated fact, which needs an audit of
its own. A parked follow-up issue, if you want one.

### D5. The registry kind's name

**Recommend `bill_version`** (12 characters; `entities.kind` is `String(16)`, so no migration).

- **The natural key:** `usa_wa_legislature:<biennium>:<bill_id>`, the `<source>:<key>` shape
  persons, orgs and roles use.
- **Registration:** singleton clusters, as for roles (#313). The kind has no matching problem.
- **Minting:** after the Q1 dedupe, so a repeated row never mints twice.

### D6. The backfill unit's time and length

The free slot is after the backup (10:21Z, about 10 s) and before the morning. Calls a night are
counted at about 2 a second.

| Length | Calls a night | Nights (about 171,700 calls) | Done if PR A lands 12-19 |
|---|---|---|---|
| 30 min | about 3,500 | about 49 | about 02-05 |
| **60 min** | about 7,000 | about 25 | about 01-13 |
| 120 min | about 14,000 | about 13 | about 12-31 |

**Recommend `usa-wa-legislation-backfill.timer` at 11:00Z daily (03:00 PST), 60 minutes:**

- **The stop:** `--budget-minutes 55` stops cleanly at a chunk edge (C9), and
  `TimeoutStartSec=3900` is only the backstop (as built: a oneshot ignores `RuntimeMaxSec=`).
- **The pace** is the nightly's, sustained for an hour at the quietest hour.
- **In session it keeps the same slot,** with one guard added: it starts only if today's nightly
  legislation stage has landed its bulk wire (a raw-store fact), so it never runs ahead of the
  current biennium.

### D7. Backfill order (C1)

You asked for 2023-24 first. **Recommend 2025-26 first, then 2023-24, then newest-first to
1991-92.** 2025-26 is the newest closed biennium, and it is the better held of the two (its full
status range is in the store). Both fit in the first two 60-minute nights, so either order
works.

## Approach

Phase A lands wires; Phase B models them (ARCHITECTURE.md). Every step goes red first. No test
makes a live request: tests replay cassettes. The test cassettes are #641's small recordings,
copied into the test tree now that a transport calls these operations (#396), plus fixtures
trimmed from held raw-store bytes. **The one live call** is the C6 `GetPrefiledLegislation()`
recording, through the paced client.

## PR A: harvest (dated: on prod before 01-08)

1. **WSDL and transport.**
   - **Vendor `LegislationService.wsdl`** from #643's recorded cassette, with no `?wsdl` GET (#563).
   - **Add one fetch and one offline parse per operation to `WSLClient`:**
     - `GetLegislationTypes`;
     - `GetLegislationByYear`;
     - `GetLegislation(biennium, billNumber)`;
     - `GetLegislationIntroducedSince`;
     - `GetPrefiledLegislation`;
     - `GetLegislativeStatusChanges` (the `ByDateRange` overload, pinned by a test, C5);
     - `GetSponsors(biennium, billId)`, on a `LegislationService` client, never `SponsorService`.
   - **Add `LegislationService` to `binding_drift`.**
2. **Resource ids and the prefix guard.** Builders and parsers for:
   - `legislation-types:`;
   - `legislation-list:<year>`;
   - `legislation:<biennium>:<number>`;
   - `legislation-since:<date>`;
   - `legislation-prefiled:<biennium>`;
   - `legislation-status:<biennium>:<begin>:<end>`;
   - `bill-sponsors:<biennium>:<bill id>`;
   - `bill-sponsors-settled:<biennium>:<bill id>` (C4).

   All eight are added to `test_no_prefix_is_a_prefix_of_another`.
3. **The settled rule, in `usa-wa-common`.** The 24-hour cosponsor window, and
   `sponsors_settled_on(introduced_date)` = introduced + 2 days. As built: the C10
   session-start fallback is not needed — the recorded `GetPrefiledLegislation()` (12-16) shows
   every prefiled bill's `IntroducedDate` is the `0001-01-01` sentinel, so a prefiled version is
   asked once on first sight and settled from its real introduced date when the session gives it one.
4. **Adoption.**
   - `clearinghouse_core.rawstore.adopt_recording(run, store, research_id, resource_id)`
     records the held object under the harvest's id. It copies nothing, keeps the recording's
     `fetched_at`, and stamps `provenance: research-recording` and `adopted_from`.
   - **An explicit table of the 52 mappings** (C2, revised), each pinned by a test to
     `LEDGER.tsv`'s arguments: 36 `ByYear`, the two `IntroducedSince`, 2025-26's whole status
     range, and the 13 January windows — adoptable once status windows went monthly (step 5).
   - **The backfill adopts before it asks.** A held recording is never fetched, and no
     separate one-shot is needed. (As built: only the backfill; every mapping is a closed
     biennium's, which the nightly never asks.)
5. **The nightly stage, as its own job.** `usa_wa_adapter_legislature.legislation.raw_harvest`
   (ledger slug `wsl-legislation`) joins the harvest loop in `pipeline-nightly.sh`, so a
   failure is contained. Each night, for the filing biennium:
   - `legislation-types:`, the `ByYear` list of each year up to the current one, and
     `IntroducedSince(since)`;
   - `GetPrefiledLegislation()` until the session starts;
   - the trailing 7-day status window, and on Sundays every month since the filing window
     opened (as built: **monthly windows**, here and in the backfill — #641's January windows
     took 0.4–4 s and 2025-26's whole range 82 s, against the 30 s per-read bound, #669);
   - `GetLegislation` for numbers listed only by `ByYear`, when the number is new or shows
     trailing status activity;
   - `bill-sponsors:` for each new non-engrossed version, and `bill-sponsors-settled:` once
     `sponsors_settled_on` has passed. As built: never for the sponsorless types, `GA`
     appointments and `I` initiatives.
   - The since-date (C6, settled by the one recorded call): the filing window's first Monday,
     2026-12-07 for 2027-28.

   A per-night cap on sponsor asks (default 1,500, about 12.5 min) carries the remainder to the
   next night, so a surprise cannot breach 1,800 s.
6. **The resumable backfill.** `usa_wa_adapter_legislature.legislation.raw_backfill`, with
   #649's guard and its `RunRoller`/`Paused` machinery. It adds:
   - `--budget-minutes`;
   - one WSL-backfill lock, shared with #649's (C9);
   - the session guard (D6);
   - the D7 order.

   Within a biennium it asks the lists, then the monthly status windows no held window covers
   (2001-02 on), then
   `GetLegislation` (per number, or only the list-only numbers where a bulk recording is held),
   then the settled sponsors for non-engrossed versions.
7. **Units and docs.**
   - `deploy/usa-wa-legislation-backfill.{service,timer}`. These hit the verify-units bootstrap
     gap: SKIP once, then re-verify on `main`.
   - Docs: DEPLOYMENT.md (the unit table), COMMANDS-BACKFILL.md, MODULES-LEGISLATURE.md and
     ENVIRONMENT.md if a knob is added.
   - **Installing and enabling the timer is a host write and needs your OK.**

**Gate:** `scripts/pre-ship.sh` (baseline 4574 passed, 2 skipped, 13 deselected), then the code
review, then CI's `gate` and `test`. The PR body says "Refs #28". Merge, `git pull` and the
timer each need your explicit OK.

## PR B: models and datasets (as built)

Branch `28-legislation-b`, from `415aa75d` (PR A merged).

1. **The publisher, S2 (D1b):** `PublishedDataset.partition_by` publishes one
   `data-<value>.csv` resource per value, and hard-links a file whose bytes match the prior
   version's. The gates sum every file; a vanished value refuses the run unless
   `--max-shrink 1.0`; an unsafe or null value refuses it; `partition_by` enters the contract
   fingerprint. PIPELINE-PUBLICATION.md § Partitioned datasets.
2. **Vocabulary and identity:** `usa_wa_common.legislation.LEGISLATION_NAMESPACES` and
   `bill_key()`, which refuses an unknown type (`UnknownLegislationType`).
   `clearinghouse_core.registry.KIND_BILL_VERSION`.
3. **Staging** (`staging/legislation.py`, five internal models):
   - `stg_wsl_legislation`: Q1 within a wire, then a full row over a listing, then the
     newest fetch. `copies` and `conflicting` measure the repeats.
   - `stg_wsl_bill_companions`.
   - `stg_wsl_bill_actions`: D2.
   - `stg_wsl_bill_sponsors`: the `(Id, Type, Order)` dedupe and the `Order` rank.
   - `stg_wsl_legislation_types`.
   - An unknown type stages refused and warns.
4. **Registry:** `registrar.load_bill_version_keys`, a singleton pass. `registry_coverage`
   gates `unregistered_bill_versions`.
5. **Conformed** (`conformed/legislation.py`): the five D1 datasets.
   - `sponsor_kind` comes from the person crosswalk, else the org crosswalk.
   - An unresolved sponsor publishes and warns.
   - Beyond D1, `bill_versions` carries `listed_only`: only a listing carries the version
     yet, so its descriptive fields are null mid-backfill.
6. **Publish:** five `conformed` entries at 1.0.0, `partition_by="biennium"`, a `FieldDoc` on
   every column, four enums. Floors are about 95% of the 12-17 build. The audit's
   `CoverageClaim` table is in `coverage.py`; `LEGISLATION_FLOOR` and `STATUS_FLOOR` derive
   from it.
7. **Fixes found on real wires:**
   - An engrossed version with no un-engrossed sibling (`ESSB 5167` in 2025-26, 342 in
     2023-24) was never asked for sponsors. Now the lowest engrossed one is asked
     (`sponsor_list_versions`), and `bill_versions.sponsor_list_bill_id` reads the same rule.
   - A `PrimeSponsorID` of 0 (every appointment's) stages as no sponsor.
8. **Measured 2026-12-17, never on prod** (103,838 staged versions, 2023-24 partial):
   - **Registrar:** on a scratch transaction it mints 2025-26 in 2.4 s and the lot in 42 s,
     then takes 0.8 s a night.
   - **Registry and dump:** the registry grows 45 M on disk; the compressed dump grows about
     3.7 M.
   - **Staging:** about 30 s.
   - **Datasets:** 57 M now, about 240 M at the end of the backfill.
9. **A power-map notice,** drafted for your consent. It lists the five datasets, their keys,
   the per-biennium files and the `bill_version` ULIDs.

## For #N

- **For #719:** amendments join `bill_key` through `BillNumber`, and `bill_versions` through
  `(biennium, bill_id)`. The 24 `research:641:amd_get_amendments_*` recordings stay unadopted
  for #719 to adopt under its own ids, the same way (step A4).
- **For #67:** `CommitteeMeetingItem.BillId` is a version id. Join it through
  `bill_versions (biennium, bill_id)` → `bill_key`, a lookup and never a prefix parse. #649's
  `committee-exec-actions` rows join `bill_key` directly.
- **For #720:** materials that are per bill (bill reports, analyses) would key on
  `bill_versions`. Meeting materials key on `AgendaId` through #67.

## Known limits

- **The passed-legislature recording is not adopted** (no harvest asks that operation). The 13
  January windows are, since the windows went monthly.
- **The nightly harvest and the backfill are separate jobs; the nightly lands nothing for a
  closed biennium.** 2025-26 is the backfill's first, from the first 11:00Z run after deploy.
- **#641's 274 small cassettes are not imported into the raw store.** About 172 `GetSponsors`
  and 100 `GetLegislation` samples, about 2 min of wire, are asked again by the backfill. They
  serve as test fixtures only.
- **A version missing from both `IntroducedSince` and `ByYear` is missed** wherever a bulk
  recording stands in for per-number calls: 2023-24, 2025-26 and the nightly. There, only the
  numbers missing from `IntroducedSince` get a `GetLegislation` call. Older bienniums are asked
  per number, so they miss nothing.
- **No `chamber` on an action** (D1).
- **`IntroducedSince(<pre-2023>)`,** a possible single-call backfill route, stays untried until
  after 04-25.
- **PR B: no `bill_version_crosswalk` dataset.** `bill_versions` carries each version's
  `entity_id` beside its key, and no version has merged, so there is no tombstone to publish.
  The backup restore check covers the person and org crosswalks only, so it does not verify
  the `bill_version` rows either.
- **PR B: mid-backfill, most old versions are `listed_only`** (93,374 of 103,838 on 12-17).
  Their descriptive fields fill as the backfill reads each biennium, so those bienniums'
  files re-mint nightly until about 01-04.
- **PR B: `current_status` comes from the status feed only from 2001-02.** Earlier versions
  carry their own `CurrentStatus` where it is dated.
- **PR B: roll calls and amendments claim no coverage here.** Their dimensions belong to the
  child that builds them (#719 for amendments).
- **PR B: `stg_wsl_legislation` and `stg_wsl_bill_companions` each parse the version wires**
  (about 11 s each on 12-17). A shared parse is worth adding only if the staging time grows
  past the budget once the backfill completes.
