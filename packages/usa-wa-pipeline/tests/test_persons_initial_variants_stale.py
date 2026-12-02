"""The stale-entry gate's dbt half (#383 CR 6).

`test_conformed_namesakes` owns what makes an entry stale. This tests the seam,
and the two things the SQL itself decides: it warns rather than errors (the
#360 stale-acceptance rule, so `build_warnings` fails the nightly without
aborting publish), and it is not judged in the hermetic build, where every
entry would read stale.
"""

from __future__ import annotations

from pathlib import Path

from stale_gate_sql import violations

from usa_wa_pipeline.conformed.namesakes import STALE_ENTRY_SCHEMA

_DBT = Path(__file__).resolve().parents[1] / "dbt"
TEST_SQL = _DBT / "tests" / "persons_initial_variants_stale.sql"
MODEL = "person_initial_variant_stale_entries"
MODEL_PY = _DBT / "models" / "conformed" / f"{MODEL}.py"


def _violations(rows: list[tuple], *, hermetic: bool = False) -> int:
    return violations(TEST_SQL, MODEL, STALE_ENTRY_SCHEMA, rows, hermetic=hermetic)


_ROW = ("usa_wa_legislature:402", "usa_wa_legislature_roster:aasmith:1915", "evidence here")


def test_no_stale_entry_passes() -> None:
    assert _violations([]) == 0


def test_a_stale_entry_is_reported() -> None:
    assert _violations([_ROW]) == 1


def test_the_hermetic_build_judges_nothing() -> None:
    """Conformed models build empty there, so every entry would read stale every run."""
    assert _violations([_ROW], hermetic=True) == 0


def test_a_stale_entry_warns_and_does_not_abort_publish() -> None:
    """The #360 rule: housekeeping, so warn; `build_warnings` still fails the nightly."""
    assert "config(severity='warn')" in TEST_SQL.read_text()


def test_the_gate_reads_the_model_the_package_builds() -> None:
    assert "ref('person_initial_variant_stale_entries')" in TEST_SQL.read_text()
    model = MODEL_PY.read_text()
    assert "from usa_wa_pipeline.conformed.namesakes import" in model
    assert "stale_initial_variant_entries(" in model
    assert 'dbt.ref("persons")' in model
    assert 'dbt.ref("person_crosswalk")' in model
