# Modules — usa-wa-facts-seats (Layer 3b)

The **composition layer** the four-layer model lacked (#189, AR-14). An *application*, in
[ARCHITECTURE.md](ARCHITECTURE.md)'s sense, derives a fact from one or more archives. Every
application in this deployment used to live inside a target-keyed **adapter** package, so
composing across targets meant an adapter importing a peer adapter — which is how
`usa-wa-adapter-legislature` became a shared kernel by accident.

What is left is pure: the House Position seat logic that joins the WSL sponsor roster to the
SOS ballot, including the WSL House roster and its chamber-mover exclusion. No DB, no CLI. Its one consumer is the
pipeline's conformed House (`usa_wa_pipeline.conformed.house`), which runs it inside the
nightly build — [PIPELINE-CONFORMED.md](PIPELINE-CONFORMED.md). The Postgres drivers — the
House and PDC span builders and refreshes, the two corroboration units, the identifier
emitter and the one-shot migrations — were deleted in #412 PR F.

```
packages/
  usa-wa-facts-seats/                 — Layer 3b: the WA legislative-seat fact family
    src/usa_wa_facts_seats/
      house/          — the House Position seat (#100/#101/#103/#118/#123). WSL owns *who sits*
                        (sponsor roster: LD + party), SOS owns *which position* (ballot
                        Position 1/2), `roster.py` supplies the chamber-mover exclusion.
        projector.py  —   pure `build_house_seat_observations`: roster x ballot -> positioned
                          `chamber-house` Observations keyed `ld-{n}-position-{p}`. Two members
                          matched through one ballot line are both refused (`refused`, #590).
                          No resolvable position → nothing (`missing_position`: a post-1965 unknown is a data
                          gap, not a position-less seat) — unless the #103 within-LD elimination
                          resolves it (2 sitting members, 1 ballot-claimed seat, 1 unmatched
                          member → the remaining position; tracked in `inferred_keys`) or a #118
                          back-chain seed does (`seeded_keys`; ballot always wins over a seed)
        positions.py  —   pure `merge_positions` (#123): a biennium's position map, the even
                          seating general's winners ∪ the odd special's winners (losers never:
                          #590 — a loser appointed to the other seat resolved to the one lost)
        backchain.py  —   pure `backchain_house_observations` (#118): carries a ballot-class
                          member's Position back one biennium at a time through continuous
                          same-LD tenure, where a mid-biennium arrival has no ballot of their
                          own (ballots reach back to 1991-92 since #140); breaks
                          at `REDISTRICTING_ERA_START_BIENNIA`, an LD move or tenure gap, and
                          `MAX_BACKCHAIN_HOPS_DEFAULT` (4)
        roster.py     —   `HouseRosterEntry` (folded surname, party, and since #713 the
                          `surname_parts` the ballot match falls back on when the whole
                          surname misses), `listed_surnames` (#713: the LD's whole surnames,
                          whose ballot lines a fallback never takes), `build_house_roster`
                          (WSL `GetSponsors` rows →
                          `{LD: [entry]}`, with the **#105 (a) mover exclusion**: a House row
                          whose `Id` also appears in a named Senate row of the same wire is
                          dropped, so the #103 elimination can seat the appointed replacement)
                          and `house_mover_ids` (#145 — that mover set, which the conformed
                          House passes to the overlay as `movers_by_biennium`, and which
                          `usa_wa_pipeline.conformed.movers` dates from the Senate seating,
                          #490). Was
                          `pdc/matching.py` until #471 deleted the PDC winner matchers and the
                          `pdc/observations.py` projectors, whose last caller #412 PR F removed
```

## Layering rules

May import Layer 1, Layer 2, `usa-wa-common` and any `usa-wa-adapter-*` (today it imports no
adapter: the pipeline parses the rows and hands them in). May **not** import an
adapter's `transport` — a fact composes archived rows, never a live wire — and may not be
imported by an adapter. May **not** import `usa-wa-pipeline` either: the pipeline is the
layer above, and imports facts (#533). Enforced by the `import-linter` contracts in the root
`pyproject.toml`, **with no exceptions**; `scripts/tests/test_import_contracts.py` asserts the `ignore_imports`
list stays empty. The pipeline sits under the same transport rule.

## Why one package, not three

The issue sketches `usa-wa-facts-house-position`, `-senate-seat` and `-committee-membership`.
The House Position seat and the PDC matching were **one fact family**: they shared the roster
builder (now `house/roster.py`), the projector's row types and the seat vocabulary. Splitting them
would immediately have required a shared module between the halves — which is exactly the
accident this issue exists to fix, reproduced one level down. Since #471 the PDC half is gone and
the House Position seat is the package's only fact.

**Committee membership is absent**, deliberately. It composes only WSL sources
(`usa_wa_adapter_legislature.membership.projector`), so it crosses no adapter boundary and
imports no peer adapter.
