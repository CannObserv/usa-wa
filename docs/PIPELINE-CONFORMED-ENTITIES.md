# The conformed tier — crosswalks + entities

The identity surface of the #302 pipeline's conformed tier — and the committee
lineage published on it (#447) — split out of
[`PIPELINE-CONFORMED.md`](PIPELINE-CONFORMED.md), which keeps the tenure spans and the
citations chain built on it.

## Conformed: crosswalks + entities (#309, in progress)

`models/conformed/`: `person_crosswalk` / `org_crosswalk` (the registry's
published identity surface — every natural key, its entity ULID, and the
`merged_into` tombstone, read via `usa_wa_pipeline.registry_read`; empty only
under `USA_WA_PIPELINE_HERMETIC=1` — a missing `DATABASE_URL` fails the build,
[`PIPELINE-PUBLICATION.md`](PIPELINE-PUBLICATION.md)) and `persons` /
`organizations` (one row per LIVE entity; logic in
`usa_wa_pipeline.conformed.entities` — person names roster > WSL > PDC with
newest-attestation-wins, org attributes from the newest biennium's roster wire,
the newest meeting window's ref for Joint/`Other` (#797), and the synthesized structural orgs —
legislature, chambers, parties — from `usa_wa_common.orgs.STRUCTURAL_ORGS`; a provisional
committee (#722) from `PROVISIONAL_COMMITTEES` beside it: `<name> (proposed)`, never `active`,
bienniums null because no WSL roster lists it).
An organization's name goes through the same blank screen as a person's
(#364 CR 5); its `acronym` deliberately does not, because 35 are space-padded
in the wire and trimming them would restate 35 published values. Its `active`
(#428) is "attested in the current biennium" — the roster wire for a committee,
a meeting window for a Joint/`Other` body, the declared `STRUCTURAL_ORGS` flag
for a structural org, never for a provisional committee — on `spans.current_biennium()`, the clock that keeps spans open, so
the INV1 dbt test ([`PIPELINE.md`](PIPELINE.md)) cannot fire on a rollover.

**A merge re-points, it does not delete** (#366). Every conformed reader of the
crosswalk attributes a tombstoned entity's keys to its survivor — the tombstone
is the published crosswalk's only re-point signal — through one shared walk,
`conformed.crosswalk` over `clearinghouse_core.registry.resolve_merged`. It is
one walk because it used to be four, and the divergence between them IS #366:
the spans and citations readers followed the tombstone, `_live_entities` dropped
the loser's rows, and the registry's first real merge published Denny Heck's
tenure span and his roster citation under the survivor while leaving his NAME
behind — `persons` carried no name for him at all, worse than the duplicate the
merge was resolving. `merge_map` also screens a tombstone as a non-blank string
rather than `is not None`, because the crosswalk models pin `merged_into` to
pandas' `string` dtype and its null is `pd.NA`.

`profiles.yml` pins `threads: 1`: threaded Python models race first-imports of
the workspace packages. Verified on the real archive 2026-09-10: 3,134 persons
(2,999 roster-named / 135 WSL / **no gap**) and 219 orgs, type distribution
matching the then-live Postgres tier exactly. Was 3,135 with one nameless entity — #366 merged
Denny Heck's WSL id with the roster identity his 1977-85 listings minted, which
is the registry's first real merge tombstone. Assignments (the span
engine as a Python model) landed next — see [`PIPELINE-CONFORMED.md`](PIPELINE-CONFORMED.md); roles/seats complete the
layer.

**A blank is not a name** (#364). `GetSponsors` answers with a name-blanked
STUB for a superseded / departed (member, chamber-tenure) — a real `Id`, `Name`
a single space, no first/last — the shape `member_rows.is_person` screens
out. Survivorship did not: `' '` is truthy,
so the stub read as the member's newest attestation and Tina Orwall, Tim
Sheldon, Robert Sutherland and Simon Sefzik published `' '` as their legal name.
Nothing here noticed; power-map#497 found it downstream a week later (the
snapshot it read, `v20260903T085702Z`, against a 2026-09-10 report), and
under the #490 contract the producer owns a person's legal name. `entities._name`
now strips every source's name field and reads blank as ABSENT — falling through
to the next link rather than stopping there, since a source that cannot name
someone does not veto the ones below it. It trims real names too (`'Marlo
Braun '` from WSL, `'MICHAEL JAMES BAUMGARTNER '` from PDC). Deliberately at
this tier, not in staging: staging re-parses the archive and holds no policy,
and nulling the stub there would erase the evidence that the wire answered with
one.

**Since #755 staging says so itself.** `stg_wsl_sponsors.stub` (1.5.0) flags each such row with
`not is_person`, so a reader no longer infers it from blank names. That is 22 rows in
2019-20 → 2025-26: 6 chamber movers' old-chamber rows and 16 departures. A reader keyed on
`(biennium, member_id)` alone used to count them. `stg_wsl_first_seen.stub` (1.1.0) is true
where no archived wire names the member that biennium, in either chamber; that is the 16
departures. There, a named sighting dates the row, so a stub is never a member-elect's first
evidence. No archived date moved.

**Every reader screens on the flag** (#755), through one helper, `usa_wa_pipeline.stubs`
(`named`, `named_frame`; `not coalesce(stub, false)` in SQL), the pipeline-side twin of
`is_person`. A stub lists no one, seats no one and attests nothing:

| Reader | What a stub no longer does |
|---|---|
| `spans.build_families` (assignments, registrar, `registry_coverage`) | count as a legislator for #469's committee test; reach any family |
| `elect.build_elect_spans` | list a winner; give a first-seen date |
| `printed_names.member_index`, `projected` | name an adopted, listed or projected officer |
| `entities.person_rows` | name a person |
| `citations.citation_rows` | cite its wire for the person or a span |
| `amendments` | stand as a candidate sponsor |
| `matching.roster_wsl`, `match_pdc_wsl.sql` | propose a link |
| `registrar.load_sponsor_keys` | mint a person (`malformed_sponsor_ids` still reads every id) |
| `build_warnings.staged_sponsors` | lift the rollover acceptance |

The one deliberate exception is `chamber_move_departures`. WSL blanks a mid-biennium
mover's old-chamber row, so the stub is the only evidence of the chamber the move left, and
that is exactly the shape the probe hunts for. A null flag reads as named. The staging
`not_null` test refuses one before any reader runs.

**Counted nightly.** `registry_coverage` reports `wsl_stubs`, the stubs per biennium in each
dataset (`stubs_by_biennium`), in its `registry_coverage_report` line and the job ledger. It
is informational and never gated. On the 12-18 build it reads `{"2019-20": 1, "2021-22": 1,
"2023-24": 15, "2025-26": 5}` for sponsors. A stub in 2027-28, or a jump, is the news.

**And an annotation is not a name either** (#378). The roster's name column
prints two unrelated things in parentheses: name content — marital forms
(`Agnes (Mrs. Thomas E.) Kehoe`) and legal-name glosses (`Jack (John T.)
Dootson`) — and facts about a person's *service*, typeset inside the name
(`(Resgnd Dec. 31, 1982)`, `(On leave of absence for military duty Jan. 8, 1991
to April 18, 1991)`). `entities._display_name` removes the second class through
`usa_wa_common.names.strip_tenure_notes` and leaves the first untouched.

The narrowness is the point, in both directions. Reusing `strip_non_name_parts`
— the matching screen — would have cut `A. L. “Slim” Rasmussen` to `A. L.
Rasmussen` and rendered `Mrs. Irwin LeCocq (Mary)` as `Irwin LeCocq`, her
husband's name published as hers; a screen whose output nothing reads may
over-strip, a published one may not. And **whether a woman should be published
under a marital print form at all is deliberately left unanswered** — it is a
real editorial question, and leaving those forms alone keeps it a decision
someone makes rather than one a strip makes silently.

**#384 made it, and `name_full` still does not move** (persons 2.1.0, #501 D9).
`name_own` carries her own name beside the printed form, from a curated table,
`conformed.own_names.OWN_NAMES`, keyed by roster natural key and pinned to the
printed form it adjudicated: class A extracts the given name printed inside the
marital form (`Mary LeCocq`), class C drops an honorific on her own name
(`Eva Anderson`), class B — only her husband's name printed — stays null.
Null on every other row: it is not a display name; read
`coalesce(name_own, name_full)`. The `persons` model refuses an entry that no
longer names a live person printing its form (a reprinted edition, a merged
key), so a stale adjudication fails the build rather than attaching.

It mattered because survivorship is roster > WSL: merging #378's 17 duplicate
pairs made the roster name win, so without this `Myron “Mike” Kreidler (On leave
of absence …)` would have become the published legal name of a live,
power-map-resolved legislator — the #364 shape again, one issue later. The fold
still reads the RAW printed name, so no registry key moves; only what publishes
is stripped. `tests/persons_unannotated.sql` gates it at zero.

**A split fold names each side from its own rows** (#525). Roster survivorship
picks the newest row *per fold*, which is one person everywhere but an
adjudicated split: there both entities read the fold's newest row, and Jurie B.
Smith published his widow's printed form. A split fold now selects per side
(`identity.split_part`), matched to the registry key through `identity_keys`;
every other fold keeps the fold-only lookup, so no other name moves. Her
`OWN_NAMES` entry is keyed `juriebsmith:1943`, her own key.

**Nor is a seat designator** (#367). The roster prints #229's Position signal
into the name cell on LD-19/LD-39 — `John Wynne – 39A` — and 8 of 3,117 rows
published it. `_display_name` applies `strip_position_suffix` *after*
`strip_tenure_notes`, because the suffix anchors on end-of-string and a name
carrying both loses it only once the note is gone.
`tests/persons_no_seat_suffix.sql` gates the designator's *shape* at zero.

Wiring, not a rule: `strip_position_suffix` has been public since CR #88 saying
it exists *"so the display-name minter shares one definition of what counts as
seat metadata"*, and the minter never called it. A screen that is written and
documented as shared can still be silently uninvoked — only a gate over the
output notices, and power-map#499 noticed first.

The guard that outlives the fix is `tests/persons_named.sql`, gated at zero:
blank, untrimmed, or a `name_full`/`name_source` pair with one side missing
fails `dbt build`. It is deliberately NOT a `not_null` test on `name_full` nor a
`required` constraint in the published datapackage — the question #364 raises.
The instance that first proved the point is gone (#366 named Denny Heck through
a merge), but the SHAPE is not: a registry entity no source attests is one
adjudication or one retired wire away at any time, and requiring a name would
wedge the nightly the day it recurs. Permitting a null costs the gate nothing —
it still refuses every blank.

**And one entity per human** (#378 step 4). `persons` is seeded from namespaces
that mint independently — the legislature's numeric member id, the roster PDF's
`<fold>:<year>`, the PDC's filer id — and nothing reconciled them, so 17 pairs
published as two people each with no `merged_into` in `person_crosswalk` to say
otherwise. power-map had already resolved every member-id entity and planned
every roster twin as a **create**; applying the subscription would have minted
17 duplicate people, Patty Murray and Jack Metcalf among them. A consumer
reading the dataset is what caught it.

`models/conformed/person_name_collisions.py` is the guard that moves that
discovery upstream: a thin binder over `usa_wa_pipeline.conformed.namesakes`,
grouping live entities by `identity_fold` and emitting every row of every
un-allowlisted collision. `tests/persons_distinct_identities.sql` gates it at
zero, so the 18th fails `dbt build` rather than shipping.

**A python model, not a SQL test**, unlike its two neighbours. The grouping key
is `identity_fold` — Python, in `usa-wa-adapter-legislature` — and `persons`
publishes only names and their source, so there is no fold in
SQL's reach; re-deriving one there is the second implementation CR 155
consolidated out of `usa_wa_common.names`. The nightly probes were the other
candidate home and run *after* publish: they can report that a bad
dataset shipped, never stop it shipping, which is precisely how the 17 got out.
The model materializes (it is not in `PUBLISHED_DATASETS`) because on a red
build the table is the hand-review work order — both sides of every pair, since
which id survives a merge is an adjudication and not something a gate may
presume.

**14 of the 17, and the allowlist is five.** The fold keeps middle initials, so
`Stanley Johnson` / `Stanley C. Johnson` and the two Salings are invisible here.
Loosening it to first-given-plus-surname recovers two and collides 42 groups over
88 rows — including `N. B. Atkinson` / `N. P. Atkinson`, which
`roster_pdf/identity.py` documents as distinct on five grounds; the miss is the
bought half of that trade. What legitimately collides is five folds: every
adjudicated split's fold **by derivation** (`split_folds`: the `elmerejohnston` and
`tombrown` year splits, #548, and the `juriebsmith` widow split, #525), since a roster split mints two entities
from one fold on purpose and restating them here would break the nightly the next
time one is added; plus `bobmccaslin` and `briansullivan`, each carrying the
evidence that settled it — an allowlist entry tells the build to stop looking
forever, so an unexplained one is a duplicate someone waved through. A split or a
namesake entry adjudicates two people, so each fold is excused only while exactly two
live entities share it: a third fails the gate like any other collision (#637).
Fewer than two warns (`tests/persons_namesakes_stale.sql`, #637), the splits included
since #663: a split counts only its roster-named entities, so a stranger on a merged
split's fold still reads one, and its `kind` row asks to re-adjudicate `IDENTITY_SPLITS`
or `IDENTITY_WIDOW_SPLITS`, never to remove the entry. The resolver guards the roster
side: a year split with pre-1991 rows on one side of its boundary raises, as the widow
split always has: the registrar fails before its first registry write, the conformed
build before publish.

This does not fix the cause: the namespaces still mint independently, so an
18th duplicate can still be *minted*. The gate catches it at build time, and an
adjudicated merge resolves it.

**The middle-initial blind spot gets its own gate** (#383).
`models/conformed/person_initial_variants.py` pairs what the fold cannot group: a
roster-only entity against a WSL/PDC-keyed one, same surname, first given name
equal or an initial of the other, folds different.
`tests/persons_initial_variants_adjudicated.sql` gates it at zero. It stays
**cross-namespace** to avoid the 42-group trade above: two roster-only entities
are one resolver's mint, and two keyed ones are WSL-internal. Its allowlist,
`namesakes.DISTINCT_INITIAL_VARIANTS`, is keyed by the **pair of natural keys**,
not a fold. Every pair it reports has two folds, so a fold entry could name only
one side and would wave through a future true twin of that name. It holds 19
pairs, all distinct, signed off 2026-11-30 on per-pair tenure dossiers
(usa-wa#383): no overlap in time, no shared seat. The narrowest is Bill Day, Jr.
against his father, William S. Day, four years apart in different districts. A
new pair is adjudicated like a collision: distinct goes in the table with its
evidence, and one person goes through `adjudicate merge`. An entry no live pair
answers any more (a key merged, moved or re-minted, or a name corrected) is listed
by `person_initial_variant_stale_entries` and warned on by
`tests/persons_initial_variants_stale.sql`, following the #360 stale-acceptance
rule: the nightly goes red through `build_warnings` until the entry is removed,
but publish still runs. It is not judged in the hermetic build, where every entry
reads stale. `DISTINCT_NAMESAKES` gets the same check (#637): an entry whose fold fewer
than two live entities still share (a later merge, a corrected name) is listed by
`person_namesake_stale_entries` and warned on by `tests/persons_namesakes_stale.sql`. The
split folds are not judged there: each drives what the resolver mints, so removing one
re-keys an identity rather than cleaning up a list.

## Conformed: committee lineage (#447)

`org_lineage` publishes the operator-attested committee succession links — 162
on 2026-10-04 (105 `succeeded_by`, 34 `merged_with`, 23 `split_from`). They live
in `registry.committee_succession_events` (#124, curated with
`committees.succession_cli`). The C3 producer pushed them to power-map as
linked-entity events until it retired with the sync (#314); from then until this
dataset, every link recorded reached no one. Logic:
`usa_wa_pipeline.conformed.lineage`. Read seam: `operator_read.succession_links`,
the operator events' pattern (own engine, empty only under
`USA_WA_PIPELINE_HERMETIC=1`).

| Column | Meaning |
|---|---|
| `subject_entity_id` | the org the link is recorded on: the predecessor (`succeeded_by`, `merged_with`) or the child (`split_from`) |
| `slug` | `succeeded_by` · `split_from` · `merged_with` |
| `linked_entity_id` | the successor, the parent, or the org merged into |
| `subject_source_id`, `linked_source_id` | the raw WSL committee ids (negative for some Other bodies) |
| `effective_year` | the boundary year; nullable |
| `evidence_url`, `notes` | the operator's evidence |

**A dataset, not columns on `organizations`.** A committee can have several
links, and each link carries its own evidence. **The key is the edge**,
`(subject_entity_id, slug, linked_entity_id)`, not the registry row. Correcting
a year supersedes the row and mints a new ULID, but the edge stays the same
and is updated in place (#127). **Only current links publish**, so a superseded
link drops out of the next version, and that absence is how it is retracted. The
same pair under two slugs is two edges, and production has one: `8265
split_from 438` plus `8265 succeeded_by 438`, a dormancy blip on a live head.

**Ends resolve through the crosswalk**, following merge tombstones like every
other conformed reader (#366). An end that resolves to nothing publishes NULL
instead of dropping the row. A dropped row would retract the link without
anyone noticing. A NULL fails the build, and the table shows what needs review.

**Gates**, all `error`, all 0 on the production build of 2026-10-04:

| Test | Refuses |
|---|---|
| `not_null` + `relationships` → `organizations` on both ends | a link to an unregistered or unpublished org |
| `accepted_values` on `slug` | a fourth relation nobody decided on |
| `org_lineage_key` | two current rows on one edge, meaning two years asserted at once |
| `org_lineage_distinct_ends` | a link whose ends a merge collapsed into one entity |
| `org_lineage_time_ordered` | a cycle that cannot be read in time order (below) |

**Cycles are legitimate. Untimely ones are not.** WSL re-uses committee ids,
so a round-trip rename is a real cycle. Production has five among
`succeeded_by` links, for example `924 → 966 → 924` (1993/1995) and `1 → 3492 →
8254 → 1` (2001/2003/2005), and #126 records them as data. A plain "no cycles"
gate would refuse correct history every night. What no history can produce is a
cycle whose years, read once around, wrap back more than once. A same-year
reversal does this: if both `A → B` and `B → A` are dated 2001, one of them has
its direction wrong. A cycle with an undated link cannot be ordered at all, so
it fails too. The gate walks both forward-flow slugs (`succeeded_by` and
`merged_with`, each predecessor → successor). `split_from` runs child → parent
and is left out. `org_lineage_cycles` is the internal model the gate reads. It
is empty on a clean build and lists every cycle that needs review otherwise.

**INV2 is derived, not only flagged.** `organizations.active` is false for the
subject of a `succeeded_by` or `merged_with` link (`organizations` 1.2.0), and
`organizations_succeeded_are_inactive` gates the hand-off between the two
models (PIPELINE.md § Ported from the canonical tier). The deciding case is
Civic Health. 35341 expired after its January 2026 final report, and SCR 8406
re-established the committee as 36500. Under the Joint/Other rule ("met this
biennium") 35341 would publish `active=true` until 2027-01-01. Flagging alone
would have failed the nightly on that one row. Deriving changes one published
value and no field, so `contract_hash` holds and the hash-gated power-map puller
needs no re-pin. The minor bump records that the meaning of `active` narrowed.
A wrong `succeeded_by` on a live standing committee would now deactivate it
silently, but INV1 (`organizations_inactive_have_no_live_members`) catches it:
a live committee has live members. A Joint/Other body has no membership spans,
so that backstop does not cover it.
