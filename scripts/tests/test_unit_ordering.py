"""Assert the intended After=/Before=/OnFailure dependency graph across deploy/ units.

This is the guard `systemd-analyze verify` **cannot** provide (issue #52, the
#50-class defect). A misspelled dep — `After=usa-wa-migrat.service` or
`OnFailure=usa-wa-notify-failrue@%n.service` — exits 0 with no warning under
`verify`, because systemd legitimately allows ordering/triggering against
not-yet-installed units. So the `verify` pre-commit gate (scripts/verify-units.sh,
#51) catches directive/section typos and bad ExecStart binaries, but a typo'd
`After=`/`Before=`/`OnFailure=` is a silent no-op it can't see. Here the expected
edges carry the *correct* spelling, so a typo fails on a set mismatch.

`OnFailure=` (issue #49) is the alerting edge: each timer-driven oneshot (and the
migrate oneshot) triggers the `usa-wa-notify-failure@%n.service` handler on a
failed result — emailing the operator via the exe.dev gateway. Asserting it here
keeps the alerting wiring from silently regressing and forces a new failable unit
to make an explicit notify decision.

Pure file parse — no DB, no systemd-analyze; runs everywhere. The unit-file
parser itself lives in ``systemd_units`` (shared with ``test_docs_timer_drift``,
#167 CR); this module owns the intended graph and the assertions over it.

The load-bearing assertion is ``test_every_unit_has_an_expected_entry``: it
cross-checks the on-disk unit set against EXPECTED's keys, so adding a unit
without a dependency decision fails the suite.
"""

from pathlib import Path

import pytest
from systemd_units import (
    DEPLOY,
    parse_bytes,
    parse_exec_start_pre,
    parse_seconds,
    parse_unit_deps,
    unit_value,
    unit_values,
)

# Intended dependency graph, encoded as data. After=/Before=/OnFailure= are
# space-separated, additive across repeated lines, and order-insensitive — so
# compared as sets.
#
# Note the deliberate asymmetry: usa-wa-migrate.service declares Before= only
# the long-running serving unit (usa-wa — the PM sync sidecar was the second
# until #314), while every oneshot/timer-driven unit (e.g. pipeline) asserts
# After=migrate from its own side. Ordering is symmetric in effect (one side suffices), so this
# is correct — captured faithfully rather than normalized.
#
# OnFailure (#49): every oneshot that can fail unattended — migrate plus all the
# timer-driven ones — triggers the templated notify handler with %n (the
# failing unit's full name) as the instance. The serving units restart in place
# (Restart=) and so don't route through the one-shot alert; the timers can't fail
# (they only activate their .service); the handler must not trigger itself.
NOTIFY = {"usa-wa-notify-failure@%n.service"}
EXPECTED: dict[str, dict[str, set[str]]] = {
    "usa-wa-migrate.service": {
        "After": {"network.target", "postgresql.service"},
        "Before": {"usa-wa.service"},
        "OnFailure": NOTIFY,
    },
    "usa-wa.service": {
        "After": {"network.target", "postgresql.service", "usa-wa-migrate.service"},
        "Before": set(),
        "OnFailure": set(),
    },
    # Nightly #302 dataset pipeline (#311): harvests → dbt → registrar → publish → probes.
    # It ordered After the three canonical refreshes while they were its parity oracle;
    # #412 PR E retired the oracle probes and PR F deleted the refreshes.
    "usa-wa-pipeline.service": {
        "After": {"network-online.target", "postgresql.service", "usa-wa-migrate.service"},
        "Before": set(),
        "OnFailure": NOTIFY,
    },
    # Nightly backup to GCS (#434): dumps the database and mirrors the raw store. It
    # reads the database (peer auth, read-only role), hence postgresql + migrate, and
    # ships to GCS, hence network-online. Not ordered after the pipeline unit: the
    # timer's 10:17 slot keeps it clear, and an edge would only delay a backup
    # behind a pipeline run someone started by hand.
    # tailscaled (#455): ordering only, so a boot-time run's co-status check-in does
    # not race MagicDNS; never Wants/Requires — the backup ships off the tailnet too.
    "usa-wa-backup.service": {
        "After": {
            "network-online.target",
            "postgresql.service",
            "usa-wa-migrate.service",
            "tailscaled.service",
        },
        "Before": set(),
        "OnFailure": NOTIFY,
    },
    # Raw-store sweep (#304; the unit's target since #412) — re-hashes file objects vs
    # their names. Postgres holds only its ledger row, hence migrate. No egress, so plain
    # network.target (not network-online). Fails (exit 1) on a mismatch → notify
    # handler, since it IS the at-rest tamper detector.
    "usa-wa-integrity-sweep.service": {
        "After": {"network.target", "postgresql.service", "usa-wa-migrate.service"},
        "Before": set(),
        "OnFailure": NOTIFY,
    },
    # Monthly roster-PDF edition re-check (#237): the roster harvest run `--dry-run --force`,
    # which fetches the document, verifies its stamp and archives nothing. Egress to
    # leg.wa.gov, so network-online; no refresh predecessor — it reads no cohort. Exit 4 on a
    # new edition (or an unlocatable document) → notify handler: the alert is the product.
    # #135: write-free (needs_db=False, no ledger row), so no Postgres/migrate edge — only
    # the egress to wslwebservices.leg.wa.gov.
    "usa-wa-wsl-availability-probe.service": {
        "After": {"network-online.target"},
        "Before": set(),
        "OnFailure": NOTIFY,
    },
    "usa-wa-roster-pdf-recheck.service": {
        "After": {"network-online.target", "postgresql.service", "usa-wa-migrate.service"},
        "Before": set(),
        "OnFailure": NOTIFY,
    },
    # Daily caucus proposal capture until day one (#647): the caucus raw harvest, bare. Egress
    # to two caucus sites and the Internet Archive, so network-online; the job ledger's row,
    # so Postgres + migrate. Exit 4 on vanished/unreadable/cycle-closed → notify handler; a
    # new revision exits 0.
    # Monthly SOS results archive re-check (#638): the archive harvest, --dry-run. Egress to
    # www.sos.wa.gov, so network-online; the job ledger's row, so Postgres + migrate. Exit 4 on
    # a change or an unlocatable/unreadable workbook → notify handler.
    "usa-wa-sos-results-archive-recheck.service": {
        "After": {"network-online.target", "postgresql.service", "usa-wa-migrate.service"},
        "Before": set(),
        "OnFailure": NOTIFY,
    },
    "usa-wa-caucus-coc-recheck.service": {
        "After": {"network-online.target", "postgresql.service", "usa-wa-migrate.service"},
        "Before": set(),
        "OnFailure": NOTIFY,
    },
    # Monthly directories and day-one journals capture (#648): their raw harvest, bare. Egress
    # to leg.wa.gov, so network-online; the job ledger's row, so Postgres + migrate. Exit 4 on
    # unreadable/vanished → notify handler; a new edition or issue exits 0.
    "usa-wa-leg-documents-recheck.service": {
        "After": {"network-online.target", "postgresql.service", "usa-wa-migrate.service"},
        "Before": set(),
        "OnFailure": NOTIFY,
    },
    # The daily legislation backfill (#28, D6): egress to wslwebservices.leg.wa.gov, so
    # network-online; the job ledger's row, so Postgres + migrate. Exit 4 on a failed fetch,
    # exit 1 on a held lock → notify handler; a pause exits 0.
    "usa-wa-legislation-backfill.service": {
        "After": {"network-online.target", "postgresql.service", "usa-wa-migrate.service"},
        "Before": set(),
        "OnFailure": NOTIFY,
    },
    "usa-wa-ocrfiles-backfill.service": {
        "After": {"network-online.target", "postgresql.service", "usa-wa-migrate.service"},
        "Before": set(),
        "OnFailure": NOTIFY,
    },
    # The hourly agenda capture and the nightly agenda backfill (#67): egress to
    # wslwebservices.leg.wa.gov, so network-online; the job ledger's row, so Postgres + migrate.
    # No edge to the pipeline or the backfills: each waits on the shared lock itself.
    "usa-wa-agenda-capture.service": {
        "After": {"network-online.target", "postgresql.service", "usa-wa-migrate.service"},
        "Before": set(),
        "OnFailure": NOTIFY,
    },
    "usa-wa-agenda-backfill.service": {
        "After": {"network-online.target", "postgresql.service", "usa-wa-migrate.service"},
        "Before": set(),
        "OnFailure": NOTIFY,
    },
    # Bill and amendment text (#748): egress to lawfilesext.leg.wa.gov (history: WSL too), so
    # network-online; the job ledger's row, so Postgres + migrate. No edge to the pipeline that
    # fetches the nightly's lists: the harvest waits for them itself. Exit 4 → notify handler.
    "usa-wa-bill-text.service": {
        "After": {"network-online.target", "postgresql.service", "usa-wa-migrate.service"},
        "Before": set(),
        "OnFailure": NOTIFY,
    },
    "usa-wa-bill-text-history.service": {
        "After": {"network-online.target", "postgresql.service", "usa-wa-migrate.service"},
        "Before": set(),
        "OnFailure": NOTIFY,
    },
    # WAC section text (#762): egress to lawfilesext.leg.wa.gov, so network-online; the job
    # ledger's row, so Postgres + migrate. It keeps clear of the pipeline in code.
    "usa-wa-section-text.service": {
        "After": {"network-online.target", "postgresql.service", "usa-wa-migrate.service"},
        "Before": set(),
        "OnFailure": NOTIFY,
    },
    # The notify handler is itself a oneshot; it carries no ordering and must NOT
    # set OnFailure on itself (a failed alert send must not recurse).
    "usa-wa-notify-failure@.service": {"After": set(), "Before": set(), "OnFailure": set()},
    # Timers carry their schedule in [Timer]; no [Unit] ordering by design.
    "usa-wa-pipeline.timer": {"After": set(), "Before": set(), "OnFailure": set()},
    "usa-wa-backup.timer": {"After": set(), "Before": set(), "OnFailure": set()},
    "usa-wa-integrity-sweep.timer": {"After": set(), "Before": set(), "OnFailure": set()},
    "usa-wa-roster-pdf-recheck.timer": {"After": set(), "Before": set(), "OnFailure": set()},
    "usa-wa-caucus-coc-recheck.timer": {"After": set(), "Before": set(), "OnFailure": set()},
    "usa-wa-leg-documents-recheck.timer": {"After": set(), "Before": set(), "OnFailure": set()},
    "usa-wa-wsl-availability-probe.timer": {"After": set(), "Before": set(), "OnFailure": set()},
    "usa-wa-legislation-backfill.timer": {"After": set(), "Before": set(), "OnFailure": set()},
    "usa-wa-ocrfiles-backfill.timer": {"After": set(), "Before": set(), "OnFailure": set()},
    "usa-wa-agenda-capture.timer": {"After": set(), "Before": set(), "OnFailure": set()},
    "usa-wa-agenda-backfill.timer": {"After": set(), "Before": set(), "OnFailure": set()},
    "usa-wa-bill-text.timer": {"After": set(), "Before": set(), "OnFailure": set()},
    "usa-wa-bill-text-history.timer": {"After": set(), "Before": set(), "OnFailure": set()},
    "usa-wa-section-text.timer": {"After": set(), "Before": set(), "OnFailure": set()},
    "usa-wa-sos-results-archive-recheck.timer": {
        "After": set(),
        "Before": set(),
        "OnFailure": set(),
    },
}


# Shared branch guard (issue #87). Every code-running prod .service carries this
# as an ExecStartPre so the unit refuses to start off a non-main checkout — the
# enforcement behind the "main is the deployed code" convention #84 showed is not
# self-enforcing. Only .service units that run repo code are guarded; the notify
# handler (the alerting path, runs notify-failure.sh not app code) is exempt, and
# timers can't carry ExecStartPre (they only activate their guarded .service).
GUARD_EXEC = "/home/exedev/usa-wa/scripts/assert-main-checkout.sh"
#: One exemption: the notify handler must still run when the repo is in the
#: state the guards refuse, because it IS the alerting path (it runs
#: notify-failure.sh, not app code). The disk GC was the second until #508
#: retired it for the canonical GC, whose units run no repo code and ship in
#: the image layer, not in deploy/.
UNGUARDED_SERVICES = {"usa-wa-notify-failure@.service"}

# Shared venv-integrity guard (issue #279). Same exemption set and the same
# reasoning as the branch guard, one layer down: #87 asserts WHICH TREE is checked
# out, this asserts WHICH TREE THE VENV RESOLVES IMPORTS FROM. A worktree that ran
# `uv run` against a linked prod .venv leaves the checkout on main and every
# editable install pointing at .worktrees/<slug>/packages/…, so the #87 guard
# passes and the unit still cannot import clearinghouse_core.
VENV_GUARD_EXEC = "/home/exedev/usa-wa/scripts/assert-venv-integrity.sh"

# Units whose Restart=on-failure engages systemd's start-rate limiter (#87 CR).
# Each must carry a StartLimit window wide enough for the burst to accumulate,
# else the guard's ExecStartPre failure restart-loops unbounded (finding 1) —
# systemd's default 10s window never trips at RestartSec=5.
# One entry since #314 deleted the PM sync sidecar, the other long-running unit.
RESTARTING_SERVICES = {"usa-wa.service"}


def _exec_start_pre_binaries(path: Path) -> list[str]:
    """The executables a unit's ExecStartPre= lines invoke, in file order.

    Systemd's `+`/`!`/`-` prefixes modify privilege and failure handling, not the
    command, so they are stripped before comparing.
    """
    return [value.lstrip("+!-").split()[0] for value in parse_exec_start_pre(path) if value]


def _guard_present(path: Path, guard: str = GUARD_EXEC) -> bool:
    return guard in _exec_start_pre_binaries(path)


def _loop_is_bounded(interval: str, restart_sec: str, burst: str) -> bool:
    """Whether a Restart= unit's start-rate limiter can trip (loop is bounded).

    The burst — `burst` starts spaced ~`restart_sec` apart — must fit inside the
    `interval` window, else the limiter never trips and an ExecStartPre failure
    (e.g. the off-main guard) restart-loops forever. `burst` is a count, not a
    span. Shared by the production assertion and its has-teeth proof so the two
    can't drift.
    """
    # burst=0 and interval=0 are both systemd sentinels that DISABLE the limiter
    # (unbounded); treat either as not-bounded rather than letting burst=0 make
    # the `>=` trivially true.
    if int(burst) < 1 or parse_seconds(interval) < 1:
        return False
    return parse_seconds(interval) >= parse_seconds(restart_sec) * int(burst)


def test_branch_guard_on_every_code_running_service():
    """Every prod .service that runs repo code carries the main-branch guard (#87).

    Cross-checked against the on-disk .service set (minus the exempt notify
    handler), so a newly added service can't silently omit the guard — it either
    carries it or is added to UNGUARDED_SERVICES as an explicit decision.
    """
    on_disk_services = {p.name for p in DEPLOY.glob("*.service")}
    expected_guarded = on_disk_services - UNGUARDED_SERVICES
    actually_guarded = {name for name in on_disk_services if _guard_present(DEPLOY / name)}
    assert actually_guarded == expected_guarded


def test_exempt_services_carry_no_guard():
    """The notify handler must not carry the guard (it's the alerting path)."""
    for name in UNGUARDED_SERVICES:
        assert not _guard_present(DEPLOY / name)


def test_guard_script_exists_and_is_executable():
    script = DEPLOY.parent / "scripts" / "assert-main-checkout.sh"
    assert script.is_file()
    assert script.stat().st_mode & 0o111, "guard script must be executable"


@pytest.mark.parametrize("name", sorted(RESTARTING_SERVICES))
def test_restart_loop_is_bounded(name):
    """A Restart= serving unit's StartLimit window must let the burst accumulate (#87 CR).

    Off-main, the guard fails ExecStartPre on every attempt; without a wide-enough
    window the limiter never trips and the unit restart-loops forever. The
    invariant StartLimitIntervalSec >= RestartSec * StartLimitBurst guarantees the
    burst (N starts ~RestartSec apart) fits inside one window, so the loop is
    provably bounded — while staying generous enough that a transient dependency
    blip still self-heals via Restart=.
    """
    path = DEPLOY / name
    assert unit_value(path, "Service", "Restart") == "on-failure"
    interval = unit_value(path, "Unit", "StartLimitIntervalSec")
    burst = unit_value(path, "Unit", "StartLimitBurst")
    restart_sec = unit_value(path, "Service", "RestartSec")
    assert interval is not None, f"{name} missing StartLimitIntervalSec"
    assert burst is not None, f"{name} missing StartLimitBurst"
    assert restart_sec is not None, f"{name} missing RestartSec"
    assert _loop_is_bounded(interval, restart_sec, burst)


def test_every_restarting_service_is_declared():
    """A new Restart=on-failure serving unit must opt into the bounded-loop assertion."""
    on_disk = {
        p.name
        for p in DEPLOY.glob("*.service")
        if unit_value(p, "Service", "Restart") == "on-failure"
    }
    assert on_disk == RESTARTING_SERVICES


def test_bounded_loop_invariant_would_fail_the_default_window():
    # Proof the shared predicate has teeth: systemd's default (10s / 5) at
    # RestartSec=5 is NOT bounded (10 < 5*5) — exactly the unbounded loop finding
    # 1 fixed. Uses the same _loop_is_bounded as the production assertion, so the
    # proof actually guards it (findings 8): a wrong edit to the predicate fails
    # here too.
    assert not _loop_is_bounded("10", "5", "5")
    # And a widened window (our 5min / 10) is bounded.
    assert _loop_is_bounded("5min", "5", "10")
    # systemd sentinels that disable the limiter (unbounded) are not bounded,
    # even though burst=0 would make the bare `>=` trivially true.
    assert not _loop_is_bounded("300", "5", "0")
    assert not _loop_is_bounded("0", "5", "10")


# The exit status a `uv run`-wrapped unit reports for a clean SIGTERM stop (#505).
# uvicorn shuts down, then re-raises SIGTERM on itself; uv (the MainPID) turns
# "child killed by signal 15" into exit(128 + 15). Unwrapped, systemd would see
# code=killed/TERM and count it clean — wrapped, every restart logged
# "Failed with result 'exit-code'". Measured on a transient unit, 2026-10-16.
UV_SIGTERM_EXIT = "143"


def _exit_statuses(path: Path, key: str) -> set[str]:
    """Every token across a unit's (additive, space-separated) exit-status lists."""
    return {token for value in unit_values(path, "Service", key) for token in value.split()}


@pytest.mark.parametrize("name", sorted(RESTARTING_SERVICES))
def test_a_clean_stop_is_not_a_failure(name):
    """`systemctl stop`/`restart` must log `Deactivated successfully` (#505).

    The token is the number: `SuccessExitStatus=SIGTERM` means *killed by* the
    signal — already clean by default — and does nothing for uv's exit(143).
    """
    assert UV_SIGTERM_EXIT in _exit_statuses(DEPLOY / name, "SuccessExitStatus")


@pytest.mark.parametrize("name", sorted(RESTARTING_SERVICES))
def test_a_stray_sigterm_still_restarts(name):
    """SuccessExitStatus=143 alone turns off the self-heal for a stray SIGTERM (#505).

    A `kill`/`pkill uvicorn` from outside systemd (or earlyoom's first signal)
    exits 143 too; counted a success, `Restart=on-failure` leaves the service
    down. RestartForceExitStatus restores the restart — and an explicit
    `systemctl stop` never restarts, so it costs the clean stop nothing.
    """
    assert UV_SIGTERM_EXIT in _exit_statuses(DEPLOY / name, "RestartForceExitStatus")


def test_oneshots_still_fail_on_sigterm():
    """A SIGTERM to a timer job is a real interruption, and its alert is wanted (#505).

    Every other service is Type=oneshot, and systemd counts no signal as clean
    for a oneshot: a stop mid-run (patch window, reboot chain) fails it however
    it is wrapped — `uv run` as exit 143, a bash script or the venv's python as
    killed by TERM (measured on transient units, 2026-10-16) — and its OnFailure=
    (every one but the notify handler) emails the operator. Exempting 143 here
    would silence only the uv-wrapped ones, so the serving unit stays the one
    exception, by decision.
    """
    others = {p.name for p in DEPLOY.glob("*.service")} - RESTARTING_SERVICES
    not_oneshot = {n for n in others if unit_value(DEPLOY / n, "Service", "Type") != "oneshot"}
    assert not not_oneshot, (
        f"{sorted(not_oneshot)} not Type=oneshot — a signal can be a clean exit "
        "there, so this test's premise needs re-deciding"
    )
    exempted = {
        p.name
        for p in DEPLOY.glob("*.service")
        if UV_SIGTERM_EXIT in _exit_statuses(p, "SuccessExitStatus")
    }
    assert exempted == RESTARTING_SERVICES


def test_parse_seconds_handles_systemd_forms():
    assert parse_seconds("300") == 300  # bare number = seconds
    assert parse_seconds("300s") == 300
    assert parse_seconds("5min") == 300
    assert parse_seconds("1min 30s") == 90
    assert parse_seconds("2h") == 7200
    with pytest.raises(ValueError):
        parse_seconds("5furlongs")  # unrecognized unit fails loudly, not silently


def test_every_unit_has_an_expected_entry():
    """Adding a unit forces an explicit dependency decision here."""
    on_disk = {p.name for p in DEPLOY.glob("*.service")} | {p.name for p in DEPLOY.glob("*.timer")}
    assert on_disk == set(EXPECTED)


@pytest.mark.parametrize("name", EXPECTED)
def test_dependency_edges_match(name):
    after, before, on_failure = parse_unit_deps(DEPLOY / name)
    assert after == EXPECTED[name]["After"]
    assert before == EXPECTED[name]["Before"]
    assert on_failure == EXPECTED[name]["OnFailure"]


def test_parser_folds_line_continuations(tmp_path):
    unit = tmp_path / "wrapped.service"
    unit.write_text(
        "[Unit]\nAfter=a.service \\\n      b.service\nBefore=c.service\n"
        "OnFailure=notify@%n.service\n[Service]\nExecStart=/bin/true\n"
    )
    after, before, on_failure = parse_unit_deps(unit)
    assert after == {"a.service", "b.service"}
    assert before == {"c.service"}
    assert on_failure == {"notify@%n.service"}


def test_parser_tolerates_trailing_backslash_at_eof(tmp_path):
    # Dangling continuation on the final line — the `if pending` branch.
    unit = tmp_path / "dangling.service"
    unit.write_text("[Unit]\nAfter=a.service \\")
    after, before, on_failure = parse_unit_deps(unit)
    assert after == {"a.service"}
    assert before == set()
    assert on_failure == set()


def test_venv_guard_on_every_code_running_service():
    """Every prod .service that runs repo code carries the venv-integrity guard (#279).

    Cross-checked against the on-disk .service set exactly as the branch guard is,
    so a newly added service either carries it or is an explicit entry in
    UNGUARDED_SERVICES.

    The unit start is the right place for this and a pre-commit gate is not: the
    corruption is committed by a *worktree*, whose own venv a gate running there
    would check instead, and it detonates at a start that may be days later. This
    is the moment the damage becomes visible, so it is the moment worth naming it
    — otherwise the operator meets `Unable to configure formatter 'json'`.
    """
    on_disk_services = {p.name for p in DEPLOY.glob("*.service")}
    expected_guarded = on_disk_services - UNGUARDED_SERVICES
    actually_guarded = {
        name for name in on_disk_services if _guard_present(DEPLOY / name, VENV_GUARD_EXEC)
    }
    assert actually_guarded == expected_guarded


def test_exempt_services_carry_no_venv_guard():
    """The notify handler must not carry it either.

    It runs notify-failure.sh, not app code, and it is the unit that reports every
    other unit's failure. A guard that can refuse to start it would suppress the
    alert for the outage it is diagnosing.
    """
    for name in UNGUARDED_SERVICES:
        assert not _guard_present(DEPLOY / name, VENV_GUARD_EXEC)


def test_venv_guard_script_exists_and_is_executable():
    script = DEPLOY.parent / "scripts" / "assert-venv-integrity.sh"
    assert script.is_file()
    assert script.stat().st_mode & 0o111, "guard script must be executable"


@pytest.mark.parametrize(
    "name", sorted({p.name for p in DEPLOY.glob("*.service")} - UNGUARDED_SERVICES)
)
def test_the_branch_guard_runs_before_the_venv_guard(name):
    """Order is diagnosis, not correctness — both are cheap and read-only.

    Off-main, the venv legitimately points at whatever that branch resolves to, so
    a venv finding reported first sends the operator after a symptom. The branch
    guard answers the prior question, so it goes first.
    """
    binaries = _exec_start_pre_binaries(DEPLOY / name)
    # Membership first: `list.index` RAISES on a missing guard, so a removal
    # turned this parametrised test into 13 opaque ValueErrors alongside the one
    # clean failure from the presence tests above — noise over the finding (CR 4).
    for guard in (GUARD_EXEC, VENV_GUARD_EXEC):
        assert guard in binaries, (
            f"{name}: no ExecStartPre runs {guard} — the presence tests above name "
            "the fix; this one only orders guards that are already there"
        )
    assert binaries.index(GUARD_EXEC) < binaries.index(VENV_GUARD_EXEC), (
        f"{name}: the venv guard runs before the branch guard, so an off-main "
        "checkout reports a venv finding — a symptom — before the cause"
    )


# Memory-pressure reservation for the serving unit (issue #389).
#
# The host is 7.7 GiB with NO swap, and an interactive session shares it with
# this service. exe.dev session processes inherit oom_score_adj -1000 from
# exe-init and sshd, so the kernel's OOM killer can never pick the process that
# caused the exhaustion — it takes a unit at adj 0 instead, and on this box the
# serving unit is the one whose death is the outage. Past the ceiling with no
# swap the kernel may not kill anything at all: it fails atomic allocations in
# unrelated processes (the shape of CannObserv/broker's 2026-09-16 incident,
# gregoryfoster/skills#295).
#
# MemoryLow protects the unit's pages from reclaim; measured peak is ~62 MB, so
# 256M is reservation with headroom rather than a limit anywhere near live usage.
# OOMScoreAdjust moves it down the victim list — the oneshot timers are
# retryable and it is not.
MEMORY_RESERVED_SERVICES = {"usa-wa.service"}
MEMORY_LOW_FLOOR_BYTES = 128 * 1024 * 1024


@pytest.mark.parametrize("name", sorted(MEMORY_RESERVED_SERVICES))
def test_serving_unit_reserves_memory(name):
    """The serving unit carries MemoryLow= and a negative OOMScoreAdjust= (#389)."""
    path = DEPLOY / name

    low = unit_value(path, "Service", "MemoryLow")
    assert low is not None, f"{name} missing MemoryLow="
    # Checked before parsing so the percentage form fails with the unit named,
    # rather than erroring out of parse_bytes with only the value (CR 3).
    assert not low.strip().endswith("%"), (
        f"{name}: MemoryLow={low} is host-relative; this guard needs an absolute "
        "quantity so the floor means the same thing on every box"
    )
    assert parse_bytes(low) >= MEMORY_LOW_FLOOR_BYTES, (
        f"{name}: MemoryLow={low} is below the unit's own working set; a "
        "reservation smaller than what it already uses reserves nothing"
    )

    adjust = unit_value(path, "Service", "OOMScoreAdjust")
    assert adjust is not None, f"{name} missing OOMScoreAdjust="
    assert int(adjust) < 0, (
        f"{name}: OOMScoreAdjust={adjust} leaves it at or above the default, so it "
        "stays a first-choice victim while the session that exhausted the host "
        "sits at -1000 and cannot be picked"
    )


def test_the_memory_floor_reads_suffixes_not_digits():
    """`parse_bytes` has teeth: the floor must reject a reservation written bare.

    `MemoryLow=256` is 256 **bytes** to systemd, not 256 MB — a reservation that
    reserves nothing while reading, in a diff, exactly like one that does. A
    comparison performed on the digits alone accepts it.
    """
    assert parse_bytes("256M") == 256 * 1024**2
    assert parse_bytes("256M") == parse_bytes("256MB")  # systemd's B is not SI
    assert parse_bytes("1G") == 1024**3
    assert parse_bytes("256") < MEMORY_LOW_FLOOR_BYTES, "a bare number must fail the floor"
    assert parse_bytes("infinity") == float("inf")

    with pytest.raises(ValueError):
        parse_bytes("256 gigabytes")


def test_the_percentage_form_is_rejected_by_name():
    """`MemoryLow=20%` is valid systemd and is NOT an absolute quantity.

    A host-relative reservation cannot be compared against a byte floor in a
    static file guard — 20% is 1.5 G here and 200 M on a small box. Rejecting it
    with a message that says so beats the generic "unparseable" the regex
    produced, which named neither the form nor why it could not be read.
    """
    with pytest.raises(ValueError, match="percentage"):
        parse_bytes("20%")
