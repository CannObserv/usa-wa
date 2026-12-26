# Modules — Layer 4 deployment

`packages/usa-wa-api/` (the FastAPI deployment) and the repo-root directories.
The Layer-1/2 primitives it builds on are in
[MODULES-FRAMEWORK.md](MODULES-FRAMEWORK.md).

**Layer 4 has one package.** It had two until usa-wa#314 retired the Power Map
sync stack — `usa-wa-sync-powermap` (the sidecar daemon, its entity descriptors
and eleven one-shot producer CLIs), the portable engine it bound
(`clearinghouse-sync-powermap`) and the generated client under it
(`powermap-client`). PM now pulls the published datasets nightly instead of
being pushed to, so the whole producer path — outbox, descriptors, reconcilers,
the LWW no-op gate — went with it, along with `MODULES-SYNC-ENGINE.md`,
`MODULES-SYNC-PRODUCERS.md`, `COMMANDS-SYNC.md` and `LWW-NOOP-GATE.md`. Read the
replatform decision in
[docs/specs/2026-09-02-dataset-publication-replatform-design.md](specs/2026-09-02-dataset-publication-replatform-design.md)
and the publication contract in [PIPELINE-PUBLICATION.md](PIPELINE-PUBLICATION.md).

```
  usa-wa-api/                         — Layer 4: WA deployment (FastAPI: published datasets + read-only REST)
    src/usa_wa_api/api/               — the HTTP surface
      main.py         — App factory, lifespan, router registration · the `/health` liveness and `/ready` readiness probes: `/ready` maps every failed `SELECT 1` to 503, never 500 (#433), and answers within `READY_TIMEOUT_S` by running the check in a task it abandons past the bound (#442) — `AsyncSession` closes in a shielded task, so a timeout inside the check cannot bound a wedged connection
      deps.py         — FastAPI dependencies (DB session). The `X-Operator-Token` gate retired at #313 with the one route it guarded
      datasets.py     — **the published-dataset surface (#311)**: `GET /datasets/{path}` serves the publisher's output tree (`catalog.json`, `<name>/<version>/data.csv|datapackage.json`, or one `data-<value>.csv` per partition, #28) off `USA_WA_DATASETS_ROOT`, resolved per request and traversal-guarded — an unpublished box is a 404, not an error · `GET /health/datasets` is the pipeline's ops probe
      serving.py      — `GET /health/serving` (#313): did THIS deployment load what the pipeline published? The sibling probe to `/health/datasets`, and a version comparison rather than a row count, since an unchanged count is the normal case for this corpus. Not to be confused with the `serving/` package below
    src/usa_wa_api/api/v1/            — **read-only product surface (#184)**: 13 GET routes
      schemas.py      — the published models; `ULIDStr` rejects the UUID-hex form PM 404s on
      pagination.py   — keyset `Page[T]`, max 200, no total count
      ops.py          — #178 ledger, #180 sources + coverage, and provenance (off the `serving` schema's published citations since #313) — the consumer those tables shipped without; an empty answer is a 200, since it *is* the finding
      products.py     — persons/orgs/roles/assignments off the `serving` schema since #313 — assignments being the span route, ONTOLOGY.md § 2, addressed by their 4-part span key rather than a ULID
                        Contracts + inventory: **[API.md](API.md)**, pinned live by `tests/test_v1_contract.py`
    src/usa_wa_api/serving/           — the #313 serving tier. A SIBLING of `api/`, not a child
      schema.py       — the disposable `serving` projection, its own MetaData so alembic never owns it; `include_name` (#573) keeps env.py from reflecting it
      load.py         — catalog-driven loader — digest + row-count + header + contract verified before a single write, one transaction, replacement not merge. Reads every resource of a version (#28: `stg_raw_fetches` is one file per fetch month), each against its own digest; partitions must agree on the schema
    src/usa_wa_api/backup/            — **the #434 nightly backup and its restore**. Runbook: [RECOVERY.md](RECOVERY.md); the restore: [RECOVERY-RESTORE.md](RECOVERY-RESTORE.md)
      gcs.py          — the bucket half both share: create-only `create_object` (412 = `unchanged` only on a matching sha256), the listing preflight, the misplaced-key refusal
      dump.py         — `pg_dump -Fc` as the peer-auth backup role; verified by `pg_restore --list` (registry tables present) and a `--data-only` read-through that counts each table's `COPY` rows
      raw_mirror.py   — the raw store's objects + manifests mirrored under `raw/`, from one manifests-first `scan` (a run landing mid-scan never ships its manifest ahead of its objects); hashed before upload (a corrupted object is never shipped); a file outside the layout fails the run rather than going unshipped unnoticed; `fetch_mirror` brings it back and rebuilds `latest.json`. `Layout` (`RAW`, `TEXT`) is what lets `scan` and `fetch_mirror` serve the text store too
      text_upload.py  — the text store's part (#748): uncompressed, run by run (objects, then the manifest), within a time budget; a damaged file is refused and holds back only itself; writes the receipt (`clearinghouse_core.receipt`) from the bucket's listing before the first upload and after every run
      dataset_mirror.py — the published datasets' part (#670), up and back: one Archive object per distinct file plus each version's manifest, oldest version first, time-boxed; a version is confirmed only when Google's MD5 of every object matches the file here, and the receipt is written from the bucket's listing, before the uploads and after them; `fetch_version` and `list_versions` are the read-back
      run.py          — the nightly job (`usa-wa-backup.service`): preflight, then the four parts independently, the text store and the published datasets last and time-boxed; any failing exits 1; then the check-in, on every path out but a dry run
      checkin.py      — the dead-man check-in to co-status (#455): `ok` with the summary, `alert` with the error; key from the unit's `checkin-key` credential, never the environment; never raises, never changes the exit; logs the 202's `dispatches` ids (`null` when its body does not say) and the `attempt` that landed (#458)
      restore.py      — by hand, as root: list / fetch + prove / load into an empty database, then check the schema version, registry counts and the ULIDs of the crosswalks published at or before the dump (a crashed publish passed over); `--raw-into`, `--text-into`; `--dataset`, `--list-datasets` (#670)
    tests/            — API tests; conftest adds the AsyncClient over the root db_session
alembic/              — single alembic root; env.py imports clearinghouse_core.models.Base, skips `serving` via `include_name`
conftest.py           — DB-free test base: prod-DSN guard (CR #191), `db` auto-marker (#185); registers the three plugins below
conftest_db.py        — the `db` tier's fixtures (test_engine/db_session); fails lazily
conftest_coverage.py  — the second coverage profile: the #198 unit-tier floor and the #216 integration exemption, both applied here rather than by a flag
conftest_network.py   — the default-tier network guard (#684): wraps `getaddrinfo`, refuses + records every outside lookup, fails the test at teardown; `integration` exempt; `-p no:conftest_network` for a re-record
docs/specs/           — Architecture specs (source of truth for design decisions)
docs/plans/           — Per-phase implementation plans
docs/research/        — Discovery outputs (Archiver/Watcher contracts, multi-state IA delta)
docs/                 — Reference docs (COMMANDS, SKILLS)
deploy/               — Systemd unit + deployment config. Service table: [DEPLOYMENT.md](DEPLOYMENT.md)
scripts/              — the ten operational shell entrypoints (migrate, dbt-gate, pipeline-nightly, notify-failure, verify-units, assert-main-checkout, assert-venv-integrity, pre-ship, audit-lock, rollover-rehearsal), `ci_service.sh` (CI only: starts `test`'s Postgres, from a second registry when the first refuses, #788 — a copy of the vendored `init-project-fastapi` asset, never edited here; [CI.md](CI.md)), `context_manifest_drift.py` behind the session hook, `notify_summary.py` (the failure email's triage summary, #656 — stdlib-only, run by notify-failure), `rehearsal_roster.py` (the #135 rehearsal's synthesized partial roster — writes only beside a `.rehearsal` marker), and `scripts/tests/` — the repo-level guards that pin these docs, the systemd units and the workspace registries. CLIs by name: [COMMANDS.md](COMMANDS.md)
.github/              — three GitHub Actions workflows: `ci.yml` and `audit.yml`, the clean-runner gate ([CI.md](CI.md)), and `context-cadence.yml`, the weekly context cadence. All three also run on a schedule, off this VM: § Scheduled work outside systemd, below. Also `dependabot.yml`, the weekly `uv.lock` and Actions-pin PRs (#499, #593): [DEPLOYMENT-HOST.md](DEPLOYMENT-HOST.md) § Dependency updates
.claude/              — Claude Code settings, hooks and the skill symlinks
.skills/              — the skill knobs (context budgets, the ship gate's path list and advice, the `patching-hosts` host knob) and `doctor.sh`
skills/               — skills discovered by agentskills.io, symlinks into the vendor trees
skills-vendor/        — the skill submodules themselves
```

The three `.skills`/`skills` trees and `.claude/` are described in
[SKILLS.md](SKILLS.md) — the symlink layout, the refresh procedure and what each
knob does.

The repo-root half of this tree and the `src/usa_wa_api/` half are both pinned
by `scripts/tests/test_docs_module_tree_drift.py` (#373). Five checks, all
against `git ls-files`: every tracked root directory is an entry, every
subpackage is placed by its full path (`src/usa_wa_api/serving/`, not a bare
`serving/`), every module in the package root or a subpackage is an entry,
every root-level `conftest*.py` is an entry, and this file carries **exactly
one** fenced block — a second would leave the guard unable to tell which one it
should be pinning. An entry is the first token on its line, so the separator
after it is free-form.

The prose beside each entry is not pinned — only the inventory. Before #373 the
tree drew `serving/` as a child of `api/`, omitted `datasets.py`, `serving.py`,
`cli/`, `conftest_coverage.py` and six of the ten root directories, and nothing
reported it.

## Scheduled work outside systemd (#221)

Three GitHub Actions workflows run on a schedule, not on this VM, and so appear in
neither table of [DEPLOYMENT.md](DEPLOYMENT.md). `ci.yml` (daily) and `audit.yml`
(Mondays) are [CI.md](CI.md)'s. The third is `.github/workflows/context-cadence.yml`,
on `11 18 * * 3` (Wed 18:11 UTC). It measures the agent-context surface —
`AGENTS.md` against its 6,000-token budget, plus the doc tree and cross-reference
seams — and appends **one** `baseline:scheduled` row to
`.skills/context-metrics.jsonl`, refreshing `.skills/context-token-ratio` and
`.skills/context-token-counts` in the same commit. It does not curate; curation
needs judgement and stays agent-triggered, prompted by what the rows show.
Installed and verified by the `curating-context` skill's `install-cadence.sh` —
re-run that rather than hand-editing the workflow.

Two consequences:

- **Its row reaches `main` by pull request.** The job reads the committed
  `.skills/merge_mode` (`pr`, #593) and, as `github-actions[bot]`, pushes its row
  to `context/weekly-measurement` and opens or updates one standing PR. It needs
  the repo's *Allow GitHub Actions to create and approve pull requests* (on since
  2026-11-28).
  To test it, dispatch *Run workflow* on `main`: *Re-run* replays the old run's
  commit and render, which pushed straight to `main` on address-validator#426.
- **Red means the mechanism broke, never that the surface grew.** Budget and seam
  drift are reported as `::warning::` and never fail the job. A failing run means
  the measurement did not happen — most likely the `ANTHROPIC_API_KEY` org secret
  stopped resolving, which the workflow preflights first precisely because the
  alternative failure is silence.

`.gitattributes` carries `.skills/context-metrics.jsonl merge=union` for this
job: the ledger is append-only, so a scheduled append racing a human commit lands
on the same last line and cannot auto-merge. The two calibration files carry
`merge=ours` and `merge=context-counts` (#593's re-render), whose drivers are per
clone: `install-cadence.sh --check` prints the two `git config` lines to run in
the main checkout.
