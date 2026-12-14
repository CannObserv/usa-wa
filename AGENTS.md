# usa-wa — Agent Guidelines

Be terse. Prefer fragments over full sentences. Skip filler and preamble. Sacrifice grammar for density. Lead with the answer or action.

## Project Overview

Washington State law, regulation, and policy tracking service.

## Development Methodology

TDD required. Red → Green → Refactor. No production code without a failing test first.

## Environment & Tooling

Python ≥3.12, uv, pytest, ruff; dbt-duckdb for the #302 pipeline — commands + model TDD policy: [`docs/PIPELINE.md`](docs/PIPELINE.md); the registry-joined conformed tier (spans, roles, citations): [`docs/PIPELINE-CONFORMED.md`](docs/PIPELINE-CONFORMED.md); the publication contract (catalog, heartbeat, schema versions): [`docs/PIPELINE-PUBLICATION.md`](docs/PIPELINE-PUBLICATION.md).

<!-- BEGIN socraticode-policy -->
## Code Exploration Policy

SocratiCode is the preferred semantic-search tool here once indexed (shared
`co-index` store + on-disk graph; manifest `.socraticodecontextartifacts.json`).
Its MCP tools are **deferred** — schemas load only after the `ToolSearch`
prefetch that `.claude/hooks/socraticode-reminder.sh` prints each session.

**Negative rule.** Use SocratiCode MCP tools first for semantic questions
("where is X", "how does Y work", "what depends on Z"). Reach for `grep`/`rg`
only on exact strings (error messages, log lines, known symbols). Reserve the
Explore subagent for path-pattern walks (`*.py` under
`packages/usa-wa-api/src/usa_wa_api/api/`), not semantic search.

| Goal | Tool |
|------|------|
| Where is X defined / how does Y work / what touches Z | `codebase_search` |
| Exact string or regex (errors, log lines, known symbols) | `grep` / `rg` |
| Imports/dependents of a file · blast radius of a change | `codebase_graph_query` / `codebase_impact` |

Full tool table, prefetch query, per-tool guidance: [`docs/SOCRATICODE.md`](docs/SOCRATICODE.md).
<!-- END socraticode-policy -->

## Code Exploration Notes (repo-specific)

**Adding a doc? Declare it.** Every tracked `*.md` at the repo root or under `docs/` goes in `.socraticodecontextartifacts.json`, or in `.skills/context-artifacts-exempt`; the suite fails on drift (#300).

## Project Layout

`uv` workspace: framework + domain shared across deployments; adapters + API per jurisdiction. Four-layer MVP design: [`docs/specs/2026-05-25-usa-wa-mvp-design.md`](docs/specs/2026-05-25-usa-wa-mvp-design.md).

**Read [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) before adding an adapter, a data source, or a span/seat builder** — the reusable Layer-3 pattern, in full, with the worked example. Two rules bind whatever you are building: audit a source's coverage before building on it, and never key a parser on an exact upstream string. Writing a published dataset's bytes adds two more — one writer per dataset, landed atomically (#357). **Phase A = an adapter's `raw_harvest` into the raw store; Phase B = the pipeline's dbt models over the adapter's pure parsers** — the Postgres canonical tier retired in #412.

**Six layers since #189 (AR-14), enforced by `import-linter`** — `uv run lint-imports`, wired into the pre-commit gate beside ruff, contracts + rationale in the root `pyproject.toml`:

| Layer | Package(s) | Rule |
|---|---|---|
| 1 framework | `clearinghouse-core` | jurisdiction-agnostic primitives |
| 2 domain | `clearinghouse-domain-legislative` | the term calendar, the span engine, the operator overlay and its attestation models |
| 2b vocabulary | `usa-wa-common` | WA facts, source-free — **may not import an adapter** |
| 3 adapters | `usa-wa-adapter-*` | sourcing only, one per jurisdiction+target — **no adapter may import a peer adapter** |
| 3b facts | `usa-wa-facts-*` | pure seat-fact logic the pipeline composes across sources — **never an adapter's `transport`** |
| 3c pipeline | `usa-wa-pipeline` | #302 dbt staging/matching/conformed models + the publisher (four catalog tiers, one of them non-dbt) — above facts (#533), **never a `transport`** |
| 4 deployment | `usa-wa-api` | serve — **never an adapter's `transport`** |

Per-package module reference — what each file is for and why it exists:

- [`docs/MODULES-FRAMEWORK.md`](docs/MODULES-FRAMEWORK.md) — Layers 1–2: the framework + domain primitives
- [`docs/MODULES-COMMON.md`](docs/MODULES-COMMON.md) — Layer 2b `usa-wa-common`: WA vocabulary (calendar, seats, names, parties, ballot, jurisdictions)
- [`docs/MODULES-LEGISLATURE.md`](docs/MODULES-LEGISLATURE.md) — WSL adapter: transport, raw harvest, resource ids, pure parsers, probes
- [`docs/MODULES-LEGISLATURE-ROSTER.md`](docs/MODULES-LEGISLATURE-ROSTER.md) — the roster-PDF source: raw harvest, parser, audit oracle, annotation clauses
- [`docs/MODULES-LEGISLATURE-SPANS.md`](docs/MODULES-LEGISLATURE-SPANS.md) — tenure-span engine, operator succession, roster hygiene
- [`docs/MODULES-PDC.md`](docs/MODULES-PDC.md) — PDC SODA adapter: raw harvest + winner-cohort parser
- [`docs/MODULES-SOS.md`](docs/MODULES-SOS.md) — SOS filings + results sources
- [`docs/MODULES-FACTS-SEATS.md`](docs/MODULES-FACTS-SEATS.md) — Layer 3b `usa-wa-facts-seats`: House Position matching and back-chaining
- [`docs/MODULES-DEPLOYMENT.md`](docs/MODULES-DEPLOYMENT.md) — Layer 4: the API deployment, repo-root directories

## Infrastructure

**Single-VM setup.** Code on `main` is the deployed code, and it lands only by pull request (`.skills/merge_mode` = `pr`, #593): never push `main`. CI (`gate` + `test`, [`docs/CI.md`](docs/CI.md)) checks every PR; merge commits, on green (`.skills/pr_merge` = `on-green`); then the prod checkout runs `git pull --ff-only` — [`docs/DEPLOYMENT.md`](docs/DEPLOYMENT.md#landing-a-change-593).

Dev server: port `8001` (load the env first; § Common Commands), at `https://usa-wa.exe.xyz:8001/` — the exe.dev proxy forwards 3000–9999.

Service table, `OnFailure=` alerting chain (#49), owner/app/test DB role split (#22): [`docs/DEPLOYMENT.md`](docs/DEPLOYMENT.md). Two rules from there that bind on every task: migrations need the **owner** role (`DATABASE_URL_OWNER`) and everything else runs as the app role (`DATABASE_URL`); `USA_WA_ALERT_EMAIL` must be set or alerting fails closed.

## Server Lifecycle

**Port 8000 belongs to systemd.** Never start uvicorn manually on port 8000.

**Prod checkout stays on `main` (issue #87).** Every code-running unit carries `ExecStartPre=…/scripts/assert-main-checkout.sh` and refuses to start off-main, so a feature branch left checked out wedges the timers rather than deploying itself. A second `ExecStartPre=…/scripts/assert-venv-integrity.sh` (#279) likewise refuses a shared `.venv` whose editable installs resolve outside `packages/` — repair: `uv sync --locked`. Do feature work in a git worktree (see the `using-git-worktrees` skill). Recovery and the start-limit reasoning: [`docs/DEPLOYMENT-HOST.md`](docs/DEPLOYMENT-HOST.md).

Bootstrap a new worktree with **both** steps — neither is done for you, and each fails in its own
way: `uv sync --locked` (`.skills/worktree_venv=none` links no venv on purpose —
[`docs/SKILLS.md`](docs/SKILLS.md#worktree-venv-isolation)) and
`git submodule update --init --recursive` (`git worktree add` never populates `skills-vendor/`,
and five tests fail until it does — [`docs/SKILLS.md`](docs/SKILLS.md#worktree-submodule-population)).

**Units never sync the venv (issue #30).** Every entrypoint runs `uv run --frozen --no-sync`, so unit start cannot apply a dependency change a `git pull` landed in `uv.lock`. Dependency changes land only via a deliberate sync:

```bash
git pull --ff-only
uv sync --locked                       # reconcile venv ⇄ uv.lock deliberately
sudo systemctl restart usa-wa-migrate  # if DB models changed (restart, not start — § Common Commands)
sudo systemctl restart usa-wa
```

Unit files are installed as root-owned **copies**, so `sudo cp deploy/<unit> /etc/systemd/system/` before `daemon-reload` — reload alone re-reads the stale copy and deploys nothing. Per-unit restart table, `uv sync --locked` rationale, `verify-units.sh` pre-commit gate (#51): [`docs/DEPLOYMENT.md`](docs/DEPLOYMENT.md).

**After finishing work.** Always restart the systemd service to pick up changes merged to main:
`sudo systemctl restart usa-wa`.

## Environment Variables

Two env files, loaded in order (later values override):

1. **`/etc/usa-wa/.env`** — production secrets (`DATABASE_URL`, etc.). Survives repo resets and worktree switches. Managed manually on the VM.
2. **`.env`** (repo root, git-ignored) — dev/agent secrets (`GH_TOKEN`, `TEST_DATABASE_URL`). Never commit.

Systemd units load only the first (#561). For shell commands:

```bash
export $(cat /etc/usa-wa/.env .env 2>/dev/null | xargs)
```

**In a worktree that line is one file short (#296).** `.env` is git-ignored and `/etc/usa-wa/.env` deliberately carries no `TEST_DATABASE_URL`, so the db tier stays broken. `scripts/pre-ship.sh` falls back to the primary checkout's `.env` itself; for an ad-hoc shell, name it:

```bash
export $(cat /etc/usa-wa/.env /home/exedev/usa-wa/.env 2>/dev/null | xargs)
```

Every variable the deployment reads is documented in [`docs/ENVIRONMENT.md`](docs/ENVIRONMENT.md).

## Common Commands

```bash
# Install dependencies
uv sync

# Load environment (before server, migrations, gh; worktrees: § Environment Variables)
export $(cat /etc/usa-wa/.env .env 2>/dev/null | xargs)

# Run tests
uv run pytest

# Concurrent db-marked runs serialize on an advisory lock, then
# fail loudly (#208) — docs/COMMANDS.md

# Unit tier (#185) — no database; own coverage gate (#198), no flags needed.
# Add --no-cov for a faster, ungated inner loop
uv run pytest -m 'not db and not integration'

# A subset — --no-cov: neither gate measures a slice
uv run pytest --no-cov packages/usa-wa-api/tests/test_health.py

# Run integration tests (PostgreSQL + prod state, read-only; no outside request). Exempt
# from the #684 network guard + coverage floor (#216) — no flags needed
uv run pytest -m integration

# Run linter
uv run ruff check .

# Database migrations (need the owner role — see docs/DEPLOYMENT.md § DB role topology)
# prod: sudo systemctl restart usa-wa-migrate (restart, not start — RemainAfterExit
#       oneshot no-ops on start once already active); ad-hoc alembic needs DATABASE_URL_OWNER
uv run alembic upgrade head
uv run alembic revision --autogenerate -m "description"

# FastAPI dev server
uv run uvicorn usa_wa_api.api.main:app --host 0.0.0.0 --port 8001 --reload --log-config packages/usa-wa-api/src/usa_wa_api/log_config.json
```

Everyday commands only. Every operational CLI is indexed in [`docs/COMMANDS.md`](docs/COMMANDS.md), which links the grouped references. Prod runs the daily/weekly/monthly ones on systemd timers (see § Server Lifecycle); pair a raw harvest with `USA_WA_BIENNIUM` to target a non-current biennium.

## Agent Skills

Skills in `skills/` (agentskills.io) and `.claude/skills/` (Claude Code). Reference: `docs/SKILLS.md`

## Conventions

**Commit Messages:**
```
#<number> [type]: <description>      # with issue
[type]: <description>                # without issue
```
Types: feat, fix, refactor, docs, test, chore

**Logging:**
```python
from clearinghouse_core.logging import get_logger
logger = get_logger(__name__)
```
Entry points only: `configure_logging()` is called once inside the FastAPI `lifespan`. Never in library modules.
**Every uvicorn invocation passes `--log-config packages/usa-wa-api/src/usa_wa_api/log_config.json`** (#155) — `configure_logging()` alone never reaches uvicorn's loggers. Why, and the test that pins it: [`docs/LOGGING.md`](docs/LOGGING.md).
JSON records carry `{timestamp, level, logger, message}` (#133). `level`/`logger`/`timestamp`/`message` are reserved: never pass them in `extra={}`.

**Date & Time:**
- All UTC
- ISO 8601: `YYYY-MM-DDTHH:MM:SS.ffffffZ` (timestamps), `YYYY-MM-DD` (dates)
- One deliberate exception: a log record's `timestamp` uses the `+00:00` offset form, not the `Z` suffix ([`docs/LOGGING.md`](docs/LOGGING.md))

**General:**
- No inline module imports; all at file top
- Docstrings for public modules, classes, functions
- Test structure mirrors source within each package (`packages/<name>/src/<pkg>/foo.py` → `packages/<name>/tests/test_foo.py`)
- Explicit imports only
- Small, focused functions

## Detail Docs

- [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) — the reusable Layer-3 pattern
- [docs/ONTOLOGY.md](docs/ONTOLOGY.md) — the domain model: entities, lifecycle axes, spans-as-assignments, the operator event tables; read before adding a fact
- the `docs/MODULES-*.md` per-package references are listed under § Project Layout above, and `docs/SOCRATICODE.md` under § Code Exploration Policy — not repeated here
- [docs/LOGGING.md](docs/LOGGING.md) — the JSON record shape and why every uvicorn invocation passes `--log-config`
- [docs/API.md](docs/API.md) — the read-only `/api/v1` surface: route inventory, pagination, and the response contracts
- [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md) — systemd units, failure alerting, DB roles, restart/lifecycle table
- [docs/ENVIRONMENT.md](docs/ENVIRONMENT.md) — every environment variable, with defaults
- [docs/COMMANDS.md](docs/COMMANDS.md) — command index plus setup, tests, migrations
- [docs/COMMANDS-SUCCESSION.md](docs/COMMANDS-SUCCESSION.md) — operator succession events and committee lineage links
- [docs/COMMANDS-BACKFILL.md](docs/COMMANDS-BACKFILL.md) — the write-free WSL probes
- [docs/SKILLS.md](docs/SKILLS.md) — vendored agent skills: inventory, symlink layout, refresh procedure
