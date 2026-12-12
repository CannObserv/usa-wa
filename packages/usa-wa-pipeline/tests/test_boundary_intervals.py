"""The D6 basis and interval invariants on `assignments` (#501), from the shipped SQL."""

import re
from pathlib import Path

import duckdb
import pytest

from clearinghouse_domain_legislative.span_kinds import OFFICER_KINDS, PROJECTED_OFFICER_KINDS
from usa_wa_common.legislative_calendar import STATUTORY_TERM_FLOOR

TEST_SQL = (
    Path(__file__).resolve().parents[1] / "dbt" / "tests" / "assignments_boundary_intervals.sql"
)
SUBSTITUTES_SQL = TEST_SQL.with_name("assignments_substitutes_nested.sql")

COLUMNS = (
    "span_key varchar, role_key varchar, entity_id varchar, span_start_biennium varchar,"
    " span_end_biennium varchar, valid_from date, valid_to date, is_active boolean,"
    " start_basis varchar, end_basis varchar, valid_from_latest date, valid_to_earliest date,"
    " membership_type varchar, span_kind varchar"
)


def _sql(path: Path) -> str:
    sql = path.read_text()
    sql = re.sub(r"\{\{\s*config\(.*?\)\s*\}\}", "", sql, flags=re.DOTALL)
    sql = re.sub(r"\{\{\s*ref\('(\w+)'\)\s*\}\}", r"\1", sql)
    assert "{{" not in sql and "{%" not in sql, f"unresolved jinja in {path.name}"
    return sql


def _failures(rows: list[dict], path: Path = TEST_SQL) -> list[tuple]:
    con = duckdb.connect(":memory:")
    con.execute(f"create table assignments ({COLUMNS})")
    names = [c.strip().split()[0] for c in COLUMNS.split(",")]
    for row in rows:
        con.execute(
            f"insert into assignments values ({', '.join('?' * len(names))})",
            [row.get(n) for n in names],
        )
    return con.execute(_sql(path)).fetchall()


def _row(**over) -> dict:
    """An observed 1971-74 tenure, its intervals as D6 defines them."""
    row = {
        "span_key": "k",
        "role_key": "seat:senate:ld-29",
        "entity_id": "01A",
        "span_start_biennium": "1971-72",
        "span_end_biennium": "1973-74",
        "valid_from": "1971-01-01",
        "valid_to": "1974-12-31",
        "is_active": False,
        "start_basis": "observed",
        "end_basis": "observed",
        "valid_from_latest": "1972-12-31",
        "valid_to_earliest": "1973-01-01",
        "membership_type": "principal",
        "span_kind": "chamber-senate",
    }
    row.update(over)
    return row


DATED = _row(
    valid_from="1971-10-04",
    valid_to="1973-03-19",
    start_basis="dated",
    end_basis="dated",
    valid_from_latest="1971-10-04",
    valid_to_earliest="1973-03-19",
)
DERIVED = _row(
    valid_from="1971-08-09",
    valid_to="1973-05-01",
    start_basis="derived",
    end_basis="derived",
    valid_from_latest="1972-12-31",
    valid_to_earliest="1973-01-01",
)
OPEN = _row(
    span_end_biennium="2025-26",
    valid_to=None,
    is_active=True,
    end_basis="open",
    valid_to_earliest=None,
)


@pytest.mark.parametrize(
    "row", [_row(), DATED, DERIVED, OPEN], ids=["observed", "dated", "derived", "open"]
)
def test_each_basis_as_defined_passes(row: dict) -> None:
    assert _failures([row]) == []


@pytest.mark.parametrize(
    "over",
    [
        # invariant 1: open ⇔ valid_to null ⇔ valid_to_earliest null ⇔ is_active
        {"end_basis": "open"},
        {"is_active": True},
        {"valid_to_earliest": None},
        # invariant 3: the bounds are ordered
        {"valid_from_latest": "1970-12-31"},
        {"valid_to_earliest": "1975-01-01"},
        # invariant 4: observed sits on its own biennium edge, the interval is the table's
        {"valid_from": "1971-06-01"},
        {"valid_to": "1974-06-01"},
        {"valid_from_latest": "1972-06-01"},
        # invariant 5: dated is exact, or one of D6a's windows — and these are neither.
        # (A dated Jan-1 start reaching its biennium's end IS an election window's shape.)
        {"start_basis": "dated", "valid_from_latest": "1972-06-01"},
        {"end_basis": "dated"},
        {"start_basis": "dated", "valid_from": "1971-10-04", "valid_from_latest": "1971-10-31"},
    ],
)
def test_a_broken_invariant_fails(over: dict) -> None:
    assert _failures([_row(**over)])


@pytest.mark.parametrize(
    "over",
    [
        # "Appointed Oct. 1971": a month
        {"valid_from": "1971-10-01", "start_basis": "dated", "valid_from_latest": "1971-10-31"},
        # "Appointed 1972": a year
        {"valid_from": "1972-01-01", "start_basis": "dated", "valid_from_latest": "1972-12-31"},
        # "Elected November 4, 1972": an election opens the start to the biennium's end
        {"valid_from": "1972-11-04", "start_basis": "dated", "valid_from_latest": "1972-12-31"},
        # "Resigned July 1974": a month, on the end
        {
            "valid_to": "1974-07-31",
            "end_basis": "dated",
            "valid_to_earliest": "1974-07-01",
            "is_active": False,
        },
    ],
)
def test_a_d6a_window_is_a_dated_edge(over: dict) -> None:
    """Invariant 5 as amended (#501 D6a): a dated edge is exact, or a calendar month or
    year opened by its outer bound, or an election opening a start to the biennium."""
    assert _failures([_row(**over)]) == []


#: Pham (#600): elected 2026-11-03, first listed 2026-11-25, seated 2027-01-11.
ELECT = _row(
    role_key="seat-elect:house:ld-4:position-1",
    span_kind="chamber-house-elect",
    span_start_biennium="2027-28",
    span_end_biennium="2027-28",
    valid_from="2026-11-03",
    valid_to="2027-01-10",
    start_basis="dated",
    end_basis="dated",
    valid_from_latest="2026-11-25",
    valid_to_earliest="2027-01-10",
)


def test_a_member_elect_s_window_closes_on_its_first_evidence() -> None:
    """#600: election day, dated, to the first evidence; no column carries that date."""
    assert _failures([ELECT]) == []


def test_a_member_elect_s_window_never_outlasts_it() -> None:
    assert _failures([{**ELECT, "valid_from_latest": "2027-01-20"}])


def test_only_a_member_elect_may_carry_an_evidence_window() -> None:
    assert _failures([{**ELECT, "span_kind": "chamber-house"}])


#: A Vice Chair-elect (#676) HDC's 12-07 slate named and a 12-20 revision dropped: opened
#: between election day and 12-07, closed between 12-07 and 12-19.
PROJECTED = _row(
    role_key="committee-vice-chair-elect-role:31643",
    span_kind="committee-vice-chair-elect",
    span_start_biennium="2027-28",
    span_end_biennium="2027-28",
    valid_from="2026-11-03",
    valid_to="2026-12-19",
    start_basis="dated",
    end_basis="dated",
    valid_from_latest="2026-12-07",
    valid_to_earliest="2026-12-07",
)


def test_a_projected_officer_is_dated_by_two_windows() -> None:
    """#676: the caucus vote between the election and the first printing; a drop between
    the last printing and the eve of the one dropping it."""
    assert _failures([PROJECTED]) == []


def test_only_a_projected_officer_may_carry_a_caucus_window() -> None:
    assert _failures([{**PROJECTED, "span_kind": "committee-vice-chair"}])


def test_a_projected_officer_s_windows_stay_ordered() -> None:
    assert _failures([{**PROJECTED, "valid_to_earliest": "2026-11-01"}])


def test_a_derived_edge_is_never_posed_as_exact() -> None:
    """Invariant 6: an inference keeps its biennium's width unless rule 3 clamps it."""
    assert _failures([{**DERIVED, "valid_from_latest": "1971-08-09"}])
    assert _failures([{**DERIVED, "valid_to_earliest": "1973-05-01"}])


def test_an_open_span_has_no_end_interval() -> None:
    assert _failures([{**OPEN, "valid_to_earliest": "2025-01-01"}])


# The substitutes (#501 D5): nested in a principal's tenure on the same seat, both
# edges dated.

BENSON = _row(
    span_key="benson",
    role_key="seat:senate:ld-6",
    entity_id="01B",
    span_start_biennium="2005-06",
    span_end_biennium="2005-06",
    valid_from="2005-01-01",
    valid_to="2006-12-31",
)
WYSS = _row(
    span_key="wyss",
    role_key="seat:senate:ld-6",
    entity_id="01W",
    span_start_biennium="2005-06",
    span_end_biennium="2005-06",
    valid_from="2005-04-14",
    valid_to="2005-04-16",
    start_basis="dated",
    end_basis="dated",
    membership_type="substitute",
)


def test_a_nested_dated_substitute_passes() -> None:
    assert _failures([BENSON, WYSS], SUBSTITUTES_SQL) == []


def test_a_substitute_with_no_principal_fails() -> None:
    assert len(_failures([WYSS], SUBSTITUTES_SQL)) == 1


def test_a_substitute_outliving_its_principal_fails() -> None:
    assert _failures([BENSON, {**WYSS, "valid_to": "2007-01-01"}], SUBSTITUTES_SQL)


def test_an_undated_substitute_fails() -> None:
    assert _failures([BENSON, {**WYSS, "start_basis": "observed"}], SUBSTITUTES_SQL)


def _term_row(**over) -> dict:
    """An observed 2021-24 tenure on statutory term edges (#598): the 2021-22 term opens
    2021-01-11 and 2023-24's closes 2025-01-12, the day before 2025-26 opens."""
    row = _row(
        span_start_biennium="2021-22",
        span_end_biennium="2023-24",
        valid_from="2021-01-11",
        valid_to="2025-01-12",
        valid_from_latest="2023-01-08",  # 2021-22's last day
        valid_to_earliest="2023-01-09",  # 2023-24's first day
    )
    row.update(over)
    return row


def test_a_statutory_observed_tenure_passes():
    assert _failures([_term_row()]) == []


def test_a_calendar_year_edge_after_1981_is_off_edge():
    """#598: from 1981 an observed edge is the term's day, not Jan 1 / Dec 31."""
    failures = _failures([_term_row(valid_from="2021-01-01", valid_from_latest="2023-01-08")])
    assert ("k", "off_edge") in failures


def test_the_1979_80_seam_ends_on_the_day_before_the_first_statutory_term():
    """1979-80 is before the floor, but its successor's term began 1981-01-12."""
    row = _row(
        span_start_biennium="1979-80",
        span_end_biennium="1979-80",
        valid_from="1979-01-01",
        valid_to="1981-01-11",
        valid_from_latest="1981-01-11",
        valid_to_earliest="1979-01-01",
    )
    assert _failures([row]) == []


def test_the_gates_term_floor_is_the_calendars():
    """The SQL restates the statute's floor; #604 lowering it must move both."""
    floors = set(re.findall(r"< (\d{4}) then make_date", TEST_SQL.read_text()))
    assert floors == {str(STATUTORY_TERM_FLOOR)}


# ---- sightings (#650) ----------------------------------------------------------------
# A committee officer's interval is narrowed by the reports the holder signed: never past
# the biennium rule, and never off the span.


def _officer_row(**over) -> dict:
    """An observed 2023-24 chair, first seen signing 2023-01-20, last 2024-02-10."""
    row = _row(
        role_key="committee-chair-role:902",
        span_kind="committee-chair",
        span_start_biennium="2023-24",
        span_end_biennium="2023-24",
        valid_from="2023-01-09",
        valid_to="2025-01-12",
        valid_from_latest="2023-01-20",
        valid_to_earliest="2024-02-10",
    )
    row.update(over)
    return row


def test_a_sighting_narrowed_officer_interval_passes() -> None:
    assert _failures([_officer_row()]) == []


def test_an_unsighted_officer_interval_is_the_rule_s() -> None:
    assert (
        _failures([_officer_row(valid_from_latest="2025-01-12", valid_to_earliest="2023-01-09")])
        == []
    )


@pytest.mark.parametrize(
    "over",
    [
        # wider than the rule: a start bound past the start term's last day
        {
            "span_end_biennium": "2025-26",
            "valid_to": None,
            "is_active": True,
            "end_basis": "open",
            "valid_to_earliest": None,
            "valid_from_latest": "2025-02-01",
        },
        # an end bound before the end term's first day
        {"valid_to_earliest": "2022-12-01"},
    ],
)
def test_an_officer_interval_wider_than_the_rule_fails(over: dict) -> None:
    assert ("k", "sighted") in _failures([_officer_row(**over)])


def test_an_adopted_officer_s_dated_start_is_exact() -> None:
    """#675: a day-one Journal dates the start, so its interval is the day (rule 4); the
    sightings still narrow the end."""
    adopted = _officer_row(start_basis="dated", valid_from_latest="2023-01-09")
    assert _failures([adopted]) == []
    # an officer only the Journal names: nothing sights it, so the end is the rule's
    assert _failures([{**adopted, "valid_to_earliest": "2023-01-09"}]) == []


def test_an_adopted_officer_s_start_bound_past_its_adoption_fails() -> None:
    """A dated start whose interval still ends at the first sighting was not dated."""
    row = _officer_row(start_basis="dated")
    assert ("k", "inexact_dated") in _failures([row])


def test_only_an_officer_may_narrow_an_observed_interval() -> None:
    """A seat's observed interval is still exactly the rule: no sighting narrows it."""
    assert ("k", "interval") in _failures([_term_row(valid_from_latest="2021-03-01")])


def test_the_gates_officer_kinds_are_the_domain_s() -> None:
    """The SQL restates OFFICER_KINDS twice (6 excludes them, 7 takes them); a fifth title
    must move both, or it would be held to neither rule."""
    lists = re.findall(r"span_kind (?:not )?in \(([^)]*)\)", TEST_SQL.read_text())
    kinds = [set(re.findall(r"'([^']+)'", body)) for body in lists if "committee-" in body]
    assert [k for k in kinds if k & set(OFFICER_KINDS)] == [set(OFFICER_KINDS), set(OFFICER_KINDS)]
    projected = [
        k & set(PROJECTED_OFFICER_KINDS) for k in kinds if k & set(PROJECTED_OFFICER_KINDS)
    ]
    assert projected == [set(PROJECTED_OFFICER_KINDS), set(PROJECTED_OFFICER_KINDS)]
