"""Triage summary for the failure email ``scripts/notify-failure.sh`` sends (#656).

The #49 alert used to carry the unit, its exit code and the last 25 raw journal
lines. The cause was in there, but usually after many lines of unrelated JSON, and
the email never said what the exit code meant or what had already succeeded.
This module reads the failed run and prints, for the shell script to send:

- line 1: a one-line headline that becomes the subject (``[usa-wa] `` is added by the
  shell script), naming what failed and why;
- the remaining lines: what the exit code means for this unit, each job's outcome
  in run order, the WARNING-and-above records grouped by event, the last success,
  the next scheduled run, where to read more, and the command that prints the full run.

**Standard library only, run as ``python3 -I``.** A broken venv (#279) and an
unreachable database are two of the failures it reports on, so it uses neither.
Everything it reads comes from journald and systemd: the job harness's
``job_finished`` records carry the same outcome and counters as the job ledger
(``clearinghouse_core.runs``), and journald still has them when Postgres is the
thing that failed. On any error the shell script sends the plain alert instead,
so a bug here can only make the email less detailed, never stop it.

**Per-unit meanings live in the unit file**, as ``X-`` keys in ``[Unit]``. systemd
ignores ``X-`` keys, and ``systemctl cat`` returns them from the installed copy:

    X-ExitMeaning=4 degraded: a caucus vanished or is unreadable, or the cycle closed
    X-Runbook=docs/COMMANDS-CAUCUS.md

A code the unit does not explain falls back to the job harness's own codes
(``clearinghouse_core.job``: 1 failed, 2 configuration, 4 degraded).

Usage: notify_summary.py <unit> <exit-code> <result> <invocation-id>
"""

import json
import re
import subprocess
import sys
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

SUBJECT_WIDTH = 180
"""Longest headline, the ``[usa-wa] `` prefix not counted."""

LINE_WIDTH = 200
"""Longest body line. A counters blob or an httpx URL is cut, not wrapped."""

FIELD_WIDTH = 60
"""Longest single field value shown in the headline."""

GATHER_BUDGET_S = 6.0
"""One deadline for every journalctl/systemctl call, inside notify-failure.sh's ``timeout 8``.
Shared rather than per-command, so a slow call costs only its own context: the calls
after it get what remains, or nothing, and the summary still renders."""

SUCCESS_ID = "7ad2d189f7e94e70a38c781354912448"
"""journald MESSAGE_ID of systemd's "Deactivated successfully" for a unit."""

FAILURE_ID = "d9b373ed55a64feb8242e02dbe79a49c"
"""journald MESSAGE_ID of systemd's "Failed with result '…'" for a unit."""

HISTORY_DEPTH = 50
"""How many past results to read for the last success and the failure streak."""

GENERIC_EXIT_MEANINGS = {
    1: "failed: the job raised, or reported a condition it treats as a failure",
    2: "configuration error: a missing variable, a bad argument or a misplaced key",
    3: "aborted: the job stopped before acting and changed nothing",
    4: "degraded: the run finished but its work did not land (an operator condition, not a crash)",
}
"""The job harness's codes (``clearinghouse_core.job``), for a unit that adds nothing.
Labelled as the convention they are: a shell unit (``migrate.sh``'s psql) can exit with
the same number for an unrelated reason, so the unit's own ``X-ExitMeaning=`` wins."""

RESULT_MEANINGS = {
    "timeout": "killed at TimeoutStartSec: the run hung or overran its bound",
    "signal": "killed by a signal",
    "core-dump": "crashed and dumped core",
    "oom-kill": "killed by the kernel's OOM killer",
    "start-limit-hit": "refused to start: the unit hit its start limit (docs/DEPLOYMENT-HOST.md)",
    "resources": "could not set up the process: a missing EnvironmentFile=, path or user",
}
"""systemd ``Result=`` values that say more than the exit code does."""

PRE_START_MEANING = (
    "the main process never ran: an ExecStartPre= check failed{status} "
    "(an off-main checkout, #87, or venv integrity, #279)"
)
"""Every unit's pre-start checks are the #87 branch guard and the #279 venv guard."""

LEVEL_RANK = {"CRITICAL": 0, "ERROR": 1, "WARNING": 2}
"""Record levels the summary shows, most severe first."""

_ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
_CONTROL_EXIT = re.compile(r": Control process exited, code=\w+, (status=\S+)")
_MAIN_EXIT = re.compile(r": Main process exited, ")
_FAILED_STAGE = re.compile(r"^[\w-]+: failed stage: (.+? \(exit \d+\))")
_HIDDEN = {"level", "logger", "message", "timestamp", "exc_info", "stack_info"}
"""Record fields the summary leaves out: the #133 reserved four, and tracebacks
(the full run has them)."""


@dataclass(frozen=True)
class Job:
    """One ``job_finished`` record: a job-harness run within the failed unit's run."""

    name: str
    outcome: str
    duration_ms: int | None
    counters: dict[str, Any]


@dataclass(frozen=True)
class Problem:
    """WARNING-or-worse records sharing a level and an event name, with the first one's fields."""

    level: str
    message: str
    count: int
    fields: dict[str, Any]


@dataclass(frozen=True)
class UnitKeys:
    """What the unit file says about itself: exit meanings, runbooks, docs URLs."""

    exit_meanings: dict[int, str]
    runbooks: list[str]
    docs: list[str]


@dataclass(frozen=True)
class History:
    """The unit's recent results, newest first: the last success and the failure streak."""

    last_success: str | None
    consecutive_failures: int


@dataclass(frozen=True)
class Facts:
    """Everything gathered about one failed run; :func:`render` turns it into the summary."""

    unit: str
    exit_code: str
    result: str
    invocation: str
    messages: list[str] = field(default_factory=list)
    unit_text: str = ""
    history: list[str] = field(default_factory=list)
    timer: str = ""
    next_run: str = ""


# --- parsing -----------------------------------------------------------------


def journal_messages(lines: list[str]) -> list[str]:
    """``journalctl -o json`` lines → their MESSAGE strings, in order.

    journald gives a MESSAGE that is not valid UTF-8 as a list of byte values;
    those are decoded with replacement characters.
    """
    messages: list[str] = []
    for line in lines:
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        message = entry.get("MESSAGE") if isinstance(entry, dict) else None
        if isinstance(message, list):
            message = bytes(message).decode("utf-8", errors="replace")
        if isinstance(message, str):
            messages.append(message)
    return messages


def _records(messages: list[str]) -> list[dict[str, Any]]:
    """The structured log records (#133) among the messages."""
    records = []
    for message in messages:
        if not message.startswith("{"):
            continue
        try:
            record = json.loads(message)
        except ValueError:
            continue
        if isinstance(record, dict) and "level" in record and "message" in record:
            records.append(record)
    return records


def jobs(messages: list[str]) -> list[Job]:
    """Every job-harness run in the unit's run, from its ``job_finished`` record."""
    found = []
    for record in _records(messages):
        if record["message"] != "job_finished" or "job" not in record:
            continue
        counters = record.get("counters")
        found.append(
            Job(
                name=str(record["job"]),
                outcome=str(record.get("outcome")),
                duration_ms=record.get("duration_ms"),
                counters=counters if isinstance(counters, dict) else {},
            )
        )
    return found


def failed_stages(messages: list[str]) -> list[str]:
    """``LABEL (exit N)`` for each stage a multi-stage script restated as failed."""
    return [match.group(1) for message in messages if (match := _FAILED_STAGE.match(message))]


def problems(messages: list[str]) -> list[Problem]:
    """WARNING-and-above records grouped by (level, event), most severe first.

    ``job_finished`` is left out: the stage list already reports each job's outcome.
    """
    groups: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for record in _records(messages):
        level = str(record["level"])
        if level not in LEVEL_RANK or record["message"] == "job_finished":
            continue
        groups.setdefault((level, str(record["message"])), []).append(record)
    ordered = sorted(groups.items(), key=lambda item: LEVEL_RANK[item[0][0]])
    return [
        Problem(
            level=level,
            message=message,
            count=len(records),
            fields={k: v for k, v in records[0].items() if k not in _HIDDEN},
        )
        for (level, message), records in ordered
    ]


def unit_keys(unit_text: str) -> UnitKeys:
    """``X-ExitMeaning=``, ``X-Runbook=`` and ``Documentation=`` from the ``[Unit]`` section."""
    meanings: dict[int, str] = {}
    runbooks: list[str] = []
    docs: list[str] = []
    section = ""
    for raw in unit_text.splitlines():
        line = raw.strip()
        if line.startswith("["):
            section = line
            continue
        if section != "[Unit]" or "=" not in line or line.startswith("#"):
            continue
        key, value = (part.strip() for part in line.split("=", 1))
        if key == "X-ExitMeaning":
            code, _, meaning = value.partition(" ")
            if code.isdigit() and meaning:
                meanings[int(code)] = meaning.strip()
        elif key == "X-Runbook" and value:
            runbooks.append(value)
        elif key == "Documentation":
            docs.extend(value.split())
    return UnitKeys(exit_meanings=meanings, runbooks=runbooks, docs=docs)


def pre_start_failure(messages: list[str]) -> str:
    """``status=N/NAME`` of a failed ExecStartPre= check, or empty if the main process ran.

    systemd logs ``Control process exited`` for it, and no ``Main process exited`` line,
    because the main process never started; ``ExecMainStatus`` is then 0, not evidence.
    """
    if any(_MAIN_EXIT.search(message) for message in messages):
        return ""
    for message in messages:
        if match := _CONTROL_EXIT.search(message):
            return match.group(1)
    return ""


def exit_meaning(exit_code: str, result: str, meanings: dict[int, str], pre_start: str = "") -> str:
    """What this exit means: systemd's result, then a failed pre-start check, then the code."""
    if result in RESULT_MEANINGS:
        return RESULT_MEANINGS[result]
    if pre_start:
        return PRE_START_MEANING.format(status=f" with {pre_start}")
    if not exit_code.isdigit():
        return "no exit code recorded"
    code = int(exit_code)
    if code == 0 and result == "exit-code":
        return PRE_START_MEANING.format(status="")
    if code in meanings:
        return meanings[code]
    if code in GENERIC_EXIT_MEANINGS:
        return f"{GENERIC_EXIT_MEANINGS[code]} (job-harness convention)"
    return "no meaning recorded for this code"


def _utc(microseconds: str) -> str:
    return datetime.fromtimestamp(int(microseconds) / 1_000_000, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def run_history(lines: list[str], current_invocation: str) -> History:
    """systemd's success/failure records for the unit, newest first → the streak.

    The failed run itself counts as one whether or not its own record is there yet:
    journald stores systemd's records asynchronously, so the handler can read the
    journal first. That record is skipped by its ``INVOCATION_ID``, never counted twice.
    """
    failures = 1
    for line in lines:
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if current_invocation and entry.get("INVOCATION_ID") == current_invocation:
            continue
        if entry.get("MESSAGE_ID") == SUCCESS_ID:
            return History(
                last_success=_utc(entry["__REALTIME_TIMESTAMP"]), consecutive_failures=failures
            )
        if entry.get("MESSAGE_ID") == FAILURE_ID:
            failures += 1
    return History(last_success=None, consecutive_failures=failures)


# --- rendering ---------------------------------------------------------------


def _clip(text: str, width: int) -> str:
    """One printable line of at most ``width`` characters: ANSI escapes dropped, line breaks
    and other control characters made spaces, column padding kept."""
    text = _CONTROL.sub(" ", " ".join(_ANSI.sub("", text).splitlines()))
    return text if len(text) <= width else text[: width - 1] + "…"


def _value(value: Any) -> str:
    if isinstance(value, str):
        return value
    return json.dumps(value, separators=(",", ":"), default=str)


def _fields(fields: dict[str, Any], *, limit: int | None = None, width: int = LINE_WIDTH) -> str:
    """``k=v`` pairs; with ``limit``, only that many scalar fields, each value clipped."""
    if limit is None:
        return " ".join(f"{k}={_value(v)}" for k, v in fields.items())
    scalars = [(k, v) for k, v in fields.items() if isinstance(v, (str, int, float, bool))]
    return " ".join(f"{k}={_clip(_value(v), width)}" for k, v in scalars[:limit])


def _stage_name(label: str) -> str:
    return label.split(" (exit", 1)[0].rsplit(".", 1)[-1]


def _what_failed(facts: Facts) -> tuple[str, str]:
    """(what failed, why) for the headline; why may be empty."""
    stages = failed_stages(facts.messages)
    bad_jobs = [job for job in jobs(facts.messages) if job.outcome != "ok"]
    if len(stages) == 1:
        what = f"{_stage_name(stages[0])} failed"
    elif stages:
        what = f"{len(stages)} stages failed: " + ", ".join(_stage_name(s) for s in stages)
    elif bad_jobs:
        what = f"{bad_jobs[-1].name} {bad_jobs[-1].outcome}"
    else:
        what = "failed"
    if bad_jobs:
        counters = bad_jobs[-1].counters
        flagged = counters.get("integrity_failures")
        if isinstance(flagged, list) and flagged:
            return what, " ".join(f"{key}={_value(counters.get(key))}" for key in flagged)
    found = problems(facts.messages)
    if found:
        why = found[0].message
        detail = _fields(found[0].fields, limit=2, width=FIELD_WIDTH)
        return what, f"{why} {detail}".strip()
    return what, ""


def headline(facts: Facts) -> str:
    """The subject line, bounded by :data:`SUBJECT_WIDTH`."""
    what, why = _what_failed(facts)
    shown_result = "" if facts.result in ("", "exit-code") else f", {facts.result}"
    suffix = f" (exit {facts.exit_code or '?'}{shown_result})"
    short = facts.unit.removeprefix("usa-wa-").removesuffix(".service")
    head = f"{short}: {what}" + (f" — {why}" if why else "")
    return _clip(head, SUBJECT_WIDTH - len(suffix)) + suffix


def _stage_lines(facts: Facts) -> list[str]:
    found = jobs(facts.messages)
    if not found:
        return []
    lines = ["", "Stages, in run order:"]
    for job in found:
        label = "ok" if job.outcome == "ok" else job.outcome.upper()
        took = f"  {job.duration_ms / 1000:.1f}s" if isinstance(job.duration_ms, int) else ""
        detail = "" if job.outcome == "ok" else "  " + _fields(job.counters)
        lines.append(f"  {label:<9}{job.name}{took}{detail}")
    lines.extend(f"Failed stage: {stage}" for stage in failed_stages(facts.messages))
    return lines


def _problem_lines(facts: Facts) -> list[str]:
    found = problems(facts.messages)
    if not found:
        return []
    lines = ["", "Warnings and errors, grouped:"]
    for problem in found:
        fields = _fields(problem.fields)
        lines.append(
            f"  {problem.level:<9}{problem.message} ×{problem.count}"
            + (f": {fields}" if fields else "")
        )
    return lines


def _context_lines(facts: Facts) -> list[str]:
    lines = [""]
    if facts.history:
        history = run_history(facts.history, facts.invocation)
        plural = "" if history.consecutive_failures == 1 else "s"
        streak = f"{history.consecutive_failures} consecutive failure{plural}"
        last = history.last_success or "none in the journal"
        lines.append(f"Last success: {last} ({streak})")
    if facts.timer and facts.next_run:
        lines.append(f"Next run: {facts.next_run} ({facts.timer})")
    elif facts.timer:
        lines.append(f"Next run: not scheduled ({facts.timer} is inactive)")
    else:
        lines.append(f"Next run: none, not timer-driven: sudo systemctl restart {facts.unit}")
    keys = unit_keys(facts.unit_text)
    lines.extend(f"Docs: {url}" for url in keys.docs)
    lines.extend(f"Runbook: {path}" for path in keys.runbooks)
    if facts.invocation:
        lines.append(f"Full run: journalctl _SYSTEMD_INVOCATION_ID={facts.invocation} --no-pager")
    return lines


def render(facts: Facts) -> tuple[str, str]:
    """(subject headline, summary body) for one failed run. Every body line is bounded."""
    meaning = exit_meaning(
        facts.exit_code,
        facts.result,
        unit_keys(facts.unit_text).exit_meanings,
        pre_start_failure(facts.messages),
    )
    lines = [f"Exit {facts.exit_code or '?'}: {meaning}"]
    lines += _stage_lines(facts) + _problem_lines(facts) + _context_lines(facts)
    return headline(facts), "\n".join(_clip(line, LINE_WIDTH) if line else line for line in lines)


# --- gathering ---------------------------------------------------------------


def _run(*command: str, deadline: float) -> str:
    """A command's stdout, or empty if it fails, overruns or the deadline has passed:
    missing context is not fatal."""
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        return ""
    try:
        done = subprocess.run(  # noqa: S603 — fixed argv, no shell, no user input
            command,
            capture_output=True,
            text=True,
            errors="replace",
            timeout=remaining,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    return done.stdout if done.returncode == 0 else ""


def gather(unit: str, exit_code: str, result: str, invocation: str) -> Facts:
    """Read the run, the unit file, its history and its timer from journald and systemd.

    Most valuable first, since the calls share one deadline: the run's own records,
    then the unit file (its exit meanings), then the history, then the timer.
    """
    deadline = time.monotonic() + GATHER_BUDGET_S
    run_query = (
        [f"_SYSTEMD_INVOCATION_ID={invocation}"] if invocation else ["-u", unit, "-n", "500"]
    )
    run = _run("journalctl", *run_query, "-o", "json", "--no-pager", deadline=deadline)
    unit_text = _run("systemctl", "cat", unit, deadline=deadline)
    history = _run(
        "journalctl",
        f"UNIT={unit}",
        "_PID=1",
        f"MESSAGE_ID={SUCCESS_ID}",
        f"MESSAGE_ID={FAILURE_ID}",
        "-o",
        "json",
        "-r",
        "-n",
        str(HISTORY_DEPTH),
        "--no-pager",
        deadline=deadline,
    )
    triggers = _run("systemctl", "show", unit, "-p", "TriggeredBy", "--value", deadline=deadline)
    timer = next((name for name in triggers.split() if name.endswith(".timer")), "")
    next_run = ""
    if timer:
        next_run = _run(
            "systemctl", "show", timer, "-p", "NextElapseUSecRealtime", "--value", deadline=deadline
        ).strip()
    return Facts(
        unit=unit,
        exit_code=exit_code,
        result=result,
        invocation=invocation,
        messages=journal_messages(run.splitlines()),
        unit_text=unit_text,
        history=history.splitlines(),
        timer=timer,
        next_run=next_run,
    )


def main(argv: list[str]) -> int:
    """Print the headline, then the summary body. Exit 2 on a usage error."""
    if len(argv) != 4:
        print(
            "usage: notify_summary.py <unit> <exit-code> <result> <invocation-id>", file=sys.stderr
        )
        return 2
    subject, body = render(gather(*argv))
    print(subject)
    print(body)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
