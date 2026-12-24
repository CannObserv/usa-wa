"""Tests for scripts/pipeline-nightly.sh — the nightly #302 chain's closing report (#331).

The #49 alert email carries only the unit's last 25 journal lines, and the chain
prints about 1,300: on the 2026-09-24 run the three harvesters' ``job_finished``
summaries sat at lines 3, 12 and 27. A failed stage's own summary line — the
counters ``JobFailure`` exists to keep — never reached the email (#331 CR 5). The
script therefore restates each failed stage's last stdout line at the very end.

Every test runs the real script against a stub ``uv`` in a tmp root, through the
two test seams. The seams are checked before anything runs: without them the
script ``cd``s to the primary checkout and runs ``/usr/local/bin/uv`` — the real
harvests, build and publish.
"""

from __future__ import annotations

import importlib.util
import os
import socket
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).parent.parent / "pipeline-nightly.sh"  # scripts/tests/ → scripts/

ALERT_TAIL = 25
"""Lines of journal ``scripts/notify-failure.sh`` puts in the email."""

#: The #661 split, as the stub names each stage: the build the registrar reads, its gate,
#: then the conformed build that reads the registry, and its gate.
DBT_INPUTS = "dbt:registrar_inputs"
GATE_INPUTS = "usa_wa_pipeline.build_warnings:registrar_inputs"
DBT_CONFORMED = "dbt:conformed"
GATE_CONFORMED = "usa_wa_pipeline.build_warnings:conformed"

NOTIFY_SUMMARY = Path(__file__).parent.parent / "notify_summary.py"

STUB_UV = r"""#!/usr/bin/env bash
# Stub `uv`: names the stage from its argv, logs, then succeeds or fails on cue.
stage=""
args=("$@")
for i in "${!args[@]}"; do
  if [ "${args[$i]}" = "-m" ]; then stage="${args[$((i + 1))]}"; break; fi
  if [ "${args[$i]}" = "dbt" ]; then stage="dbt"; break; fi
done
# #661: two dbt builds and two gates a night — name each by its selector or tier.
for i in "${!args[@]}"; do
  case "${args[$i]}" in --selector|--tier) stage="$stage:${args[$((i + 1))]}"; break ;; esac
done
case " ${STUB_SILENT:-} " in *" $stage "*) exit 1 ;; esac
echo "stub-argv $stage $*"
echo "stub-log $stage"
for _ in $(seq 1 "${STUB_NOISE:-0}"); do echo "stub-noise $stage"; done
case " ${STUB_FAIL:-} " in
  *" $stage "*) echo "job=$stage outcome=failed fetched=3"; exit "${STUB_RC:-1}" ;;
esac
case " ${STUB_COLOR:-} " in
  *" $stage "*) printf '\033[0m08:06:34  \033[31mDone. PASS=110 ERROR=1\033[0m\n'; exit 1 ;;
esac
case " ${STUB_NO_NEWLINE:-} " in
  *" $stage "*) printf 'job=%s outcome=failed fetched=5' "$stage"; exit 1 ;;
esac
echo "job=$stage outcome=ok"
"""


def _refuse_without_seams() -> None:
    """Never run the real chain: the seams must exist before the script is executed."""
    text = SCRIPT.read_text()
    for seam in ('"${PIPELINE_NIGHTLY_ROOT:-', '"${PIPELINE_NIGHTLY_UV:-'):
        if seam not in text:
            pytest.fail(f"{SCRIPT.name} does not honour {seam}…}} — refusing to run it")


@pytest.fixture
def run_nightly(tmp_path):
    """Run the script with a stub ``uv``; return (exit code, journal-ordered lines).

    stderr is merged into stdout, the order the journal records them in, so the
    returned tail is what the alert email would carry.
    """
    _refuse_without_seams()
    stub = tmp_path / "uv"
    stub.write_text(STUB_UV)
    stub.chmod(0o755)

    def _run(*, journal_socket: bool = False, **stub_env: str) -> tuple[int, list[str]]:
        env = {
            "PATH": "/usr/bin:/bin",
            "HOME": str(tmp_path),
            "PIPELINE_NIGHTLY_ROOT": str(tmp_path),
            "PIPELINE_NIGHTLY_UV": str(stub),
            **stub_env,
        }
        if not journal_socket:
            proc = subprocess.run(
                ["bash", str(SCRIPT)],
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                timeout=60,
                check=False,
            )
            return proc.returncode, proc.stdout.splitlines()
        # Under systemd both streams are a socket to journald, not a pipe — and a
        # socket, unlike a pipe, cannot be reopened through /dev/stdout (ENXIO).
        reader, writer = socket.socketpair()
        with reader, writer:
            proc = subprocess.run(
                ["bash", str(SCRIPT)],
                env=env,
                stdout=writer.fileno(),
                stderr=writer.fileno(),
                timeout=60,
                check=False,
            )
            writer.shutdown(socket.SHUT_WR)
            chunks = iter(lambda: reader.recv(65536), b"")
            return proc.returncode, b"".join(chunks).decode().splitlines()

    return _run


def test_a_clean_night_exits_zero_and_restates_nothing(run_nightly):
    code, lines = run_nightly()

    assert code == 0
    assert not [line for line in lines if "failed stage" in line]


def test_every_stage_still_streams_its_output(run_nightly):
    """The capture is a copy: each stage's output still reaches the journal."""
    _, lines = run_nightly(STUB_FAIL="usa_wa_pipeline.publish")

    assert "stub-log usa_wa_adapter_legislature.raw_harvest" in lines
    assert "job=usa_wa_adapter_sos.raw_harvest outcome=ok" in lines
    assert "stub-log usa_wa_pipeline.parity_citations" in lines


def test_a_failed_harvest_reaches_the_alert_tail(run_nightly):
    """The #331 case: a harvest fails first, hundreds of lines precede the end,
    and its summary — counters included — is still in the email."""
    code, lines = run_nightly(STUB_FAIL="usa_wa_adapter_legislature.raw_harvest", STUB_NOISE="200")

    assert code == 1
    tail = "\n".join(lines[-ALERT_TAIL:])
    assert (
        "usa_wa_adapter_legislature.raw_harvest (exit 1): "
        "job=usa_wa_adapter_legislature.raw_harvest outcome=failed fetched=3"
    ) in tail
    assert "pipeline-nightly: 1 stage(s) failed" in tail


def test_each_failed_stage_is_restated_with_its_own_exit_code(run_nightly):
    code, lines = run_nightly(
        STUB_FAIL="usa_wa_adapter_pdc.raw_harvest usa_wa_pipeline.registrar", STUB_RC="4"
    )

    assert code == 1
    restated = [line for line in lines if "failed stage" in line]
    assert len(restated) == 2
    assert "usa_wa_adapter_pdc.raw_harvest (exit 4)" in restated[0]
    assert "usa_wa_pipeline.registrar (exit 4)" in restated[1]


def test_a_build_abort_still_restates_the_failures_before_it(run_nightly):
    """A failed build aborts the chain — the harvest failures that preceded it
    (and likely caused it) must not be dropped by the early exit."""
    code, lines = run_nightly(
        STUB_FAIL=f"usa_wa_adapter_sos.raw_harvest {DBT_INPUTS}", STUB_NOISE="200"
    )

    assert code == 1
    assert "stub-log usa_wa_pipeline.registrar" not in lines
    tail = "\n".join(lines[-ALERT_TAIL:])
    assert "usa_wa_adapter_sos.raw_harvest (exit 1): job=usa_wa_adapter_sos" in tail
    assert f"dbt build registrar_inputs (exit 1): job={DBT_INPUTS} outcome=failed" in tail


def test_a_stage_with_no_stdout_is_still_named(run_nightly):
    """A crash before the harness prints its summary (an import error) leaves
    nothing on stdout; the stage is named anyway."""
    code, lines = run_nightly(STUB_SILENT="usa_wa_pipeline.publish")

    assert code == 1
    assert any("usa_wa_pipeline.publish (exit 1): (no summary on stdout)" in line for line in lines)


def test_the_closing_report_survives_stdout_on_the_journal_socket(run_nightly):
    """The capture must never open ``/dev/stdout`` or ``/dev/fd/N``: on the journal
    socket that is ENXIO, and a pipe — what the other tests use — would hide it."""
    code, lines = run_nightly(journal_socket=True, STUB_FAIL="usa_wa_adapter_pdc.raw_harvest")

    assert code == 1
    assert "job=usa_wa_adapter_pdc.raw_harvest outcome=failed fetched=3" in lines
    assert not [line for line in lines if "No such device or address" in line]
    assert lines[-1].startswith("pipeline-nightly: failed stage: usa_wa_adapter_pdc.raw_harvest")


def test_the_capture_needs_no_disk(run_nightly, tmp_path):
    """CR 8: on a disk-full night — the CR 1 case, and ``/tmp`` shares ``/`` with the
    raw store — a file-backed capture either claims "no summary" or restates a stale
    line. The capture is in memory, so an unusable ``TMPDIR`` changes nothing."""
    code, lines = run_nightly(
        STUB_FAIL="usa_wa_adapter_pdc.raw_harvest", TMPDIR=str(tmp_path / "does-not-exist")
    )

    assert code == 1
    assert (
        "pipeline-nightly: failed stage: usa_wa_adapter_pdc.raw_harvest (exit 1): "
        "job=usa_wa_adapter_pdc.raw_harvest outcome=failed fetched=3"
    ) in lines


def test_a_last_line_without_a_newline_is_still_captured(run_nightly):
    code, lines = run_nightly(STUB_NO_NEWLINE="usa_wa_pipeline.publish")

    assert code == 1
    assert (
        "pipeline-nightly: failed stage: usa_wa_pipeline.publish (exit 1): "
        "job=usa_wa_pipeline.publish outcome=failed fetched=5"
    ) in lines


def test_a_colored_summary_is_restated_as_plain_text(run_nightly):
    """CR 9: dbt colors its output off a TTY too — its real last line is
    ``ESC[0m08:06:34  Done. PASS=…`` — and journalctl hands the escapes to the
    email raw. The restatement strips them; the stage's own lines are untouched."""
    code, lines = run_nightly(STUB_COLOR=DBT_INPUTS)

    assert code == 1
    assert lines[-1] == (
        "pipeline-nightly: failed stage: dbt build registrar_inputs (exit 1): "
        "08:06:34  Done. PASS=110 ERROR=1"
    )
    assert "\x1b[31mDone." in "\n".join(lines[:-1])


def test_the_seams_default_to_the_production_paths():
    """Unset, the script runs exactly what it ran before the seams existed."""
    text = SCRIPT.read_text()
    assert '"${PIPELINE_NIGHTLY_ROOT:-/home/exedev/usa-wa}"' in text
    assert '"${PIPELINE_NIGHTLY_UV:-/usr/local/bin/uv run --frozen --no-sync}"' in text
    assert os.access(SCRIPT, os.X_OK)


def test_registry_coverage_runs_after_the_registrar_and_is_counted(run_nightly):
    """#412 PR B: the post-registrar probe runs where the parity probes run.
    After the registrar, so a first-seen identity it just registered reads as
    bound; its failure is counted like theirs, never an abort."""
    code, lines = run_nightly(STUB_FAIL="usa_wa_pipeline.registry_coverage")

    assert code == 1
    order = [line for line in lines if line.startswith("stub-log usa_wa_pipeline.")]
    assert order.index("stub-log usa_wa_pipeline.registrar") < order.index(
        "stub-log usa_wa_pipeline.registry_coverage"
    )
    assert "stub-log usa_wa_pipeline.parity_citations" in lines
    assert any("failed stage: usa_wa_pipeline.registry_coverage (exit 1)" in line for line in lines)


def test_the_chamber_move_probe_runs_last_and_is_counted(run_nightly):
    """#518: a guard over the operator events, not over what publishes. Last in the
    probe loop, after publish, so a hit alerts and never holds a publish back."""
    code, lines = run_nightly(STUB_FAIL="usa_wa_pipeline.chamber_move_departures")

    assert code == 1
    stages = [line.removeprefix("stub-log ") for line in lines if line.startswith("stub-log ")]
    assert stages[-1] == "usa_wa_pipeline.chamber_move_departures"
    assert stages.index("usa_wa_pipeline.publish") < stages.index(
        "usa_wa_pipeline.chamber_move_departures"
    )
    assert any(
        "failed stage: usa_wa_pipeline.chamber_move_departures (exit 1)" in line for line in lines
    )


def test_the_datasets_size_is_measured_after_publish_and_counted(run_nightly):
    """#670: past its limit the tree wants an operator, and nothing is wrong with what
    published. So it is counted, and every probe after it still runs."""
    code, lines = run_nightly(STUB_FAIL="usa_wa_pipeline.datasets_size", STUB_RC="4")

    assert code == 1
    stages = _stages(lines)
    assert stages.index("usa_wa_pipeline.publish") < stages.index("usa_wa_pipeline.datasets_size")
    assert stages[-1] == "usa_wa_pipeline.chamber_move_departures"
    assert any("failed stage: usa_wa_pipeline.datasets_size (exit 4)" in line for line in lines)


def test_the_multi_person_folds_probe_runs_after_publish_and_is_counted(run_nightly):
    """#548: a roster identity holding two people. In the probe loop, after publish,
    so a hit emails the operator and never holds the catalog back."""
    code, lines = run_nightly(STUB_FAIL="usa_wa_pipeline.multi_person_folds")

    assert code == 1
    stages = [line.removeprefix("stub-log ") for line in lines if line.startswith("stub-log ")]
    assert stages.index("usa_wa_pipeline.publish") < stages.index(
        "usa_wa_pipeline.multi_person_folds"
    )
    assert "usa_wa_pipeline.chamber_move_departures" in stages
    assert any(
        "failed stage: usa_wa_pipeline.multi_person_folds (exit 1)" in line for line in lines
    )


@pytest.mark.parametrize(
    ("build", "gate", "label"),
    [
        (DBT_INPUTS, GATE_INPUTS, "usa_wa_pipeline.build_warnings registrar_inputs"),
        (DBT_CONFORMED, GATE_CONFORMED, "usa_wa_pipeline.build_warnings conformed"),
    ],
)
def test_a_dbt_warning_is_counted_after_its_build_and_publish_still_runs(
    run_nightly, build, gate, label
):
    """#412 PR E: a dbt ``warn`` never changes ``dbt build``'s exit code, so the chain
    gates it as its own stage. Right after each build (#661: #637's stale-entry warns
    run in the conformed one), counted and never an abort: a vacancy is news, not a
    defect, so the registrar and publish still run."""
    code, lines = run_nightly(STUB_FAIL=gate)

    assert code == 1
    stages = _stages(lines)
    assert stages.index(build) + 1 == stages.index(gate)
    assert {"usa_wa_pipeline.registrar", "usa_wa_pipeline.publish"} <= set(stages)
    assert any(f"failed stage: {label} (exit 1)" in line for line in lines)


def test_the_registrar_runs_between_the_two_builds(run_nightly):
    """#661: the conformed models read the registry live, so a registrar after the whole
    build left a first-seen identity headless for one night. It now runs after the build
    it reads (staging and matching) and before the build that reads the registry."""
    code, lines = run_nightly()

    assert code == 0
    stages = _stages(lines)
    chain = [
        "usa_wa_pipeline.text_receipt",
        DBT_INPUTS,
        GATE_INPUTS,
        "usa_wa_pipeline.registrar",
        DBT_CONFORMED,
        GATE_CONFORMED,
        "usa_wa_pipeline.publish",
    ]
    assert [stage for stage in stages if stage in chain] == chain
    assert "dbt" not in stages  # no unselected build left over


def test_a_refused_text_receipt_is_counted_and_the_night_still_publishes(run_nightly):
    """#748, spec § The receipt: a bad receipt reports the night degraded after publishing;
    the build reads the last good copy, so it holds nothing back."""
    code, lines = run_nightly(STUB_FAIL="usa_wa_pipeline.text_receipt", STUB_RC="4")

    assert code == 1
    stages = _stages(lines)
    assert stages.index("usa_wa_pipeline.text_receipt") < stages.index(DBT_INPUTS)
    assert "usa_wa_pipeline.publish" in stages
    assert any("failed stage: usa_wa_pipeline.text_receipt (exit 4)" in line for line in lines)
    assert "--db data/pipeline.duckdb" in _argv(lines, "usa_wa_pipeline.text_receipt")
    # Exit 4 has two causes, and the operator's repair differs (CR 13).
    assert any("text receipt refused, or a text run unreadable" in line for line in lines)


def test_a_failed_registrar_inputs_build_never_reaches_the_registrar(run_nightly):
    """The header's invariant, narrowed by #661: a failed staging/matching build never
    reaches the registrar, so nothing is minted from a half-built input."""
    code, lines = run_nightly(STUB_FAIL=DBT_INPUTS)

    assert code == 1
    stages = _stages(lines)
    for later in ("usa_wa_pipeline.registrar", DBT_CONFORMED, "usa_wa_pipeline.publish"):
        assert later not in stages
    assert (
        "pipeline-nightly: dbt build registrar_inputs failed — aborting before registrar/publish"
        in lines
    )


def test_a_failed_conformed_build_aborts_before_publish(run_nightly):
    """Owner, 2026-12-02: a failed conformed build aborts before publish, as a failed
    build did before #661. The registrar has already run — its mints stand, unpublished
    until the next good night — and its own failure is restated beside the build's."""
    code, lines = run_nightly(
        STUB_FAIL=f"usa_wa_pipeline.registrar {DBT_CONFORMED}", STUB_RC="4", STUB_NOISE="200"
    )

    assert code == 1
    stages = _stages(lines)
    assert "usa_wa_pipeline.registrar" in stages
    for later in (GATE_CONFORMED, "usa_wa_pipeline.publish", "usa_wa_api.serving.load"):
        assert later not in stages
    assert "usa_wa_pipeline.registry_coverage" not in stages
    tail = "\n".join(lines[-ALERT_TAIL:])
    assert "pipeline-nightly: dbt build conformed failed — aborting before publish" in tail
    assert "failed stage: usa_wa_pipeline.registrar (exit 4)" in tail
    assert f"failed stage: dbt build conformed (exit 4): job={DBT_CONFORMED} outcome=failed" in tail


def test_each_build_is_gated_against_its_own_run_results(run_nightly):
    """#661 pre-flight 3: both builds once wrote one ``run_results.json``, so the second
    would have hidden the first. The first build writes its own target dir; the conformed
    one keeps ``data/target``, whose full-project manifest publish reads lineage from."""
    _code, lines = run_nightly()

    data = "/home/exedev/usa-wa/data"
    inputs = _argv(lines, DBT_INPUTS)
    assert f"--target-path {data}/target-registrar-inputs " in inputs
    assert "--selector registrar_inputs" in inputs
    gate = _argv(lines, GATE_INPUTS)
    assert f"--run-results {data}/target-registrar-inputs/run_results.json" in gate
    conformed = _argv(lines, DBT_CONFORMED)
    assert f"--target-path {data}/target " in conformed
    assert "--selector conformed" in conformed
    assert f"--run-results {data}/target/run_results.json" in _argv(lines, GATE_CONFORMED)
    assert f"--manifest {data}/target/manifest.json" in _argv(lines, "usa_wa_pipeline.publish")


def test_two_failed_gates_read_as_two_stages_in_the_email(run_nightly):
    """#656's headline names a stage by the text after its last dot: one shared label
    would have read ``2 stages failed: build_warnings, build_warnings``."""
    spec = importlib.util.spec_from_file_location("notify_summary", NOTIFY_SUMMARY)
    notify = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(notify)
    code, lines = run_nightly(STUB_FAIL=f"{GATE_INPUTS} {GATE_CONFORMED}")

    assert code == 1
    names = [notify._stage_name(stage) for stage in notify.failed_stages(lines)]
    assert names == ["build_warnings registrar_inputs", "build_warnings conformed"]


def test_the_oracle_backed_probes_are_retired(run_nightly):
    """#412 PR E: the canonical refreshes stop, so a probe comparing against canonical
    would compare against a frozen tier. The two probes that need no oracle stay."""
    _, lines = run_nightly()

    stages = {line.removeprefix("stub-log ") for line in lines if line.startswith("stub-log ")}
    for retired in ("parity_wsl", "parity_pdc", "parity_registry", "parity_spans"):
        assert f"usa_wa_pipeline.{retired}" not in stages
    assert {"usa_wa_pipeline.registry_coverage", "usa_wa_pipeline.parity_citations"} <= stages


def test_coverage_seed_runs_after_the_serving_load_and_is_counted(run_nightly):
    """#412 PR E CR 1: the refreshes that reconciled ``source_coverage`` are disabled, so
    the nightly does it. Counted, like every stage after the build."""
    code, lines = run_nightly(STUB_FAIL="usa_wa_pipeline.coverage_seed")

    assert code == 1
    stages = [line.removeprefix("stub-log ") for line in lines if line.startswith("stub-log ")]
    assert stages.index("usa_wa_api.serving.load") < stages.index("usa_wa_pipeline.coverage_seed")
    assert "usa_wa_pipeline.parity_citations" in stages
    assert any("failed stage: usa_wa_pipeline.coverage_seed (exit 1)" in line for line in lines)


# --- the #135 rollover rehearsal ---------------------------------------------

#: The three stages that write state other than the scratch roots: the registry, the
#: API's serving tables, and ``/sources``. A rehearsal never runs them.
SHARED_STATE_WRITERS = (
    "usa_wa_pipeline.registrar",
    "usa_wa_api.serving.load",
    "usa_wa_pipeline.coverage_seed",
)
HARVESTS = (
    "usa_wa_adapter_legislature.raw_harvest",
    # #28: legislation, its own job beside the roster harvest
    "usa_wa_adapter_legislature.legislation.raw_harvest",
    # #719: amendments, their own job after legislation
    "usa_wa_adapter_legislature.amendments.raw_harvest",
    "usa_wa_adapter_pdc.raw_harvest",
    "usa_wa_adapter_sos.raw_harvest",
    # #695: the day-one Journals, nightly
    "usa_wa_adapter_legislature.leg_documents.raw_harvest",
    # #761: the RCW and WAC refresh, last
    "usa_wa_adapter_legislature.ocrfiles.raw_harvest",
)


@pytest.fixture
def scratch(tmp_path_factory):
    """A rehearsal's scratch dir — outside the checkout, as the script requires — and the
    environment that points every root into it."""
    root = tmp_path_factory.mktemp("rehearsal")
    return root, {
        "PIPELINE_NIGHTLY_REHEARSAL": str(root),
        "USA_WA_RAW_ROOT": str(root / "raw"),
        "USA_WA_PIPELINE_DB": str(root / "pipeline.duckdb"),
        "USA_WA_DATASETS_ROOT": str(root / "datasets"),
        "USA_WA_JOB_LEDGER": "0",
    }


def _stages(lines: list[str]) -> list[str]:
    return [line.removeprefix("stub-log ") for line in lines if line.startswith("stub-log ")]


def _argv(lines: list[str], stage: str) -> str:
    [line] = [line for line in lines if line.startswith(f"stub-argv {stage} ")]
    return line


def test_a_rehearsal_skips_the_shared_state_writers(run_nightly, scratch):
    """#135: the rehearsal runs the real chain, so anything it writes outside its scratch
    roots would land in production. It says which stages it skipped, and why."""
    _root, env = scratch
    code, lines = run_nightly(**env)

    assert code == 0
    stages = _stages(lines)
    assert not set(SHARED_STATE_WRITERS) & set(stages)
    assert {*HARVESTS, DBT_INPUTS, GATE_INPUTS, DBT_CONFORMED, GATE_CONFORMED} <= set(stages)
    assert "usa_wa_pipeline.publish" in stages
    assert {"usa_wa_pipeline.registry_coverage", "usa_wa_pipeline.parity_citations"} <= set(stages)
    for writer in SHARED_STATE_WRITERS:
        assert f"pipeline-nightly: rehearsal skipped {writer} (writes shared state)" in lines


def test_a_rehearsal_writes_only_under_its_scratch_dir(run_nightly, scratch):
    """The build, its warnings, publish and the probes all read and write the scratch
    duckdb and target dir — never the production `data/` paths the unit uses."""
    root, env = scratch
    _code, lines = run_nightly(**env)

    for build, target in ((DBT_INPUTS, "target-registrar-inputs"), (DBT_CONFORMED, "target")):
        dbt = _argv(lines, build)
        assert f"--target-path {root}/{target} " in dbt
        assert f"--log-path {root}/dbt-logs" in dbt
    for gate, target in ((GATE_INPUTS, "target-registrar-inputs"), (GATE_CONFORMED, "target")):
        argv = _argv(lines, gate)
        assert f"--run-results {root}/{target}/run_results.json" in argv
        assert f"--db {root}/pipeline.duckdb" in argv  # #452: its staged sponsors
    publish = _argv(lines, "usa_wa_pipeline.publish")
    assert f"--db {root}/pipeline.duckdb" in publish
    assert f"--manifest {root}/target/manifest.json" in publish
    for stage in (
        "usa_wa_pipeline.text_receipt",  # #748: its copy sits beside the duckdb it is given
        "usa_wa_pipeline.registry_coverage",
        "usa_wa_pipeline.parity_citations",
        "usa_wa_pipeline.multi_person_folds",
        "usa_wa_pipeline.chamber_move_departures",
    ):
        assert f"--db {root}/pipeline.duckdb" in _argv(lines, stage)
    assert not [line for line in lines if line.startswith("stub-argv") and "/data/" in line]


def test_production_paths_are_unchanged(run_nightly):
    """Unset, every stage gets exactly the paths it got before the rehearsal mode."""
    _code, lines = run_nightly()

    dbt = _argv(lines, DBT_CONFORMED)
    assert "--target-path /home/exedev/usa-wa/data/target " in dbt
    assert "--log-path /home/exedev/usa-wa/data/dbt-logs" in dbt
    assert "--db data/pipeline.duckdb" in _argv(lines, "usa_wa_pipeline.registrar")
    assert "--db data/pipeline.duckdb" in _argv(lines, "usa_wa_pipeline.publish")
    assert set(SHARED_STATE_WRITERS) <= set(_stages(lines))


@pytest.mark.parametrize(
    ("var", "value"),
    [
        ("USA_WA_RAW_ROOT", "/home/exedev/usa-wa/raw"),
        ("USA_WA_PIPELINE_DB", "data/pipeline.duckdb"),
        ("USA_WA_DATASETS_ROOT", "/home/exedev/usa-wa/data/datasets"),
        ("USA_WA_JOB_LEDGER", ""),
    ],
)
def test_a_rehearsal_refuses_any_root_outside_its_scratch_dir(run_nightly, scratch, var, value):
    """Fail closed before the first stage: prod sets USA_WA_RAW_ROOT in /etc/usa-wa/.env, so
    a wrapper that forgot one override would harvest into the production raw store."""
    _root, env = scratch
    code, lines = run_nightly(**{**env, var: value})

    assert code == 2
    assert _stages(lines) == []
    assert any(var in line and "refusing" in line for line in lines)


def test_a_rehearsal_inside_the_checkout_is_refused(run_nightly, tmp_path):
    """The checkout holds the production raw/ and data/; a scratch dir under it is not one."""
    root = tmp_path / "scratch"
    code, lines = run_nightly(
        PIPELINE_NIGHTLY_REHEARSAL=str(root),
        USA_WA_RAW_ROOT=str(root / "raw"),
        USA_WA_PIPELINE_DB=str(root / "pipeline.duckdb"),
        USA_WA_DATASETS_ROOT=str(root / "datasets"),
        USA_WA_JOB_LEDGER="0",
    )

    assert code == 2
    assert _stages(lines) == []


def test_a_rehearsal_can_skip_the_harvests(run_nightly, scratch):
    """The partial-roster scenario builds from a wire injected into scratch raw; a live
    harvest would re-fetch that resource and supersede it."""
    _root, env = scratch
    code, lines = run_nightly(**env, PIPELINE_NIGHTLY_SKIP=" ".join(HARVESTS))

    assert code == 0
    assert not set(HARVESTS) & set(_stages(lines))
    assert DBT_INPUTS in _stages(lines)


def test_the_skip_list_is_ignored_outside_a_rehearsal(run_nightly):
    """Production can never be talked into skipping a stage by a stray variable."""
    _code, lines = run_nightly(PIPELINE_NIGHTLY_SKIP=" ".join((*HARVESTS, *SHARED_STATE_WRITERS)))

    assert {*HARVESTS, *SHARED_STATE_WRITERS} <= set(_stages(lines))


#: (scratch dir, its root prefix) — each lets a root land on production's own files.
PRODUCTION_SHAPES = {
    # above production: every root under it passes "under <dir>" — production's included
    "above-production": ("/home/exedev", "/home/exedev/usa-wa"),
    # inside production: <dir>/datasets IS production's data/datasets
    "inside-production": ("/home/exedev/usa-wa/data", "/home/exedev/usa-wa/data"),
}


@pytest.mark.parametrize("shape", PRODUCTION_SHAPES)
def test_a_rehearsal_never_reaches_the_production_checkout(run_nightly, shape):
    """CR 1: from a worktree $PWD is the worktree, so "inside the checkout" alone let a
    scratch dir above or inside the production checkout through, with roots that are
    production's own raw store, catalog and duckdb. Refused before any stage."""
    scratch_dir, prefix = PRODUCTION_SHAPES[shape]
    code, lines = run_nightly(
        PIPELINE_NIGHTLY_REHEARSAL=scratch_dir,
        USA_WA_RAW_ROOT=f"{prefix}/raw",
        USA_WA_PIPELINE_DB=f"{prefix}/pipeline.duckdb",
        USA_WA_DATASETS_ROOT=f"{prefix}/datasets",
        USA_WA_JOB_LEDGER="0",
    )

    assert code == 2
    assert _stages(lines) == []
    assert any("production checkout" in line for line in lines)


def test_a_ledger_switch_leaked_into_production_is_counted(run_nightly):
    """CR 5: USA_WA_JOB_LEDGER=0 copied into /etc/usa-wa/.env would blind /health/jobs for
    every job, with only a per-job WARNING in the journal. Production still publishes — a
    monitoring loss is no reason to stop the chain — but the run fails, so it is mailed."""
    code, lines = run_nightly(USA_WA_JOB_LEDGER="0")

    assert code == 1
    assert {*HARVESTS, *SHARED_STATE_WRITERS, "usa_wa_pipeline.publish"} <= set(_stages(lines))
    assert any(
        line.startswith("pipeline-nightly: failed stage: USA_WA_JOB_LEDGER=0") for line in lines
    )


def test_a_checkout_reached_through_a_symlink_is_still_the_checkout(run_nightly, tmp_path_factory):
    """CR 10: after `cd` through a symlink, $PWD is the link while every root is resolved, so
    the two never compared equal and a scratch dir inside the checkout passed."""
    real = tmp_path_factory.mktemp("checkout")
    link = tmp_path_factory.mktemp("links") / "checkout"
    link.symlink_to(real)
    scratch = f"{link}/scratch"
    code, lines = run_nightly(
        PIPELINE_NIGHTLY_ROOT=str(link),
        PIPELINE_NIGHTLY_REHEARSAL=scratch,
        USA_WA_RAW_ROOT=f"{scratch}/raw",
        USA_WA_PIPELINE_DB=f"{scratch}/pipeline.duckdb",
        USA_WA_DATASETS_ROOT=f"{scratch}/datasets",
        USA_WA_JOB_LEDGER="0",
    )

    assert code == 2
    assert _stages(lines) == []


JOURNALS = "usa_wa_adapter_legislature.leg_documents.raw_harvest"


def test_the_day_one_journals_are_archived_before_the_first_build(run_nightly):
    """#695 (owner, 2026-12-05: "archive the journals nightly"): the journal feed only, the
    last harvest, so an issue posted today builds tonight."""
    code, lines = run_nightly()
    assert code == 0
    stages = _stages(lines)
    assert stages.index(JOURNALS) == stages.index("usa_wa_adapter_sos.raw_harvest") + 1
    assert stages.index(JOURNALS) < stages.index(DBT_INPUTS)
    assert _argv(lines, JOURNALS).endswith(f"-m {JOURNALS} --feed journal")


def test_a_failed_journal_capture_is_counted_and_the_build_still_runs(run_nightly):
    """Contained, as every harvest is: exit 4 (an unreadable index) is an operator's."""
    code, lines = run_nightly(STUB_FAIL=JOURNALS, STUB_RC="4")
    assert code == 1
    assert DBT_CONFORMED in _stages(lines)
    assert lines[-1].startswith(f"pipeline-nightly: failed stage: {JOURNALS} (exit 4)")


OCRFILES = "usa_wa_adapter_legislature.ocrfiles.raw_harvest"


def test_the_rcw_and_wac_refresh_is_the_last_harvest_before_the_first_build(run_nightly):
    """#761: its own stage after the journals, so a lawfilesext failure is contained and named
    on its own. Bare: the module's default is the capped refresh, which fits the unit's
    TimeoutStartSec, and defers each code to the backfill unit while its backfill is
    outstanding."""
    code, lines = run_nightly()
    assert code == 0
    stages = _stages(lines)
    assert stages.index(OCRFILES) == stages.index(JOURNALS) + 1
    assert stages.index(OCRFILES) < stages.index(DBT_INPUTS)
    assert _argv(lines, OCRFILES).endswith(f"-m {OCRFILES}")


def test_a_failed_ocrfiles_refresh_is_counted_and_the_build_still_runs(run_nightly):
    """One odd WAC chapter, or the file server down, must never cost bills or legislators
    their publish (spec § Dataset contracts)."""
    code, lines = run_nightly(STUB_FAIL=OCRFILES, STUB_RC="4")
    assert code == 1
    assert DBT_CONFORMED in _stages(lines)
    assert lines[-1].startswith(f"pipeline-nightly: failed stage: {OCRFILES} (exit 4)")


LEGISLATION = "usa_wa_adapter_legislature.legislation.raw_harvest"


def test_legislation_is_harvested_beside_the_roster_before_the_first_build(run_nightly):
    """#28: its own stage after the WSL roster harvest, so a legislation failure is contained
    and named on its own, and tonight's bills reach tonight's build."""
    code, lines = run_nightly()
    assert code == 0
    stages = _stages(lines)
    assert stages.index(LEGISLATION) == stages.index("usa_wa_adapter_legislature.raw_harvest") + 1
    assert stages.index(LEGISLATION) < stages.index(DBT_INPUTS)


def test_a_failed_legislation_harvest_is_counted_and_the_build_still_runs(run_nightly):
    code, lines = run_nightly(STUB_FAIL=LEGISLATION)
    assert code == 1
    assert DBT_CONFORMED in _stages(lines)
    assert lines[-1].startswith(f"pipeline-nightly: failed stage: {LEGISLATION} (exit 1)")


AMENDMENTS = "usa_wa_adapter_legislature.amendments.raw_harvest"


def test_amendments_are_harvested_after_legislation_before_the_first_build(run_nightly):
    """#719: its own stage after the legislation harvest, so an AmendmentService failure is
    contained and named on its own, and tonight's amendments reach tonight's build."""
    code, lines = run_nightly()
    assert code == 0
    stages = _stages(lines)
    assert stages.index(AMENDMENTS) == stages.index(LEGISLATION) + 1
    assert stages.index(AMENDMENTS) < stages.index(DBT_INPUTS)


def test_a_failed_amendment_harvest_is_counted_and_the_build_still_runs(run_nightly):
    code, lines = run_nightly(STUB_FAIL=AMENDMENTS)
    assert code == 1
    assert DBT_CONFORMED in _stages(lines)
    assert lines[-1].startswith(f"pipeline-nightly: failed stage: {AMENDMENTS} (exit 1)")
