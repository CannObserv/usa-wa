# Runbook — biennium rollover (Nov 2026 → Feb 2027)

The first rollover since the #302 replatform (#135). Two clocks flip, on different days
(#597, `usa_wa_common.legislative_calendar`):

- the **filing window** (CannObserv/cli's rule) on **2026-12-07**, 00:00 Pacific, which is the
  08:00 UTC nightly. From then on, the harvests target `2027-28`, meetings windows are
  filing windows, and WSL also refreshes 2025-26 (the outgoing pass) until its terms end;
- the **term** on **2027-01-11**, the second Monday in January (RCW 44.04.021, #598), at which
  `spans.current_biennium()` and `organizations.active` move together. 2025-26 spans close at
  2027-01-10, their term's last day. Until then the 2025-26 legislators read active.

WSL publishes the new biennium on its own schedule.
This page says what to expect, what to check, and the few steps that stay manual.

**Status, 2026-11-24: WSL published 2027-28 before the rollover.** The availability probe
measured the first rows that morning: 74 House and 44 Senate sponsors, 34 committees, and
362 committee members. These are 2025-26 incumbents carried forward, plus one newcomer
(#595). The two #452 acceptances below were written for a rollover with nothing published
yet. Neither would ever have applied, so both were removed the same day, unused. Sections
that describe that unpublished window are kept as the record of what was planned.

Evidence for every "expected" below comes from the rehearsals in
[research/2026-10-01-biennium-rollover-rehearsal.md](research/2026-10-01-biennium-rollover-rehearsal.md),
run with `scripts/rollover-rehearsal.sh`.

## What runs on its own

| Unit | When | What it does in this window |
|---|---|---|
| `usa-wa-pipeline.timer` | daily 08:00 UTC | From **2026-11-04** the PDC and SOS harvests also fetch the 2026 general (`lookahead_election_year`). From #601's deploy (the first nightly after it) the WSL harvest also lands `2027-28`'s sponsors, committee roster and members (#599: the next biennium, from the night WSL publishes it; its own `next_biennium` counters). From **2026-12-07** every harvest targets `2027-28` (the filing window, #597) — the PDC and SOS harvests fetch its odd-year general only from **2027-11-03**, the day after it is held (#715) — and the WSL harvest refreshes 2025-26 as `outgoing_biennium` until the term flip. |
| `usa-wa-wsl-availability-probe.timer` | daily 09:20 UTC, through 2027-02-28 | Measures how much of `2027-28` WSL serves (`data/research/wsl-availability.jsonl`). **Exit 4 = a roster changed state** (faulting, empty, has rows): the morning WSL starts publishing. Growth alone is logged, not mailed. |
| claude.ai routine `trig_01RrbHtAt554TKzoHDsBxAbc` | 2026-11-04 16:07 UTC, once | Checks the upstream sources from outside, then @mentions the owner on #135 with the 11-04 checklist below. |

## 2026-11-04 — the first early-capture nightly

A failing lookahead fetch **never alerts**. Each failed cohort is recorded as an `err`
manifest entry, and the 2024/2025 cohorts always land, so the run exits 0. Check by hand:

- [ ] `raw/usa_wa_sos_results/latest.json` has `sos-legresults:20261103` with a recent `fetched_at`
- [ ] `raw/usa_wa_pdc/latest.json` has `house-winners:2026` and `senate-winners:2026` (an empty cohort before PDC marks winners is expected)
- [ ] `journalctl -u usa-wa-pipeline --since 2026-11-04 | grep -E 'sos_raw_harvest_cohort_failed|pdc_raw_harvest_cohort_failed'` returns nothing
- [ ] the `pdc_raw_harvest_complete` / `sos_raw_harvest_complete` lines carry `lookahead_year: 2026`

From the same night, the published `stg_sos_results` carries the 2026 election's
**provisional** counts, which change nightly until SOS certifies (~2026-12-03).

## November–December

- **Certification.** `sos-legresults:20261103` settled on 2026-12-05 (23 bodies from 11-04,
  none since). `stg_sos_election.is_official_results` was already `true` on 11-27, so the
  hash settling dates it, not the flag. **PDC has not marked a 2026 winner:**
  `house-winners:2026` is still the empty 3-byte cohort (2026-12-11). Nothing derives from
  it before the flip (pinned by `test_match_pdc_wsl`, `test_conformed_house`).
- **Rehearse the flip on the raw store, not upstream (#451):**
  ```bash
  scripts/rollover-rehearsal.sh replay     # the copied raw store, no harvest
  ```
  `replay` copies `raw/` as the 08:00 nightly left it and asks upstream nothing (the owner's
  network directive, 2026-12-04). Since #599 that nightly lands 2027-28's WSL wires every
  morning, so the copy is the published case. The `USA_WA_BIENNIUM` pin also sets the build's
  day: `as_of_date()` is 2027-01-11, the `(current_biennium, as_of)` the unpinned 01-11
  nightly computes (`test_the_rehearsal_pin_stands_where_the_flip_nightly_does`), so no clock
  tool is needed. `empty` (live harvests) and `partial` (a synthesized roster that overwrites
  the real `sponsors:2027-28`, meaningless since 11-24) stay for a rollover WSL has not yet
  published. Not while the 08:00 nightly runs (the wrapper refuses: it would copy a
  half-written run). Each prints its scratch dir under `~/rehearsal/`; record the outcome
  lines in the research doc, then delete the dir (808 MB on 2026-12-11).
  A rehearsal skips the registrar, so a first-seen identity fails `registry_coverage` and
  `parity_citations.unregistered_roles` there (#661): expected in a rehearsal, real in a nightly.
  Likewise the legislation datasets (#28): `bill_versions` joins the live registry, so a
  rehearsal run before any nightly has minted the `bill_version` keys builds it empty and its
  floor refuses the publish. Rehearse after the first nightly that follows #28's merge.
- **Appointments dated in December** still need their operator `seated` event (#107).
  #282 tracks why an even-year November/December seating can be inert.

## 2027-01-11, the term flip

The first nightly of the 2027-28 term: `current_biennium()` and `organizations.active` move,
2025-26 spans close at 2027-01-10, and operator endings dated 01-10 fall due (#617).
Rehearsed 2026-12-11, finally 2026-12-13 after #676 (research doc § Rehearsal 3): the
nightly publishes and exits 0, with no email. What it does turns on WSL's 2027-28
listing that morning and on four operator events. (The plan before 2026-11-24, a rollover
with nothing published under the #452 acceptances, never applied: WSL published first, and
both acceptances are gone. Any email on the night is unaccepted.)

- **Without the events, the 01-11 nightly aborts before publish.** As of 12-11, WSL lists 50
  senators for 2027-28. Torres (34047) is still under LD15, though she won LD8, beside
  Dufault, who won LD15. Conway (972), who did not run, is beside Mena, who won LD29. LD8 has
  no one. `assignments_chamber_excess` (error) fails the conformed build: nothing publishes,
  the API serves the 01-10 snapshot (2025-26 still current), and every nightly after fails
  the same way.
- **The events (entered 2026-12-11).** Enter them any day before the 01-11 nightly. Since
  #617 an ending applies from the nightly after its date, so December nightlies don't change.
  Commands:
  [COMMANDS-SUCCESSION.md](COMMANDS-SUCCESSION.md).
  - Conway 972: `departed`, `retired`, 2027-01-10.
  - Jacobsen 31528: `departed`, `defeated`, 2027-01-10. The 2026 ballot already closes her
    LD25 Position 2 at 01-10, and Strickling (36572) holds it from 01-11 with no event. The
    event closes the party span and the 3 committee memberships WSL carries forward. It
    replaces the old `vacated`/`defeated` plan, which closed only the seat.
  - Torres 34047: `vacated`, `moved`, chamber-senate 15, 2027-01-10; then `seated`,
    `sworn_in`, chamber-senate 8, 2027-01-11.

  With all four (a write-free what-if over the rehearsal's inputs): Senate 49/49, House 98/98.
  If WSL corrects a listing first, its event still states the same fact; re-run `replay` to
  confirm. Treat a new excess listing the same way.
- **Kilduff (20753, LD28).** No seat, but her party span re-opens active (#717), because the
  stale screen is off while WSL's 2027-28 committee rosters cover under 90% of its sponsors
  (0.753 on 12-11). It lasts until WSL publishes the organized rosters. Known, not mailed.
- **Expected, and real:** every committee officer role closes (148 active on 12-13, 0 after),
  and so do the projected (`-elect`) officers (#676's 69; 83 with #722's 14), at the eve of day one, until the day-one
  Journals name the 2027-28 officers; there is no President span until the day-one
  Senate Journal is harvested (#695); active committee memberships drop from 473 to ~355, the
  carried-forward rosters (353 in the final run).
- **The WSL harvest** should be ok. `GetCommittees(2027-28)` has answered since 11-24, so a
  fault now is an outage. From 01-11 it stops refreshing 2025-26 (the term flip ends the
  outgoing pass).
- **The vacancy warning** fails `build_warnings` (exit 1) only if a chamber is short. The 2026
  ballot seats all 98 House Positions, and the Senate fills once the events stand. That email
  is real: it names the open seats.
- **If no email came,** check that the nightly ran (`GET /health/datasets`,
  `GET /api/v1/health/jobs`).

## When WSL publishes 2027-28

The availability probe mails (exit 4) the morning a roster changes state: first rows, or `GetCommittees` stops faulting. `jq . data/research/wsl-availability.jsonl` shows what moved.

**Done for 2027-28 (2026-11-24):** WSL published before 2027-01-01, so the two #452
acceptances were removed before they ever applied, and the date is recorded in the research
doc. At the next rollover, an entry still in place when sponsors land fails both stages with
`stale_acceptances` (`wsl_raw_harvest_acceptance_stale` / `dbt_build_acceptance_stale`) every
night until it is removed. The log line's `follow_up` names the cleanup.

- **Sponsors land.** The next nightly stages them. Returning members' Senate and party
  spans reopen with their original start (same span keys). The registrar mints
  newcomers (#403), and `match_pdc_wsl` pairs the 2026 winners. **House seats reopen
  only through the 2026 ballot:** a 2027-28 Position comes from `sos-legresults:20261103`
  alone, so with no ballot in `raw/` every House seat stays closed (rehearsal: 0 of 61).
  `assignments_chamber_vacancy` stops once both chambers fill; a partial roster keeps it
  warning, with smaller deficits.
- **Committees land.** The WSL harvest stops degrading, committee spans reopen, and
  committees read `active` again.
- If a nightly's `registry_coverage` reports `unregistered_spans`, it is real: the
  registrar runs before the conformed build (#661), so there is no one-night lag left
  to wait out.

## What to watch

- `GET /health/datasets`: the catalog heartbeat. It should stay fresh every night of
  the window, because publish runs despite the warnings.
- `GET /api/v1/health/jobs`: the latest run per job slug. Rehearsal runs never appear
  here (`USA_WA_JOB_LEDGER=0`).
- Any nightly email in the window: no acceptance is in force, so each one is real.

## Manual steps

- [ ] 2026-11-04: the checklist above (the routine's #135 comment will prompt it)
- [x] December: rehearse with `replay`; record it (run 1: 2026-12-11; final: 2026-12-13, after #676)
- [x] Before the 01-11 nightly: enter the four operator events (§ the term flip): 2026-12-11
- [ ] As each source starts answering: record the date in the research doc (WSL: 2026-11-24)
- [x] Remove both #452 entries: done 2026-11-24, before they applied (§ When WSL publishes)
- [ ] After the 01-14 nightly, once WSL lists each committee: record `succeeded_by` from each
      provisional committee (#722, five) to its WSL Id, `--year 2027`
      ([COMMANDS-SUCCESSION.md](COMMANDS-SUCCESSION.md)); one never adopted gets no link
- [ ] After 2027-02-28: `sudo systemctl disable --now usa-wa-wsl-availability-probe.timer`
      (the probe already asks nothing past `--until`). For the 2029 rollover, bump
      `--biennium` / `--until` in the unit and re-enable.
