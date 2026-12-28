# CI: the clean-runner gate (#726)

Two workflows check every PR and every push to `main` on a GitHub-hosted runner.
They are a gate, never a deploy: the VM deploys only by `git pull --ff-only`
([`DEPLOYMENT.md` § Landing a change](DEPLOYMENT.md#landing-a-change-593)), and
no workflow touches the host. Neither uses a secret.

The port follows CannObserv/address-validator#470 and power-map's `gate.yml`:
pre-commit's own definition runs in CI, never a copied list of jobs, so a PR
that skipped the hook (Dependabot, `--no-verify`) meets the same checks.

## What runs where

| Check | Where | When | What |
|---|---|---|---|
| `gate` (`ci.yml`) | runner | PR and push to `main`, dispatch, daily 09:37 UTC | `pre-commit run --all-files`: every hook in `.pre-commit-config.yaml` |
| `test` (`ci.yml`) | runner | same | Postgres 16, migration replay + `alembic check`, then `uv run pytest -rs`: the default tier and the 96% coverage floor |
| `audit` (`audit.yml`) | runner | PR and push to `main`, dispatch, Mondays 14:23 UTC | `scripts/audit-lock.sh`: `uv.lock` against OSV, **report-only** (an annotation and the job summary, never red) |
| `scripts/pre-ship.sh` | VM | every ship | the full suite, `--no-cov`, plus the lock audit |
| `uv run pytest -m integration` | VM only | by hand | the 13 integration tests: prod state, the registry, the published tree, `data/pipeline.duckdb` |

`gate` and `test` are required checks on ruleset `28297175` (owner, 2026-12-14).
`audit` never is.

## The runner, set up as the host

- **`ubuntu-24.04`**, the host's release, never `ubuntu-latest`. Its PostgreSQL 16
  client matches the server for the backup tests' real `pg_dump`.
- **uv 0.13.5**, the host's: it writes `uv.lock` (revision 5). `UV_LOCKED: "1"`
  makes `uv sync` fail on a stale lock. The hooks' own `uv run --frozen` ignores
  the variable, with a warning, so the sync step is where the lock is checked.
  `test_uv_is_the_hosts` compares the pin to the uv on the machine running it. So
  after a host uv upgrade (`exeuntu update`), the suite is red on the VM until
  `version:` moves in both `ci.yml` and `audit.yml`. Move them in their own PR.
- **`submodules: recursive`**: `hook-registration` and the suite read
  `skills-vendor/`. A shallow checkout is enough: no test reads history.
- **Action pins** are `<sha> # vX.Y.Z` (`scripts/tests/test_dependabot.py`), and
  Dependabot's weekly `github-actions` PR moves them.
- **`systemd-verify-units`** runs `systemd-analyze verify` over `deploy/` as the
  VM runs it, and a missing `Exec` program fails it. So `gate` first symlinks
  `/home/exedev/usa-wa` to the workspace and `/usr/local/bin/uv` to the runner's
  uv. A missing `User=` or `EnvironmentFile=` does not fail `verify`.
- **Postgres** 16, the host's major, is started by a step in `test` that runs
  `scripts/ci_service.sh`, never by `services:` (#788). `services:` takes one image,
  so its registry refusing the pull fails the job before any step, and the commit
  has no verdict. The script tries `mirror.gcr.io`, then ECR Public, and waits until
  the server is healthy. It never tries Docker Hub, which rate-limits shared runners
  (CannObserv/processor#43) and whose auth outages fail every pull (skills#793).
  - A registry it got past is a warning on the run's page. If both refuse, re-run
    the failed job: it gets another runner.
  - When a later step fails, or the job times out or is cancelled, the job's last step
    prints the server's log (#801). `log_lock_waits` is on, so a session that waited over
    1 s for a lock is in it, with the process holding the lock.
  - The script is a copy of the vendored `init-project-fastapi` asset. Never edit it:
    raise a change on gregoryfoster/skills. When the vendored one is newer, the guard
    warns with the `cp` that updates it.
- **The test role.** As on the host, `usa_wa_test` is owned by `usa_wa_test_owner`,
  which is neither superuser nor createdb. `alembic upgrade head` then `alembic
  check` run as that role. The suite builds its schema with `create_all`, so this
  step is the only replay of the migration chain from empty.
- **No network at test time:** the #684 guard holds. The runner fetches only the
  actions, the submodules, uv packages, pre-commit's ruff hook and the Postgres
  image.

## What only the VM runs

A green `test` does not cover the following.

- **The integration tier**: `addopts` deselects it.
- **The host-coupled tests**: 8 skips on a runner, measured on #726's PR run
  (`49383650271`: 98.19% coverage against the host's 98.18%). Its `-rs` summary
  names each one:
  - `scripts/tests/test_socraticode_config.py` (4): the host-local settings
    channels (`~/.claude`, VS Code's machine settings, `.claude/settings.local.json`
    in the primary checkout and in the tree);
  - `scripts/tests/test_canonical_disk_gc.py` (2) and
    `scripts/tests/test_patching_hosts_knob.py` (1): the canonical disk GC isn't
    installed;
  - `scripts/tests/test_assert_venv_integrity.py::test_the_production_venv_is_intact`:
    there's no production checkout.

  The `/etc/...` and `/home/exedev/...` paths in the other unit and backup tests
  are literals checked against `deploy/` and `scripts/`. They run on the runner,
  as a user other than the host's uid 1000: that is how the runner caught a test
  that held only for exedev (#726).
- **The installed units and the live database.** CI verifies the files under
  `deploy/` only, never what `systemctl` has loaded.

## Running it by hand

`GH_TOKEN` (repo `.env`) has had Actions read/write since 2026-11-28.

```bash
gh workflow run ci.yml --ref main          # a run on main's tip
gh run list --workflow ci.yml --limit 5    # its id
gh run watch <id> --exit-status
gh run view <id> --log-failed              # a red job's tail
```

A failed scheduled run notifies the user who last changed the workflow's
`schedule:`.

## Merging on green

`.skills/pr_merge` = `on-green` (gregoryfoster/skills#760, owner 2026-12-14).

- A `pr`-mode ship merges once every check on its pushed head is green, and the
  post-merge pass pulls the merge into the primary checkout in the same
  invocation.
- With no check on the head it refuses: `pr-merge.sh` exits 3.
- It needs the vendored `pr-merge.sh`, which arrives with the skills refresh
  that carries skills#760 (#721).

## Guards

- `scripts/tests/test_gate_workflow.py` checks `ci.yml`:
  - the job set;
  - that the gate is pre-commit and nothing else, with no `SKIP`, and each local
    hook's tool provisioned;
  - the layout step, derived from the units' `Exec` lines;
  - `UV_LOCKED`, and the host's uv;
  - the runner image, permissions, triggers and concurrency;
  - the `test` tier, and a DSN the conftest accepts;
  - no `services:`, and no image from Docker Hub, `ci_service.sh`'s own registries
    included (#744);
  - Postgres's log printed whenever the job did not pass, a timeout included, with lock waits
    in it (#801);
  - `scripts/ci_service.sh` unedited (a lagging copy only warns).
- `scripts/tests/test_audit_lock.py` checks `audit.yml` and the script's Actions
  branch.
- `scripts/tests/test_pr_merge_knob.py` checks the knob.
