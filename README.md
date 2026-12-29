# usa-wa

Washington State law, regulation, and policy tracking service.

## Setup

```bash
# Install Python dependencies (creates .venv, locks deps in uv.lock)
uv sync

# Install pre-commit hooks (runs ruff on commit)
uv run pre-commit install

# Load environment (production secrets, then dev/agent secrets)
export $(cat /etc/usa-wa/.env .env 2>/dev/null | xargs)
```

## Dev server

Live service runs as systemd on port `8000` — never start uvicorn manually on that port.
Use port `8001` (= API_PORT + 1) for the dev server so the live service stays up:

```bash
uv run uvicorn usa_wa_api.api.main:app --host 0.0.0.0 --port 8001 --reload --log-config packages/usa-wa-api/src/usa_wa_api/log_config.json
```

Reachable at `https://usa-wa.exe.xyz:8001/` via the exe.dev proxy.

## HTTP API

A read-only `/api/v1` over the **published datasets** (#184, flipped to the serving schema at
#313) — persons, organizations, roles, assignments (which *are* the tenure spans), sources,
coverage and provenance chains — plus the unversioned probes (`/health`, `/ready`,
`/health/datasets`, `/health/serving`) and the `/datasets/*` tree itself.

Read-only literally: since #313 the deployment registers no mutating route at all.

```bash
curl -s localhost:8001/api/v1/health/jobs | jq            # last run per job slug (#178)
curl -s localhost:8001/api/v1/sources/usa_wa_sos/coverage | jq       # declared vs verified, gaps too (#180)
curl -s 'localhost:8001/api/v1/assignments?span_kind=chamber-house&as_of=2019-06-01' | jq
curl -s localhost:8001/openapi.json | jq '.paths | keys'
```

Full route inventory, the pagination contract and the identifier form:
[`docs/API.md`](docs/API.md).

## Tests

```bash
# Unit tier (#185) — no database at all; own coverage gate over packages/*/src/**
# (#198), so no flags needed. Add --no-cov for a faster, ungated inner loop
uv run pytest -m 'not db and not integration'

# Full suite (requires TEST_DATABASE_URL) — gated on the whole-tree floor
# (fail_under in pyproject.toml)
uv run pytest

# Single file (--no-cov: neither gate measures a slice)
uv run pytest --no-cov packages/usa-wa-api/tests/test_health.py

# Integration tests only (excluded by default)
uv run pytest -m integration
```

`TEST_DATABASE_URL` must be a dedicated test database, distinct from `DATABASE_URL` — the
test conftest enforces this, and teardown drops each declared schema CASCADE (not
`Base.metadata.drop_all`, which fails on the circular bill ↔ bill_version FKs).

## Database migrations

Migrations need the owner role (DDL). In production, run the oneshot unit
(`alembic upgrade head` + `scripts/grants.sql` under `DATABASE_URL_OWNER`):
`sudo systemctl start usa-wa-migrate`. Ad-hoc `alembic` works when
`DATABASE_URL_OWNER` is set (`alembic/env.py` prefers it over `DATABASE_URL`):

```bash
uv run alembic upgrade head
uv run alembic revision --autogenerate -m "description"
```

## Lint

```bash
uv run ruff check .
uv run ruff format .
```

Full command reference: [`docs/COMMANDS.md`](docs/COMMANDS.md) — it carries the
index of every operational CLI, grouped by the reference that documents each:
[succession](docs/COMMANDS-SUCCESSION.md),
[probes](docs/COMMANDS-BACKFILL.md),
[roster PDF](docs/COMMANDS-ROSTER.md).

Agent-facing docs (architecture, per-package module maps, deployment,
environment) are indexed under **Detail Docs** in [`AGENTS.md`](AGENTS.md).

## Deploy

The systemd units live under [`deploy/`](deploy/) — the live API, a migrate
oneshot, and fifteen timer-driven oneshots. (The PM sync sidecar and its three weekly
committee reconcilers were four more until usa-wa#314 retired the PM sync stack, and
the Postgres canonical tier's refreshes and invariant gates nine more until #412.)

Production secrets live in `/etc/usa-wa/.env` (managed manually on the VM, not in
the repo) — **this file must exist before enabling any unit**, or migrate (owner
DSN) and the services (app DSN) fail to start. The unit's `ExecStartPre` writes
the current git SHA to `/run/usa-wa/build-id` and exposes it as `BUILD_ID`.

To install on a fresh host, copy all units, then enable in this order at
provision time — migrate first, run synchronously by `--now`. Boot ordering is
already enforced by the units (the API declares
`After=usa-wa-migrate.service`, and migrate declares the reciprocal `Before=`;
the timer-driven oneshots below carry the same `After=`), so a reboot can't serve
against a not-yet-migrated schema. The `--now` here is for provision-time
synchrony: it runs migrate to completion before you enable the services in the
same session.

```bash
# Copy all units into systemd's path
sudo cp deploy/usa-wa*.{service,timer} /etc/systemd/system/
sudo systemctl daemon-reload

# 1. Migrate to head (owner role; RemainAfterExit oneshot — runs once now)
sudo systemctl enable --now usa-wa-migrate

# 2. Long-running service (app role)
sudo systemctl enable --now usa-wa

# Tail logs
sudo journalctl -u usa-wa -f
```

### Scheduled units

The deploy also ships timer-driven oneshots; a fresh host must `enable` their
**timers** explicitly — they are not pulled in by `usa-wa.service`. (The units
above already landed in `/etc/systemd/system/` via the `usa-wa*` copy.)

Enable **every** timer the block enables. The nightly pipeline is the one that
matters most: its dbt tests and probes are the invariant gates, and they exit 1 and
email the operator (`OnFailure=`, #49) when the data drifts — skip it and nothing
fails, nothing alerts, and the absence looks identical to "no drift". The disk GC
and headroom sensor are the cohort's canonical ones, not this repo's units: a fresh
host adopts them with the `maintaining-host-disk` skill (#508,
[`docs/DEPLOYMENT-HOST.md`](docs/DEPLOYMENT-HOST.md) § Host maintenance). The monthly roster re-check (#237) is the same bargain for a
document revised about twice a decade: it archives nothing and exits 4 when a new
edition is published — the alert is the only notice that one exists.

```bash
# Committee-meeting agendas (hourly within 12 days of the meeting) — keeps every change; import
# the audit's recordings first (docs/COMMANDS-AGENDAS.md)
sudo systemctl enable --now usa-wa-agenda-capture.timer                     # hourly at :35 UTC (#67)

# WAC and RCW section text (daily) — every section's page as served, then each publication's changes, from lawfilesext
sudo systemctl enable --now usa-wa-section-text.timer                       # daily 02:00 UTC (#762)

# Dataset pipeline (daily) — the #302 publish chain
sudo systemctl enable --now usa-wa-pipeline.timer                           # daily 08:00 UTC (#311)

# Bill and amendment text (daily) — the open biennium's new and changed documents from lawfilesext
sudo systemctl enable --now usa-wa-bill-text.timer                          # daily 08:45 UTC (#748)

# Rollover measurement (daily, through 2027-02-28) — write-free; exit 4 = a WSL 2027-28 roster changed state
sudo systemctl enable --now usa-wa-wsl-availability-probe.timer             # daily 09:20 UTC (#135)

# Caucus proposal capture (daily, through 2027-01-11) — archives each new revision; exit 4 =
# vanished, unreadable, or the cycle closed (then disable it, or roll the cycle)
sudo systemctl enable --now usa-wa-caucus-coc-recheck.timer                 # daily 09:40 UTC (#647)

# Backup (daily) — the database dump, the raw and text stores + the published datasets to GCS, create-only; needs the buckets,
# the key, the role and the receipts group first (docs/RECOVERY.md § Install and first run)
sudo systemctl enable --now usa-wa-backup.timer                             # daily 10:17 UTC (#434)

# Legislation backfill (daily, until a run reports complete=true; then disable it) — 55 min a
# day, newest biennium first, after tonight's legislation harvest
sudo systemctl enable --now usa-wa-legislation-backfill.timer               # daily 11:00 UTC (#28)

# RCW and WAC index backfill (daily, until a run reports both codes complete; then disable it) —
# at most 1,600 lawfilesext requests a run; enable only inside an approved window (#761)
sudo systemctl enable --now usa-wa-ocrfiles-backfill.timer                  # daily 12:15 UTC (#761)

# Committee-meeting agenda backfill (daily, until a run reports complete=true; then disable it) —
# one closed biennium a run, newest first
sudo systemctl enable --now usa-wa-agenda-backfill.timer                    # daily 12:45 UTC (#67)

# Bill and amendment text history (daily, until a run reports complete=true; then disable
# it) — closed bienniums, newest first; quiet by itself 2027-01-11 → 2027-04-25
sudo systemctl enable --now usa-wa-bill-text-history.timer                  # daily 13:30 UTC (#748)

# Sweep (weekly)
sudo systemctl enable --now usa-wa-integrity-sweep.timer                    # weekly Sun 08:00 UTC

# Edition re-check (monthly) — dry-run fetch; exit 4 = new roster edition → operator email
sudo systemctl enable --now usa-wa-roster-pdf-recheck.timer                 # monthly 1st 09:00 UTC (#237)

# Directories + day-one journals (monthly) — archives each new edition or issue; exit 4 =
# a feed unreadable or vanished
sudo systemctl enable --now usa-wa-leg-documents-recheck.timer              # monthly 2nd 09:00 UTC (#648)

# SOS results archive (monthly) — conditional dry run (a quiet month is a 304); exit 4 = the
# workbook changed, moved or was never archived → run the real harvest
sudo systemctl enable --now usa-wa-sos-results-archive-recheck.timer        # monthly 3rd 09:00 UTC (#638)

sudo systemctl list-timers 'usa-wa-*'                                       # verify next-elapse
```

What each one does is in [`docs/DEPLOYMENT.md`](docs/DEPLOYMENT.md) § Services.
This block is pinned against `deploy/*.timer` by
`scripts/tests/test_docs_timer_drift.py` (#167) — a new timer fails the suite
until it is listed here with its own `OnCalendar=` cadence.
