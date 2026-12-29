"""The nightly's dbt-warning gate (#412 PR E).

A dbt ``warn`` never changes ``dbt build``'s exit code, so before this gate a warning
reached only the journal. ``succession-invariants`` used to email on a low chamber count;
once PR E disables it, the ``assignments_chamber_vacancy`` warning (and the seat-occupancy
ratchet's "ratchet me down") must reach the operator some other way. This stage reads the
build's ``run_results.json`` and fails the run, counted, on any node that did not pass.
"""

from __future__ import annotations

import json
import logging

import duckdb
import pytest

from clearinghouse_core.job import EXIT_DEGRADED, OUTCOME_DEGRADED, OUTCOME_FAILED, OUTCOME_OK
from clearinghouse_core.testing import patch_job_runtime
from usa_wa_pipeline import build_warnings
from usa_wa_pipeline.build_warnings import (
    ACCEPTED_WARNINGS,
    INFORMATIONAL_NODES,
    JOB_SLUG,
    AcceptedWarning,
    main,
    staged_sponsors,
    summarize,
)


def _results(*statuses: tuple[str, str]) -> dict:
    return {
        "args": {"which": "build"},
        "metadata": {"generated_at": "2026-09-29T08:02:00Z"},
        "results": [
            {"unique_id": uid, "status": status, "failures": 1 if status == "warn" else 0}
            for uid, status in statuses
        ],
    }


CLEAN = _results(
    ("model.usa_wa_pipeline.assignments", "success"),
    ("test.usa_wa_pipeline.assignments_chamber_vacancy", "pass"),
)


MAY_TIER = "test.usa_wa_pipeline.assignments_seat_occupancy_may"
UNLISTED = "test.usa_wa_pipeline.published_chapters_unlisted"
UNKNOWN_MEETING = "test.usa_wa_pipeline.stg_wsl_meeting_agendas_meeting_unknown"


def test_only_the_listings_are_informational() -> None:
    """#501 correction 2: the may tier is never empty, so failing the stage on it would email
    every night. #761: a chapter leaving the code is the source's news, not a fault. #67: a
    meeting posted and withdrawn between two nightlies stays unknown to them for good. Nothing
    else is quiet."""
    assert set(INFORMATIONAL_NODES) == {MAY_TIER, UNLISTED, UNKNOWN_MEETING}
    assert all(why.strip() for why in INFORMATIONAL_NODES.values())


def test_an_informational_warning_is_counted_not_failed(caplog) -> None:
    run = _results(("model.usa_wa_pipeline.assignments", "success"), (MAY_TIER, "warn"))
    run["results"][1]["failures"] = 23
    with caplog.at_level(logging.INFO):
        result = summarize(run)
    assert result.outcome == OUTCOME_OK
    assert result.counters["informational"] == {MAY_TIER: 23}
    assert result.counters["not_clean"] == []
    [record] = [r for r in caplog.records if r.getMessage() == "dbt_build_informational_warning"]
    assert record.nodes == {MAY_TIER: 23}


def test_an_informational_node_that_errors_still_fails() -> None:
    """Informational covers a WARN only: a node that could not run is no list."""
    result = summarize(_results((MAY_TIER, "error")))
    assert result.outcome == OUTCOME_FAILED
    assert result.counters["not_clean"] == [MAY_TIER]


def test_slug_is_stable() -> None:
    assert JOB_SLUG == "dbt-build-warnings"


@pytest.mark.parametrize(
    ("argv", "slug"),
    [
        (["--tier", "registrar_inputs"], "dbt-build-warnings-registrar-inputs"),
        (["--tier", "conformed"], "dbt-build-warnings-conformed"),
        ([], "dbt-build-warnings"),
    ],
)
def test_each_tier_records_under_its_own_slug(monkeypatch, argv, slug) -> None:
    """#661: the nightly gates two builds. ``/health/jobs`` serves the latest run per
    slug, so under one slug a clean conformed gate would hide a warned first one. A
    by-hand run with no tier keeps the original slug."""
    seen = []
    monkeypatch.setattr(build_warnings, "run_job", lambda name, *_a, **_k: seen.append(name) or 0)
    assert main(["--run-results", "x.json", *argv]) == 0
    assert seen == [slug]


def test_an_unknown_tier_is_refused(monkeypatch) -> None:
    monkeypatch.setattr(build_warnings, "run_job", lambda *_a, **_k: pytest.fail("ran"))
    with pytest.raises(SystemExit) as exc:
        main(["--tier", "staging"])
    assert exc.value.code == 2


def test_main_accepts_the_tier_it_was_named_by(tmp_path, monkeypatch) -> None:
    """The tier picks the slug; the job's own parser must accept it too."""
    patch_job_runtime(monkeypatch)
    monkeypatch.setenv("USA_WA_BIENNIUM", "2025-26")
    path = tmp_path / "run_results.json"
    path.write_text(json.dumps({**CLEAN, "args": {"which": "build", "selector": "conformed"}}))
    assert main(["--run-results", str(path), "--tier", "conformed"]) == 0


def test_a_clean_build_is_ok() -> None:
    result = summarize(CLEAN)
    assert result.outcome == OUTCOME_OK
    assert result.counters["nodes"] == 2
    assert result.counters["warned"] == 0


def test_a_warning_fails_the_stage_and_names_the_node() -> None:
    result = summarize(
        _results(
            ("model.usa_wa_pipeline.assignments", "success"),
            ("test.usa_wa_pipeline.assignments_chamber_vacancy", "warn"),
        )
    )
    assert result.outcome == OUTCOME_FAILED
    assert result.resolved_exit_code() == 1
    assert result.counters["warned"] == 1
    assert result.counters["not_clean"] == ["test.usa_wa_pipeline.assignments_chamber_vacancy"]


@pytest.mark.parametrize("status", ["error", "fail", "skipped", "runtime error"])
def test_any_status_but_pass_or_success_fails_too(status) -> None:
    """``dbt build`` exits non-zero on these, so the nightly aborts first; if one ever
    reaches this stage anyway, it must not read as clean."""
    result = summarize(_results(("test.usa_wa_pipeline.x", status)))
    assert result.outcome == OUTCOME_FAILED
    assert result.counters["not_clean"] == ["test.usa_wa_pipeline.x"]


def test_an_empty_run_is_degraded_not_clean() -> None:
    """No nodes means no build was read: an empty file must not pass as zero warnings."""
    result = summarize(_results())
    assert result.outcome == OUTCOME_DEGRADED


def test_a_run_that_was_not_a_build_is_degraded() -> None:
    """A ``dbt test`` or ``dbt run`` left in the target dir covers only half the nodes."""
    results = CLEAN | {"args": {"which": "test"}}
    assert summarize(results).outcome == OUTCOME_DEGRADED


def test_main_reads_the_file_and_exits_by_outcome(tmp_path, monkeypatch) -> None:
    patch_job_runtime(monkeypatch)
    # Pinned off the #452 acceptance's biennium, so the clock cannot turn this into it.
    monkeypatch.setenv("USA_WA_BIENNIUM", "2025-26")
    path = tmp_path / "run_results.json"
    path.write_text(json.dumps(CLEAN))
    assert main(["--run-results", str(path)]) == 0

    warned = _results(("test.usa_wa_pipeline.assignments_chamber_vacancy", "warn"))
    path.write_text(json.dumps(warned))
    assert main(["--run-results", str(path)]) == 1


def test_a_missing_file_is_degraded(tmp_path, monkeypatch) -> None:
    patch_job_runtime(monkeypatch)
    assert main(["--run-results", str(tmp_path / "absent.json")]) == EXIT_DEGRADED


VACANCY = "test.usa_wa_pipeline.assignments_chamber_vacancy"
ROLLOVER = _results(("model.usa_wa_pipeline.assignments", "success"), (VACANCY, "warn"))


class TestAcceptedWarnings:
    """#452: from 2027-01-01 until WSL publishes 2027-28, every 2025-26 span has closed and
    nothing is open, so ``assignments_chamber_vacancy`` warns every night — an email nobody
    can act on (#333). Accepted while the current biennium has no staged sponsors; stale
    (degraded, naming itself) once sponsors stage, which forces its removal."""

    ACCEPT = (
        AcceptedWarning(
            node=VACANCY,
            biennium="2027-28",
            reason="unpublished",
            issue="#452",
            observed="2026-10-01",
            follow_up=("remove this entry",),
        ),
    )

    def test_the_rollover_vacancy_is_accepted(self, caplog) -> None:
        with caplog.at_level(logging.WARNING):
            result = summarize(
                ROLLOVER, accepted=self.ACCEPT, biennium="2027-28", staged_sponsors=0
            )
        assert result.outcome == OUTCOME_OK
        assert result.counters["accepted_warnings"] == [VACANCY]
        assert result.counters["not_clean"] == []
        assert result.counters["warned"] == 1  # still legible, just unalarmed
        [record] = [r for r in caplog.records if r.message == "dbt_build_accepted_warning"]
        assert record.issues == ["#452"]

    def test_another_biennium_is_not_covered(self) -> None:
        """The biennium pin is the time box: dormant before 2027-01-01."""
        result = summarize(ROLLOVER, accepted=self.ACCEPT, biennium="2025-26", staged_sponsors=0)
        assert result.outcome == OUTCOME_FAILED
        assert result.counters["stale_acceptances"] == []

    def test_unknown_staged_sponsors_are_not_covered(self) -> None:
        result = summarize(ROLLOVER, accepted=self.ACCEPT, biennium="2027-28", staged_sponsors=None)
        assert result.outcome == OUTCOME_FAILED
        assert result.counters["stale_acceptances"] == []

    def test_only_the_named_node_is_covered(self) -> None:
        other = "test.usa_wa_pipeline.assignments_seat_occupancy"
        result = summarize(
            _results((VACANCY, "warn"), (other, "warn")),
            accepted=self.ACCEPT,
            biennium="2027-28",
            staged_sponsors=0,
        )
        assert result.outcome == OUTCOME_FAILED
        assert result.counters["not_clean"] == [other]

    def test_only_a_warning_is_covered_never_an_error(self) -> None:
        result = summarize(
            _results((VACANCY, "error")),
            accepted=self.ACCEPT,
            biennium="2027-28",
            staged_sponsors=0,
        )
        assert result.outcome == OUTCOME_FAILED
        assert result.counters["not_clean"] == [VACANCY]

    def test_staged_sponsors_make_the_acceptance_stale(self, caplog) -> None:
        """WSL published: degraded, with the whole cleanup on the line."""
        with caplog.at_level(logging.WARNING):
            result = summarize(CLEAN, accepted=self.ACCEPT, biennium="2027-28", staged_sponsors=88)
        assert result.outcome == OUTCOME_DEGRADED
        assert result.resolved_exit_code() == EXIT_DEGRADED
        assert result.counters["stale_acceptances"] == [VACANCY]
        [record] = [r for r in caplog.records if r.message == "dbt_build_acceptance_stale"]
        assert record.follow_up == ["remove this entry"]

    def test_a_partial_roster_still_warns_and_names_the_stale_entry(self) -> None:
        """Sponsors landed but the chambers have not filled: the vacancy is real again."""
        result = summarize(ROLLOVER, accepted=self.ACCEPT, biennium="2027-28", staged_sponsors=88)
        assert result.outcome == OUTCOME_FAILED
        assert result.resolved_exit_code() == 1
        assert result.counters["not_clean"] == [VACANCY]
        assert result.counters["stale_acceptances"] == [VACANCY]

    def test_nothing_is_shipped_between_rollover_windows(self) -> None:
        """Pins what is shipped, so adding an entry is a deliberate diff. The 2027-28 entry
        was removed when WSL published 2027-28 sponsors on 2026-11-24 (#135), before it
        ever applied."""
        assert ACCEPTED_WARNINGS == ()


def _db_with_sponsors(tmp_path, bienniums: list[str]):
    path = tmp_path / "pipeline.duckdb"
    con = duckdb.connect(str(path))
    con.execute("create table stg_wsl_sponsors (biennium varchar, member_id varchar, stub boolean)")
    for i, biennium in enumerate(bienniums):
        con.execute("insert into stg_wsl_sponsors values (?, ?, false)", [biennium, str(i)])
    con.close()
    return path


class TestStagedSponsors:
    def test_counts_only_the_biennium_asked_about(self, tmp_path) -> None:
        db = _db_with_sponsors(tmp_path, ["2025-26", "2025-26", "2027-28"])
        assert staged_sponsors(db, "2025-26") == 2
        assert staged_sponsors(db, "2027-28") == 1
        assert staged_sponsors(db, "2029-30") == 0

    def test_a_stub_is_no_staged_sponsor(self, tmp_path) -> None:
        """#755: a departure WSL rolls into the next listing as a stub is no sign the
        listing has landed, so it never lifts the rollover's acceptance."""
        db = _db_with_sponsors(tmp_path, ["2025-26"])
        con = duckdb.connect(str(db))
        con.execute("insert into stg_wsl_sponsors values ('2027-28', '2006', true)")
        con.close()
        assert staged_sponsors(db, "2027-28") == 0
        assert staged_sponsors(db, "2025-26") == 1

    def test_a_missing_database_is_unknown(self, tmp_path) -> None:
        assert staged_sponsors(tmp_path / "absent.duckdb", "2027-28") is None

    def test_a_database_without_the_staging_table_is_unknown(self, tmp_path) -> None:
        path = tmp_path / "pipeline.duckdb"
        duckdb.connect(str(path)).close()
        assert staged_sponsors(path, "2027-28") is None


def test_main_accepts_the_rollover_vacancy_from_the_built_db(tmp_path, monkeypatch) -> None:
    """End to end: the current biennium and its staged sponsors come from the run itself,
    and the acceptances from the module's live tuple (the shipped one is empty between
    rollover windows)."""
    patch_job_runtime(monkeypatch)
    monkeypatch.setattr(build_warnings, "ACCEPTED_WARNINGS", TestAcceptedWarnings.ACCEPT)
    monkeypatch.setenv("USA_WA_BIENNIUM", "2027-28")
    path = tmp_path / "run_results.json"
    path.write_text(json.dumps(ROLLOVER))
    empty = _db_with_sponsors(tmp_path, ["2025-26"])
    assert main(["--run-results", str(path), "--db", str(empty)]) == 0

    published = tmp_path / "published"
    published.mkdir()
    db = _db_with_sponsors(published, ["2027-28"])
    assert main(["--run-results", str(path), "--db", str(db)]) == 1


def test_main_reads_the_db_from_the_environment_by_default(tmp_path, monkeypatch) -> None:
    patch_job_runtime(monkeypatch)
    monkeypatch.setattr(build_warnings, "ACCEPTED_WARNINGS", TestAcceptedWarnings.ACCEPT)
    monkeypatch.setenv("USA_WA_BIENNIUM", "2027-28")
    monkeypatch.setenv("USA_WA_PIPELINE_DB", str(_db_with_sponsors(tmp_path, [])))
    path = tmp_path / "run_results.json"
    path.write_text(json.dumps(ROLLOVER))
    assert main(["--run-results", str(path)]) == 0


class TestTierMatchesTheBuild:
    """CR 1 (#661): a gate named for one build must be reading that build's results.
    ``run_results.json`` records the selector it ran under; a target-path slip that
    handed the conformed gate the first build's results would otherwise gate the wrong
    76 nodes and read clean while #637's warns went unread."""

    @staticmethod
    def _built(selector: str | None) -> dict:
        run = _results(("model.usa_wa_pipeline.assignments", "success"))
        run["args"]["selector"] = selector
        return run

    def test_the_build_named_by_the_tier_is_gated(self) -> None:
        assert summarize(self._built("conformed"), tier="conformed").outcome == OUTCOME_OK

    @pytest.mark.parametrize("selector", ["registrar_inputs", None])
    def test_another_builds_results_are_degraded_not_clean(self, selector) -> None:
        result = summarize(self._built(selector), tier="conformed")
        assert result.outcome == OUTCOME_DEGRADED
        assert result.counters["tier"] == "conformed"
        assert result.counters["selector"] == selector

    def test_an_untiered_gate_reads_any_build(self) -> None:
        assert summarize(self._built(None)).outcome == OUTCOME_OK

    def test_main_passes_its_tier_to_the_gate(self, tmp_path, monkeypatch) -> None:
        patch_job_runtime(monkeypatch)
        monkeypatch.setenv("USA_WA_BIENNIUM", "2025-26")
        path = tmp_path / "run_results.json"
        path.write_text(json.dumps(self._built("registrar_inputs")))
        assert main(["--run-results", str(path), "--tier", "conformed"]) == EXIT_DEGRADED
