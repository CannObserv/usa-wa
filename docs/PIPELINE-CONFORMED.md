# The conformed tier

The registry-joined half of the #302 pipeline (`packages/usa-wa-pipeline/dbt/
models/conformed/`): stateless joins against the identity registry that turn
staging rows into the published products. Split out of
[`PIPELINE.md`](PIPELINE.md) — which keeps layout, commands, the raw tier,
staging, the registry and publication — because these three sections carry the
guards, and each guard encodes a production incident worth reading before
touching the model it protects.
The first of them, crosswalks + entities, is split out again
into [`PIPELINE-CONFORMED-ENTITIES.md`](PIPELINE-CONFORMED-ENTITIES.md).

## Conformed: tenure spans (#309 part 2)

`models/conformed/assignments.py` is a thin binder over
`usa_wa_pipeline.conformed.spans` — merged tenure spans for all four kinds
(`party`, `chamber-senate`, `committee`, `chamber-house`), plus the member-elects
(`chamber-senate-elect` / `chamber-house-elect`, `conformed.elect`, #600: built from the
inputs before the future-biennium guard, since the listing that names one is the next
biennium's; `registry_coverage` reports their `member_elects` counts), and the projected
committee officers (`committee-*-elect`, `conformed.projected`, #676, built at the same point
for the same reason), joined to the person
crosswalk. The span `source_id`'s parts become real columns
(`span_kind` / `span_discriminator` / `span_start_biennium`), retiring the
string-splitting workaround `docs/API.md` documents.

**Two families, one table, disjoint identity spaces.** The WSL archive keys on
numeric member ids from 1991; the roster PDF keys on minted
`<fold>:<first-session-year>` identities before it. `source` names which space
a row's `member_id` belongs to, and the crosswalk lookup is
`<source>:<member_id>` for both — a row must never inherit a module default.
The roster family is the retired tier's pre-1991 builder minus everything that
existed to mutate Postgres (minting Persons, retiring unasserted rows, the
anchor bootstrap, citation writes); what it keeps is the operator overlay
scoped to its own members — every pre-1991 span is this
builder's, so the roster's 922 dated mid-term boundaries take effect here or
nowhere (#226) — and the unattested-span check, which refuses a seat the
overlay synthesized from an event the edition never listed. The scoping runs
the other way too (#460): `build_families` hands `build_all_spans` the minted
ids as `roster_members`, whose events never reach the WSL overlays — they could
match nothing there, and each logged miss was noise in
`operator_seated_no_span_out_of_biennium` (54 of the 90 seatings #282 measured).
An id no family holds still reaches them, so a typo's miss is still reported.
Within the WSL family a `departed` miss is the family's, not each overlay's
(#466): the three overlays share one `applied_departures` tally, and
`build_all_spans` logs `operator_departed_no_open_span` only for an event none
applied — or `operator_departed_already_closed` for a term end the wire had
already closed.

**One resolve feeds both.** `roster_resolution()` runs the ~8,600-record
identity resolve once and partitions by disposition: WSL-joined observations
deepen the sponsor build (#228), minted ones are the roster family. Resolving
twice would double the cost and let the halves disagree about who is joined.
The acceptance oracle (`roster_pdf.oracle.verify_pre1991` — partition
exactness, person-side Senate simultaneity — plus the party vocabulary) runs
before anything is built.

Nothing about the span engine is re-implemented. The pure engine
(`build_tenure_spans`, `apply_operator_events`), the projections, the #105
roster hygiene, the #145 biennium-scoped exemption and the #144 artifact
denylist are all **imported unchanged** and applied in the order the retired
Postgres tier settled — each encodes a production incident. One step postdates
it: #717's seat check (`with_seatless_exclusions`), which in the current biennium
only excludes a committee-absent, listed-before House row the House family seats
nowhere, where the coverage floor has switched the stale screen off (the term
flip's carried-forward rosters). Two structural
properties:

- **No DB half.** A stateless transform recomputes everything, so a span the
  archive stops asserting is simply absent (retraction-as-absence, the
  publication contract) — no stale-span sweep (#83), no anchor bootstrap.
- **Context spans come from the same run** (#267): committee spans build first,
  then House, and both serve as the sponsor build's context — no cross-builder
  blindness and no DB read. With `chamber-house` landed the seam is complete:
  Liz Pike's 2,190-day party gap, the incident #267 is named for, is exactly a
  member who returned only to a House seat.

**The House Position seat** (`conformed/house.py`) is the Layer-3b composition
the other families do not need: WSL owns *who sits* (the sponsor roster — LD +
party), SOS owns *which position* (the ballot's Position 1/2). The #105 (a)
mover exclusion, the #123 even-seating ∪ odd-special-**winners** map, the #118
back-chain and the #103 within-LD elimination are imported unchanged from
`usa_wa_facts_seats`. A stateless rebuild is unconditionally the unrestricted,
deep one, so the #100 depth-mismatch question cannot arise here at all.

**A chamber move dates both chambers** (#490, `conformed/movers.py`). WSL lists a
mid-biennium House→Senate mover in both chambers, and on both chambers' committees,
for the whole biennium. The mover exclusion drops their House row so the
elimination can seat the successor, and before #490 nothing carried their own
tenure on: June Robinson's House span ended 2018-12-31, not at her 2020-05-13
Senate seating. Eleven others were cut short the same way, McDermott (2007) through
Alvarado (2025). The roster PDF records each one ("Resigned; Appointed to the
Senate"). The move date is the mover's `seated chamber-senate` event, or else their
`vacated chamber-house`; an undated mover is logged (`chamber_move_undated`) and
left as it was. The House family adds the mover's seat in that biennium as an
**observation**, after the elimination, so it merges into the tenure it continues
under that tenure's key. The biennium's own ballot positions the seat. Without a
ballot, the prior-biennium seat is used, but only within one district map and one
LD, which is the back-chain's own stop (#118/#140); otherwise nothing is carried
(`chamber_move_house_seat_unknown`). When there is neither, as below the Position floor,
the seat is the one a successor's mid-biennium `seated chamber-house` names in the
mover's LD (#492): only when exactly one seat is named, it is not held by another
member that biennium, no other LD member without a known seat left before it was
filled, and the mover has no explicit House vacate. That gave six movers
the House span they had lacked entirely: Keiser and Doumit (2001-02), and Pflug and Berkey
(2003-04). It is closed by an implied `vacated` at the move, or at a
successor's earlier seating on the same seat: Liias's successor was appointed a day
before his Senate seating, and the later date would add a both-dated overlap to
`assignments_seat_occupancy`. The committee family ends House committees with the
House seat and starts floor-opened Senate committees at the move. Movers with
explicit #145 vacates (Stanford, Angel, Nelson) had been published as two rows, one
per biennium; they now merge into one row. A mover with no ballot Position, no
prior seat and no successor seating carries nothing. That covers one appointed into
the House that biennium, and Delvin and Carrell (2003-04), whose successors' seatings
are not recorded.

**A biennium after the current one builds no span** (#135).
`build_families` first drops WSL sponsor and committee-member rows from any
biennium after `spans.current_biennium()` (`without_future_bienniums`, logged
`spans_future_bienniums_excluded`). Staging stages every wire the raw root holds,
and a run ending past the current biennium reads as closed: one early
`sponsors:2027-28` wire would close every returning member at 2028-12-31 and
publish newcomers' spans before they start. **Spans only:** the registrar
(`load_sponsor_keys`), `persons`, `organizations` and `citations` still read every
staged biennium. Since #599 the WSL harvest lands the next biennium nightly once WSL
publishes it, and a write-free build measured all four as recording what WSL states:
newcomers get a `persons` row with no assignment yet, committees read the next
biennium as `last_biennium` (with `active` unchanged), and persons and committees
cite the next biennium's wires. No assignment changes. The exclusion line is INFO.
The rollover itself needs no switch:
on the term flip (`current_biennium()` is the TERM clock, `legislative_calendar.term_biennium_on`,
#597/#598: the second Monday in January, 2027-01-11, never the 12-07 filing window the harvests
follow) the clock flips, every 2025-26 span closes at 2027-01-10, the term's last day (the
`assignments_chamber_vacancy` warning), and the new roster reopens them.

**An operator event waits for its date** (#617). `build_families` takes `as_of`
(`spans.as_of_date()`: today, or under a pin the later of today and that term's first day),
and every builder drops an event not yet due before any read of the events: the stale
exemption, the chamber moves, the overlays. An ending is due the day after its date, a
seating on it, a `never_seated` always. A pending event is logged once,
`operator_events_pending`, and moves nothing.

**A committee seat is a legislator's** (#469). `build_families` then drops a
committee-member row whose `(biennium, member_id)` no sponsor row carries
(`without_non_legislator_committee_rows`, logged at INFO
`spans_non_legislator_committee_rows_excluded` with the member ids). WSL lists the
Lt. Governor on Senate Rules ex officio — Brad Owen (321) only, 1999-00 to 2011-12,
under his old senator record — which published a 1999–2012 "Member" span for a
non-legislator. A biennium with no sponsor rows is not judged. Spans only, like
#135's guard; modelling the office itself is #479.

**Committee officers are observed, one biennium at a time** (#650, `conformed/officers.py`).
`stg_wsl_committee_officers` folds every `CommitteeActionService` signature under a title into
one row per (biennium, committee, member, title); each builds one span in the WSL family, after
the memberships are final, joined by `MemberId` and committee `Id` (never a name). The edges are
the term's (`observed`), clamped to the holder's `committee` span on the same committee
(`derived` where it starts or ends inside the term), so a departure or a chamber move that ends
the membership ends the title; the first and last sighting narrow the interval
(`TenureSpan.first_sighted`/`last_sighted`) and never move an edge. Never merged across
bienniums, never stitched across a gap. An Acting Chair holds the chair `acting`. Every row that builds nothing is refused and named:
`title_unrecognized` (staged with its refusal; a budget cabinet is staged `not_an_officer` and counted apart, under `excluded`), `member_not_listed` (no sponsor row that
biennium, #469's rule), `committee_not_listed` (no committee-roster row that biennium; its org
would be unregistered), `not_a_member`, `sighting_outside_tenure`. `registry_coverage` reports
them under `committee_officers` with each biennium's join rate — counted, never gated. Outside
`SINGLE_HOLDER_KINDS`, so the clip never reads an officer; `role_periods` gives each officer
role one open period with no stated limit; `assignments_boundary_intervals` holds an officer's
interval inside the D6 rule (`sighted`) rather than to it.

**An adoption and its sightings are one tenure** (#675, `conformed/adopted.py`). Each chamber
adopts its committees on a session's first day; `stg_journal_committee_officers` stages what
the Journal prints, names only. `adopt_officers` joins each row inside its chamber and
biennium, **exact or refused, never fuzzy**: the committee by its name folded for case,
spacing and punctuation, the member by surname plus the first printed initial. Three curated
tables carry what a name cannot: `DAY_ONE_COMMITTEES` (a committee WSL renamed since day
one), `PRINTED_NAME_ALIASES` (a member renamed since) and `PRESIDING_OFFICER_CHAIRS` (the Lt.
Governor chairs Senate Rules and is no senator: refused `presiding_officer`, whoever shares
the surname; #479, #644). The officer build then folds an adoption with the CAS row on the
key the span is published under (biennium, committee, member, kind, qualifier), so
`assignments_key` never sees two rows:

| Evidence | Span |
|---|---|
| both | one; start `dated` on the adoption day, the sightings still narrow the end |
| Journal only (Rules reports no bills) | one; `dated` start, ending as a sighted span ends, no sighting |
| CAS only (named after day one) | unchanged, `observed` |
| a mid-session change | two holders of one role, overlapping: nothing dates the handover |

An adoption never moves evidence: one a sighting precedes dates nothing (`kept_observed`);
one outside the tenure is refused (`adoption_outside_tenure`) and the sighted span builds as
before; one whose CAS row is refused is refused with it.

**A directory listing confirms, or stands alone** (#678, `conformed/listed.py`).
`stg_directory_committee_officers` stages what each telephone directory edition prints, 1992
→ 2025-26: a holder in the edition's biennium, never a day. `list_officers` joins it exactly as
the Journals join (`conformed/printed_names.py`, shared), with its own curated tables:
`DIRECTORY_COMMITTEES` (a committee the edition names other than WSL's roster that biennium,
each from 1999-00 checked against that committee's membership) and `DIRECTORY_NAME_ALIASES`
(an OCR misreading, `Hom` for Horn, or a rename; every Journal rename too). The presiding
officer is refused before anything else, however the name reads. A listing meets the CAS row
and the adoption on the same key:

| Evidence | Span |
|---|---|
| a sighted or adopted tenure | unchanged; the listing is `confirmed` and the edition cited |
| listed only (every officer before 2003-04; Rules before 2025) | one; the term, `observed`, clamped to the one membership on the committee (`derived`); several and no day: `memberships_ambiguous` |
| listed only, before 1999-00 (WSL archives no membership) | one; the term clamped to the member's service, the party spans joined unbroken: none is `not_serving` |
| two editions, one holder / two holders | one span / two, overlapping |
| listed beside its holder's sighted or adopted tenure, under another qualifier (a respelled title: `Vice Chair, Budget` for CAS's operating budget) | none: `qualifier_unmatched`; the tenure stands |

A listing whose CAS row or adoption is refused is refused with it. `registry_coverage` reports
it under `committee_officers.listed`, per edition — counted, never gated. `registry_coverage` reports all of
it under `committee_officers.adopted`, per Journal, with `not_latest` — counted,
never gated. The join runs inside `build_families`, from staging, so the registrar and the
coverage probe rebuild the same spans. A qualified role only a Journal names takes the
Journal's printing; CAS names any role both print. **A new biennium's Journals plug in with
no code change**; a renamed committee or member is refused by name until curated.

**A caucus proposes, the chamber adopts** (#676, `conformed/projected.py`; owner 2026-12-08).
`stg_caucus_committee_officers` stages what each held caucus revision prints, names only. Each
officer it names is a *projected* role, `committee-<title>-elect-role:<committee id>[:<qualifier>]`
(`Chair-elect`, `Vice Chair-elect`), beside the officer role the chamber adopts on day one,
never instead of it. The joins are `printed_names`', exact or refused, inside the revision's
chamber and biennium: the committee by its folded name (a declared provisional committee first, #722, below;
else `committee_not_listed`: a committee WSL has not listed); a table row (SDC prints surnames) by surname plus initial; a slate row
by first name **and** surname, where a first name that is only the first word of WSL's
(`Monica Jurado Stonier`) or a surname that is one part of a compound (#713) matches, logged
`projected_name_form_match`, and one curated alias (`PROJECTED_NAME_ALIASES`) names what the
slate prints otherwise (`Shelly Kloba`). The Lt. Governor is refused `presiding_officer`; the
Speaker's Rules chair is projected.

| Edge | Value |
|---|---|
| start | `dated`: the caucus's vote, to the day, where a curated entry dates it (#727, `CAUCUS_DECISIONS`, cited; HDC 2027-28: 2026-12-04), the caucus's first printing names the role and its window holds that day; else a window: general election day (or the day after the last revision printing the committee without the officer) to the first revision naming it; a printing before the election opens on its own day |
| end, still standing | the eve of day one (`dated`): the stage closes at adoption |
| end, dropped | a later day's revisions of the same caucus print the committee without it: a window from the last day naming it to the eve of that day (`dated`) |

Never `is_active`, never open. Revisions first seen on one day are one printing (nothing orders
them), and a day holding a row staging refused drops nothing on that committee. A revision ends
only roles on committees it prints, so a partial revision ends nothing it omits; a role printed again after a drop is refused `reprojected`; a
revision first seen on or after day one is refused `after_day_one`. Every revision printing a
span is cited. `registry_coverage` reports all of it under `committee_officers.projected`, per
caucus, with the caucuses no revision is held for (`without_revision`) — counted, never gated.
After day one, `confirmation` counts each span against the adopted officers (`confirmed`,
`qualifier_differs`, `unconfirmed`), named, never gated.

**A committee WSL has not listed yet is its own organization** (#722, owner 2026-12-13).
`usa_wa_common.orgs.PROVISIONAL_COMMITTEES` declares each by biennium, chamber and printed name:
five for 2027-28. Its projected officers bind to the provisional org, matched by folded name, and
stay there once WSL lists the committee, so nothing re-keys. The org is never active, and is cited
at the first revision printing it. `confirmation` compares its officers with WSL's committee of
the same name that biennium; under another name they read `unconfirmed`. When the chamber adopts
it, an operator records `succeeded_by` ([`COMMANDS-SUCCESSION.md`](COMMANDS-SUCCESSION.md)); one
never adopted gets no link. A committee nobody declared is still refused. Never remove an entry:
its registry key never unbinds, and the org would publish nameless.

**The President of the Senate is the members PDF's table, curated** (#479,
`conformed/presidents.py`). `stg_roster_officers` stages the *Presidents of the Senate* table of
the same newest revision `stg_roster_members` reads (`roster_pdf.officers`, a geometry parser
bounded by the two tables' headings; a line it cannot place fails the staging). Each printed
holder joins a person through `PRESIDENT_HOLDERS` — exact, each with the PDF index's evidence,
and **an uncurated holder fails the build**; nine never sat and are registered by
`adjudicate register` under the key their name folds to, and `persons` names them from the
table. One `president` span per row, on the term's edges, open in the current biennium; four
edges the annotations date are curated in `PRESIDENT_EDGES`, each failing the build if the
clause it reads is reprinted. The title gives `membership_type`. **A biennium no edition
prints a session of opens on its day-one Senate Journal instead** (#695, the owner's H1):
`stg_journal_presiding_officers` stages the President the opening names presiding, confirmed
by the closing signature; the span is `dated` at that day, cited to the Journal, its holder and
title through the same curated maps. Once an edition prints the session, the table's span stands
alone (`journal_gave_way`), so the 2027-28 span moves from `dated` to `observed` and from the
Journal's citation to the edition's at the handoff. A Journal President the table's session
does not print, or two in one biennium, fails the build. No carry-forward: until the day-one
Journal is captured (nightly since #695) the new biennium has no President and no chair, counted
`chair_no_president`. The President's Rules chair
joins the refusals: every directory edition or day-one Journal row `presiding_chair` refuses
names a committee and a biennium, and each of that biennium's President spans is copied onto
`committee-chair` on the committee, `ex_officio`. Both join `build_families` last, in the
holder's family; `registry_coverage` reports their counts under
`committee_officers.presidents`.

**Roles and seats are structural, not registered** (`conformed/roles.py`). A
Role is a named slot in an Organization; an Assignment binds one in time
(ONTOLOGY.md § 2). The span already carries the slot's identity as
`(span_kind, span_discriminator)`, so the `role_key` is a pure function of it —
`seat:house:ld-5:position-1`, `party-role:democratic`,
`committee-member-role:28240`, `seat:senate:ld-22` — identical on every run and
the key a subscriber matches a seat on. No ULID mediates it; only the
*organization* the slot belongs to is registry-joined. Every key function is
imported unchanged from the adapter's normalizer and the WA vocabulary.

**#313 adds a role's own `entity_id`** without disturbing that. The key is still
structural and still what PM matches on; the ULID is a stable handle for the API
to address, minted through the registry's third kind
([`PIPELINE.md` § Identity registry](PIPELINE.md#identity-registry-308)),
seeded once from the retired tier's role ULIDs so each role kept the id it was
already published under. Neither crosswalk may drop a role: a seat exists
whether or not the registry has reached it. The registrar registers a role for
**every slot a span names**, rebuilt from the build's staging exactly as
`registry_coverage` rebuilds it (`staging_read`), not read off the built `roles`
(#655), and it runs between the nightly's two builds (#661): after the staging and
matching tiers it reads, before the conformed tier that reads the registry. So a
brand-new seat, its first-seen holder and a brand-new org (`organizations` is one
row per registered entity) all publish the night they first appear. Until #661 the
nightly ran one `dbt build → registrar → publish`, and each published a night late:
a first-seen holder's span was headless, a registered holder's new seat published
with a null `entity_id`, and a new committee was absent (Joint committee 36500,
first seen 2026-09-22). A null `entity_id` now means the registrar did not bind
the seat, and `parity_citations` gates it at zero.

**An assignment names itself with `span_key`** (usa-wa#370): the five
structural fields — `entity_id | role_key | span_kind | span_discriminator |
span_start_biennium` — as one string, unique across the set (8,395/8,395 on
2026-09-11). It exists because power-map#490's applier measures
retraction-as-absence in the dataset's key space and an assignment has no id
of its own, so the crosswalk PM seeds from had nothing to join to. The
separator is `|`, not `:`, because `role_key` already carries colons; a value
containing it is **refused** rather than escaped, so the day a vocabulary
needs the character the build fails here instead of two tuples quietly
serializing alike.

It began as one half of a pair — `pm_anchors` copied the column rather than
recomputing it, so the two sides could not disagree about how five fields
become one string — and #314 retired that crosswalk once power-map#525 re-keyed
onto this column. What was the cutover's safety property is now simply PM's
only handle on an assignment row.

A deterministic join that has forked is the one failure this design cannot
tolerate — but the dbt `assignments_name_a_role` test does **not** detect it
(CR 77). `roles` is generated by iterating `assignments` through the same
`role_for_span`, so `assignments.role_key ⊆ roles.role_key` holds by
construction and that query is unfalsifiable; it pins containment, which is
worth pinning, and nothing more. The fork that can actually happen is a key or
attribute drifting from what consumers already matched on — and the one
production instance changed no key at all: #110 churned 305 party roles on
local `member` against PM's `party_member`. Until #412 that was diffed against
the retired tier's roles (312/312, keys and attributes, 0 mismatches). Nothing
recomputes them independently now: the key functions are imported unchanged
from `role_keys` and `usa_wa_common.seats`, so a fork needs an edit there, and
`roles.role_type`'s `accepted_values` test refuses a new classification.

Each family's input carries a **refusal**, on one rule: an input whose absence
silently deletes facts must refuse, not return empty (CR 57). The roster tier
for the #228 deepening, the SOS ballot for the House seat — chamber-house is
~4% of the table, inside the publish gate's 10% shrink threshold, so its
disappearance is exactly the kind nothing downstream would catch. Both have an
explicit seam (`extra_observations`, `house_spans`) for stating the family
rather than deriving it.

Two curated Postgres inputs, both read through explicit seams and both empty
only under `USA_WA_PIPELINE_HERMETIC=1`: the registry crosswalk
(`registry_read`) and the operator succession events (`operator_read`). The
event read orders by `(effective_date, id)`: the overlay sorts **stably**, so
input order settles same-date ties (prod holds seven such pairs) and a
content-hashed dataset cannot inherit Postgres's unspecified order.

**The #228 deepening is a standing input, not an enrichment.** An empty roster
under a live sponsor corpus is *refused*, because the failure is invisible
downstream: the key set shifts to shallow 1991-start spans while the row count
barely moves, so the publish shrink gate sees nothing and every probe runs only
afterward. Both routes to an empty deepening are refused — an empty roster
tier, and a roster tier present but parsing to zero records (an upstream
rename) — and the refusal lives on **`roster_resolution`**, not only on
`build_all_spans` (CR 76). That distinction is the whole point: `build_all_spans`
raises only when `extra_observations is None`, and neither production caller
passes `None` — the `assignments` model and `registry_coverage` both hand it
`roster_resolution(...).joined`, so the resolve runs once for two families. The
guard therefore sat on a door production never opens. It now sits on the resolve,
which is the door they use. Pass `extra_observations` — `[]` included — to state
the deepening rather than derive it; an empty *corpus* (no sponsors, the
hermetic build) still resolves to an empty partition without complaint.

**Python models cannot log.** A `dbt build` never calls `configure_logging()`,
so a `get_logger()` call inside a model emits nothing — the info path is
dropped and the warning path reaches `logging.lastResort`, which prints the
message and discards `extra`. Counters that must reach an operator therefore
belong in a job, not a model: `registry_coverage` (#412 PR B) recomputes the
crosswalk join and reports it under the harness, where records serialize as JSON.

**Reported is not enough — counters are gated at zero.** The nightly's
`OnFailure=` alerting fires on the *exit code*, so a counter that only reaches
journald tells nobody while the job passes. **`registry_coverage`** carries
them: `unregistered_spans` (a registrar gap silently shrinking the published
table), `unregistered_orgs` (the same gap in the role dimension — a role whose
org is unregistered still publishes, by design, so nothing else notices it
going headless), `unregistered_roles` and `unregistered_bill_versions` (#28: a staged
version with no `bill_version` key, which `bill_versions` leaves out), each naming itself in
`integrity_failures` when nonzero. `seat_overlaps_unclipped` (#360) rides
along, reported. Partial roster corruption quietly degrading the #228
deepening is gated in-build instead, by `stg_roster_members`' `not_null` tests.

**Post-registrar, never in-build.** The `unregistered_*` counters cannot
be dbt tests: a new legislator, seat or committee is unregistered in the first
build that sees it, by design, and a failed build never reaches the registrar
that would register it — so every night after would fail the same way.

`unregistered_orgs` reaches the probe rather than the model for the reason
above, and the role keys are derived there from **every span**, not from the
crosswalk-joined rows: a slot exists whether or not the person filling it is
registered, so reading the joined rows would let a person gap hide the roles
only that person's spans name (CR 86).

The probe's crosswalk read is the registry as it stands after the registrar, the
one the conformed build joined (#661); a by-hand rebuild since may differ. Its
staging read **is** the model's: `registry_coverage`
rebuilds the families from the built duckdb's own staging tables, not the raw
store. `registered_spans` therefore describes the registry as it
stands *now* — the state tomorrow's build publishes from, which is the gap
worth alarming on. A gap the registrar has since closed is transient and
correctly reads as zero.

## Seat occupancy and clipping (#359, #360, #501)

The occupancy predicate and its two tiers, `role_periods` capacity, the named
accepted list, counterpart clipping and the annotation windows:
[`PIPELINE-CONFORMED-OCCUPANCY.md`](PIPELINE-CONFORMED-OCCUPANCY.md).

## Conformed: legislation (#28)

`conformed/legislation.py` builds the five D1 datasets from the legislation staging and the
registry. Each is published at 1.0.0, one file per biennium (PIPELINE-PUBLICATION.md §
Partitioned datasets). The models read staging through `records()`, native values, never
pandas' NaN or NaT.

| Dataset | Key | What decides |
|---|---|---|
| `bill_versions` | (biennium, bill_id) | `entity_id` is the version's `bill_version` ULID, keyed `usa_wa_legislature:<biennium>:<bill_id>` (D5); the registrar mints one per staged version before this tier builds. A version refused for its type or unregistered is left out and counted. `current_status` is the newest action's, else the version's own dated status. `sponsor_list_bill_id` is the version whose list it takes (`sponsor_list_versions`, the rule the harvest asks by): an engrossed version its un-engrossed sibling, else the lowest engrossed one. None for a sponsorless type |
| `bills` | bill_key | Structural (`<namespace>:<biennium>:<number>`), no registry entity. Folded onto the latest active version (older listings flag every version active), else the latest; `original_agency` null where the versions disagree |
| `bill_sponsorships` | (biennium, bill_id, observation, sponsor_wsl_id, sponsor_type) | The kind is the crosswalk that resolves the id: person, else committee (WSL's id spaces are disjoint). One neither resolves publishes unresolved, and `bill_sponsorships_unresolved` warns |
| `bill_actions` | (biennium, bill_id, action_date, ordinal) | As staged (D2), with the bill key; no chamber |
| `bill_companions` | (biennium, bill_id, companion_biennium, companion_bill_id) | As staged: a link, never a merge |

**A closed biennium lists only each version's last name (#828).** Engrossing renames a version.
WSL lists every stage while the biennium is current and only the last once it closes: no biennium
from 1991-92 to 2023-24 has one. 2025-26's are in wires fetched 2026-12-13, before it closed, and
WSL may no longer serve them. Staging reads the newest wire of each resource id, so never re-ask
a closed biennium under an id the store holds: the answer would replace those stages.

Measured 2026-12-17, mid-backfill (103,838 versions, 2023-24 partial): the registrar mints the
lot in 42 s once (0.8 s a night after), the registry grows 45 M on disk and the dump 3.7 M,
and the five datasets weigh 57 M, about 240 M once the backfill reaches 1991-92.

## Conformed: amendments (#719)

`conformed/amendments.py` builds `amendments` (1.0.0, one file per biennium) from
`stg_wsl_amendments`, keyed structurally `(year, name, floor_number, ordinal)` (D1): no
registry kind, so the registrar is untouched.

- **The bill** joins `bill_versions` on `(biennium, bill_id)`: `bill_key` and
  `bill_version_entity_id`, both null where no version matches (6 rows, `HR 4602` 2021,
  counted `bill_unmatched`).
- **The chamber** is `stg_wsl_amendment_documents.chamber` on `(biennium, name)` (E1).
  - With no document, it is the floor's `agency`. The two agree on all 29,212 floor rows that
    have both. 15 rows need this; WSL serves them `DocumentExists=false`.
  - Otherwise it is null: 2 committee amendments from 2010 that have no sponsor, agency or
    document.
  - Both sides' `name` is trimmed. 2013's `5805 AMS .... S2028.1 ` is the one padded name.
- **The sponsor** is matched by name, never parsed (#719 Q4). A row with `agency` set matches
  the members of that chamber that biennium (`stg_wsl_sponsors`) on `last_name` or
  `<last_name>, <first initial>.`, the wire's form for a same-chamber namesake; any other
  matches the biennium's committees (`stg_wsl_committees`) on `name`, in the document's chamber
  when known. One candidate is `resolved`, several `ambiguous`, none `unmatched`; no name is
  `none`. **Elimination:** WSL writes same-chamber namesakes with an initial in 8 of the 9
  cases since 2003. 2007-08's House is the exception: Brian Sullivan is `Sullivan, B.` and Pat
  is a bare `Sullivan`. A bare last name that several members answer to sets aside each member
  the biennium's rows already write with an initial, using an initialled form that names that
  member alone. If one member is left, the row resolves and is counted `sponsor_eliminated`.
  The drafting code `SULP` on 9 of the 10 rows confirms Pat; it is evidence only, never
  parsed. The id goes through the person or org crosswalk (`entity_index`, which follows
  merges). `amendments_sponsor_unmatched` and `amendments_sponsor_unregistered` (resolved, no
  entity) warn; `ambiguous` is counted, not warned.

Measured 2026-12-18 on the 24 adopted years and three lists (only 2025-26's in the 2003+
range): 36,121 rows, 29,217 member and 2,218 committee sponsors resolved, 469 ambiguous (10 the
2007-08 House `Sullivan`, 459 committees named in both chambers where no list is held), 0
unmatched, 0 unregistered. The three models build in about 6 s; the dataset is 17 M.

Re-measured 2026-12-19, after `--documents-history` landed the 11 missing lists (2003-04 →
2023-24): `chamber` is set on 36,104 rows. The 17 without one have no document in the list,
and 2 of them are committee amendments. All 2,677 committee sponsors now resolve. That leaves
10 ambiguous rows, the 2007-08 House `Sullivan`, a real namesake. The elimination rule and
the chamber fallback (2026-12-19) then take ambiguous rows to 0 (all 10 resolve to Pat) and
`chamber` to 36,119 of 36,121.

## Conformed: committee meetings (#67)

`conformed/meetings.py` builds two of the four datasets (1.2.0, one file per biennium):

- **`committee_meetings`**, keyed `agenda_id` (WSL's `AgendaId`, stable when a meeting is
  rescheduled; no registry kind), as staged: every meeting ever listed.
  - WSL flags most cancelled meetings (`cancelled`) and keeps listing them.
  - One it stops listing stays, `withdrawn`, as last listed (owner, 2026-12-26). WSL gives no
    reason, so we give none. `wire_sha256` names the archived wire that shows it.
  - `committee_meetings_mass_withdrawal` stops the publish when one fetch withdraws more than
    25: a truncated answer no longer shrinks the dataset, so the shrink gate can't see it.
- **`committee_meeting_committees`**, keyed `(agenda_id, committee_wsl_id)`: the committees a
  meeting names, each with its organization through `org_crosswalk` (`entity_index`, which
  follows merges). `committee_meetings_committee_unregistered` warns on a meeting that names
  no registered committee.

**Which biennium** (owner, 2026-12-29: WSL's). A bill carries WSL's label, and one pre-filed in
December is the next biennium's. A meeting carries none, but its agenda items do, and WSL moves
that label on the first day of session: so a meeting takes the biennium in session on its day
(`term_biennium_on`), and December's meetings before a new Legislature are the outgoing one's.
Until 1.2.0 they followed the filing window.

**Their agendas** (`conformed/agendas.py`: two datasets, one file per biennium) join on
`agenda_id`. Each is the agenda as WSL last answered, an upcoming meeting's included (owner,
2026-12-29): a night's publish shows the newest version, as `committee_meetings` does. Earlier
versions stay in the raw store and aren't in these rows (#815).

- **`committee_meeting_agendas`**, keyed `agenda_id`: every agenda WSL answered for. `item_count` 0
  listed nothing, as every cancelled meeting's does; a meeting with no row here has not been asked
  about yet, or no answer of its could be read.
- **`committee_meeting_items`**, keyed `(agenda_id, position)`: its items in the answer's order, each
  with its bill through `bill_versions` on the item's own `(item_biennium, bill_id)`.
  - **A version heard before it was engrossed is matched under its later name** (#828, 1.1.0).
    Engrossing renames a version (`SB 5175` → `ESB 5175`). While a biennium is current, WSL lists
    every stage; once it closes, only the last. The agenda keeps the name as heard, so about 3% of
    a closed biennium's bill items name a row WSL no longer lists. Those take the renamed version,
    with `bill_version_inferred` true and `bill_id` unchanged. The earlier names are built from
    `EngrossedVersion` (`names_before_engrossing`), never parsed from an id.
    Measured 2027-01-01: 283 items in 2023-24 and 192 in 2021-22, which leaves none unmatched.
  - `committee_meeting_items_bill_unmatched` warns on a version we hold under no name.
  - `committee_meeting_items_version_gap` warns on an inferred version in a biennium that lists its
    other bills stage by stage (2025-26, 2027-28), where the version heard is missing. Check WSL's
    own answer before the harvest: it left out 2 of 329 in 2025-26 (`HR 4607`, `SSB 5167`).

The backfill (`wsl-agenda-backfill`) adds a biennium a night, newest first, so the older files
appear one by one. Measured 2026-12-29 with 2025-26 landed: 1,573 agendas (86 empty, 85 of them
cancelled), 9,111 items. Every item's `item_biennium` is its meeting's `biennium`. 7,550 items name a
bill and all match; 7,150 carry its `long_description` word for word. The first is on 2025-01-13, so
**no agenda has yet named a pre-filed bill before its session opened**: December and early January
held none.

Each row of all four carries its own wire (`source`, `resource_id`), as the legislation datasets'
do, so none is a `citations` entity.
Coverage starts 1999-01-01, so 1997-98's file holds only the first days of January 1999. The twelve bienniums before 2023
were fetched once, on 2026-12-27 (#797, `wsl-meetings-backfill`), and landed apart. Their rows are looser:
`agency` is null on 141, `committee_type` is null on 989 and free text on others until 2017-18.
They also name 156 committees no roster lists, which the registry holds as inactive `other`
organizations. Where one body has several WSL ids, a lineage link joins them (owner,
2026-12-28); they are never merged.

Withdrawals are known from 2026-06-30, the archive's first fetch, and only between two nightly
fetches. A window fetched once shows none.

Measured 2026-12-27 on a copy of the store with the backfill landed: 26,178 meetings (1,532 to 2,423
a full biennium), one withdrawn (agenda 33496), 26,595 committee rows (375 meetings name several), 337
committees. Before it, on 46 distinct wires: 3,120 meetings, 3,132 committee rows, 57 committees; 2.0 M a
full version, of which a session night re-writes only the current biennium's files (about 1 M
at a biennium's end). The audit: [the plan](plans/2026-12-26-67-committee-meetings.md).

## Conformed: preserved bill and amendment text (#748)

`conformed/documents.py` builds `legislative_document_versions`
([`2026-12-22-preserved-text-design.md`](specs/2026-12-22-preserved-text-design.md) § The dataset):
one row per document per unbroken run of identical bytes, keyed structurally `(biennium,
document_class, document_name, captured_at)`. A file that changes and changes back is three rows.

- **Only confirmed bytes.** A version is left out until the bucket is confirmed to hold it, so
  every published `raw_uri` resolves. The pipeline can't ask the bucket: the backup's receipt
  says ([RECOVERY.md](RECOVERY.md) § The text store).
- **The receipt is vetted first.** `python -m usa_wa_pipeline.text_receipt`, the step before the
  first build, copies a good receipt to `text-receipt.json` beside the duckdb, and the build
  reads the copy. One that is missing, unreadable or no longer confirms a run or an object the
  copy does is refused: the copy stays, and the step exits 4, which the nightly counts and
  mails after publishing. Without this, one bad receipt would empty the dataset and the floor
  would refuse every other. To accept the loss for good, delete the copy.
- **A run that can't be read keeps the versions it gave.** Without the run that brought a newer
  version, the replaced one would read as the newest again. Each staged row names its run
  (`run_id`), and a row last built from a run whose manifest is damaged or gone joins the history
  as if it were there, while new runs go on adding theirs. The step names a run that is damaged, or
  confirmed and gone (`unread_runs`), and exits 4 until it is repaired ([RECOVERY.md](RECOVERY.md)
  § The text store). An address once given stands unless the receipt lists the object as missing.
  The memory is the staged table: after a lost duckdb, only what can be read is built.
- **An unknown `Class` never fails the build.** Staging warns, and the version is left out.
- **`superseded_at`** is when the next version was first fetched, confirmed or not. So a document
  can briefly have no open row: its newest text is held but not in the bucket yet.
- **Type, kind and bill follow WSL's newest list**, the same on every version of a document; the
  URLs and the three dates are the version's own. A document that left the list keeps its rows.
- **`bill_key` is a link, not an identity:** an original bill and its engrossed text can share a
  `BillId`. Null where `bill_versions` has none: a few resolutions WSL's bill feed doesn't list.
- **Joining amendments:** `(biennium, document_name)` with `document_class = 'Amendments'` is
  `amendments` on `(biennium, name)`.
- **Published, one file per biennium** ([PIPELINE-PUBLICATION.md](PIPELINE-PUBLICATION.md)
  § Partitioned datasets). `document_class` is a declared `enum`, so a new class is a version
  bump. The floor is about 95% of the first nightly build that holds all of 2025-26. The two
  staging models are not published: they hold versions with no confirmed address.
- **Its floor makes the receipt matter to every dataset.** On a rebuilt host, with no duckdb and
  no receipt, nothing is confirmed: the dataset builds empty and the publisher refuses the
  run. Run the backup, which writes the receipt, before the pipeline
  ([RECOVERY-RESTORE.md](RECOVERY-RESTORE.md), step 6).

Measured 2026-12-23 on the first day's captures: 4,999 versions, all confirmed; no list date and
served date more than a minute apart; all 1,915 amendments join; 3 bill documents with no
`bill_key`. The three models add 5 s to the build. 190,000 synthetic versions, about all of
history, take 9 s and peak at 1.2 GB of memory with as many read back from the build before.

## Conformed: the RCW and WAC index (#761)

`conformed/ocrfiles.py` builds the spec's eight P1 datasets
([`2026-12-21-rcw-wac-design.md`](specs/2026-12-21-rcw-wac-design.md) § Dataset contracts) from
the staged snapshot: `statute_{titles,chapters,sections,publications}` and the `code_*` four.
Structural keys, the cite as printed (`rcw:69.50.4011`, and `rcw:62A.1-101` in the Uniform
Commercial Code), no registry kind.

- **Chapters that built:** `current`, or `fell-back` to their newest wire that parses: their
  newest answers didn't read; or were 404s, or their title's listing left them out, though its
  digest lists them as current. A
  never-parsed or absent chapter is left out; its staging warn is the signal. A `leftover` (a
  chapter its title's digest doesn't name, or heads as formerly codified) is not in the code, and
  is left out.
- **Current sections only.** A cite a digest lists twice (a section amended more than once
  prints once per version) keeps its first place, so its caption names one amendment only.
- **Counts from what is kept:** `section_count` (0 for a listed chapter with no current
  section), `chapter_count`.
- **Two dates:** `currency_date`, the snapshot's; `wire_currency_date` on chapters and
  sections, the publication of the wire read. They differ only on a chapter that fell back.
- **The bytes read:** `wire_sha256` on chapters and titles, the raw object each was read from;
  a section's is its chapter's.
- **Published** at `1.0.0`, one `data.csv` each: Observo reads that path, and refuses two
  currency dates in one version (observo#1087). Floors at about 95% of each code's first
  complete build.

**A published chapter leaves only for a reason the source gives.** Absence retracts, and the
shrink gate passes anything under 10%, so `published_chapters_gone`
(`conformed/published_chapters.py`, not published) lists each chapter of the catalog's last
`*_chapters` that this build leaves out or empties. It reads the publisher's tree
(`published_read.latest_published`); a hermetic build, or one before the first publish, compares
nothing.

| Reason | What happened | Sounds as |
|---|---|---|
| `lost` | no page of it that read is held, and nothing current says it left the code: the raw store lost wires | `published_chapters_lost` **fails the build**, so nothing publishes |
| `leftover` | its title's digest stopped naming it, or heads it as formerly codified: it left, or that digest looks whole and isn't | `published_chapters_left` warns |
| `title-unlisted` | its whole title left the root listing | the same |
| `unconfirmed` | its title's listing stopped naming it, and the title's digest can't say (missing, cut short, a row unread, none of the title's chapters listed and not all of them accounted for) or the snapshot is older than the published one | the same |
| `emptied` | still published, but it had sections and its page has no row of any kind | the same |
| `older` | the snapshot is older than the published one, so newer sections go too: one row, no chapter | the same |
| `unread` | the catalog's version has no file, so nothing was compared: one row, no chapter | the same |
| `unlisted` | its title's listing and digest both stopped naming it: how a chapter properly leaves | `published_chapters_unlisted`, counted only (`INFORMATIONAL_NODES`) |
| `absent`, `never-parsed` | no page may stand in, or none ever read | their own `ocr_` warns |

**Repairing a `lost`:** restore a newer `raw/` ([RECOVERY.md](RECOVERY.md)), or fetch again
(`ocrfiles.raw_harvest --mode backfill` until `complete`). If nobody can get the page back,
except that chapter in `published_chapters_lost.sql`, in a reviewed commit that says why.

A departure sounds for one night: the version published after it no longer has the chapter.

## Conformed: the citations chain (#313)

`models/conformed/citations.py` answers *how do we know this?* for every
published entity, as a **stateless join** rather than the append-only Postgres
`Citation` ledger it replaced — so a citation the archive no longer supports
stops being emitted, exactly as a span the archive no longer asserts stops being
published. It is the **internal** tier: published bytes, immutable versions, the
same `/datasets` tree, but no subscriber contract and no schema-stability
promise, because its columns follow `/provenance`, not consumers.

One row per `(entity_type, entity_id, source, resource_id)`; the digest, fetch
time and URL are one join away in `stg_raw_fetches`, not duplicated onto every
row. `entity_id` is a registry
ULID for `person`/`organization`/`role`, and the **4-part span `source_id`** for
`assignment` — the serving tier keys assignments structurally, so a span's
published identity is its key.

Per kind: a person is cited by every staging row carrying one of its natural
keys (merge tombstones followed — a citation into a retired entity is a dangling
one); an organization by the committee-roster, membership and meeting wires
naming it; an assignment **once per biennium it covers**, the rule the Postgres
emitter applied, moved from emit time to build time — except a committee officer (#650), cited
by the wires that date its published interval: the first sighting's always, the last sighting's
once the span has closed, so an open span's citations hold still through a session instead of
re-minting this dataset each night a report is signed, plus the Journal that adopted them where
it dated the published start (#675: `start_basis` `dated` on the adoption's own day; an adoption
that dated nothing is never cited), and every directory edition that lists the tenure (#678);
a President of the Senate (#479), person and span, by the officers-table row of the session (or,
for a biennium the table does not print, the day-one Journal that opens it, #695), and
the President's ex-officio Rules chair by every edition and Journal that prints it; a
role by the union of its assignments' citations, since `role_for_span` is a pure
function of the seat and there is no staging row to cite.

Two departures from a naive biennium join, both measured rather than assumed. A
**roster** span is cited with no year filter: the §5 truncation bound derives a
term from the *next* listing on a seat, so a span's bienniums routinely exclude
the listing that attests it (Gary M. Odegaard's 1987-88 Senate span rests on a
1985 listing), and filtering dropped 49 spans to zero citations. A **WSL-family**
span starting before the archive's own earliest biennium — the floor read off
the sponsor corpus, not hardcoded as 1991 — falls back to the roster, by the
member's registered fold where one exists and otherwise at every roster wire:
the fold that deepened such a span is the resolver's, and the roster↔WSL link
rule only proposes folds with a 1991+ listing, so a member who left before then
has no roster key at all. Staging keeps one revision, so that is one document.

**One stated gap.** The SOS corroboration tier is not per-entity addressable —
its rows carry ballot names and races, never a member id — so a House-Position
span corroborated by SOS is cited at its WSL evidence only.

```bash
uv run python -m usa_wa_pipeline.parity_citations   # nightly probe loop, after registry_coverage
```

The probe asks the **built artifact**, not a recomputation: that is the only
check that catches a binder which dropped an input the pure function handles
fine. Gated at zero — `orphan_citations` (a citation naming a resource
`stg_raw_fetches` does not carry), `uncited_assignments`, `uncited_roles` and
`uncited_organizations`, and `unregistered_roles` (#661).

`uncited_roles` counts **registered** roles only: a role with no ULID has nothing
to be cited *by*, so it is counted apart as `unregistered_roles`. CR 98 left that
counter ungated while the nightly ran one `dbt build → registrar → publish` and
every new seat published unbound for a night. Since #661 the registrar runs
before the conformed build, so a null `entity_id` is a seat the registrar did not
bind ("Roles and seats", [§ tenure spans](#conformed-tenure-spans-309-part-2)),
and the zero gate is the guard for that order. `registry_coverage` still catches
the persistent case from the registry's side. A role
registered before any assignment names it (#655) has no row here, so it never
reads as uncited. Ratcheted — `uncited_persons`, baseline **0** since #525. It was 2, the two
Elmer E. Johnstons sharing the fold `elmerejohnston`, which the citer refuses to
guess between; a fold an adjudicated split shares (`identity.split_folds`) now
cites each row through its own key instead, so they and the `juriebsmith` widow
split are cited, and every other shared fold keeps the guard. Was 3 before that
— the registered WSL member no wire names left the count when #366 merged him
with the roster entity that cites him. Counted only —
`structural_organizations` (11: the Legislature, both chambers, eight parties),
definitional rows from `usa_wa_common.orgs` that no wire could attest, kept out
of `uncited_organizations` so a zero gate stays meaningful. Measured clean
2026-09-04: 32,790 citations over 1,391 attestations, 0 orphans.
