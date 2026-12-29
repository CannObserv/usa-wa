# The publication contract

What `usa-wa` publishes and what each field promises: the versioned dataset
tree, the catalog and its heartbeat, per-dataset schema versions, the tiers, and
the CSV dialect. Written for a subscriber as much as for this repo — power-map
builds against it. Pipeline layout, commands and the models upstream of
publication: [`PIPELINE.md`](PIPELINE.md).

## Publication (#311)

`python -m usa_wa_pipeline.publish` materializes each dataset in
`publish.PUBLISHED_DATASETS` (deliberate config — publishing is a decision;
lineage comes from the dbt manifest) as an
immutable `USA_WA_DATASETS_ROOT/<name>/<version>/data.csv + datapackage.json` (one
`data-<value>.csv` per partition instead, for a partitioned dataset: § Partitioned datasets)
and flips `catalog.json` last (tmp+rename both — a crash leaves unlisted
orphans, never a listed partial). Skip-if-unchanged: no version churn on a
quiet day. Producer-side gates: a missing table, a row count below the dataset's
committed floor (`min_rows`), or a row shrink beyond `--max-shrink` (default 10%)
against the max of its last 7 versions refuses the whole run with nothing minted —
retraction=absence means a degraded build must never ship as mass retraction (#472:
the window sees a slow nightly decay, the floors a drift slower than the window).
`--max-shrink 1.0` accepts a verified contraction for one run and later runs measure
from it; a floor moves only by a commit.
The API serves the tree at `/datasets/*` with `/health/datasets` as the
publication probe. The nightly systemd chain (`scripts/pipeline-nightly.sh`,
`usa-wa-pipeline.timer`, daily 08:00 UTC) runs harvests → `text_receipt` (#748) → `dbt build --selector
registrar_inputs` → `build_warnings` → registrar → `dbt build --selector conformed` →
`build_warnings` → publish → serving load → `coverage_seed` → `datasets_size` (#670, § Retention) → probes
(`registry_coverage`, `parity_citations`, `multi_person_folds` #548, then `chamber_move_departures` #518); any counted failure exits 1 so `OnFailure=` emails
the operator, with each failed stage's summary line restated last (#331). A failed build
aborts: the first before the registrar, the conformed one before publish (#661). `build_warnings`
(#412 PR E) fails the run on any dbt `warn`, which `dbt build` alone exits 0 on, except one
named in `ACCEPTED_WARNINGS` for the rollover window (#452) or in `INFORMATIONAL_NODES` — the
occupancy may tier, a listing that is never empty (#501), counted and never failing;
`coverage_seed` reconciles each adapter's declared coverage claims into `/sources` (#180).
`USA_WA_JOB_LEDGER=0` outside a rehearsal is counted too: it blinds `/health/jobs` (#135).
`PIPELINE_NIGHTLY_REHEARSAL` runs the same chain against scratch roots with the registrar,
serving load and coverage seed skipped — the rollover rehearsal ([RUNBOOK-ROLLOVER.md](RUNBOOK-ROLLOVER.md)).

Three tiers, each answering a different question about who may depend on it.
`tier` is per-dataset in the catalog and `/health/datasets` returns it, so the
tier is published rather than inferred:

| Tier | Datasets | Contract |
|---|---|---|
| `staging` | `stg_*` | The triage/lineage surface — one row per wire, source coordinates attached |
| `conformed` | `persons`, `organizations`, `roles`, `assignments`, `role_periods`, `org_lineage`, the crosswalks, the legislation datasets (`bills`, `bill_versions`, `bill_sponsorships`, `bill_actions`, `bill_companions`, #28), `amendments` (#719), `committee_meetings`, `committee_meeting_committees`, `committee_meeting_agendas` and `committee_meeting_items` (#67), the RCW and WAC index (`statute_*` and `code_*`: `titles`, `chapters`, `sections`, `publications`, #761), `legislative_document_versions` (#748) | The subscriber contract; schema-stable, semver'd |
| `internal` | `citations` | Published bytes, no stability promise; its columns follow the API, not consumers |

A fourth tier, `cutover`, held one dataset — `pm_anchors`, the PM crosswalk
seed (#312) delivered as a dataset (#354, power-map#495) — and **#314 retired
both**. power-map#525 re-keyed its assignment crosswalk off the Postgres ULIDs
that dataset carried and onto `assignments.span_key`, and reported it needs no
further seed, so the producer stopped asserting the mapping. Delisting is the
whole retraction: `catalog.json` is rebuilt from `PUBLISHED_DATASETS` every
run, so the entry stopped appearing, while the version dirs already minted stay
on disk and keep answering at their URLs. `PUBLISHED_DATASETS` pins the tier
empty (`test_the_cutover_tier_is_empty`), which is also what keeps the column
drop unblocked: the publisher refuses a run whose table is missing, so a
lingering entry would have wedged the nightly publish for every other dataset
the day the `pm_*` columns went.

That removal took the old catalog-wide `SCHEMA_VERSION` to **2.0.0** — and
produced the defect #385 filed. See § Schema versions are per-dataset below.

## Timestamps (#719)

A `TIMESTAMP` column is written `YYYY-MM-DDTHH:MM:SS.ffffffZ` (`publish.CSV_TIMESTAMP_FORMAT`),
UTC by convention, and declared a Frictionless `datetime`: duckdb's `COPY` default
(`2025-04-27 00:00:00`) is neither. A source that serves local time is converted in staging:
WSL's clock is Pacific, so `floor_action_date` midnight Pacific publishes as `07:00Z`/`08:00Z`.
`committee_meetings.starts_at` (#67) is null there instead: a meeting's midnight is a day with
no stated time, and `meeting_date` carries the day. `amendments.floor_action_date` is the first published one;
no earlier dataset carried a `TIMESTAMP`, so no prior bytes moved.
`legislative_document_versions` (#748) carries five: WSL's two list dates are converted the same
way, the other three are UTC as recorded.

## Partitioned datasets (#28 D1b)

A dataset declared with `partition_by` publishes **one resource per value** of that column,
`data-<value>.csv`, instead of one `data.csv`: the five legislation datasets,
`amendments` (#719) and `legislative_document_versions` (#748), one file per biennium
(`bills/<version>/data-2025-26.csv`), and the four committee-meeting datasets (#67), one per
biennium. Each file is a full resource in
`datapackage.json` (name `<dataset>-<value>`, its own `hash`, `bytes`, `rows`, `dialect` and
`schema`), and the catalog entry names `partition_by`. The labels are stable: a biennium's
file keeps its name forever, never "current" or "history".

- **A new version re-writes only what changed.** A file whose bytes match the prior
  version's is hard-linked into the new version directory, so a closed biennium costs a
  nightly mint no disk. Skip-if-unchanged still holds for the dataset as a whole.
- **The dataset's digest** is the sha256 over its resources' `path hash` lines, so a
  partitioned dataset re-mints when any one file changes. An unpartitioned dataset's digest
  is its `data.csv`'s hash, as before.
- **The gates count every file.** The floor and the shrink window sum rows across files.
  A value that vanishes (a biennium's file in the prior version and not in this one) refuses
  the run, as a mass retraction would; `--max-shrink 1.0` lifts it for one run.
- **A value must be filename-safe** (`[A-Za-z0-9][A-Za-z0-9._-]*`), and never null: the
  publisher refuses the run, with nothing minted, rather than name a file it cannot.
- **A month grain** (`partition_grain="month"`, #28 D1, owner 2026-12-17) names each file by
  the `YYYY-MM` its column's ISO-8601 text starts with, and refuses any value that names no
  month. `stg_raw_fetches` (3.0.0) is the one: `data-2026-12.csv`, by each resource's
  newest fetch. That key only moves forward, so a re-fetch moves a row into the current
  month and a closed month nothing touched is hard-linked. A month emptied by re-fetches has
  moved, not vanished: the vanished-partition gate skips a month grain, and the floor and
  shrink gates over the whole dataset hold it. The catalog entry names `partition_grain`,
  and the grain is contract too.
- **The layout is contract.** `partition_by` enters the contract fingerprint, so moving a
  dataset into or out of partitions is a version bump, never a silent re-shape.
- The serving load reads every resource of each of its fixed `SERVED_DATASETS`, each
  against its own digest, row count and header, and refuses partitions that disagree on the
  schema. `stg_raw_fetches` is the one partitioned dataset it serves. `/datasets/*` serves
  every file by path.

## Retention (#396, #670)

**Today nothing prunes.** Every version directory ever minted stays on disk and
keeps answering at `/datasets/<name>/<version>/…`. What follows is the contract the
pruner must honour, as the owner settled it on 2026-12-24
([the design](specs/2026-12-24-dataset-retention-design.md)). It is built after 2027-01-14.

**Old versions move, they are not lost.** The nightly backup copies every version to
`gs://co-gcs-usa-wa-backup/datasets/` the night it appears and writes a receipt of what is proven
there ([RECOVERY.md](RECOVERY.md) § The published datasets). A version may leave the host only if
that receipt names it, and an operator can read any of them back
([RECOVERY-RESTORE.md](RECOVERY-RESTORE.md)).

**Only `latest_version` is promised.** `catalog.json` names one version per
dataset. No `derived_from` edge names a version: lineage is model names, and on
2026-11-30 none of the 272 `datapackage.json` files on the host named a version
other than its own. power-map's puller builds every URL from the catalog's
`latest_version` and prunes its own copies. A version URL held from an earlier
catalog is not part of the contract.

**Why skip-if-unchanged is not enough.** It stops a *quiet* dataset from minting,
but not every dataset is quiet. `stg_raw_fetches` is the ledger of the daily
fetches, so it mints every day by construction (106 versions by 2026-11-30). The
RCW and WAC index is the opposite case, quiet but whole: every row carries its publication's
`currency_date`, so one new publication rewrites the file (`statute_sections`, 15 MB; the WAC
republishes twice a month). The rule is the same for every dataset but the two crosswalks. An exemption by name does not
survive a rename, so a test must tie those two names to the ones the restore reads.

**The rule.** A pruner may remove a version only if it is none of the following:

| Kept | Why: what breaks without it |
|---|---|
| The catalog's `latest_version` | The published contract: `/datasets/*`, the serving load, power-map |
| The newest `SHRINK_WINDOW` (7) versions, **the floor** | The #472 shrink gate reads its baseline from these directories, and pruning below the window silently shortens it. It also covers a subscriber that read the catalog just before a publish flipped it. The floor alone is not exact, though: `_shrink_baseline` replays the override history further back than the window, so **a prune that would change any dataset's baseline is refused** (compute it before and after). In a simulation, keeping only the floor moved the baseline after a `--max-shrink` in about 4% of histories, and loosened it by up to `max_shrink` |
| Of `person_crosswalk` and `org_crosswalk` only: every version that was the latest at any moment within the bucket's `db/` lifecycle (90 days today) | `backup.restore` checks a restored registry against the newest crosswalk version at or before the dump, not the latest. The window follows the lifecycle rule ([RECOVERY.md](RECOVERY.md)), not this number: if that rule changes, this window changes with it. Without it the check silently weakens. No other dataset's old rows are read by any code |

Until 2026-12-24 the rule kept those 90 days of every dataset, and each month's first version as an
archival sample. With every version in the bucket neither is needed here, and that rule would have
freed only about 40 MB of 704 on 2026-12-23.

A dataset that has been delisted (`pm_anchors`, #314; `stg_sos_filings`, #333) is frozen: it mints
nothing, so it never grows, and the pruner leaves its tree alone.

**A pruner is a second writer of this tree (#357).** It writes no bytes, but the
publisher's own decisions read the tree it would change: the shrink history,
skip-if-unchanged against the latest version, and a stray sweep that assumes
"the nightly oneshot is the only publisher". So the pruner lives in `publish.py`
and runs in the publish step after the catalog flip, never as its own unit. It
removes a version by renaming it to `.tmp-*` and then deleting it, so the existing
sweep finishes a crashed prune and no reader ever sees a half-removed version.

**The size is watched** (#670). `usa_wa_pipeline.datasets_size`, after every publish, reports the
tree's real bytes, each hard-linked file once, and fails the night past **2 GiB**. That limit is for
the weeks before the pruner runs; the pruner lowers it.

**What drives the growth.** The tree was 211 MB on 2026-12-03 and 704 MB on 2026-12-23, growing 27
to 56 MB a night. Most of it is `stg_raw_fetches`, which mints every night, then `citations` and
`assignments`. The #394 headroom sensor watches the disk as a whole: it alerts at 85% of `/` used,
about 3.75 G free of 25 G (`alert_at_percent` in `/etc/cannobserv/disk-gc/disk-gc.conf`).
#650's committee officers add ~1.8 M to a night that re-mints them all (assignments +0.55 M,
citations +0.7 M, roles and role_periods +0.1 M, `stg_wsl_committee_officers` 0.4 M). In
session only the staging dataset re-mints nightly, since an open officer span cites its
first sighting and publishes no last one; the conformed ones move when an officer first
appears.
The legislation backfill (#28) adds about 170k raw resources by early January 2027, which
would have grown each daily `stg_raw_fetches` version from 9.5 M (2026-12-17) to about 66 M,
about 2 G a month. The owner's answer (2026-12-17) was one file per fetch month (3.0.0, §
Partitioned datasets): a daily version re-writes the months a re-fetch touched, the current
one always, and hard-links the rest. Through the backfill that is most of the ledger, since
the backfill's own resources land in December and January; after it, a closed month costs
a new version no bytes. The legislation datasets likewise re-mint only the bienniums that
changed.
`legislative_document_versions` (#748) is about 636 B a row (3.2 M for 4,999 rows, 2026-12-23),
so about 120 M for all of history's 190,000 `[estimate]`, held once: a closed biennium hard-links.
It mints on any night that confirmed new text, re-writing the bienniums it touched, at about 6.6 M for
one the size of 2025-26 (10,456 documents). In session that is 2027-28, nearly every night.

## Schema versions are per-dataset (#385)

Each entry in `publish.PUBLISHED_DATASETS` carries its own version history — a
tuple of `ContractRelease(version, columns, note)`. `schema_version` in that
dataset's `datapackage.json` and catalog entry is the latest release's version,
and it moves **only when that dataset's contract moves**.

It used to be one module constant, `SCHEMA_VERSION`, stamped onto whatever
dataset minted next. Carry-forward (an unchanged dataset keeps its prior catalog
entry) plus skip-if-unchanged meant the corpus spanned versions indefinitely —
sixteen datasets across seven values — so a dataset's major encoded *when it last
minted*, not what its shape was. power-map's puller pins a major and refused
`persons` and `person_crosswalk` over #314's 2.0.0 bump, whose whole content was
`pm_anchors` leaving the catalog; neither dataset's shape had moved by a field.
A consumer correctly implementing semver was refusing a dataset over a bump that
asserted nothing about it.

**Who bumps.** Whoever changes the contract, at the moment the drift test goes
red. Never edit a standing release: append a new `ContractRelease` with the next
version and the columns the build now produces. Additive = minor; rename,
removal or a type change = major, per dataset. A type change moves no name, so
the drift test stays green: bump when you edit a `*_SCHEMA` type, or the
publisher's gate below refuses the night's publish (`stg_sos_filings` 2.0.0, #361; delisted in #333).

**Two gates, catching different mistakes.**

| Gate | Where | Catches |
|---|---|---|
| `test_every_declared_contract_matches_the_build` | unit tier, hermetic dbt build | a model's columns moved and its entry did not |
| the publisher's own contract gate | nightly publish, against what was last published | a declaration edited in place, and a contract that moves with no code change at all |

The declaration records column **names and order**, not types. Types are declared
once, on the model: every Python model casts to its `*_SCHEMA` (#361), and
`test_model_schemas` pins the hermetic build to those types — so the hermetic
build's types are the real ones. Before #361 they were not: an empty model's
columns inferred `INTEGER`, and `stg_sos_filings`, empty in production too,
published every field as `integer` until 2.0.0. Names and order were verified
identical between the hermetic and live builds for all sixteen datasets
(2026-09-18). A type change under an unbumped version is caught by the
publish-time gate, which compares the full `contract_hash` — the dataset's name, tier, dialect and
its ordered fields *with* types — against what was last published, both sides
read from a real build. Lineage is deliberately **not** in the fingerprint:
`derived_from` comes from the dbt manifest, so folding it in would churn every
downstream dataset's version when an intermediate model is refactored.
Instead a carried-forward catalog entry gets the current `derived_from` on every
run (#388), so the catalog's copy is current as of `checked_at`, while the copy
in the version dir's datapackage stays as it shipped. After a refactor the two
disagree on purpose: the catalog says what the parents are now, the datapackage
what that version was built from.

The gate is enforced one way — a contract change requires a bump — and not as an
"if and only if". A semantics-only change (a column re-derived, its meaning
shifted, its type unmoved) has no fingerprint to move; demanding the iff would
forbid the honest major. A bump with no shape change is allowed, and re-mints.

**Fields carry their meaning** (#501 D8). A `PublishedDataset` declares a
`FieldDoc` per column: a Frictionless `description`, and for a closed vocabulary
its `constraints.enum`. The description is prose and stays **out** of the
fingerprint, so documenting a dataset moves no hash — but it reaches the wire only
when the dataset next mints, since an unchanged one keeps its version dir. The
enum is contract, and enters the fingerprint **only where declared**: no
undocumented dataset's hash moved, and a later change to a declared enum does
move it. Declared enums: `assignments.start_basis` / `end_basis` /
`membership_type` and `role_periods.max_holders_basis`, each pinned to its Python
constant and its dbt `accepted_values` by `test_published_contracts.py`. An enum
on a standing column (`roles.role_type`) would move a hash no bump accompanies,
which the publisher refuses — so it stays prose there.

**`contract_hash` ships beside `schema_version`** in both the datapackage and
the catalog entry. It answers the question a consumer actually asks — "is this
the shape I validated?" — and unlike a major it cannot lie. The semver stays as
the cheap human-readable gate.

**The transition froze each dataset in place.** Every dataset kept the number it
was already publishing on 2026-09-18 (`persons` 2.0.0, `organizations` 1.0.0,
the six other `stg_*` 1.4.0, and so on), and moves only on its own contract from
there. Resetting to a clean 1.0.0 would have *downgraded* four datasets on the
wire, refusing for the consumer who had just re-pinned to major 2; renumbering
everything up to 2.0.0 would have asserted a major change for twelve datasets
that had none, and re-minted them to say it. The starting values are therefore
arbitrary and harmless: a major is only ever compared within a dataset.
`test_the_transition_froze_each_dataset_at_the_version_it_was_publishing`
records them, because nothing else joins the pre-cutover archive to the numbers
published after it.

**Each published assignment carries its `span_key`** (usa-wa#370,
power-map#490), and that outlives the crosswalk. A published assignment has no
id of its own — #302 gave assignments deterministic structural keys and no
registry — so PM's applier, which measures retraction-as-absence in the
dataset's own key space, had nothing for an assignment anchor to be absent
*from*: the crosswalk's `usa_wa_id` appeared in no published column, and
crosswalk- vs dataset-membership overlapped on **0 of 8,777** assignment rows
(roles coincide at 312/312, which is why roles worked as built and assignments
did not). The column is serialized once by
[`conformed/span_key.py`](../packages/usa-wa-pipeline/src/usa_wa_pipeline/conformed/span_key.py).
It is now the *only* handle PM holds on an assignment row, which is the point:
the crosswalk was the cutover artifact and the key is the thing that replaced
it.

## The catalog's heartbeat (#386)

| Field | Where | Means | No-mint run |
|---|---|---|---|
| `checked_at` | catalog top level | the publisher completed a run | **advances** |
| `stale_after` | catalog top level | the deadline for the next `checked_at` | moves to the next run's |
| `generated_at` | each entry + its `datapackage.json` | that version's mint time | carried forward |
| `derived_from` | each catalog entry | the dataset's direct dbt parents in the latest run's manifest | **refreshed** (#388) |
| `derived_from` | each `datapackage.json` | the parents that version was built from | frozen at mint |

`checked_at` is the producer's liveness signal — a quiet day and a dead pipeline
differ only here. Scope is the **publisher**, not the chain: a contained harvest
failure, an SOS `ACCEPTED_OUTAGES` outage, registrar conflicts and any failure
after publish all leave it **fresh**; a `dbt build` failure, a publish
refusal/crash, or a unit that never runs leave it **stale**. Fresh = "published
over a successful build", not "every source is fresh".

Half a consumer's check: `now > stale_after` = the producer is behind the
clock. Built from ≠ the entry's `latest_version` = the consumer is behind the
producer (power-map#535 — the incident that raised #386, during which the
catalog's run timestamp, then a top-level `generated_at`, was fresh).

`stale_after` = the next scheduled run after `checked_at` (08:00 UTC) +
`publish.PUBLISH_GRACE` (45 min: 5-min jitter + 30-min `TimeoutStartSec=` +
margin). A deadline, not a duration: a 26h `stale_after_seconds` left a single
missed night invisible to power-map's 09:00 pull (24h55m old, then repaired by
the next run before the pull after).
`scripts/tests/test_catalog_staleness_threshold.py` pins schedule and grace to
the unit files.

Per-entry `generated_at` is mint time, not data-change time: a contract-only
re-mint moves it over identical bytes (2026-09-19, #385's `contract_hash`:
sixteen re-mints, `persons` sha256 unchanged). `hash` says whether data changed.
A pre-#386 catalog has a top-level `generated_at` and no deadline;
`/health/datasets` reads it as `checked_at` with `stale: null`.

## The serialisation is part of the contract (#357)

The bytes are the product: a `hash` only means something once what it hashes is
pinned. Every published `data.csv` is written by duckdb `COPY` and obeys one
dialect, now declared in each resource's `dialect` (Frictionless) as well as
here, so a strict parser does not have to sniff and a second producer has
something to conform to:

| Property | Value |
|---|---|
| encoding | UTF-8 |
| delimiter | `,` |
| line terminator | `\n` — **not** CRLF |
| header | present, matching `schema.fields` in order |
| quoting | `"`, doubled to escape (`""`) |
| NULL | bare empty field; an empty *string* is `""`, so the two stay distinct |
| row order | `order by all` — every column, left to right, ascending |

Row order is load-bearing: it is what makes skip-if-unchanged mean "nothing
moved" rather than "duckdb returned rows differently". It was load-bearing a
second way while `pm_anchors` had two writers — row order and line endings
together were why the local artifact and the published one agreed byte for
byte, `csv`'s default excel dialect writing CRLF being one byte per row, 12,462
bytes and a second conflicting digest for identical content (#354). #357 made
one writer per dataset the rule and #314 retired that dataset, so the second
reason is history; the first still holds every night.

`SCHEMA_VERSION` 1.6.0 added `dialect`, and under the old carry-forward rule a
bump reached a dataset only when it next minted — so version dirs published
before 1.6.0 keep the datapackage they shipped with, and this document is the
declaration for them. #385 closed that gap for everything after it: a dataset
now re-mints when its contract changes even if its bytes did not, so a
metadata-only change reaches every dataset on the next run instead of waiting on
unrelated data to move. `test_published_bytes_obey_the_declared_dialect` parses every published CSV back with its own
declared dialect and checks the shape, so the table is enforced rather than
aspirational.

A dev/CI build with NO database must say so: `USA_WA_PIPELINE_HERMETIC=1`
(set by `scripts/dbt-gate.sh` and the dbt tests) is the only thing that lets
the conformed crosswalk models materialize empty — otherwise a missing
`DATABASE_URL` fails the build loudly (#302 CR: empty identity must never
publish with a green build).
