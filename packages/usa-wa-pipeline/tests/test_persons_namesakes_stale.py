"""The allowed-fold stale gate's dbt half (#637, widened to the splits in #663).

`test_conformed_namesakes` owns what makes an allowed fold's entry stale. This
tests the seam, and the two things the SQL itself decides: it warns rather than errors
(the #360 stale-acceptance rule, so `build_warnings` fails the nightly without aborting
publish), and it is not judged in the hermetic build, where every entry would read stale.
"""

from __future__ import annotations

from pathlib import Path

from stale_gate_sql import violations

from usa_wa_pipeline.conformed.namesakes import (
    KIND_NAMESAKE,
    KIND_YEAR_SPLIT,
    STALE_NAMESAKE_SCHEMA,
)

_DBT = Path(__file__).resolve().parents[1] / "dbt"
TEST_SQL = _DBT / "tests" / "persons_namesakes_stale.sql"
MODEL = "person_namesake_stale_entries"
MODEL_PY = _DBT / "models" / "conformed" / f"{MODEL}.py"

_ROW = (
    "bobmccaslin",
    KIND_NAMESAKE,
    1,
    "WSL 268 Senate LD4 1981-2010 vs WSL 20741 House LD4 2015-2022",
)
_SPLIT_ROW = ("tombrown", KIND_YEAR_SPLIT, 1, "boundary 1937; re-adjudicate IDENTITY_SPLITS")


def _violations(rows: list[tuple], *, hermetic: bool = False) -> int:
    return violations(TEST_SQL, MODEL, STALE_NAMESAKE_SCHEMA, rows, hermetic=hermetic)


def test_no_stale_entry_passes() -> None:
    assert _violations([]) == 0


def test_a_stale_entry_is_reported() -> None:
    assert _violations([_ROW]) == 1


def test_a_stale_split_is_reported_beside_a_namesake() -> None:
    """#663: the split folds share the gate, one row each."""
    assert _violations([_ROW, _SPLIT_ROW]) == 2


def test_the_warn_names_each_row_s_kind() -> None:
    """A split row's fix is a re-adjudication, a namesake's a removal: the warn says which."""
    (select,) = [line for line in TEST_SQL.read_text().splitlines() if line.startswith("select")]
    assert "kind" in select


def test_the_hermetic_build_judges_nothing() -> None:
    """Conformed models build empty there, so every entry would read stale every run."""
    assert _violations([_ROW], hermetic=True) == 0


def test_a_stale_entry_warns_and_does_not_abort_publish() -> None:
    """The #360 rule: housekeeping, so warn; `build_warnings` still fails the nightly."""
    assert "config(severity='warn')" in TEST_SQL.read_text()


def test_the_gate_reads_the_model_the_package_builds() -> None:
    assert f"ref('{MODEL}')" in TEST_SQL.read_text()
    model = MODEL_PY.read_text()
    assert "from usa_wa_pipeline.conformed.namesakes import" in model
    assert "stale_namesake_entries(" in model
    assert 'dbt.ref("persons")' in model
