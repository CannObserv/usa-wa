"""The lock audit reports and never fails (#499).

``scripts/audit-lock.sh`` runs ``uv audit --frozen`` against ``uv.lock``;
``scripts/pre-ship.sh`` runs it before handing off to the gate. The update
mechanism itself is Dependabot, weekly and grouped (``.github/dependabot.yml``):
this report is what shows a disclosure between its runs.

**Report-only is the contract.** A gate that failed on a finding would block
every unrelated ship on someone else's disclosure date (CannObserv/broker#86,
#79). So every exit is 0. A finding prints a ``WARNING:`` line, and an audit
that could not run gets its own wording, so it never reads as clean.

Ported from broker's ``scripts/audit_lock.sh``. Its GitHub Actions branch came
with ``.github/workflows/audit.yml`` (#726, owner 2026-12-14): under Actions a
finding is a warning annotation and the audit text goes to the job summary,
never red. The weekly run reads the lock nobody touched, since disclosures
arrive without commits. The script runs here against a fake ``uv`` on
``PATH``, so nothing reaches OSV.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest
import yaml

SCRIPT = Path(__file__).parent.parent / "audit-lock.sh"  # scripts/tests/ → scripts/
REPO = SCRIPT.parent.parent
WORKFLOW = REPO / ".github" / "workflows" / "audit.yml"
CI = REPO / ".github" / "workflows" / "ci.yml"


def _run(tmp_path: Path, uv_exit: int, uv_output: str = "", extra_env: dict | None = None):
    """Run the script with a fake ``uv`` that records its argv, prints
    ``uv_output`` and exits ``uv_exit``."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    argv_file = tmp_path / "argv"
    (tmp_path / "output").write_text(uv_output)
    fake = bin_dir / "uv"
    fake.write_text(
        "#!/usr/bin/env bash\n"
        f'printf "%s\\n" "$@" > "{argv_file}"\n'
        f'cat "{tmp_path / "output"}"\n'
        f"exit {uv_exit}\n"
    )
    fake.chmod(0o755)
    env = {"PATH": f"{bin_dir}:{os.environ['PATH']}", "HOME": str(tmp_path), **(extra_env or {})}
    result = subprocess.run(
        ["bash", str(SCRIPT)], env=env, capture_output=True, text=True, timeout=30
    )
    argv = argv_file.read_text().split() if argv_file.exists() else []
    return result, argv


@pytest.mark.parametrize("uv_exit", [0, 1, 2, 127])
def test_every_exit_is_zero(tmp_path, uv_exit):
    """Whatever uv says, pre-ship carries on: report-only."""
    result, _ = _run(tmp_path, uv_exit)
    assert result.returncode == 0, result.stderr


def test_audits_the_lock_without_relocking(tmp_path):
    """``--frozen`` reads ``uv.lock`` as committed: the report describes the
    lock being shipped, not one re-resolved on the spot."""
    _, argv = _run(tmp_path, 0)
    assert argv[:2] == ["audit", "--frozen"]


def test_names_the_preview_feature_this_uv_knows(tmp_path):
    """``uv audit`` is a preview command. uv 0.11 calls the feature ``audit``;
    broker's ``audit-command`` is an unknown flag here and exits 2, which would
    make every run read "did not run"."""
    _, argv = _run(tmp_path, 0)
    assert argv[argv.index("--preview-features") + 1] == "audit"


def test_clean_lock_raises_no_warning(tmp_path):
    result, _ = _run(tmp_path, 0, "Found no known vulnerabilities\n")
    assert "WARNING" not in result.stdout + result.stderr
    assert "Found no known vulnerabilities" in result.stdout


def test_finding_prints_the_audit_and_a_warning(tmp_path):
    out = "- PYSEC-2026-4175: urllib3: HTTPS proxy TLS configuration\n"
    result, _ = _run(tmp_path, 1, out)
    assert "PYSEC-2026-4175" in result.stdout
    assert "WARNING: uv.lock advisories" in result.stderr


@pytest.mark.parametrize("uv_exit", [2, 127])
def test_an_audit_that_did_not_run_never_reads_as_clean(tmp_path, uv_exit):
    """uv exits 1 for findings and 2 for an error: an outage at OSV, or a
    changed flag on an experimental command. A missing uv exits 127."""
    result, _ = _run(tmp_path, uv_exit)
    assert "WARNING: uv audit did not run" in result.stderr
    assert f"exited {uv_exit}" in result.stderr
    assert "uv.lock advisories" not in result.stderr


def test_the_warning_names_the_remedy_that_moves_a_transitive_package(tmp_path):
    """Dependabot's grouped uv PR targets direct dependencies only
    (dependabot-core#14073): 34 of #499's 43 advisories sat in transitive ones
    (starlette, urllib3, mako, virtualenv). It still moves transitive ones as a
    side effect (#526: 22 moved against 12 named), just never for an advisory,
    so the warning says "targets", not "moves" (#530). It names
    ``uv lock --upgrade-package`` and never promises the weekly PR carries it."""
    result, _ = _run(tmp_path, 1, "- PYSEC-2026-4175: urllib3\n")
    assert "uv lock --upgrade-package <name>" in result.stderr
    assert "targets direct dependencies only" in result.stderr
    assert "moves direct dependencies" not in result.stderr
    assert "carry it" not in result.stderr


def _actions(tmp_path: Path, uv_exit: int, uv_output: str = ""):
    summary = tmp_path / "summary.md"
    env = {"GITHUB_ACTIONS": "true", "GITHUB_STEP_SUMMARY": str(summary)}
    result, _ = _run(tmp_path, uv_exit, uv_output, env)
    return result, summary.read_text() if summary.exists() else ""


@pytest.mark.parametrize("uv_exit", [0, 1, 2])
def test_under_actions_every_exit_is_zero_and_the_audit_reaches_the_summary(tmp_path, uv_exit):
    result, summary = _actions(tmp_path, uv_exit, "- PYSEC-2026-4175: urllib3\n")
    assert result.returncode == 0, result.stderr
    assert f"exit {uv_exit}" in summary
    assert "PYSEC-2026-4175" in summary


def test_under_actions_a_finding_is_a_warning_annotation(tmp_path):
    result, _ = _actions(tmp_path, 1, "- PYSEC-2026-4175: urllib3\n")
    assert "::warning title=uv.lock advisories::" in result.stdout
    assert "uv lock --upgrade-package <name>" in result.stdout
    assert "::error" not in result.stdout


def test_under_actions_an_audit_that_did_not_run_is_its_own_annotation(tmp_path):
    result, _ = _actions(tmp_path, 2)
    assert "::warning title=uv audit did not run::" in result.stdout
    assert "uv.lock advisories" not in result.stdout


def test_under_actions_a_clean_lock_raises_no_annotation(tmp_path):
    result, _ = _actions(tmp_path, 0, "Found no known vulnerabilities\n")
    assert "::warning" not in result.stdout


def test_under_actions_osv_text_cannot_issue_a_workflow_command(tmp_path):
    """The audit text is OSV's: a line of it starting ``::`` would be read as a
    workflow command, so the stdout copy sits between stop-commands and a
    random resume token."""
    result, _ = _actions(tmp_path, 1, "::error::injected\n")
    lines = result.stdout.splitlines()
    stop = next(i for i, line in enumerate(lines) if line.startswith("::stop-commands::"))
    token = lines[stop].removeprefix("::stop-commands::")
    assert len(token) == 32
    resume = lines.index(f"::{token}::")
    assert stop < lines.index("::error::injected") < resume


def _workflow() -> dict:
    assert WORKFLOW.is_file(), f"{WORKFLOW.relative_to(REPO)} is missing"
    return yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))


def test_the_audit_workflow_runs_on_changes_and_weekly_on_the_untouched_lock():
    workflow = _workflow()
    triggers = workflow.get("on", workflow.get(True))
    assert set(triggers) == {"push", "pull_request", "schedule", "workflow_dispatch"}
    assert triggers["push"] == {"branches": ["main"]}
    assert triggers["pull_request"] == {"branches": ["main"]}
    (cron,) = (entry["cron"] for entry in triggers["schedule"])
    assert cron.split()[2:4] == ["*", "*"] and cron.split()[4] != "*", "weekly"


def test_the_weekly_run_has_its_own_concurrency_group():
    """GitHub keeps one pending run per group and cancels the older, whatever
    cancel-in-progress says: a push to main sharing the schedule's group could
    cancel the one run that reads the untouched lock."""
    concurrency = _workflow()["concurrency"]
    assert "'schedule'" in concurrency["group"] and "'dispatch'" in concurrency["group"]
    assert concurrency["cancel-in-progress"] == "${{ github.event_name == 'pull_request' }}"


def test_the_audit_workflow_is_report_only_bounded_and_read_only():
    workflow = _workflow()
    assert workflow["permissions"] == {"contents": "read"}
    assert "secrets." not in WORKFLOW.read_text(encoding="utf-8")
    (job,) = workflow["jobs"].values()
    assert job["runs-on"] == "ubuntu-24.04"
    assert job["timeout-minutes"]
    runs = [" ".join(str(step["run"]).split()) for step in job["steps"] if "run" in step]
    assert runs == ["bash scripts/audit-lock.sh"]


def test_the_audit_workflow_runs_the_uv_ci_pins():
    """One uv for the repo: the host's, as ci.yml pins it (test_gate_workflow)."""

    def setup_uv(path: Path) -> set[str]:
        jobs = yaml.safe_load(path.read_text(encoding="utf-8"))["jobs"].values()
        return {
            str(step.get("with", {}).get("version"))
            for job in jobs
            for step in job["steps"]
            if str(step.get("uses", "")).startswith("astral-sh/setup-uv@")
        }

    assert setup_uv(WORKFLOW) == setup_uv(CI)
