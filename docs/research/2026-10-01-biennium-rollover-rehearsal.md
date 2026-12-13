# Biennium-rollover rehearsal and source availability (#135)

The record behind [RUNBOOK-ROLLOVER.md](../RUNBOOK-ROLLOVER.md): what the nightly chain does
when `2027-28` becomes current (#135 item 2), and when each upstream source starts answering
for the new cycle (#135 item 4). Rehearsals are appended per run, and availability dates as
they are observed. The predictions came first, in the
[#135 review](https://github.com/CannObserv/usa-wa/issues/135#issuecomment-5921666182);
each result below says whether it held.

## Method

`scripts/rollover-rehearsal.sh <empty|partial>` copies production `raw/` and
`data/datasets/` into `~/rehearsal/<biennium>-<scenario>-<stamp>/` and runs the **real**
`scripts/pipeline-nightly.sh` with `USA_WA_BIENNIUM=2027-28` in its rehearsal mode:
- every root lives in the scratch dir, and none of them (nor the dir itself) in the checkout
  or the production checkout, or the chain refuses to start;
- the registrar, the serving load and the coverage seed are skipped;
- `USA_WA_JOB_LEDGER=0`.

Production is only **read**: the registry crosswalk and operator events, which the build
joins. The scenarios:
- **`replay`** (#451) skips the harvests and builds the copied store as the 08:00 nightly left
  it. Since #599 that store holds the published `2027-28` wires, so this is the flip on real
  data, with no request upstream. The pin sets the build's day too: `as_of_date()` = 2027-01-11.
- **`empty`** harvests live, which shows how upstream answers for `2027-28` that day.
- **`partial`** skips the harvests and builds from a synthesized `sponsors:2027-28` wire:
  a deterministic 60% of the 2025-26 wire's members (`scripts/rehearsal_roster.py`).

## Rehearsal 1 — 2026-10-01 (before #412 PR F, before the election)

Caveats: the chain still had #412's pre-PR-F shape, and no 2026 ballot existed yet, so the
SOS lookahead and the House Position seat both behave as they would if early capture had
failed. Re-run in December (runbook).

### `empty` — exit 1

| Stage | Result | Prediction |
|---|---|---|
| WSL harvest | **degraded**, `errors=1`: `GetCommittees(2027-28)` raises `DataPortal.Fetch failed (Object reference not set to an instance of an object.)`, a server fault, not the empty list the past-floor case returns. `GetSponsors(2027-28)` answers an empty envelope (352 B). `GetCommitteeMeetings` for the 2027–28 window answers empty. | **missed**: not predicted |
| PDC harvest | ok, 5 empty cohorts | held |
| SOS harvest | degraded: `2026` and `2027` results both fail | an October artifact. By Jan 1 the certified 2026 export lands, and only `2027` fails, so the source is not degraded |
| dbt build | PASS=123, WARN=1 (`assignments_chamber_vacancy`, both chambers), ERROR=0 | held |
| `build_warnings` | exit 1 (the vacancy) | held |
| publish | ok: `assignments`, `organizations` and `stg_raw_fetches` minted, row counts flat, **no shrink refusal** | held |
| `registry_coverage` / `parity_citations` | ok, 0 unregistered, 0 uncited | held |

Data state: `assignments` keeps all 8,395 rows. **0 of 773** formerly active spans are
active, and every closed span has `valid_to = 2026-12-31`. `organizations`: 0 of 34
committees and 0 of 22 Joint/Other bodies active (#428). Side note: `committees:2027-28`
archives `GetActiveCommittees`, which takes no biennium, so it stores 2025-26's active set
under the 2027-28 label. No pipeline model reads that prefix (only the retiring Postgres
tier does).

### `partial` — exit 1

`sponsors:2027-28` = 101 of the 2025-26 wire's 158 members (61 House, 40 Senate).

| Stage | Result |
|---|---|
| harvests | skipped (`PIPELINE_NIGHTLY_SKIP`) |
| dbt build | PASS=123, WARN=1 (vacancy, both chambers, smaller deficits), ERROR=0 |
| publish | ok, 5 minted, no shrink refusal |
| probes | ok; the same 8,395 spans, so returning members' spans **reopen under their original keys** |

Data state:
- 35 Senate seats and 93 party spans active again. The 5 kept senators who stayed closed
  are departed members the synthesized wire carried over: 3 name-blanked stubs, Nguyen and
  Ramos. Hygiene and the operator overlay correctly hold them closed, and a real 2027-28
  wire won't list them.
- **0 House seats active**, though 61 House members are staged. A 2027-28 House seat's
  Position comes only from the 2026 ballot (`merge_positions`: the even November seats the
  next biennium), and the back-chain carries a Position backward, never forward. On
  Jan 1, then, the House can reopen only if `sos-legresults:20261103` is in `raw/`. **The
  early capture is load-bearing for the whole House chamber.**
- Every committee span is closed and every committee inactive (no 2027-28 committee rosters).

### Findings

1. **`GetCommittees(<next>)` faults until WSL publishes**, so the WSL raw harvest degrades
   and the nightly mails every night of the window, alongside the vacancy warning. The
   message is a generic server null-reference. The repo's rule (never key a parser on an
   exact upstream string) argues against treating it as benign the way `"valid biennium"`
   is, so the harvest is unchanged, and the runbook names the expected email exactly.
   **Since #452 (decided 2026-10-13):** the fault is accepted for `2027-28` while
   `GetSponsors` answers empty, keyed on the SOAP `Fault` type, never its text, and so is
   the vacancy warning while no 2027-28 sponsors stage. The window sends no email; the
   acceptances go stale, and mail, the night sponsors land.
2. **The House chamber depends on the early-captured 2026 ballot.** Already handled by
   #449; the runbook's 2026-11-04 checklist confirms it landed.
3. Every other prediction held: spans close at the old biennium's end, committees go
   inactive, publish proceeds without a shrink refusal, and the probes stay clean.

## Rehearsal 2 — 2026-10-14 (#452 branch, `empty` only, before the election)

Run from the #452 worktree, to exercise the two acceptances against live upstream answers.
This is not the December re-run the runbook asks for: the 2026 ballot still does not exist.

### `empty` — exit 1

| Stage | Result |
|---|---|
| WSL harvest | **ok**, `errors=1 fanout_skipped=1 roster_faulted=1 sponsor_rows=0 accepted_faults=["2027-28"]`; logs `wsl_raw_harvest_accepted_fault` (#452). `GetCommittees(2027-28)` still faults |
| PDC harvest | ok, 5 cohorts, all unchanged |
| SOS harvest | degraded, the only failed stage: `results` fails for `2026`/`2027` (the October artifact above; filings accepted under #333) |
| dbt build | PASS=138, WARN=1 (`assignments_chamber_vacancy`), ERROR=0 |
| `build_warnings` | **ok**, `warned=1 not_clean=[] accepted_warnings=[vacancy]`; logs `dbt_build_accepted_warning` (#452) |
| publish | ok, 3 minted, no shrink refusal |
| `registry_coverage` / `parity_citations` | ok, 0 unregistered, 0 orphan citations |

Both #452 predictions held. On 2027-01-01, with the certified 2026 export landed, the
nightly should exit 0 and send no email.

## Rehearsal 3 — 2026-12-11 and 12-13 (#451, `replay`, after certification)

The December run the runbook asked for, on the certified 2026 ballot and WSL's published
2027-28 roster (`sponsors:2027-28` fetched 08:01:58Z that morning). It runs `replay`, not
`empty`: the owner's network directive (2026-12-04) put the store first, and the store already
held what `empty` would fetch. `partial` is obsolete since 11-24. Branch `5a345151` (main
`5fa78ff1` + the replay scenario). The flip the run stands on: `current_biennium = 2027-28`,
`as_of = 2027-01-11`. Owner's checkpoint: pin only, replay only, measure before any event.

### Run 1 — exit 1

| Stage | Result |
|---|---|
| harvests | skipped (`replay`) |
| dbt build `registrar_inputs` | PASS=122, WARN=0, ERROR=0 |
| registrar | skipped (rehearsal) |
| dbt build `conformed` | **ERROR=1: `assignments_chamber_excess`** (PASS=86, SKIP=26): 50 open Senate occupancies |
| publish, probes | not reached: the chain aborts before publish |

**Missed by every earlier prediction.** WSL's carried-forward 2027-28 listing seats leavers
beside winners, and the House is the only chamber a ballot checks:

| Listing | The flip build | Why |
|---|---|---|
| House LD25 (Berg, Jacobsen, Strickling) | seats clean with **no event**: Jacobsen's P2 closes 01-10, Strickling holds it from 01-11. Jacobsen's party span and 3 committee memberships stay active | Positions come from the 2026 winners (`merge_positions`); she lost 28,464–28,544. The committee rosters are 2025-26's carried forward |
| House LD28 (Bronoske, Kilduff, Leavitt) | seats clean. **Kilduff's party span re-opens** (2015-01-12 → open), closed at 2021-01-10 today (#717) | listed every biennium since she left in 2021; the stale screen is off for 2027-28 (coverage 113/150 = 0.753 < 0.9: 28 first listings await committees) |
| Senate LD15 (Dufault, Torres) | **both active** | Dufault won LD15; Torres won **LD8**, but WSL still lists her in 15 |
| Senate LD29 (Conway, Mena) | **both active** | Mena won; Conway did not run, WSL carries him forward |
| Senate LD8 | **empty**, and no LD8 member-elect | Boehnke unlisted; Torres under 15 |

Other counts: House 98/98, party 150 (148 seat-holders + Jacobsen + Kilduff), committees 356
(473 active today), committee officers 0 (148 today; 2027-28 officers are #676's), President
0 (#695: the day-one Journal). Scratch: 808 MB, not the 135 MB of October.

**What-if (write-free).** The same inputs through `build_families` at `as_of = 2027-01-11`,
with production's operator events read-only and candidates appended. Without candidates it
reproduces the dbt build exactly. With Conway `departed` 01-10, Jacobsen `departed` 01-10 and
Torres `vacated` senate 15 01-10 + `seated` senate 8 01-11: Senate 49/49, no doubled or empty
LD, party 148, no committee span without a seat. Kilduff's party span stays: a `departed`
dated 2021-01-10 does not close the re-opened span (#717).

### Run 1b — 2026-12-11, with the four events, exit 0

The same `replay` after PR #718 (`209e6061`) and the four events were written (2026-12-11,
archived `raw/usa_wa_operator/runs/20261211T215856-779157.json`). Conformed PASS=112, WARN=1
(`assignments_seat_occupancy_may`: 21, informational, as in production), publish ok, every
probe ok. Senate 49/49, House 98/98, party 148, committees 353.

### Final run — 2026-12-13, after #676, exit 0

`replay` on production `main` `8db85b99` (#676 merged and published by the 12-13 08:01Z
nightly), with the raw store that nightly left. This is the prediction for the 2027-01-11
nightly, unless WSL or the ballot changes before then.

| Stage | Result |
|---|---|
| harvests | skipped (`replay`) |
| dbt build `registrar_inputs` | PASS=133, WARN=0, ERROR=0 |
| registrar | skipped (rehearsal) |
| dbt build `conformed` | PASS=112, **WARN=1** (`assignments_seat_occupancy_may`: 21, informational), ERROR=0 |
| `build_warnings` | ok, `not_clean=[]`: no email |
| publish | ok, minted 3 (`assignments`, `citations`, `organizations`), unchanged 20 |
| `registry_coverage` | unregistered spans 0, roles 0; member-elects won 122, built 120, unlisted 2 |
| `parity_citations` | clean (orphan 0, uncited 0, unregistered roles 0) |
| `multi_person_folds`, `chamber_move_departures` | ok, no unaccepted hit |

The flip build, against the 12-13 production `assignments` (11,509 → 11,571 rows: +62 new
2027-28 spans, 0 removed):

| Active | 12-13 | Flip |
|---|---|---|
| House seats | 98 | 98 |
| Senate seats | 49 | 49 (49 distinct LDs: LD8 Torres, LD15 Dufault, LD29 Mena from 01-11) |
| party | 147 | 148 (the 147 seat-holders + Kilduff, #717) |
| committee memberships | 473 | 353 |
| committee officers | 148 | 0 |
| President | 1 | 0 |

- **#676's projected officers** (69 spans) all close on 2027-01-10, the eve of day one, as
  built. Their roles' periods stay open, as the seat-elect roles' do.
- Conway's, Jacobsen's and Torres's 2025-26 spans close on 2027-01-10, and Strickling holds
  LD25 Position 2 from 01-11. 15 organizations go inactive.
- The committee officers stay at 0 until the day-one Journals name the 2027-28 officers, and
  the President until `sj_27_001` (#695).

### Findings

1. **The 01-11 nightly aborts on WSL's carried-forward Senate listing** unless operator
   events close it. Four events are planned (runbook § the term flip). `departed` had no
   reason for a term's-end leaver, so #451 adds `defeated` and `retired`.
2. **The ballot closes the LD25 seat on its own.** The runbook's `vacated`/`defeated` plan,
   and its warning that `assignments_seat_occupancy` would stop the publish, were wrong about
   the seat. They were right that an event is needed, for the party and committee spans.
3. **The stale screen is off for the new term** until WSL's committee rosters cover 90% of its
   sponsors. A long-gone listing re-opens a party span (#717). Measuring coverage without the
   first listings would wrongly drop five chamber movers and a district mover, so the floor is
   the safer failure until a second signal exists.
4. **No clock tool needed** (the owner's checkpoint): the pin's `as_of_date()` is the 01-11
   nightly's, pinned by `test_the_rehearsal_pin_stands_where_the_flip_nightly_does`.
5. **The firm prediction (final run, 2026-12-13):** the 2027-01-11 nightly publishes and
   exits 0, with no email. Only a change in WSL's listing or the ballot after 12-13 can move
   it; re-run `replay` if one lands before then.

## Source availability for 2027-28

| Source | Operation | First answered | How measured |
|---|---|---|---|
| WSL | `GetSponsors(2027-28)` has rows | **2026-11-24** (74 House, 44 Senate) | `usa-wa-wsl-availability-probe` (daily; `data/research/wsl-availability.jsonl`) |
| WSL | `GetCommittees(2027-28)` stops faulting | **2026-11-24** (34 committees) | same |
| WSL | `GetCommitteeMembers(2027-28, …)` has rows | **2026-11-24** (34 committees, 362 members) | same |
| PDC | `Won in general` marked for 2026 | — (still empty 2026-12-11) | the nightly's lookahead fetch: first non-empty `house-winners:2026` |
| SOS | 2026 results (unofficial) | **2026-11-04** (17:27Z, the #575 re-run) | first `ok` fetch of `sos-legresults:20261103` |
| SOS | 2026 results (certified) | **2026-12-05** (settled: the 23rd body since 11-04, none after) | that resource's sha256 settling; `stg_sos_election`'s official flag was already `true` on 11-27 and can't date it |

Baseline, 2026-10-01: GetSponsors empty, GetCommittees faulting, no committee members.

**WSL, 2026-11-24.** The probe's 09:23Z run measured the first change of state. The previous
run, 2026-11-23 09:24Z, found nothing, so WSL published inside that day. All three WSL
operations answered at once. The roster is a carry-forward, not a seated one: 117 of the 118
sponsors are 2025-26 members, and the one newcomer is Hillary Pham (House LD 4, #595). The 34
committee names match 2025-26, and their rosters are 2025-26's minus the members who are
leaving, with no additions. That makes this an early, partial roster (5 Senate and 24 House
seats unlisted), published before certification (~2026-12-03) and before the 2027 session
organizes. Both #452 acceptances were removed the same day, before 2027-01-01, so neither
ever applied.

**SOS, through 2026-11-24.** `sos-legresults:20261103` has changed hash on most nights since
election night (17 distinct bodies, 153,854–154,431 bytes) as counting continued. So
certification shows as the hash **settling**, not as the first change after election night,
as predicted below. PDC's `house-winners:2026` is still the empty 3-byte cohort it has been
since 2026-07-30.

For the PDC and SOS rows, the raw store's run manifests are the record. Each nightly run
adds one manifest, and a changed body shows up as a new sha256. **Date PDC by its first
non-empty cohort, not by hash changes:** its wire's hash churns with no change in what it
says (`house-winners:2024` moved between 196,103 and 196,088 bytes five times over
July–August 2026). The SOS export's hash has been stable, so its certification will show
as the first hash change after election night.

```bash
uv run python -c "
import json, pathlib
for rid, slug in (('sos-legresults:20261103', 'usa_wa_sos_results'), ('house-winners:2026', 'usa_wa_pdc')):
    last = None
    for m in sorted(pathlib.Path('raw', slug, 'runs').glob('*.json')):
        for e in json.loads(m.read_text())['entries']:
            if e['resource_id'] == rid and e['sha256'] != last:
                print(rid, e['fetched_at'], e['status'], e['bytes'], (e['sha256'] or '')[:12]); last = e['sha256']
"
```

(The SOS filings source is excluded from this table: dead upstream, #333.)
