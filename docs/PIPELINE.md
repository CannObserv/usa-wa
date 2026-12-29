# The dataset-publication pipeline

`packages/usa-wa-pipeline/` — the dbt-core + dbt-duckdb project at the center of the
#302 replatform (spec: [specs/2026-09-02-dataset-publication-replatform-design.md](specs/2026-09-02-dataset-publication-replatform-design.md)).
This page: layout, commands, and the TDD policy for dbt models. Scaffolded at #303;
each layer's models arrive with its sub-issue (#306–#309).

## Layout

```
packages/usa-wa-pipeline/
  src/usa_wa_pipeline/   — Python surface: staging/matching/conformed logic, the registrar,
                           the probes + the publisher
  dbt/                   — the dbt project
    dbt_project.yml      — three model layers: staging / matching / conformed
    profiles.yml         — duckdb target; USA_WA_PIPELINE_DB names the db file
                           (default data/pipeline.duckdb relative to the repo root;
                           gate + tests always override with a throwaway path)
    selectors.yml        — the nightly's two builds around the registrar (#661):
                           registrar_inputs (seeds, staging, matching), conformed
    models/staging/      — one cleaning regime per source, NATURAL KEYS ONLY
    models/matching/     — cross-source link proposals feeding the registrar (#308)
    models/conformed/    — registry-joined products with stable ULIDs, plus the
                           structurally-keyed roles dimension (#309)
    seeds/, macros/      — curated test inputs and shared test SQL: the occupancy
                           gate's accepted pairs and predicate (#360)
```

**Run artifacts are bounded already, so nothing prunes them (#396).** All are
git-ignored under `data/`. `scripts/pipeline-nightly.sh` writes the first three
and `usa-wa-wsl-availability-probe` writes the fourth; tests write theirs to
`tmp_path`. Losing any of the first three breaks nothing: the next run
rebuilds it.

- `pipeline.duckdb` (18 M) is rebuilt by every `dbt build`.
- `target/` and `target-registrar-inputs/` (4 M each: one per nightly build, #661)
  are overwritten each run and bounded by the model count.
- `dbt-logs/` is rotated by dbt itself (`RotatingFileHandler`: `dbt.log` and 5
  backups of 10 MiB each), so it never passes about 60 M.
- `research/wsl-availability.jsonl`, the #135 probe's log, stops growing at the
  probe's `--until` (2027-02-28). It is the exception: nothing rebuilds it, so
  losing it loses the measurements, though no pipeline input.

Layer rules are the spec's: staging never joins across sources and never sees a ULID;
matching proposes and never writes identity; conformed is a stateless join against the
registry crosswalk. `usa_wa_pipeline` sits directly above `usa_wa_facts_seats` in the
import-linter layer order (#533): the conformed House and movers models compose facts' pure
seat logic, and facts may never import the pipeline. Like facts, it may never import an
adapter `transport` — models re-parse the archive, they do not drive wires. Nor may it import the retired Postgres
tier by any chain: the contract *The pipeline, the API and the raw harvests never import the
retired Postgres tier* refuses the import, and `RETIRED_MODULES` refuses a deleted module's
name if it comes back (ARCHITECTURE.md lists the contracts). The dbt Python models sit outside `src/`, where `lint-imports` never looks;
`scripts/tests/test_dbt_model_imports.py` holds them to every contract (#535), in the suite and
in the `dbt-model-imports` pre-commit hook (#551).

## Commands

```bash
# Build everything + run all schema/data tests against a throwaway db (what the gate runs)
scripts/dbt-gate.sh

# Iterate against a persistent local db
export USA_WA_PIPELINE_DB=data/pipeline.duckdb
uv run dbt build --project-dir packages/usa-wa-pipeline/dbt --profiles-dir packages/usa-wa-pipeline/dbt

# One model + its tests
uv run dbt build --project-dir packages/usa-wa-pipeline/dbt --profiles-dir packages/usa-wa-pipeline/dbt -s stg_sos_results
```

The pre-commit hook `dbt-build` runs the gate whenever a commit touches
`packages/usa-wa-pipeline/` (pinned by `scripts/tests/test_pipeline_gate.py`). dbt's
`target/` and `logs/` and the local `data/` db are git-ignored; the gate writes its
artifacts into a temp dir so the checkout stays clean.

**dbt stays offline (#683):** `flags: send_anonymous_usage_stats: false` in `dbt_project.yml`
(pinned, with a recorded real `dbt parse`). `dbt --version` still calls PyPI; use `uv pip show
dbt-core`.

## The raw tier (#304)

Upstream of dbt: pristine wires in a file store at `USA_WA_RAW_ROOT` (default
`raw/`), the successor to the Postgres provenance tables #412 dropped and the only
input the staging models read (#306).

```
raw/<source-slug>/
  objects/<sha[:2]>/<sha256>   — content-addressed wire bodies, immutable, deduped
  runs/<run_id>.json           — one manifest per harvest run, a record per fetch
  latest.json                  — resource_id → newest ok fetch, for TTL decisions
```

- Harvesters: `python -m usa_wa_adapter_legislature.raw_harvest` (daily SOAP set +
  member fan-out, committees enumerated from the run's own roster wire — no DB),
  `…usa_wa_adapter_legislature.legislation.raw_harvest` (#28, its own stage after it: the filing
  biennium's bills, versions, status and sponsors; the closed bienniums come from the daily
  `legislation.raw_backfill` unit),
  `…usa_wa_adapter_legislature.amendments.raw_harvest` (#719, its own stage after legislation:
  the current year's `GetAmendments` and the filing biennium's amendment document list; the
  closed years 2003–2026 are adopted from #641's recordings, never asked),
  `…usa_wa_adapter_pdc.raw_harvest` (winner cohorts), `…usa_wa_adapter_sos.raw_harvest`
  (legislative results; the filings source retired in #333), nightly — both also fetch the next biennium's seating election
  from the day after it is held (#135 early capture); `…usa_wa_adapter_legislature.leg_documents.raw_harvest --feed journal`
  (#695), nightly and last, so a day-one Journal posted today builds tonight (the directories stay monthly, #648); `…usa_wa_adapter_legislature.roster_pdf.raw_harvest`
  (#421), **on demand** — one roster edition, the input `stg_roster_members` parses, with
  its own 90-day freshness window and stamp check (runbook: COMMANDS-ROSTER.md). All reuse the adapters' transports, rate limiters and pure
  `resources` modules (the archive's resource-id vocabulary); per-resource failures are contained as
  `err` manifest entries; a byte-identical re-fetch is recorded but stored once
  (`skip_unchanged` parity). `--ttl-days N` skips fresh resources; the default 0
  forces the daily wire.
- Integrity: `python -m clearinghouse_core.raw_integrity` re-hashes objects against
  the sha256 they are stored under (the name is the baseline) — rolling
  `--byte-budget` with a cursor at `<root>/.raw_integrity_state.json`, exit 1 on any
  mismatch/missing object. Weekly via `usa-wa-integrity-sweep` (#412).
- **Retention (#396): nothing here is ever deleted, neither objects nor manifests.**
  The sources are archival (#54).
  - **Objects:** `raw_integrity` re-hashes them against their names, the #54
    provenance chain rests on them, and re-harvesting cannot reproduce them.
  - **Manifests (5% of the bytes):** four readers walk all of them, not only
    the newest. `first_fetches` dates `stg_wsl_first_seen` (#600), so pruning
    one changes published rows. `ok_fetches` replays the meeting wires (#67), so
    pruning one loses withdrawn meetings. `rebuild_latest` rebuilds `latest.json` from
    them in the #434 restore, so pruning one loses resources. `verify_store`
    reaches objects only through them.

  Trigger, not mechanism: if `raw/` passes **2 G** (81 M on 2026-11-30), open
  an issue on whether archival storage belongs on the 25 G root volume. Off-box
  copy already exists: the bucket's `raw/` mirror ([RECOVERY.md](RECOVERY.md)).

## Staging: legislature (#306)

The models under `models/staging/`, each a thin adapter over a pytest-covered
row-builder in `usa_wa_pipeline.staging` (wsl.py, legislation.py, roster.py and the rest); the offline SOAP
parse goes through `usa_wa_adapter_legislature.parsing` (same operation
bindings as the live pulls, built from the adapter's vendored WSDLs — no network, so a
WSL outage cannot fail the build, #563; only a wire the vendored copy rejects re-parses
live, MODULES-LEGISLATURE.md § Vendored WSDLs):

| Model | Key | Notes |
|---|---|---|
| `stg_wsl_committees` | (biennium, committee_id) | newest `committees-roster:*` wire per biennium |
| `stg_wsl_sponsors` | (biennium, member_id, agency) | a chamber move lists both agencies |
| `stg_wsl_first_seen` | (biennium, member_id) | #600; the EARLIEST archived ok `sponsors:*` wire listing each member, across every run manifest (staging is otherwise newest-wire only): a member-elect's first evidence. When the archive first held it, not when WSL published it — evidence only for a biennium captured ahead of its term (2027-28 on, #599); before that it is the archive's start |
| `stg_wsl_committee_members` | (biennium, committee_id, member_id, long_name) | chamber movers list twice; committee key rides the resource id (#82) |
| `stg_wsl_committee_officers` | (biennium, committee_id, member_id, officer_kind, qualifier_slug) | #650; every `committee-exec-actions:*` officer signature, one row per officer-biennium: first/last sighting, signature count, the first sighting's wire (`resource_id`) and the last's (`last_resource_id`). An unreadable title stages with `refusal` set. Floor 2003-04. Parses every CAS wire nightly: 75 s for 26,436 (2026-12-03) |
| `stg_journal_committee_officers` | (journal, committee_name, printed_name, title) | #675; a day-one Journal's adopted officers, names only (ids join in `conformed/adopted.py`). Parses only the standing issue, the latest by the PDF's `ModDate`, never fetch order; one reading no list gives way (`latest_issue` false). Refused rows keep `refusal`. Floor 2025-26. ~15 s a Journal |
| `stg_journal_presiding_officers` | (journal) | #695; each day-one Senate Journal's presiding President, names only (the holder joins in `conformed/presidents.py`): the opening's `<title> <name>, President of the Senate,`, bounded by the closing signature's name. Issues ranked as `stg_journal_committee_officers` ranks them, read until one names a President; a House Journal stages nothing, a Senate Journal that reads none one row with `refusal` set. Reads three head pages and back to the signature (~2.5 s an issue). Floor: the 2025 day one reads a President. Internal: no published dataset |
| `stg_directory_committee_officers` | (edition, chamber, committee_name, printed_name, title, unplaced_line) | #678; each telephone directory edition's printed committee officers, names only (ids join in `conformed/listed.py`): the printed year and its biennium, never a day. Lays out only the list pages (pdfium finds each page with a block head, pdfplumber reads it and the page after); a block's names must number its printed size or it is refused whole. Star legends and the OCR's readings of the stars are curated per edition (`LEGENDS`, `OCR_STARS`). Refused rows keep `refusal`. Floor 1991-92 (#681 reads earlier editions). ~25 s for the 32 editions (2026-12-04) |
| `stg_caucus_committee_officers` | (resource_id, committee_name, printed_name, title, qualifier_slug) | #676; each held caucus revision's proposed committee officers (every `coc:` revision of the four caucuses, `caucus/proposals.py`), names only (ids join in `conformed/projected.py`): the revision's `seen_on`, the printed honorific, first name, surname or initials, party and city. A name printed twice under one title is refused `listed_twice`; the readers' refusals keep `refusal`. Floor 2027-28 |
| `stg_wsl_meetings` | none (raw refs) | all agencies kept; Joint/`Other` filter is downstream policy |
| `stg_wsl_committee_meetings` | agenda_id | #67; the meetings themselves, from the same `committee-meetings:*` wires (`staging/meetings.py`), whose windows overlap. One row per meeting **ever listed**: every archived fetch is replayed in order, and a meeting's newest listing supplies its row. One the newest fetch covering its day does not list is `withdrawn` and stays as last listed (owner, 2026-12-26), with `last_listed_at`, `withdrawn_seen_at` and `wire_sha256`, all null while listed. `starts_at` is WSL's Pacific wall-clock staged as UTC, null at midnight (a day with no stated time); `0001-01-01` is null; `biennium` is WSL's: the one in session on `meeting_date`, from the second Monday in January (owner, 2026-12-29). Internal |
| `stg_wsl_committee_meeting_committees` | (agenda_id, committee_wsl_id) | #67; the committees each of those rows' own wire names. Internal |
| `stg_wsl_meeting_agendas` | agenda_id | #67; one row per agenda WSL answered for, from the newest `committee-meeting-items:*` wire (`staging/agendas.py`). `item_count` 0 is an agenda that listed nothing. The capture keeps an answer no binding reads: that agenda is `unreadable`, stands as last read, and warns (`stg_wsl_meeting_agendas_unreadable`), so it can't stop the publish. One whose meeting no nightly list held is named by `stg_wsl_meeting_agendas_meeting_unknown`, an informational warning. Internal |
| `stg_wsl_meeting_agenda_items` | (agenda_id, position) | #67; those answers' items. `position` is the 1-based place in the answer: an item has no id and WSL's `Order` repeats. `item_biennium` is the item's own, half its bill's key. Parses every wire nightly: about 4 s for 26,000. Internal |
| `stg_wsl_legislation` | (biennium, bill_id) | #28; every legislation version, from the by-year listing, per-number `GetLegislation`, `IntroducedSince` and the prefile list (`staging/legislation.py`). A row's own `Biennium` attributes it. Within a wire the #641 Q1 preference picks among repeated copies (active, a `Request`, a dated status, first served; `copies`/`conflicting` measure them); across wires a full row outranks a listing, then the newest fetch wins. `0001-01-01` is null; a `PrimeSponsorID` of 0 is no sponsor. A type `LEGISLATION_NAMESPACES` lacks stages `refusal` `type_unknown` with no `bill_key` and warns (`stg_wsl_legislation_type_unknown`). `listed_only`: only a listing carries it yet. Internal: no published dataset |
| `stg_wsl_bill_companions` | (biennium, bill_id, companion_biennium, companion_bill_id) | #28; the chosen version copy's `Companions` (a lone one comes as a dict). Internal |
| `stg_wsl_bill_actions` | (biennium, bill_id, action_date, ordinal) | #28 D2; `legislation-status:*` rows. A day's rows come from the one wire authoritative for it: the newest whose window covers the day, else (WSL applies windows loosely) the newest that returned rows for it (`in_window` false). `ordinal` is the row's place among its version's rows that day, so repeats survive. The biennium is the request's. An undated row stages nothing. Internal |
| `stg_wsl_bill_sponsors` | (biennium, bill_id, observation, sponsor_wsl_id, sponsor_type) | #28; `bill-sponsors:*` is `first_seen`, `bill-sponsors-settled:*` is `settled`, `observed_at` the wire's fetch time. Deduped on (Id, Type, Order) (an engrossed version doubles every row) and ranked by `Order`, which starts at 0 or 1 by era. Internal |
| `stg_wsl_amendments` | (year, name, floor_number, ordinal) | #719 D1; `amendments:<year>` rows, exact duplicates collapsed (13 in the archive). `ordinal` numbers rows sharing (name, floor_number) — the 42 conference pairs — by `floor_action_date` (nulls last), then `floor_action`, then content; never wire order. Year and biennium from the resource id; `floor_action`/`amendment_type` trimmed; `0001-01-01` null; `floor_action_date` (and the document dates) are WSL's Pacific wall-clock, staged as UTC (CR 1). A `Type` or `FloorAction` the audit never saw warns (the vocabulary in schema.yml). Internal |
| `stg_wsl_amendment_documents` | (biennium, name) | #719 E1; `amendment-documents:<biennium>`, `LegislativeDocumentService.GetAllDocumentsByClass(biennium, "Amendments")`. `chamber` is the document's `Type`; anything but House/Senate warns. A repeated name stages its newest modified copy, `copies` counting. Internal |
| `stg_wsl_bill_documents` | (biennium, name) | #748; `bill-documents:<biennium>`, the same service's `Bills` list: the same columns, `document_type` (`House Bills`, `Session Laws`) for `chamber`. Internal |
| `stg_bill_text_versions` | (biennium, document_class, document_name, captured_at) | #748 D5; one row per unbroken run of identical bytes of a bill or amendment text, from the **text store's** run manifests (`USA_WA_TEXT_ROOT`; no stored file is opened). A row last built from a run (`run_id`) that is damaged or gone now is carried into the history. `raw_uri` is null until the kept receipt confirms the bytes in the bucket. Type, kind and bill are the document's newest recorded list row; URLs and dates as of capture. Its `source`/`resource_id` name the text store, which `stg_raw_fetches` doesn't cover. Internal |
| `stg_wsl_legislation_types` | (legislation_type) | #28; `GetLegislationTypes`, each code with its namespace; a code with none warns. Internal |
| `stg_roster_members` | (year, chamber, district, order, name) | order is seat-lineage order (#229): a successor inherits it |
| `stg_roster_officers` | (year, order) | #479; the same edition's *Presidents of the Senate* table, a session's successor at `order` 2 (1909, 1919). An unplaceable line fails the model. Floor: every odd year from 1889 (`stg_roster_officers_coverage_floor`). Internal: no published dataset |
| `stg_pdc_winners` | (chamber, election_year, filer_id) | #307; `person_id` is the `wa_pdc` link value |
| `stg_sos_results` | (election_date, race, candidate) | #307. **Provisional rows (#135):** the early capture stages the next biennium's seating election from the day after it is held, so from election night until SOS certifies (~30 days) that election's votes change nightly — each export replaces the last under the same `resource_id`. No column here marks it: `stg_sos_election` (#600, 2026+) dates certification, the first wire whose `is_official_results` is true |
| `stg_sos_archive_house` | (election_year, ld, position, candidate) | #140; the results archive's House candidacies of the 1990–2006 even-year generals (`ARCHIVE_HOUSE_YEARS`), guarded by `usa_wa_adapter_sos.archive.house` (MODULES-SOS.md). Never in `stg_sos_results`; only the conformed House reads it, and refuses it empty under a corpus reaching 1991-92. Floor: `stg_sos_archive_house_coverage_floor`. Internal: no published dataset |
| `stg_sos_election` | (election_date, sha256) | #600; every distinct platform election JSON (`sos-election:<date>`, 2026+) at its first fetch — the first with `is_official_results` true dates certification |
| `stg_raw_fetches` | (source, resource_id) | #313; the attestation dimension — sources DISCOVERED from the raw root, never configured. Resources too: it carries the `research:` recordings #728 imports (uncited; no other model selects them). Published one file per fetch month since 3.0.0 (#28) |

**Every staging row names its own wire (#313).** `source` + `resource_id` are
appended to every builder's column list, so the chain
`entity → staging row → resource → sha256` closes without a lookup nobody
maintains. The digest, fetch time and URL are NOT duplicated onto those rows —
they live once per resource in `stg_raw_fetches`, which reads `latest.json` for
the digest and the run manifest it names for the URL and byte count. Here, a
missing manifest costs a row its colour, never the row itself. Other readers
of the manifests are less forgiving, which is why none is pruned (§ The raw
tier).

Composite keys + coverage floors (sponsors 1991-92, roster 1889) live as
singular tests under `dbt/tests/` — vacuous on an empty store, so the hermetic
commit gate stays fast.

## Staging: the RCW and WAC index (#761)

`staging/ocrfiles.py` stages each code's **newest complete snapshot** (spec
[`2026-12-21-rcw-wac-design.md`](specs/2026-12-21-rcw-wac-design.md) § Snapshots) from the
Office of the Code Reviser's wires: `raw/usa_wa_ocr_statute/` (the RCW, `stg_statute_*`) and
`raw/usa_wa_ocr_code/` (the WAC, `stg_code_*`). It imports no transport. Which snapshot is
complete is the harvest's own rule, read from one place:
`usa_wa_adapter_legislature.ocrfiles.snapshot.CodeState.newest_complete()`, which judges each
publication on the wires fetched in its own window (MODULES-LEGISLATURE.md § ocrfiles). Before
any snapshot is complete (the backfill's first nights), titles, chapters and sections stage
nothing.

| Model | Key | Notes |
|---|---|---|
| `stg_{statute,code}_titles` | title_key | one per title the root listing names; `caption` from the title digest; `digest_status` `current` or `absent` (404 in two runs), null when the title lists no digest; `digest_decides`, whether that digest may say which chapters are in the code and its every row read; `unlisted_chapters`, those it lists as current and the title's listing doesn't name |
| `stg_{statute,code}_chapters` | chapter_key | one per chapter the title listings name, with its verdict: `current`; `fell-back`, built from its newest wire that parses (its newest answers didn't read, on two UTC days, or were 404s in two runs, or its title's listing left it out, though its title's digest lists it as current); `never-parsed`; `absent`; `leftover`, a chapter its title's digest doesn't name, or heads as formerly codified, so not in the code (spec § Snapshots): never asked, no sections, `resource_id` that title digest. `listed_current`: whether that title digest lists it as current law; `digest_rows`: every row of its page. `wire_currency_date` is the publication of the wire read (the owner's stamping, 2026-12-22), `currency_date` the snapshot's. `digest_cite` and `unread_rows`: the digest's own cite (null where its heading names no chapter: Title 62A's `Article 1`), and its current list's rows that fit no shape (CR 57); `unread_after_list` counts those in a later table, `note_rows` the list's editorial and blank rows, which are no section |
| `stg_{statute,code}_sections` | (chapter_key, ordinal) | every row of every chapter with a wire, in legal order, the retired kept for P3 (`retired`: `repealed`, `expired`, `decodified`, `recodified`, `formerly-codified`) |
| `stg_{statute,code}_publications` | currency_date | every currency date a readable publish-info wire said, at its first fetch, complete or not |

**Loud, never blocking** (spec § How the gates apply): `ocr_chapters_fell_back`,
`ocr_chapters_never_parsed`, `ocr_chapters_unread_rows`, `ocr_digests_absent`,
`ocr_titles_undecided` (a title digest that can't say which chapters are in the code: cut short,
a row unread or a note; or none named by a title listing that names chapters),
`ocr_titles_unlisted_chapters`, `ocr_chapters_cite_mismatch` and `ocr_sections_duplicate_cites`
are warns, so `build_warnings` fails the nightly after publish and nothing else is held. An
unread row may be a lost section (Title 62A lost 656 until its hyphenated cites were read), so
any is loud, but one past the current list (the WAC's dispositions) is only counted, in
`unread_after_list`, and so is one whose shape is no section's (an editorial line in a heading's
own table, or a blank row; 42 in the WAC, 2026-12-26), in `note_rows`; where a digest's heading
names no chapter, the mismatch check reads its rows' cites instead. Each names something to look
at, so none may stand every night: a `leftover` chapter warns nowhere, and
`ocr_sections_duplicate_cites` counts only the versions of a cite that lack an `(as amended by
<year> c <n>)` ending. A section a session amended twice prints once per act (18.79.070, by 2025
c 58 and 2025 c 5), so one unmarked version beside marked ones is law, and so is one act's
version listed again (82.04.050's page does it); two unmarked ones, or every version repeated as
a page read twice would, are a parser's fault.

**One snapshot per build.** The binders pass `staging.ocrfiles.pinned(store)`, the closed
manifests (immutable once written) as the build process first saw them, so the four models of
a code stage the same snapshot even if a harvest closes a manifest mid-build; the four share
one staging pass. **The bytes read:** `resource_id` resolves through `stg_raw_fetches` to a
resource's newest wire, but an older snapshot reads older bytes, so every row carries
`wire_sha256`, the raw object it was read from.

## The conformed tier (#309, #313)

Crosswalks + entities, the tenure-span engine, the roles dimension and the
citations chain — the registry-joined products and every guard each one
carries: [`PIPELINE-CONFORMED.md`](PIPELINE-CONFORMED.md), with crosswalks + entities split out
into [`PIPELINE-CONFORMED-ENTITIES.md`](PIPELINE-CONFORMED-ENTITIES.md).

## Identity registry (#308)

`registry` Postgres schema (master state — the pipeline's ONLY mutable state):
`entities` / `entity_keys` / `adjudications`, machinery in
`clearinghouse_core.registry` (jurisdiction-blind by design — see
MODULES-FRAMEWORK.md). Key namespaces: `<source-slug>:<source_id>` and
`<scheme>:<value>` (e.g. `usa_wa_legislature:27992`, `wa_pdc:7710`).

**Three kinds since #313: `person`, `org`, `role`.** Roles are the odd one, and
deliberately so — a role has **no matching problem**. `role_for_span(kind,
discriminator)` is a pure function, two runs necessarily agree, and roles never
merge, so the ledger is always a 1:1 map from one natural key
(`usa_wa_legislature:<role_key>`) to one entity. It exists for the *other*
service a registry provides: a stable handle. `role_key` is a derived string,
and this repo's rule against keying on an exact upstream string applies just as
much to a public id — so `/api/v1` addresses a role by ULID while `role_key`
stays published beside it, because that key is what a subscriber matches a seat on
and mediating it away is what #309 refused.

**The registry cannot be rebuilt.** It was seeded once from the retired tier's
ULIDs (312/312 roles, 2026-09-24), so every entity published before the
cutover kept its id; since then the registrar *mints* for anything
unregistered. A registry rebuilt from empty would mint fresh ULIDs for all of
them, and a ULID is the `entity_id` every published dataset joins on, so every
consumer's join would silently re-point. It is the pipeline's only master
state, which is why the #434 backup exists and why its restore checks the
registry's row counts.

**Orgs register nightly too** (`registrar.load_org_keys`): singleton clusters
over every staged committee id (`stg_wsl_committees` ∪ `stg_wsl_meetings`) plus
`STRUCTURAL_ORGS` and `PROVISIONAL_COMMITTEES` (#722). **Roles too** (`registrar.load_role_keys`, #655): one per
slot any span names, rebuilt from staging the way `registry-coverage` rebuilds
it, so a new member's only seat registers in the member's run. **Legislation
versions too** (`registrar.load_bill_version_keys`, #28 D5): one `bill_version` per
staged `(biennium, bill_id)`, keyed `usa_wa_legislature:<biennium>:<bill_id>`, so a version
first seen tonight publishes tonight (`registry-coverage` gates `unregistered_bill_versions`).
It runs between
the nightly's two builds (#661, `selectors.yml`), so the conformed tier joins a
registry that already holds that night's first-seen identities.

**Persons: every WSL sponsor, not only the matched ones (#403).** `proposed_links`
holds only matched pairs, so a legislator no rule pairs — an appointee with no
PDC winner row, a member newer than the roster PDF — never reached the
registrar (111 of 640 sponsors on 2026-09-22, registered only by the seed), and
the next one would fail `registry-coverage` (`unregistered_spans`).
`registrar.load_sponsor_keys` adds a singleton
`(key, key)` pair per staged `usa_wa_legislature:<member_id>`; union-find folds
a paired sponsor into its component, so matched clusters are unchanged. Only a
numeric id mints alone — the registry has no delete — and any other (blank,
NULL) degrades the job, named in `malformed_sponsor_ids`. **WSL keys only**
(decided 2026-09-23): a roster key (`usa_wa_legislature_roster:<fold>:<year>`)
is built by us from a name, so a parser or fold change would mint a published
duplicate — it stays pair-only, and drift surfaces as an unregistered span in
`registry-coverage`, for adjudication: `move` onto the existing person, or
`register` a genuinely new one (#514). A PDC id is a crosswalk key on a WSL person, never a standalone
one. Like a new seat or committee, a new legislator publishes the night they
first stage (#661); `registry-coverage` re-reads the registry after the
registrar, so only a gap it left open trips it.

```bash
# Nightly: cluster proposed_links and apply the decision table (dry-run first)
uv run python -m usa_wa_pipeline.registrar --db data/pipeline.duckdb [--dry-run]
# Human corrections (merge/move/register), each with a mandatory recorded note
uv run python -m usa_wa_pipeline.adjudicate merge --kind person --loser <ULID> --survivor <ULID> --note "…"
# A new roster-only person (the registrar never mints a roster key); prints the ULID
uv run python -m usa_wa_pipeline.adjudicate register --kind person --key <reported key> --note "…"
# A WRONG merge is corrected by unmerge (a reverse merge is refused — it would
# cycle the tombstones and drop both entities from conformed). Two steps, in
# THIS order (`move` refuses a tombstoned destination, so the revive comes
# first). Unmerge reports `keys_moved_away` in its counters — the keys still
# bound elsewhere; move each back onto the revived entity, or it stays keyless
# (absent from conformed, and registry_coverage alarms nightly once a span needs it):
uv run python -m usa_wa_pipeline.adjudicate unmerge --kind person --entity <revived-ULID> --note "…"
uv run python -m usa_wa_pipeline.adjudicate move --kind person --key <each reported key> --to <revived-ULID> --note "…"
```

Matching models (`models/matching/`): `match_pdc_wsl` (SQL — same seat + seating
biennium + surname token-containment; PDC renders names in both orders) and
`match_roster_wsl` (Python — MUST use the adapter's `identity_fold`, the same
fold the seeded roster keys carry; join = biennium + chamber + district +
fold-equal names) union into `proposed_links`, the registrar's only source of
pairs — persons also take a singleton per staged WSL sponsor (§ above, #403).
Corrections are always adjudications — a matching-rule change can propose the
world and move nothing (sticky registry). Splink's fuzzy tail is deferred: the
seeded registry carries every historical link, so exact rules only need the
forward flow; verified live 2026-09-03 — 813 proposals → 0 mints, 0 conflicts,
505 crosswalk-key appends.

## Publication (#311)

The publication contract — the versioned dataset tree, the catalog and its
heartbeat, per-dataset schema versions, tiers, the CSV dialect:
[`PIPELINE-PUBLICATION.md`](PIPELINE-PUBLICATION.md).

## Assignment gates (#359, #360, #363)

Historical seat occupancy over conformed `assignments`, and the duration check
beside it.

### Seat occupancy is gated (#359, #501)

`dbt/tests/assignments_seat_occupancy.sql` asserts that no seat holds more
principals than `role_periods` allows, in two tiers on the boundary intervals
(#501 D7). The **certain** tier errors unless `dbt/seeds/accepted_seat_overlaps.csv`
names the pair; `assignments_seat_occupancy_may` lists every outer-bound pair for
the power-map cross-check and is informational in `build_warnings`;
`assignments_seat_occupancy_stale` warns by name on a listed pair no longer
certain. `assignments_seat_kinds_covered.sql` fails if a `seat:*` role carries a
`span_kind` the gate does not cover — an allow-list narrows silently. The
predicate, the tiers, capacity and the counterpart clipping that drains the gate:
[`PIPELINE-CONFORMED-OCCUPANCY.md`](PIPELINE-CONFORMED-OCCUPANCY.md#seat-occupancy-and-clipping-359-360-501).

### A tenure has duration (#363)

`dbt/tests/assignments_span_duration.sql` asserts `valid_to is null or valid_to >
valid_from`. A plain `error`, no baseline — the corpus is clean on this, so a
threshold would only be somewhere for a regression to hide.

It exists because the occupancy gate above cannot see a single span. That gate
needs **two distinct holders** overlapping on one seat; `assignments_key` tests
span identity, which one degenerate span passes cleanly. So a tenure collapsed to
a point was invisible to the whole conformed tier — and one was: Derek Stanford's
LD-1 Senate seat, closed by a person-scoped `departed` at the instant a `seated`
opened it, taking 18 months of a sitting senator's service out of the published
record. The overlay now refuses to let a departure end a tenure that began at the
same instant (a chamber move is not an exit), and this gate is the independent
check that would have caught it without anyone triaging #360.

Short is not empty. Washington seats military substitutes for days at a time — Jon
Wyss held LD-6 for two days in 2005 while Brad Benson was on military leave — so
the gate asserts duration, never a minimum (#362).

### Ported from the canonical tier (#412)

The checks the retired Postgres units ran, rebuilt on `assignments` (#412 PR B) —
and lineage INV1 on `organizations` ⋈ `roles` ⋈ `assignments` (#428), INV2 on
`organizations` ⋈ `org_lineage` (#447). Each was 0 on the production build (PR B's
2026-09-27, INV1's 2026-09-28, INV2's 2026-10-04 once derived); each file's header
carries its reasoning.

| Test | Replaces | Severity |
|---|---|---|
| `assignments_chamber_excess` | `succession-invariants` chamber count, high side | error: more than 49 / 98 open is a ghost-open predecessor |
| `assignments_chamber_vacancy` | the same count, low side | **warn**: a vacancy is a real state (a death, the 2027-01-11 term flip), and an `error` would stop publishing until the seat filled. The rollover window is accepted (#452, RUNBOOK-ROLLOVER) |
| `assignments_one_seat_per_member` | `succession-invariants` member duplicates | error, over **all history** and **across chambers** (the #145 mover), not only the open cohort of one chamber |
| `assignments_start_in_key_biennium` | `succession-invariants` #272 misdating | error |
| `assignments_odd_year_winners_seated` | `house-corroboration`, `senate-corroboration` | error, over **every archived odd year**, probed at December 31 of the election year |
| `not_null` on `stg_roster_members.order` | `parity_spans`' `malformed_roster_rows` | error |
| `organizations_inactive_have_no_live_members` | `committee-lineage-invariants` INV1 (#428) | error, over **every org type**, not only committees |
| `organizations_succeeded_are_inactive` | `committee-lineage-invariants` INV2 (#447) | error, over **every org type** — the unit read canonical `committee` rows, blind to Joint/Other links |

The chamber gate is split in two because dbt thresholds count result rows and
cannot tell an excess from a vacancy in one test. Its literals are pinned to
`usa_wa_common.seats.SENATE_SEATS` / `HOUSE_SEATS`. Corroboration joins
`seat_winners`, an internal model of each seat a ballot decided, keyed by the
`role_key` assignments carry, so no SQL re-parses a race label. Not ported: the
units' surname-`mismatched` report, which was never gated, and the Senate unit's
SOS citation writer (#412 Q3: published citations exclude SOS by design).
INV1 rides on `organizations.active` (#428, `organizations` 1.1.0): a committee
is active when the current biennium's roster wire attests it, a Joint/Other body
when it met this biennium, a structural org by its declared `STRUCTURAL_ORGS`
flag, a provisional committee (#722) never. `active` and the open spans both read `spans.current_biennium()`, so the
term flip (2027-01-11, #598) retires the old committees and closes their spans in the
same build. INV2 (a succeeded or merged predecessor is inactive; `split_from`
exempt) is **derived** since #447: `org_lineage` publishes the attested links from
`registry.committee_succession_events`, and `organizations` reads them, so Civic
Health 35341 — expired January 2026, met in 2025-26 — publishes inactive instead of
waiting for the rollover. The dbt test guards the hand-off between the two models.
`org_lineage`'s own gates (resolvable ends, edge key, distinct ends, time-ordered
cycles): [`PIPELINE-CONFORMED-ENTITIES.md`](PIPELINE-CONFORMED-ENTITIES.md).

The three `unregistered_*` counters are **not** dbt tests, and must not become
them: an error there aborts the night before publish, where a registrar refusal
is counted, never fatal, and the hermetic build has no registry. They live in a
post-registrar probe:

```bash
# Write-free: the registry binds every person, org and role the build derives
uv run python -m usa_wa_pipeline.registry_coverage --db data/pipeline.duckdb
```

It rebuilds both span families from the built duckdb's staging tables and the
operator events, joins them against the registry as the registrar left it, and
exits 1 on any `unregistered_*`, or 4 when the build holds no sponsors, roster or
ballot rows. It runs first in the nightly's probe loop, beside `parity_citations`.

## TDD for dbt models

Red → Green → Refactor applies; what changes is where each color lives:

- **A model's contract is its schema entry.** Before writing `stg_x.sql`, write the
  `schema.yml` block declaring its columns and data tests (`not_null`, `unique`,
  `accepted_values`, relationship tests). A declared model with no SQL fails `dbt
  build` — that is the red. The SQL that satisfies the tests is the green.
- **Behavior beyond column shape** (a survivorship rule, a dedup, a windowing edge)
  gets a dbt **data test** (`tests/*.sql` — a query that must return zero rows) or a
  seed-driven unit test: check in a minimal input seed + the expected output as a
  seed, and a test selecting the symmetric difference. Write it failing first.
- **dbt Python models** (the span engine, #309) keep their logic in importable,
  pytest-covered functions (`clearinghouse_domain_legislative` stays the home of the
  pure span code); the dbt model is a thin adapter over them. pytest owns the logic's
  red/green; dbt data tests own the wiring's.
- **A Python model's column types are declared, never inferred (#361).** Its row
  builder's module carries a `*_SCHEMA` — ordered column → duckdb type, with
  `*_COLUMNS = list(*_SCHEMA)` — and the model returns
  `frames.typed_relation(session, rows, SCHEMA)`, not a bare `pd.DataFrame`. duckdb
  reads an `object` column with no values as `INTEGER`, so a bare frame types every
  column of an empty model (the whole hermetic build, and any empty source in
  production) and any all-NULL column wrong — and a dbt test that is correct against
  real types then fails to bind. `test_model_schemas` checks every Python model
  against its schema in the hermetic build, and fails when a model is not listed.
  A data test therefore never needs a `cast` just to bind there.
- **Never weaken a test to go green.** Same rule as everywhere in this repo; a data
  test that fails on real source data is a finding about the source — record it
  (coverage claim, exclusion with a comment, or an upstream issue), don't delete it.

pytest still owns everything Python: `packages/usa-wa-pipeline/tests/` drives dbt
in-process (`dbtRunner`) and proves the harness end-to-end, including that a violated
data test fails the build.
