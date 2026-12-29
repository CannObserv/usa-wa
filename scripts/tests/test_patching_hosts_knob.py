"""The patching-hosts knob reads clean, and keeps the decisions it records (#497).

``.skills/patching-hosts`` tells the vendored ``patching-hosts`` skill what only
this repo's owner knows: the window, the quiet ranges, the backup that stands in
for a dump, who is told before a restart. **A malformed line makes the host
report-only** until it is fixed, which reads as "nothing to do" at the next
weekly run rather than as an error, so the skill's own reader runs here.

The reader ships in the submodule; an unpopulated one (a fresh worktree) skips
that test. The rest are pure parses of the knob and ``deploy/``:

- **Each timer's run sits inside a quiet range**, from 5 min before its
  ``OnCalendar=`` to its ``RandomizedDelaySec=`` plus its service's
  ``TimeoutStartSec=``. Moving a timer without its range fails here, not as a
  patch step started on top of a pipeline run.
- **The inflight count sees a running oneshot.** Every ``usa-wa-*`` oneshot is
  ``activating`` while it runs (no ``RemainAfterExit=``), so ``--state=active``
  alone counts 0 mid-run; ``usa-wa-migrate`` is the one that stays ``active``.
- **No knob command escalates.** ``health`` and ``inflight`` run as the invoking
  user by design; a ``sudo`` in one would hand root to whoever commits the knob.
- **The backup covers the data store**, so the recovery point is the nightly
  GCS backup (#434), not a second dump.
- **No ``image-owner`` line, and only public callers**: this repo is public, so
  either would publish a private repo's name (gregoryfoster/skills#350).
"""

import json
import re
import shutil
import subprocess
from fnmatch import fnmatch
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]  # scripts/tests/ → repo root
KNOB = REPO / ".skills" / "patching-hosts"
READ_KNOB = REPO / "skills" / "patching-hosts" / "scripts" / "read-knob.sh"
PRUNE_LIB = REPO / "skills" / "patching-hosts" / "scripts" / "_prune-lib.sh"
DEPLOY = REPO / "deploy"
HOST = "usa-wa"

# Past every review-by date the knob could hold.
FAR_FUTURE = "2099-12-31"
# How far ahead of OnCalendar= each quiet range opens.
LEAD_MINUTES = 5
DAY = 24 * 60

#: Fires every hour (#67), so no quiet range can hold it without closing every window: the
#: ``inflight`` probe refuses a step that meets a run, and a reboot costs one hour's asks.
HOURLY_TIMERS = frozenset({"usa-wa-agenda-capture.timer"})

PUBLIC_CALLERS = {"CannObserv/power-map"}

#: The canonical disk GC (#508) ships its units in the image layer, not in
#: ``deploy/``, so its schedule is pinned here from the installed VERSION 3:
#: ``OnCalendar=*-*-* 05:15:00 UTC``, ``RandomizedDelaySec=30min``,
#: ``TimeoutStartSec=1800``. Checked against the installed copy where there is one.
CANONICAL_GC = "cannobserv-disk-gc"
CANONICAL_GC_SCHEDULE = {"OnCalendar": "*-*-* 05:15:00 UTC", "RandomizedDelaySec": "30min"}
CANONICAL_GC_TIMEOUT = "1800"
CANONICAL_UNIT_DIR = Path("/usr/local/lib/systemd/system")


def _read_knob(today: str | None = None, knob: Path = KNOB) -> dict:
    """The knob as the vendored reader resolves it for this host."""
    if not READ_KNOB.is_file():
        pytest.skip("skills-vendor/ unpopulated: git submodule update --init --recursive")
    bash = shutil.which("bash")
    assert bash
    argv = [bash, str(READ_KNOB), "--config", str(knob), "--host", HOST]
    if today:
        argv += ["--today", today]
    result = subprocess.run(argv, capture_output=True, text=True, check=False)  # noqa: S603
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def _malformed(knob: dict) -> list[dict]:
    """The reader's findings, less the dates that ran out."""
    return [f for f in knob["findings"] if f["kind"] not in {"expired-exception", "soak-ended"}]


def _directives() -> list[list[str]]:
    """Each directive line's words; ``#`` opens a comment at a line's start or
    after whitespace (knob.md), so a command keeps a bare ``#``."""
    lines = []
    for raw in KNOB.read_text().splitlines():
        words = []
        for word in raw.split():
            if word.startswith("#"):
                break
            words.append(word)
        if words:
            lines.append(words)
    return lines


def _named(directive: str) -> list[list[str]]:
    return [words[1:] for words in _directives() if words[0] == directive]


def _minutes(hhmm: str) -> int:
    hours, minutes = hhmm.split(":")
    return int(hours) * 60 + int(minutes)


def _seconds(value: str) -> int:
    """A systemd time span as this repo writes them: ``300``, ``10min``, ``1h``."""
    match = re.fullmatch(r"(\d+)\s*(s|sec|min|m|h)?", value.strip())
    assert match, value
    scale = {None: 1, "s": 1, "sec": 1, "min": 60, "m": 60, "h": 3600}[match.group(2)]
    return int(match.group(1)) * scale


def _unit_setting(path: Path, key: str) -> str | None:
    for line in path.read_text().splitlines():
        if line.startswith(f"{key}="):
            return line.split("=", 1)[1]
    return None


def _quiet_ranges() -> list[tuple[int, int]]:
    """Each weekday-free quiet range as (start, end) minutes, unwrapped past midnight."""
    ranges = []
    for words in _named("quiet"):
        assert len(words) == 1, f"a weekday-scoped quiet range needs its own check: {words}"
        start, end = (_minutes(t) for t in words[0].split("-"))
        ranges.append((start, end if end > start else end + DAY))
    return ranges


def _covered(start: int, end: int, ranges: list[tuple[int, int]]) -> bool:
    return any(lo <= start and end <= hi for lo, hi in ranges) or any(
        lo <= start + DAY and end + DAY <= hi for lo, hi in ranges
    )


def _run(name: str, calendar: str, delay: str, timeout: str) -> tuple[str, int, int]:
    """A timer's (name, earliest, latest) minute of day its run can be active."""
    hours, minutes = re.search(r"(\d\d):(\d\d):\d\d", calendar).groups()
    at = int(hours) * 60 + int(minutes)
    latest = at + -(-(_seconds(delay) + _seconds(timeout)) // 60)
    return (name, at - LEAD_MINUTES, latest)


def _timer_runs() -> list[tuple[str, int, int]]:
    """Each timer's (name, earliest, latest) minute of day a run can be active."""
    runs = []
    for timer in sorted(DEPLOY.glob("usa-wa-*.timer")):
        calendar = _unit_setting(timer, "OnCalendar")
        assert calendar, timer
        assert (timer.name in HOURLY_TIMERS) == ("*:" in calendar.split()[1]), timer
        if timer.name in HOURLY_TIMERS:
            continue
        service = timer.with_suffix(".service")
        timeout = _unit_setting(service, "TimeoutStartSec")
        # A oneshot's default is infinity: no quiet range can cover an unbounded run.
        assert timeout, f"{service.name}: a oneshot without TimeoutStartSec= has no bound"
        delay = _unit_setting(timer, "RandomizedDelaySec") or "0"
        runs.append(_run(timer.name, calendar, delay, timeout))
    runs.append(
        _run(
            f"{CANONICAL_GC}.timer",
            CANONICAL_GC_SCHEDULE["OnCalendar"],
            CANONICAL_GC_SCHEDULE["RandomizedDelaySec"],
            CANONICAL_GC_TIMEOUT,
        )
    )
    return runs


@pytest.mark.parametrize("today", [None, FAR_FUTURE])
def test_the_knob_reads_clean(today: str | None) -> None:
    """No malformed line on any date; a date that ran out is the probe's to report."""
    knob = _read_knob(today)
    assert knob["knob"]["present"]
    assert _malformed(knob) == []


def test_a_prunes_soak_may_end_without_failing_the_suite(tmp_path: Path) -> None:
    """A ``disabled:`` or ``removed:`` line's date is its soak (pruning.md): its passing
    prompts the next stage, so it must not turn every suite run red until then (#822).
    A line the reader can't read still does. The package is made up, and only its
    findings are counted: the knob may declare a real prune of its own."""
    knob = tmp_path / "patching-hosts"
    soaking = (
        "exception disabled:apt:example 2027-01-05 soaking\n"
        "exception removed:apt:example 2027-01-05 soaking"
    )
    knob.write_text(f"{KNOB.read_text()}\n{soaking}\n")
    read = _read_knob(FAR_FUTURE, knob)
    ended = [f["message"] for f in read["findings"] if f["kind"] == "soak-ended"]
    assert len([message for message in ended if "apt:example" in message]) == 2
    assert _malformed(read) == []

    knob.write_text(f"{KNOB.read_text()}\nexception disabled:apt:example someday soaking\n")
    assert _malformed(_read_knob(FAR_FUTURE, knob)) != []


def test_the_host_is_scheduled_production_and_not_report_only() -> None:
    knob = _read_knob()
    assert knob["report_only"] is False, knob["report_only_reasons"]
    assert knob["class"]["value"] == "production"
    assert knob["posture"]["value"] == "scheduled"
    assert knob["window"], "no window: apply.sh refuses every step"


def test_every_timer_run_sits_inside_a_quiet_range() -> None:
    ranges = _quiet_ranges()
    runs = _timer_runs()
    assert runs
    for name, start, end in runs:
        at = f"{start // 60:02d}:{start % 60:02d}"
        assert _covered(start, end, ranges), f"{name}: the run from {at} meets no quiet range"


def test_the_pinned_canonical_gc_schedule_is_the_installed_one() -> None:
    """The constants above, against the layer's own units where they are installed."""
    timer = CANONICAL_UNIT_DIR / f"{CANONICAL_GC}.timer"
    if not timer.is_file():
        pytest.skip("the canonical disk GC is not installed on this host")
    for key, value in CANONICAL_GC_SCHEDULE.items():
        assert _unit_setting(timer, key) == value, key
    service = CANONICAL_UNIT_DIR / f"{CANONICAL_GC}.service"
    assert _unit_setting(service, "TimeoutStartSec") == CANONICAL_GC_TIMEOUT


def test_the_cadence_is_weekly() -> None:
    """The owner's round is weekly since 2026-11-29 (#593; monthly from #497): one run a week,
    in its Tue or Wed window, beside the week's Dependabot lock PR. Declared, not left to the
    reader's weekly default, so the decision is in the knob."""
    assert _read_knob()["cadence"]["value"] == "weekly"


def test_no_window_meets_a_quiet_range() -> None:
    ranges = _quiet_ranges()
    for words in _named("window"):
        start, end = (_minutes(t) for t in words[1].split("-"))
        end = end if end > start else end + DAY
        for lo, hi in ranges:
            for shift in (0, DAY, -DAY):
                assert end <= lo + shift or hi + shift <= start, (words, (lo, hi))


def test_inflight_counts_running_oneshots_but_not_migrate() -> None:
    commands = [" ".join(words) for words in _named("inflight")]
    (oneshots,) = [c for c in commands if "usa-wa-*" in c]
    states = oneshots.split("--state=", 1)[1].split()[0].split(",")
    assert "activating" in states
    assert "usa-wa-migrate.service" in oneshots
    # The canonical disk GC took over usa-wa-disk-gc's place in the count (#508).
    assert f"{CANONICAL_GC}.service" in oneshots
    assert "RemainAfterExit=yes" in (DEPLOY / "usa-wa-migrate.service").read_text()


def test_every_timer_the_scan_cannot_follow_is_declared() -> None:
    """The probe looks for timers that could restart a service mid-run. It reads a unit's
    script, never a ``python -m`` module, so each of those is declared once its module is
    read: ``restarter <timer>`` if it can restart a service, else ``not-restarter:<service>``,
    never both. Three timers were added with neither (#822)."""
    services = [t.with_suffix(".service") for t in DEPLOY.glob("usa-wa-*.timer")]
    modules = {s.name for s in services if " -m " in (_unit_setting(s, "ExecStart") or "")}
    harmless = {
        words[0].removeprefix("not-restarter:")
        for words in _named("exception")
        if words[0].startswith("not-restarter:")
    }
    restarters = {
        words[0].removesuffix(".timer") + ".service"
        for words in _named("restarter")
        if words[0].endswith(".timer")
    }
    assert modules
    assert harmless == modules - restarters


def test_no_knob_command_escalates() -> None:
    commands = [" ".join(words) for words in _named("health") + _named("inflight")]
    assert commands
    for command in commands:
        for word in ("sudo", "runuser", "su ", "pkexec"):
            assert word not in command, f"{word!r} in a knob command: {command}"


def test_the_backup_covers_the_postgres_datastore() -> None:
    assert _named("datastore") == [["postgres", "postgresql@16-main", "usa_wa"]]
    assert _named("backup") == [["usa-wa-backup.service", "postgresql@16-main"]]
    assert (DEPLOY / "usa-wa-backup.service").is_file()


def test_the_service_is_usa_wa() -> None:
    assert _named("service") == [["usa-wa.service"]]


def test_only_public_callers_and_no_image_owner() -> None:
    assert {words[0] for words in _named("caller")} == PUBLIC_CALLERS
    assert _named("image-owner") == []


OWNER_WINDOWS = [["Tue", "16:00-23:30"], ["Wed", "16:00-23:30"]]

# An out-of-cycle window for a security bulletin (policy.md § two lanes), each
# keyed to the issue whose closing PR removes it again. Empty between bulletins;
# the last one held Mon 16:00-23:30 for #534 (Tailscale TS-2026-013).
TEMPORARY_WINDOWS: dict[tuple[str, str], str] = {}


def test_the_window_is_the_owners() -> None:
    """Tue and Wed, 16:00-23:30 UTC (owner, 2026-10-14): 09:00-16:30 PDT, 08:00-15:30 PST."""
    windows = _named("window")
    assert [w for w in windows if w in OWNER_WINDOWS] == OWNER_WINDOWS


def test_every_other_window_is_a_listed_temporary_one() -> None:
    """A window beyond the owner's is temporary, named here with its issue."""
    others = {tuple(w) for w in _named("window") if w not in OWNER_WINDOWS}
    assert others == set(TEMPORARY_WINDOWS)


def test_tailscale_is_followed_scoped_and_its_own_step() -> None:
    """Followed in the maintenance lane, scoped by the pin file, and held: its
    postinst restarts tailscaled, so it is approved on its own (3(a))."""
    assert ["pkgs.tailscale.com", "follow"] in _named("origin")
    assert ["tailscale", "tailscale"] in _named("hold")
    assert (DEPLOY / "apt-preferences.d" / "tailscale.pref").is_file()


def test_gh_is_followed_scoped_and_never_held() -> None:
    """Followed and scoped like Tailscale, but no service runs it, so nothing restarts
    and the bulk step takes it (#820). A hold is one or more globs, then its step's name."""
    assert ["cli.github.com", "follow"] in _named("origin")
    held = [glob for *globs, _step in _named("hold") for glob in globs]
    assert not [glob for glob in held if fnmatch("gh", glob)]
    assert (DEPLOY / "apt-preferences.d" / "github-cli.pref").is_file()


def test_no_other_origin_is_followed() -> None:
    """Each third-party origin is the owner's decision, with its own pin file."""
    assert sorted(words[0] for words in _named("origin")) == [
        "cli.github.com",
        "pkgs.tailscale.com",
    ]


def test_the_checkout_tree_is_owned_by_this_repo() -> None:
    """The probe reads a tree's owner from its origin, and misses the deploy-key
    alias remote (``git@github-usa-wa:…``), so the knob names it: without this
    line the language class reports owner ``unknown``."""
    assert ["/home/exedev/usa-wa", "self"] in _named("owner")


def test_fwupd_is_declared_purged() -> None:
    """The image deleted fwupd's motd conffile, so its upgrade stopped
    unattended-upgrade at a conffile prompt; it was purged with its 53 orphans
    on 2026-10-14 (#497, wslcb-licensing-tracker#193's route)."""
    (purged,) = [e for e in _named("exception") if e[0] == "purged:fwupd"]
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2}", purged[1])


def test_docker_is_declared_purged() -> None:
    """Docker ran only SocratiCode's local store, which moved to ``co-index``; it was
    purged with its group and data on 2026-11-08 (#556). The line stays until the
    base image stops shipping Docker (pruning.md), so a re-provisioned VM's Docker
    reads as a decision already made rather than as a new prune candidate."""
    (purged,) = [e for e in _named("exception") if e[0] == "purged:docker"]
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2}", purged[1])
    assert purged[2:], "an exception needs its reason"


def test_nginx_has_one_prune_stage_declared() -> None:
    """The image ships nginx, unused; its default site listens on the API's port 8000. It
    was masked on 2026-12-29 (#822). The line moves from ``disabled:`` to ``purged:`` with
    the prune, and stays while the image ships nginx, as Docker's does."""
    stages = ("disabled:nginx", "removed:nginx", "purged:nginx")
    (declared,) = [e for e in _named("exception") if e[0] in stages]
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2}", declared[1])
    assert declared[2:], "an exception needs its reason"


def test_docker_is_a_component_the_skill_knows() -> None:
    """``purged:<name>`` covers a component only under the skill's own name for it."""
    if not PRUNE_LIB.is_file():
        pytest.skip("skills-vendor/ unpopulated: git submodule update --init --recursive")
    (line,) = [
        ln for ln in PRUNE_LIB.read_text().splitlines() if ln.startswith("PRUNE_COMPONENTS=")
    ]
    assert "docker" in line.split("=", 1)[1].strip("\"'").split()


#: The retired local store's names, whatever an exception would call it.
RETIRED_STORE = ("socraticode", "qdrant", "ollama")


def test_the_retired_local_store_has_no_exception() -> None:
    """No exception is kept for a datastore the host no longer runs: one would excuse a
    resurrected local Qdrant from the backup check without anyone deciding it again.
    The way back in docs/SOCRATICODE.md is that decision, and changes this test."""
    names = [e[0] for e in _named("exception") if e[0].startswith("datastore:")]
    assert not [n for n in names if any(word in n.lower() for word in RETIRED_STORE)], names


def test_migrate_is_the_only_oneshot_that_stays_active() -> None:
    """The inflight count excludes ``usa-wa-migrate`` alone. A second unit with
    ``RemainAfterExit=yes`` would read ``active (exited)`` for good, so the
    count would never reach 0 and every step would refuse."""
    remain = {
        unit.name
        for unit in DEPLOY.glob("usa-wa-*.service")
        if "RemainAfterExit=yes" in unit.read_text()
    }
    assert remain == {"usa-wa-migrate.service"}
