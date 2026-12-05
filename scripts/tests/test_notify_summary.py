"""Tests for scripts/notify_summary.py — the failure email's triage summary (#656).

The fixtures are the two real failed runs of 2026-12-01: the pipeline's
``registry_coverage`` probe (#655) and the caucus re-check's unreadable Archive
query (#647). They come from ``journalctl -o json``, trimmed to the fields the
module reads, and the pipeline run has its dbt output removed.
"""

import importlib.util
import json
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).parent.parent / "notify_summary.py"
FIXTURES = Path(__file__).parent / "fixtures" / "notify"

_spec = importlib.util.spec_from_file_location("notify_summary", SCRIPT)
ns = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ns)

SUCCESS = "7ad2d189f7e94e70a38c781354912448"
FAILURE = "d9b373ed55a64feb8242e02dbe79a49c"

CAUCUS_UNIT_TEXT = """\
# /etc/systemd/system/usa-wa-caucus-coc-recheck.service
[Unit]
Description=usa-wa — caucus capture
Documentation=https://github.com/CannObserv/usa-wa/issues/647
X-ExitMeaning=4 degraded: a caucus vanished or is unreadable, or the cycle closed
X-ExitMeaning=1 a bug
X-Runbook=docs/COMMANDS-CAUCUS.md
OnFailure=usa-wa-notify-failure@%n.service

[Service]
Type=oneshot
X-ExitMeaning=9 not in [Unit], ignored
"""


def _messages(name: str) -> list[str]:
    return ns.journal_messages((FIXTURES / f"{name}.run.jsonl").read_text().splitlines())


@pytest.fixture(scope="module")
def pipeline() -> list[str]:
    return _messages("usa-wa-pipeline")


@pytest.fixture(scope="module")
def caucus() -> list[str]:
    return _messages("usa-wa-caucus-coc-recheck")


CURRENT = "edf343934c9543f0ac02bf09db343813"
"""The failed run's invocation id, as the shell script passes it."""


def _history(*events: tuple[str, int, str]) -> list[str]:
    """``journalctl -r`` lines, newest first: (message id, realtime µs, invocation id)."""
    return [
        json.dumps({"MESSAGE_ID": mid, "__REALTIME_TIMESTAMP": str(us), "INVOCATION_ID": inv})
        for mid, us, inv in events
    ]


# --- journal parsing ---------------------------------------------------------


def test_journal_messages_decodes_byte_array_messages():
    """journald hands a non-UTF-8 MESSAGE over as a byte array, not a string."""
    lines = [json.dumps({"MESSAGE": list(b"caf\xc3\xa9 \xff")}), json.dumps({"MESSAGE": "plain"})]
    assert ns.journal_messages(lines) == ["café �", "plain"]


def test_journal_messages_skips_blank_and_malformed_lines():
    assert ns.journal_messages(["", "not json", json.dumps({"_PID": "1"})]) == []


def test_jobs_reads_every_job_finished_record_in_order(pipeline):
    names = [job.name for job in ns.jobs(pipeline)]
    assert names[:3] == ["wsl-raw-harvest", "pdc-raw-harvest", "sos-raw-harvest"]
    assert "dataset-publish" in names and "serving-load" in names
    outcomes = {job.name: job.outcome for job in ns.jobs(pipeline)}
    assert outcomes["registry-coverage"] == "failed"
    assert outcomes["dataset-publish"] == "ok"


def test_failed_stages_reads_the_pipeline_restatement(pipeline):
    assert ns.failed_stages(pipeline) == ["usa_wa_pipeline.registry_coverage (exit 1)"]


def test_failed_stages_is_empty_for_a_single_job_unit(caucus):
    assert ns.failed_stages(caucus) == []


def test_problems_groups_warnings_and_puts_errors_first(pipeline):
    problems = ns.problems(pipeline)
    levels = [p.level for p in problems]
    assert levels == sorted(levels, key=ns.LEVEL_RANK.__getitem__)
    errors = [p.message for p in problems if p.level == "ERROR"]
    # The fixture night predates #333: the retired WhoFiled harvest's 500s logged an ERROR too.
    assert errors == ["sos_raw_harvest_cohort_failed", "registry_coverage_report"]
    by_message = {p.message: p for p in problems}
    assert by_message["operator_event_predates_span"].count > 1
    assert "job_finished" not in by_message  # the stage list carries it


def test_problems_leave_tracebacks_to_the_full_run(pipeline):
    [harvest] = [p for p in ns.problems(pipeline) if p.message == "sos_raw_harvest_cohort_failed"]
    assert "exc_info" not in harvest.fields
    assert harvest.count == 3


def test_problems_names_the_unreadable_caucus(caucus):
    [problem] = ns.problems(caucus)
    assert (problem.level, problem.message, problem.count) == (
        "WARNING",
        "caucus_coc_unreadable",
        1,
    )
    assert problem.fields["caucus"] == "hrc"


# --- unit file keys ----------------------------------------------------------


def test_unit_keys_reads_exit_meanings_runbooks_and_docs_from_unit_section():
    keys = ns.unit_keys(CAUCUS_UNIT_TEXT)
    assert keys.exit_meanings == {
        4: "degraded: a caucus vanished or is unreadable, or the cycle closed",
        1: "a bug",
    }
    assert keys.runbooks == ["docs/COMMANDS-CAUCUS.md"]
    assert keys.docs == ["https://github.com/CannObserv/usa-wa/issues/647"]


def test_unit_keys_of_an_unreadable_unit_is_empty():
    keys = ns.unit_keys("")
    assert (keys.exit_meanings, keys.runbooks, keys.docs) == ({}, [], [])


def test_exit_meaning_prefers_the_units_own_meaning():
    keys = ns.unit_keys(CAUCUS_UNIT_TEXT)
    assert ns.exit_meaning("4", "exit-code", keys.exit_meanings).startswith(
        "degraded: a caucus vanished"
    )


def test_a_generic_meaning_says_it_is_only_the_harness_convention():
    """A shell unit can exit with any code: a fallback must not read as this unit's fact."""
    assert ns.exit_meaning("3", "exit-code", {}).endswith("(job-harness convention)")


def test_exit_meaning_falls_back_to_the_harness_codes():
    assert "degraded" in ns.exit_meaning("4", "exit-code", {})
    assert "configuration" in ns.exit_meaning("2", "exit-code", {})


def test_exit_meaning_names_a_timeout_whatever_the_code():
    assert "TimeoutStartSec" in ns.exit_meaning("15", "timeout", {})


def test_exit_meaning_of_a_failed_pre_start_check():
    """An ExecStartPre= refusal (#87, #279) leaves the main process's status at 0."""
    assert "ExecStartPre=" in ns.exit_meaning("0", "exit-code", {})


PRE_START_LINE = "usa-wa-backup.service: Control process exited, code=exited, status=1/FAILURE"
"""systemd's line when an ExecStartPre= check fails (probed on a transient unit)."""


def test_pre_start_failure_reads_the_control_process_status():
    assert ns.pre_start_failure(["Starting x...", PRE_START_LINE]) == "status=1/FAILURE"
    assert ns.pre_start_failure(["Main process exited, code=exited, status=4/NOPERMISSION"]) == ""


def test_a_pre_start_failure_is_named_whatever_the_main_status_says():
    """The journal states it; the main process's status is not evidence either way."""
    _subject, body = _render([PRE_START_LINE], unit="usa-wa-backup.service", code="4")
    assert body.splitlines()[0] == (
        "Exit 4: the main process never ran: an ExecStartPre= check failed with "
        "status=1/FAILURE (an off-main checkout, #87, or venv integrity, #279)"
    )


def test_main_refuses_the_wrong_argument_count(capsys):
    assert ns.main(["usa-wa-backup.service"]) == 2
    assert "usage:" in capsys.readouterr().err


def test_exit_meaning_of_an_unknown_code_says_so():
    assert ns.exit_meaning("77", "exit-code", {}) == "no meaning recorded for this code"


# --- run history -------------------------------------------------------------


def test_history_counts_failures_back_to_the_last_success():
    lines = _history(
        (FAILURE, 3_000_000, CURRENT),
        (FAILURE, 2_000_000, "b"),
        (SUCCESS, 1_000_000, "c"),
        (FAILURE, 500_000, "d"),
    )
    history = ns.run_history(lines, CURRENT)
    assert history.consecutive_failures == 2
    assert history.last_success == "1970-01-01T00:00:01Z"


def test_history_counts_the_current_failure_before_journald_stores_it():
    """journald ingests systemd's record asynchronously; the handler may read first."""
    lines = _history((FAILURE, 2_000_000, "b"), (SUCCESS, 1_000_000, "c"))
    assert ns.run_history(lines, CURRENT).consecutive_failures == 2


def test_history_with_no_success_in_retention():
    history = ns.run_history(_history((FAILURE, 2_000_000, CURRENT)), CURRENT)
    assert (history.consecutive_failures, history.last_success) == (1, None)


# --- the rendered summary ----------------------------------------------------


def _render(
    messages, *, unit, code, result="exit-code", unit_text="", history=(), timer="", next_run=""
):
    return ns.render(
        ns.Facts(
            unit=unit,
            exit_code=code,
            result=result,
            invocation=CURRENT,
            messages=messages,
            unit_text=unit_text,
            history=list(history),
            timer=timer,
            next_run=next_run,
        )
    )


def test_pipeline_subject_names_the_failed_stage_and_its_integrity_failure(pipeline):
    subject, _body = _render(pipeline, unit="usa-wa-pipeline.service", code="1")
    assert subject == "pipeline: registry_coverage failed — unregistered_roles=2 (exit 1)"


def test_caucus_subject_names_the_degraded_job_and_the_unreadable_source(caucus):
    subject, _body = _render(caucus, unit="usa-wa-caucus-coc-recheck.service", code="4")
    assert subject.startswith(
        "caucus-coc-recheck: caucus-coc-raw-harvest degraded — caucus_coc_unreadable caucus=hrc"
    )
    assert "503 Service Unavailable" in subject
    assert subject.endswith("(exit 4)")
    assert len(subject) <= ns.SUBJECT_WIDTH


def test_body_says_publish_already_succeeded(pipeline):
    _subject, body = _render(pipeline, unit="usa-wa-pipeline.service", code="1")
    stages = body.split("Stages", 1)[1]
    assert "ok       dataset-publish" in stages
    assert "ok       serving-load" in stages
    assert "FAILED   registry-coverage" in stages


def test_body_explains_the_exit_code_from_the_unit(caucus):
    _subject, body = _render(
        caucus, unit="usa-wa-caucus-coc-recheck.service", code="4", unit_text=CAUCUS_UNIT_TEXT
    )
    assert "Exit 4: degraded: a caucus vanished or is unreadable" in body


def test_body_gives_history_next_run_and_where_to_look(caucus):
    _subject, body = _render(
        caucus,
        unit="usa-wa-caucus-coc-recheck.service",
        code="4",
        unit_text=CAUCUS_UNIT_TEXT,
        history=_history((FAILURE, 3_000_000, CURRENT), (SUCCESS, 2_000_000, "b")),
        timer="usa-wa-caucus-coc-recheck.timer",
        next_run="Wed 2026-12-02 09:41:07 UTC",
    )
    assert "Last success: 1970-01-01T00:00:02Z (1 consecutive failure)" in body
    assert "Next run: Wed 2026-12-02 09:41:07 UTC (usa-wa-caucus-coc-recheck.timer)" in body
    assert "docs/COMMANDS-CAUCUS.md" in body
    assert "https://github.com/CannObserv/usa-wa/issues/647" in body
    assert "journalctl _SYSTEMD_INVOCATION_ID=edf343934c9543f0ac02bf09db343813 --no-pager" in body


def test_body_of_a_unit_with_no_timer_says_it_needs_a_rerun():
    _subject, body = _render([], unit="usa-wa-migrate.service", code="1")
    assert "Next run: none, not timer-driven: sudo systemctl restart usa-wa-migrate.service" in body


def test_body_lines_are_bounded(pipeline):
    _subject, body = _render(pipeline, unit="usa-wa-pipeline.service", code="1")
    assert max(len(line) for line in body.splitlines()) <= ns.LINE_WIDTH


def test_control_characters_never_reach_the_email():
    """Upstream error text can carry ANSI escapes or a stray CR; mail clients show garbage."""
    record = json.dumps(
        {"level": "ERROR", "logger": "x", "message": "boom", "detail": "\x1b[31mred\x1b[0m\rok\x07"}
    )
    subject, body = _render([record], unit="usa-wa-backup.service", code="1")
    for text in (subject, body):
        assert not any(ord(ch) < 32 and ch != "\n" for ch in text), repr(text)


def test_a_run_with_nothing_parseable_still_renders():
    subject, body = _render([], unit="usa-wa-backup.service", code="1")
    assert subject == "backup: failed (exit 1)"
    assert "Exit 1:" in body


def test_subject_carries_a_non_exit_code_result():
    subject, _body = _render([], unit="usa-wa-backup.service", code="15", result="timeout")
    assert subject == "backup: failed (exit 15, timeout)"


# --- gathering ---------------------------------------------------------------


def test_gather_shares_one_deadline_so_a_slow_command_costs_only_its_own_context(monkeypatch):
    """The shell kills the summary at 8 s; per-command timeouts must not add up past that."""
    clock = {"now": 0.0}
    timeouts: list[float] = []

    def slow_run(command, *, timeout, **_kwargs):
        timeouts.append(timeout)
        clock["now"] += 4.0
        return subprocess.CompletedProcess(command, 0, stdout="", stderr="")

    monkeypatch.setattr(ns.time, "monotonic", lambda: clock["now"])
    monkeypatch.setattr(ns.subprocess, "run", slow_run)
    facts = ns.gather("usa-wa-backup.service", "1", "exit-code", CURRENT)
    assert timeouts == [ns.GATHER_BUDGET_S, ns.GATHER_BUDGET_S - 4.0]
    assert ns.GATHER_BUDGET_S < 8, "must finish inside notify-failure.sh's `timeout 8`"
    assert ns.render(facts)[0] == "backup: failed (exit 1)"
