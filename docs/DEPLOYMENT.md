# Deployment

Service topology, failure alerting, DB roles, the systemd lifecycle, and the
environment-variable reference for the single-VM deployment. Operating rules
that apply on nearly every task stay in [`AGENTS.md`](../AGENTS.md); this is the
detail behind them.
The host hazards — the main-only checkout guard (#87), shared-venv
integrity (#279), memory pressure (#389) and the canonical disk GC (#394, #508) — are in
[`DEPLOYMENT-HOST.md`](DEPLOYMENT-HOST.md).
So are the weekly window's two update runs, OS (#497) and dependencies (#499).

## Services

| Service | Framework | Port | Managed by |
|---|---|---|---|
| API (live) | FastAPI | 8000 | `systemctl` (`usa-wa.service`) |
| Dataset pipeline (daily) | oneshot + timer | — | `systemctl` (`usa-wa-pipeline.timer` → `.service`; 08:00 UTC, #311). The #302 nightly chain: three raw harvests, the WSL legislation stage beside the first (#28), the day-one Journals (#695, `--feed journal`), and the RCW and WAC refresh (#761, capped at 600 requests and 12 minutes; the WAC first; only probes while a code's backfill is outstanding; asks for no digest from 2027-01-08 to 01-14; fails while a WAC update is a week overdue, #792) → `text_receipt` (#748: vets the backup's receipt) → dbt build of the registrar's inputs → registrar → conformed dbt build (#661; `build_warnings` after each) → publish → serving load → `coverage_seed` → `datasets_size` (#670) → four probes (`scripts/pipeline-nightly.sh`; listed in [PIPELINE-PUBLICATION.md](PIPELINE-PUBLICATION.md)). Harvest failures contained; a build failure aborts; a dbt warning (#412 PR E; bar a #452 acceptance), a refused text receipt or unreadable text run, registrar conflicts, a publish-gate refusal, a published tree past its size limit or a probe failure exit 1 → operator email, the last good catalog standing. Either exit restates each failed stage's last stdout line last: the email carries only 25 lines (#331). |
| Raw-store integrity sweep (weekly) | oneshot + timer | — | `systemctl` (`usa-wa-integrity-sweep.timer` → `.service`; Sun 08:00 UTC). `python -m clearinghouse_core.raw_integrity` (#304): re-hashes the raw file store's objects against the sha256 they are stored under, a 256 MiB rolling slice per run; exit 1 = a mismatched or missing object → operator email. The unit passes `--expect-objects`, so a missing or empty store exits 4 (a moved store or a renamed `USA_WA_RAW_ROOT`) rather than passing. The text store (`text/`, #748) is swept after it, on its own cursor, 1 GiB (uncompressed) a run, by the same rules: it must exist and hold something. Overlapping the 08:00 harvests is safe: a run manifest lands by tmp+replace, after its objects |
| Roster PDF edition re-check (monthly) | oneshot + timer | — | `systemctl` (`usa-wa-roster-pdf-recheck.timer` → `.service`; 1st 09:00 UTC, #237). The roster raw harvest (#421) run `--dry-run --force`: fetches the *Members of the Legislature* PDF, verifies its `Revision Date` against `DEFAULT_REVISION` in code, and writes nothing. Exit 4 = a new edition, an unlocatable document or an unreadable stamp → operator email, monthly until handled — runbook: [COMMANDS-ROSTER.md](COMMANDS-ROSTER.md) § Roster PDF |
| WSL availability probe (daily, #135) | oneshot + timer | — | `systemctl` (`usa-wa-wsl-availability-probe.timer` → `.service`; 09:20 UTC, #135). `python -m usa_wa_adapter_legislature.probe_availability --biennium 2027-28 --until 2027-02-28`: write-free (no raw store, no database, no ledger row). Appends how much of 2027-28 WSL serves to `data/research/wsl-availability.jsonl`; **exit 4 = a count changed state** (faulting → empty → has rows; growth alone is logged, not mailed) — the morning WSL starts publishing the new biennium, which is when the rollover's nightly warnings can stop. After `--until` it asks nothing and exits 0; disable the timer then. Runbook: [RUNBOOK-ROLLOVER.md](RUNBOOK-ROLLOVER.md) |
| Caucus proposal capture (daily, #647) | oneshot + timer | — | `systemctl` (`usa-wa-caucus-coc-recheck.timer` → `.service`; 09:40 UTC). Exit 4 = an operator condition; disable it after 2027-01-11. Runbook: [COMMANDS-CAUCUS.md](COMMANDS-CAUCUS.md) |
| Directory + journal capture (monthly, #648) | oneshot + timer | — | `systemctl` (`usa-wa-leg-documents-recheck.timer` → `.service`; 2nd 09:00 UTC). Exit 4 = an operator condition. Runbook: [COMMANDS-LEG-DOCUMENTS.md](COMMANDS-LEG-DOCUMENTS.md) |
| SOS results archive re-check (monthly, #638) | oneshot + timer | — | `systemctl` (`usa-wa-sos-results-archive-recheck.timer` → `.service`; 3rd 09:00 UTC). A conditional dry run: a quiet month is a 304. Exit 4 = a change or an unlocatable/unreadable workbook. Runbook: [COMMANDS-SOS-ARCHIVE.md](COMMANDS-SOS-ARCHIVE.md) |
| Nightly backup (daily) | oneshot + timer | — | `systemctl` (`usa-wa-backup.timer` → `.service`; 10:17 UTC, #434). `python -m usa_wa_api.backup.run`: dumps the database (`pg_dump -Fc`, verified, the registry's row counts as metadata) to `gs://co-gcs-usa-wa-backup/db/<host>/<stamp>.dump` and mirrors the raw store's new objects and manifests under `raw/`, create-only; then uploads the text store to `gs://co-gcs-usa-wa-text/text/` in a 30-minute budget and writes its receipt to `/var/lib/usa-wa-receipts/text.json` (#748); then uploads every published dataset version to `gs://co-gcs-usa-wa-backup/datasets/` in a 10-minute budget, with `datasets.json` beside that receipt (#670). Exit 1 = a part did not ship → operator email; exit 2 = no bucket configured or a misplaced key. Every run but a dry one checks in to the co-status dead-man monitor (#455), which alarms when a night's check-in never arrives. Runs sandboxed as its own dynamic user `usa_wa_backup` with no capabilities, no database credential (peer auth to a `pg_read_all_data` role) and the GCS key as a systemd credential — the one unit that loads `/etc/usa-wa/backup.env` and **not** `/etc/usa-wa/.env`. Runbook, restore and provisioning: [RECOVERY.md](RECOVERY.md) |
| Legislation backfill (daily, #28) | oneshot + timer | — | `systemctl` (`usa-wa-legislation-backfill.timer` → `.service`; 11:00 UTC). `python -m usa_wa_adapter_legislature.legislation.raw_backfill --budget-minutes 55`: every closed biennium's WSL legislation into the raw store, newest first (2025-26 → 1991-92), adopting #641's recordings before it asks anything. Resumable: 55 minutes a day until a run reports `complete=true`; then disable the timer. Asks nothing until tonight's legislation harvest has landed; stops 20 minutes before the nightly; shares #649's backfill lock. A pause exits 0; exit 4 = a failed fetch (the next run retries it); exit 1 = the lock was held. Runbook: [COMMANDS-BACKFILL.md](COMMANDS-BACKFILL.md) |
| RCW and WAC index backfill (daily, #761) | oneshot + timer | — | `systemctl` (`usa-wa-ocrfiles-backfill.timer` → `.service`; 12:15 UTC). `python -m usa_wa_adapter_legislature.ocrfiles.raw_harvest --mode backfill --max-requests 1600 --budget-minutes 50`: both codes' publish-info, root and title listings, title digests and chapter digests from `lawfilesext.leg.wa.gov` into the raw store, at most 1,600 requests a run (the approved per-night cap, 2026-12-22), a second apart. Resumable: the store is the plan. This unit and the nightly's refresh stage share one cap of 1,600 requests a UTC day, counted from the manifests, and while this unit has asked anything in the last 10 days (running, or paused for a freeze) the refresh only probes, so the two never add up past it. Disabling the timer hands both codes to the nightly refresh 10 days later (until then nothing sweeps a currency change); a code it then can't take (more than 100 resources never fetched, or no root that reads) is `stranded`, and the nightly's stage exits 4 until the timer is re-enabled. Enable only inside an approved window; disable once a run reports both codes `complete`. Shares one lock with the nightly's refresh stage. A pause exits 0; exit 4 = a probe, listing or fetch failed (the next run asks it again); exit 1 = the lock was held. Commands: [COMMANDS.md](COMMANDS.md) |
| Bill and amendment text (daily, #748) | oneshot + timer | — | `systemctl` (`usa-wa-bill-text.timer` → `.service`; 08:45 UTC). `python -m usa_wa_adapter_legislature.bill_text.harvest --mode nightly`: the open biennium's new and changed documents from `lawfilesext.leg.wa.gov` into the text store (`text/`, `USA_WA_TEXT_ROOT`), at most 1,000 requests a run, a second apart, by date. Waits up to 35 minutes for a running pipeline to fetch the two document lists it reads. A pause exits 0; exit 4 = a failed fetch, a first 404, a stale or missing list, or the file server's lock held for 10 minutes. Runbook: [COMMANDS.md](COMMANDS.md) |
| Bill and amendment text history (daily, #748) | oneshot + timer | — | `systemctl` (`usa-wa-bill-text-history.timer` → `.service`; 13:30 UTC). The same harvest, `--mode history`: closed bienniums, newest first (2025-26 → 1991-92), resumable. It and the unit above share one cap of 5,000 requests a UTC day (approved 2026-12-22), counted from the manifests; this one leaves the nightly what it still needs. Guarded in code: quiet 2027-01-11 → 2027-04-25 (exits 0, asks nothing), and never beside the pipeline or the nightly. Exit 4 = as above, or refused because one of them was running or due. Leave the timer enabled through the session; disable it once a run reports `complete=true` |
| Agenda capture (hourly, #67) | oneshot + timer | — | `systemctl` (`usa-wa-agenda-capture.timer` → `.service`; hourly at :35 UTC). Every upcoming committee meeting's agenda, hourly within 12 days of it and every 8 hours beyond, each change kept in the raw store. Exit 4 = no answer for three hours, then once a day. Runbook: [COMMANDS-AGENDAS.md](COMMANDS-AGENDAS.md) |
| Agenda backfill (daily, #67) | oneshot + timer | — | `systemctl` (`usa-wa-agenda-backfill.timer` → `.service`; 12:45 UTC). One closed biennium's agendas a run, 2025-26 → 1999-00; disable at `complete=true`. Runbook: [COMMANDS-AGENDAS.md](COMMANDS-AGENDAS.md) |
| WAC and RCW section text (daily, #762) | oneshot + timer | — | `systemctl` (`usa-wa-section-text.timer` → `.service`; 02:00 UTC). `python -m usa_wa_adapter_legislature.section_text.harvest`: every WAC and RCW section's page from `lawfilesext.leg.wa.gov` into the text store, as served; the chapter listings that lead to them into the raw store. At most 8,000 requests a UTC day, a second apart. Each code's first full copy takes about a week, the WAC's first; then each publication's changes, and nothing on most nights. Not `Persistent=`: a missed run waits for the next night. Guarded in code: never beside the pipeline or the nightly bill text. A pause exits 0; exit 4 = a page or listing failed or was gone, a file name didn't read, a code's index isn't held, or the run could not start. Leave the timer enabled. Runbook: [COMMANDS.md](COMMANDS.md) |
| Failure alerts | templated oneshot | — | `OnFailure=` → `usa-wa-notify-failure@.service` |
| API (dev) | FastAPI | 8001 | manual uvicorn |

Every timer row above is pinned against the unit's own `OnCalendar=` by
`scripts/tests/test_docs_timer_drift.py` (#167): a shipped `deploy/*.timer` with
no row here — or a row whose cadence has drifted from the unit — fails the suite.
The same guard pins README's fresh-host provisioning block.

## Scheduled work outside systemd (#221)

Three scheduled GitHub Actions jobs run off this VM. The weekly context cadence: what
it does, how its row reaches `main`, what a red run means:
[MODULES-DEPLOYMENT.md](MODULES-DEPLOYMENT.md#scheduled-work-outside-systemd-221).
CI's daily backstop and the weekly lock audit (#726): [CI.md](CI.md).

## Failure alerting (#49)

The unattended oneshots fail silently on a headless box — a `failed` state in the
journal nobody is watching. Each failable oneshot (`usa-wa-migrate`,
`usa-wa-integrity-sweep`, `usa-wa-pipeline` (#311),
`usa-wa-roster-pdf-recheck` (#237 — its exit 4 is the new-edition notice),
`usa-wa-wsl-availability-probe` (#135 — its exit 4 is "a WSL 2027-28 roster changed state"),
`usa-wa-legislation-backfill` (#28 — exit 4 = a failed fetch, retried next run),
`usa-wa-ocrfiles-backfill` (#761 — exit 4 = a probe, listing or fetch failed, asked again next run, or a listed digest answered 404),
`usa-wa-agenda-capture` and `usa-wa-agenda-backfill` (#67 — [COMMANDS-AGENDAS.md](COMMANDS-AGENDAS.md)),
`usa-wa-bill-text` and `usa-wa-bill-text-history` (#748 — exit 4 = a fetch failed or found nothing, a list was stale or missing, or the run could not start; asked again next run),
`usa-wa-section-text` (#762 — exit 4 = a page or a chapter listing failed or was gone, a file name didn't read, or the run could not start; asked again next run),
`usa-wa-backup` (#434 — exit 1 = a part did not ship, exit 2 = no bucket or a misplaced key)) carries
`OnFailure=usa-wa-notify-failure@%n.service`, so systemd starts the templated
handler on a non-zero exit **or** a `TimeoutStartSec=` hang. `%n` (the failing
unit's full name) becomes the handler's instance. The canonical disk GC's
`cannobserv-disk-gc.service` gets the same line as a drop-in (#508).

[`deploy/usa-wa-notify-failure@.service`](../deploy/usa-wa-notify-failure@.service)
runs [`scripts/notify-failure.sh`](../scripts/notify-failure.sh), which emails the
operator via the **exe.dev email gateway** (`POST
http://169.254.169.254/gateway/email/send`, a documented VM feature — no MTA/SMTP
creds needed). The subject names what failed and why; the body leads with a triage
summary (the code's meaning from the unit's `X-ExitMeaning=` keys, each stage's
outcome, last success, next run, `X-Runbook=`) above the journal's tail —
[`scripts/notify_summary.py`](../scripts/notify_summary.py) (#656), stdlib-only so a
broken venv or a down database still gets one; on any error the plain alert goes out. Recipient is `USA_WA_ALERT_EMAIL`
(`/etc/usa-wa/.env`); the script **fails closed** if it's unset — set it before
relying on alerts. The handler has no `OnFailure=` on itself (a failed send must
not recurse); a dropped alert still leaves the failure in the journal. The
serving unit (`usa-wa`) restarts in place via `Restart=` and so does not route
through this one-shot alert. The PM sync sidecar was the second such unit and
closed that gap itself (#85, in-process email on a failure streak); #314 deleted
it, so `Restart=` units are back to being covered by systemd state alone. `uv run` reports a clean stop as exit 143, so `usa-wa` sets `SuccessExitStatus=143` (restarts log `Deactivated successfully`) plus `RestartForceExitStatus=143` (a stray SIGTERM still restarts it) — #505. Oneshots stay failures on any SIGTERM: systemd counts no signal clean for `Type=oneshot`.

## DB role topology (defense-in-depth, issue #22)

DDL and DML rights are split across roles so a misconfigured DSN can't migrate/drop the live DB:

| Role | Rights | Used by |
|---|---|---|
| `usa_wa_owner` | owns all tables/sequences; CREATE/ALTER/DROP | `alembic upgrade head` only — the `usa-wa-migrate.service` oneshot |
| `usa_wa_app` | SELECT/INSERT/UPDATE/DELETE only (no DDL) | live API, the nightly pipeline, on-box CLIs |
| `usa_wa_backup` | `pg_read_all_data`, LOGIN, no password; peer auth only | the nightly backup's `pg_dump` (#434) — created by [`scripts/setup-backup-role.sql`](../scripts/setup-backup-role.sql), once per cluster; [RECOVERY.md](RECOVERY.md) |
| `usa_wa_test_owner` | owns the **separate** `usa_wa_test` database; DDL | `TEST_DATABASE_URL` — the suite owns its own schema lifecycle (`create_all`/drop per session) |

- `DATABASE_URL` (app role) serves; `DATABASE_URL_OWNER` (owner role, migrate host only) migrates. `alembic/env.py` prefers `DATABASE_URL_OWNER` when set, else `DATABASE_URL`.
- **`serving` is the one schema alembic does not own** (#313). It is a disposable projection of
  the published datasets, so `scripts/grants.sql` creates it and grants the app role `CREATE`
  *inside* it; the loader builds its own tables there and replaces every row each run. Drop the
  schema and the next `python -m usa_wa_api.serving.load` rebuilds it from `published/` alone.
  **A serving model that gains a column is a two-step deploy** (#428). Only the loader rebuilds a
  drifted table (#370); the API never does. Restart `usa-wa` onto the new model before the loader
  has run, and every route reading that table 500s on the missing column until the next nightly.
  So after the merge: run the pipeline (`sudo systemctl start usa-wa-pipeline`, or wait for the
  08:00 UTC nightly), which publishes the new field and then loads it; *then* restart `usa-wa`. The
  old API process is safe meanwhile, since it selects its columns by name.
  The app role deliberately cannot `CREATE SCHEMA` — Postgres checks that privilege before
  `IF NOT EXISTS` short-circuits, so the loader never issues one.
- [`scripts/grants.sql`](../scripts/grants.sql) is the version-controlled source of truth for grants — idempotent, re-applied after every migration by [`scripts/migrate.sh`](../scripts/migrate.sh). `ALTER DEFAULT PRIVILEGES` means new tables auto-grant DML to the app role. **Add new schemas to it** when a migration introduces one — and **remove one when a migration drops it**, in the same change. The two directions are not symmetric: a missing schema merely under-grants, while a `GRANT` naming a schema that no longer exists is an **error**, which would wedge `usa-wa-migrate` on the very deploy that dropped it. `sync` left the lists with #314 step C.
- Provision prod once as superuser: `psql -d usa_wa -v reassign_from=usa_wa -f scripts/grants.sql` (then per-role `ALTER ROLE … PASSWORD` out-of-band; passwords are never committed).
- The **test DB** needs only its role + ownership — do **not** run `grants.sql` against it (its schemas don't exist until the suite creates them, so the schema-grant steps would error). Provision with: `psql -c "CREATE ROLE usa_wa_test_owner LOGIN PASSWORD '…'"` then `ALTER DATABASE usa_wa_test OWNER TO usa_wa_test_owner`.
- The API lifespan logs a startup fingerprint (`current_user` + `current_database`) — role/DB confusion shows up in the first `journalctl` line.

## Landing a change (#593)

`.skills/merge_mode` holds `pr`, so every change reaches `main` by pull request,
and a push to `main` is a deploy no one reviewed. Agents push a branch and open a
PR (`shipping-work`'s PR pass), and never push `main`. CI checks every PR head and
every merge on a clean runner ([CI.md](CI.md), #726). `.skills/pr_merge` =
`on-green` (owner, 2026-12-14): a ship merges its PR once every check on the
pushed head is green, then pulls the merge into the prod checkout in the same
invocation. Without the knob, or where the vendored `pr-merge.sh` is absent (until
#721), each merge and each prod `git pull` takes the owner's explicit OK.

- **The ruleset on `main`**, the cohort's (CannObserv/address-validator#426), set
  by the owner (checklist on #593; until then nothing enforces this): target the
  default branch; restrict deletions, block force pushes, require a pull request
  with 0 approvals and the `merge` method alone; **no bypass actors**. Agents' `gh`
  acts as the owner (the `.env` PAT), so an owner bypass would be theirs too.
- **Merge commits, not fast-forwards.** No GitHub merge method keeps a PR's SHAs
  but a merge commit, and a ruleset allowing only `merge` refuses a fast-forward push of a PR's head
  (GH013, measured on address-validator#426). So `main` is not linear: the merge
  commit's second parent is the head `scripts/pre-ship.sh` and CI gated; CI's push
  run on `main` then checks the merge commit itself. Merge pinned to that head:
  `gh pr merge <n> --merge --match-head-commit <sha>`. If `main` moved since the gate, merge `origin/main` into the branch and gate
  again first, so the tree that lands is a tree that was gated.
- **After the merge,** in `/home/exedev/usa-wa`: `git switch main && git pull
  --ff-only`, then [§ Deploy convention](#deploy-convention-units-never-sync-the-venv-issue-30)
  as the change needs. A refused fast-forward means local commits on `main`: stop.
- **Bots propose too.** The skills refresh hook opens one PR from
  `skills/submodule-refresh`, with the repo `.env`'s `GH_TOKEN` (`.skills/doctor.sh`
  warns without one, #576); the cadence job one from `context/weekly-measurement`
  (above); Dependabot a lock PR and an action-pin PR each week ([`DEPLOYMENT-HOST.md` § Dependency
  updates](DEPLOYMENT-HOST.md#dependency-updates-499)). CI checks each; someone
  merges each. The ruleset targets `main` alone, so those branches stay pushable.

## Deploy convention: units never sync the venv (issue #30)

**Deploy convention: units never sync the venv (issue #30).** Every systemd
entrypoint runs `uv run --frozen --no-sync` (`usa-wa.service`,
`usa-wa-integrity-sweep.service`, `usa-wa-roster-pdf-recheck.service`,
`usa-wa-wsl-availability-probe.service`,
`scripts/migrate.sh`, `scripts/pipeline-nightly.sh`). One exception, which
doesn't sync either: `usa-wa-backup.service` (#434), which runs the venv's own
`.venv/bin/python` — its sandbox leaves uv no writable cache, and the venv is checked
by `assert-venv-integrity.sh` like every other unit's ([RECOVERY.md](RECOVERY.md)).
`--no-sync` runs against the installed venv as-is; `--frozen` skips re-locking.
So unit start never mutates the environment — the nightly pipeline timer can't
silently apply a dependency change a `git pull` landed in `uv.lock`. (Note:
`--frozen` *alone* would not prevent this — it still syncs the venv to the lock;
`--no-sync` is the flag that stops it.) **Dependency changes land only via a
deliberate `uv sync --locked` after a pull that touches `uv.lock`:**

```bash
git pull --ff-only
uv sync --locked                       # reconcile venv ⇄ uv.lock deliberately
sudo systemctl restart usa-wa-migrate  # if DB models changed (restart, not start — see note)
sudo systemctl restart usa-wa
```

`uv sync` here uses `--locked` (not `--frozen`): it additionally asserts
`uv.lock` is consistent with `pyproject.toml`, catching a committed lock that
went stale — a deploy-time integrity check worth failing on. Units stay on
`--frozen` so a lock/pyproject drift can't wedge the daily timer.

If the venv is missing a locked dependency, units fail loudly at import — the
intended signal to run `uv sync`. **First provision (or after a venv wipe)
requires a plain `uv sync`** — `--no-sync` units can't start against an absent
`.venv`.

**Where `uv.lock` changes come from, and landing the week's Dependabot PR (#499):**
[`DEPLOYMENT-HOST.md` § Dependency updates](DEPLOYMENT-HOST.md#dependency-updates-499).

**Units are installed as copies, not symlinks.** Every `/etc/systemd/system/usa-wa*`
unit is a root-owned copy of its `deploy/` counterpart, so after editing a unit file
run `sudo cp deploy/<unit> /etc/systemd/system/` **before** the `daemon-reload` the
rows below prescribe — `daemon-reload` alone re-reads the stale installed copy and
silently deploys nothing. Pinned by `scripts/tests/test_docs_unit_copy_drift.py` (#509).

## Lifecycle reference

| Situation | Action |
|---|---|
| Code committed to main | `sudo systemctl restart usa-wa` (run `uv sync --locked` first if `uv.lock` changed — units are `--no-sync`; see convention above) |
| Testing a worktree/branch | `uv run uvicorn ... --port 8001 --reload` |
| Debugging the live service | `sudo journalctl -u usa-wa -f` |
| After editing `deploy/usa-wa.service` | `sudo cp deploy/usa-wa.service /etc/systemd/system/ && sudo systemctl daemon-reload && sudo systemctl restart usa-wa` |
| After editing `deploy/usa-wa-pipeline.{service,timer}` | `sudo cp deploy/usa-wa-pipeline.{service,timer} /etc/systemd/system/ && sudo systemctl daemon-reload && sudo systemctl restart usa-wa-pipeline.timer` |
| After editing `deploy/usa-wa-integrity-sweep.{service,timer}` | `sudo cp deploy/usa-wa-integrity-sweep.{service,timer} /etc/systemd/system/ && sudo systemctl daemon-reload && sudo systemctl restart usa-wa-integrity-sweep.timer` |
| After editing `deploy/usa-wa-roster-pdf-recheck.{service,timer}` | `sudo cp deploy/usa-wa-roster-pdf-recheck.{service,timer} /etc/systemd/system/ && sudo systemctl daemon-reload && sudo systemctl restart usa-wa-roster-pdf-recheck.timer` |
| After editing `deploy/usa-wa-caucus-coc-recheck.{service,timer}` | `sudo cp deploy/usa-wa-caucus-coc-recheck.{service,timer} /etc/systemd/system/ && sudo systemctl daemon-reload && sudo systemctl restart usa-wa-caucus-coc-recheck.timer` |
| After editing `deploy/usa-wa-leg-documents-recheck.{service,timer}` | `sudo cp deploy/usa-wa-leg-documents-recheck.{service,timer} /etc/systemd/system/ && sudo systemctl daemon-reload && sudo systemctl restart usa-wa-leg-documents-recheck.timer` |
| After editing `deploy/usa-wa-sos-results-archive-recheck.{service,timer}` | `sudo cp deploy/usa-wa-sos-results-archive-recheck.{service,timer} /etc/systemd/system/ && sudo systemctl daemon-reload && sudo systemctl restart usa-wa-sos-results-archive-recheck.timer` |
| After editing `deploy/usa-wa-wsl-availability-probe.{service,timer}` | `sudo cp deploy/usa-wa-wsl-availability-probe.{service,timer} /etc/systemd/system/ && sudo systemctl daemon-reload && sudo systemctl restart usa-wa-wsl-availability-probe.timer` — the 2029 rollover bumps `--biennium`/`--until` here (#135). Write-free, so a by-hand `systemctl start usa-wa-wsl-availability-probe.service` is safe |
| After editing `deploy/usa-wa-legislation-backfill.{service,timer}` | `sudo cp deploy/usa-wa-legislation-backfill.{service,timer} /etc/systemd/system/ && sudo systemctl daemon-reload && sudo systemctl restart usa-wa-legislation-backfill.timer`. Once a run reports `complete=true`: `sudo systemctl disable --now usa-wa-legislation-backfill.timer` |
| After editing `deploy/usa-wa-ocrfiles-backfill.{service,timer}` | `sudo cp deploy/usa-wa-ocrfiles-backfill.{service,timer} /etc/systemd/system/ && sudo systemctl daemon-reload && sudo systemctl restart usa-wa-ocrfiles-backfill.timer`. Once a run reports both codes `complete`: `sudo systemctl disable --now usa-wa-ocrfiles-backfill.timer` |
| After editing `deploy/usa-wa-bill-text.{service,timer}` | `sudo cp deploy/usa-wa-bill-text.{service,timer} /etc/systemd/system/ && sudo systemctl daemon-reload && sudo systemctl restart usa-wa-bill-text.timer` |
| After editing `deploy/usa-wa-bill-text-history.{service,timer}` | `sudo cp deploy/usa-wa-bill-text-history.{service,timer} /etc/systemd/system/ && sudo systemctl daemon-reload && sudo systemctl restart usa-wa-bill-text-history.timer`. Once a run reports `complete=true`: `sudo systemctl disable --now usa-wa-bill-text-history.timer` |
| After editing `deploy/usa-wa-agenda-capture.{service,timer}` | `sudo cp deploy/usa-wa-agenda-capture.{service,timer} /etc/systemd/system/ && sudo systemctl daemon-reload && sudo systemctl restart usa-wa-agenda-capture.timer` |
| After editing `deploy/usa-wa-agenda-backfill.{service,timer}` | `sudo cp deploy/usa-wa-agenda-backfill.{service,timer} /etc/systemd/system/ && sudo systemctl daemon-reload && sudo systemctl restart usa-wa-agenda-backfill.timer`. Once a run reports `complete=true`: `sudo systemctl disable --now usa-wa-agenda-backfill.timer` |
| After editing `deploy/usa-wa-section-text.{service,timer}` | `sudo cp deploy/usa-wa-section-text.{service,timer} /etc/systemd/system/ && sudo systemctl daemon-reload && sudo systemctl restart usa-wa-section-text.timer` |
| After editing `deploy/usa-wa-backup.{service,timer}` | `sudo cp deploy/usa-wa-backup.{service,timer} /etc/systemd/system/ && sudo systemctl daemon-reload && sudo systemctl restart usa-wa-backup.timer`. A sandbox line changed? Prove it with one by-hand run before the next 10:17 ([RECOVERY.md](RECOVERY.md) § The sandbox). A new `LoadCredential=` source must exist first, or the run fails `243/CREDENTIALS` — `/etc/usa-wa/backup-checkin.key` since #455, empty until its monitor exists. So must the `usa-wa-receipts` group (#748), or it fails `216/GROUP` ([RECOVERY.md](RECOVERY.md) § The text store) |
| After editing `deploy/usa-wa-notify-failure@.service` | `sudo cp deploy/usa-wa-notify-failure@.service /etc/systemd/system/ && sudo systemctl daemon-reload` (templated `OnFailure=` handler — nothing to restart; next failure picks it up) |
| After editing `deploy/usa-wa-migrate.service` | `sudo cp deploy/usa-wa-migrate.service /etc/systemd/system/ && sudo systemctl daemon-reload` — lands on the next migrate (row below) |
| After DB model changes | `sudo systemctl restart usa-wa-migrate` (runs alembic + grants under the owner role), then restart usa-wa — run `uv sync --locked` first if `uv.lock` changed (`migrate.sh` is `--no-sync`). **`restart`, not `start`** — the unit is a `RemainAfterExit` oneshot, so once it's `active (exited)` from an earlier migrate this boot, `start` is a silent no-op (exits 0, applies nothing). |
| Run the nightly pipeline now (ad-hoc) | `sudo systemctl start usa-wa-pipeline.service` |
| Run the raw-store integrity sweep now (ad-hoc) | `sudo systemctl start usa-wa-integrity-sweep.service` |
| Re-check the roster PDF edition now (ad-hoc) | `sudo systemctl start usa-wa-roster-pdf-recheck.service` (one 5.7MB GET; archives nothing) |
| Run the backup now (ad-hoc) | `sudo systemctl start usa-wa-backup.service`, then `sudo journalctl -u usa-wa-backup.service -n 30`. Safe to repeat: each run is a new dump name, and the stores send only what their buckets lack |
| Reclaim disk / check free space now (ad-hoc) | `sudo systemctl start cannobserv-disk-gc.service` (the canonical GC, #508), or its report-only run — [DEPLOYMENT-HOST.md § Host maintenance](DEPLOYMENT-HOST.md#host-maintenance-394-508) |

## Validating unit edits (#51)

**Validating unit edits (#51).** A path-filtered pre-commit hook
(`systemd-verify-units` → [`scripts/verify-units.sh`](../scripts/verify-units.sh))
runs `systemd-analyze verify` on any changed `deploy/*.{service,timer}`. It
fails on a non-zero exit **and** on stderr warning markers (`Unknown key name`,
`Unknown section`, `ignoring`, …), because `systemd-analyze` exits 0 on
unknown/misspelled directives — a plain `$?` gate would pass them. Catches:
directive/section typos, malformed syntax, nonexistent `ExecStart=` binaries.
Does **not** catch misspelled `After=`/`Before=` ordering deps (systemd treats
ordering against absent units as legitimate) — that gap is closed instead by
[`scripts/tests/test_unit_ordering.py`](../scripts/tests/test_unit_ordering.py)
(#52), which asserts the intended `After=`/`Before=` graph as data and
cross-checks the on-disk unit set so a new unit forces an explicit ordering
decision. Neither notices a unit the **docs** never mention: that third gap is
[`scripts/tests/test_docs_timer_drift.py`](../scripts/tests/test_docs_timer_drift.py)
(#167), which pins the § Services cadences above and README's fresh-host enable
block against each timer's own `OnCalendar=`. Both tests read units through the
shared [`scripts/tests/systemd_units.py`](../scripts/tests/systemd_units.py)
parser, so they cannot disagree about what a unit says. No-ops where
`systemd-analyze` is absent. Because `verify` resolves absolute `ExecStart=` paths
(`/usr/local/bin/uv`) and `User=exedev` against the *local* box, off-VM it can
false-**fail** even with `systemd-analyze` present — a failure off-VM means "run
it on the VM," not "your unit is broken." Run ad-hoc:
`./scripts/verify-units.sh deploy/*.service deploy/*.timer`.
