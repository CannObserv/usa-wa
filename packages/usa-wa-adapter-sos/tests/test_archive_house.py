"""The results archive's House generals (#140): the parse and every #585 guard.

Synthetic workbooks (``archive_fakes``) carry rows shaped like the held file's, the real
races named where a guard came from one. The real workbook is 2.5 MB and stays in the raw
store; the staging model reads it there.
"""

from __future__ import annotations

import pytest
from archive_fakes import ARCHIVE_HEADER, archive_row, archive_table_workbook

from usa_wa_adapter_sos.archive.aliases import BALLOT_ALIASES
from usa_wa_adapter_sos.archive.house import archive_house_winners, house_general_rows
from usa_wa_adapter_sos.results.workbook import WorkbookUnreadable
from usa_wa_common.ballot import position_for
from usa_wa_common.names import fold_token


def _rows(*rows: dict[str, object]) -> list[dict[str, object]]:
    return house_general_rows(archive_table_workbook(list(rows)))


def _seats(rows: list[dict[str, object]]) -> set[tuple[int, int, str, str]]:
    return {(r["election_year"], r["ld"], r["position"], r["candidate"]) for r in rows}


def test_an_even_general_house_race_stages_every_candidacy() -> None:
    rows = _rows(
        archive_row(1990, 1, 1, "Nancy Rust", 18999),
        archive_row(1990, 1, 1, "A Rival", 9000, party="Republican"),
    )
    assert rows == [
        {
            "election_year": 1990,
            "ld": 1,
            "position": "1",
            "candidate": "Nancy Rust",
            "party": "Democratic",
            "votes": 18999,
        },
        {
            "election_year": 1990,
            "ld": 1,
            "position": "1",
            "candidate": "A Rival",
            "party": "Republican",
            "votes": 9000,
        },
    ]


def test_only_even_year_house_generals_stage() -> None:
    """Primaries nominate; an odd-year special's Position label is wrong 6 times in 16 (#585);
    the Senate half is deferred; a congressional race is no legislative seat."""
    rows = _rows(
        archive_row(1990, 2, 1, "Kept General", 100),
        archive_row(1990, 2, 1, "A Primary", 90, kind="Primary"),
        archive_row(2005, 19, 2, "Brian Takko", 100),
        archive_row(1990, 2, None, "A Senator", 100),
        archive_row(
            1990,
            2,
            1,
            "Congress Person",
            100,
            office_type="Federal",
            office="U.S. Representative District #2",
        ),
    )
    assert _seats(rows) == {(1990, 2, "1", "Kept General")}


def test_the_year_is_the_descriptions_never_the_election_date() -> None:
    """31 of 59 general dates are wrong (#585 § 7); 2000's says the 4th, held on the 7th."""
    [row] = _rows(archive_row(2000, 5, 2, "Glenn Anderson", 10, election_date=1))
    assert row["election_year"] == 2000


def test_the_ballot_name_is_read_never_the_last_name() -> None:
    """``LastName`` is a boolean cell for Arthur L. True (#585 § 7)."""
    [row] = _rows(archive_row(1990, 6, 1, "Arthur L. True", 10, last_name=True))
    assert row["candidate"] == "Arthur L. True"


def test_a_race_repeating_another_elections_counts_is_dropped() -> None:
    """The 1983 block repeats 1982 vote for vote under re-keyed names (#585 § Defects 2). Found
    by the counts, so a later even-year race is caught the same way; the first is kept."""
    rows = _rows(
        archive_row(1990, 43, 1, "Art Niemi", 18543),
        archive_row(1990, 43, 1, "Grytting", 3326),
        archive_row(1992, 43, 1, "Arthur Niemi", 18543),
        archive_row(1992, 43, 1, "B. Grytting", 3326),
        archive_row(1992, 43, 2, "Other Seat", 7),
    )
    assert _seats(rows) == {
        (1990, 43, "1", "Art Niemi"),
        (1990, 43, "1", "Grytting"),
        (1992, 43, "2", "Other Seat"),
    }


def test_equal_counts_in_another_office_are_no_repeat() -> None:
    rows = _rows(
        archive_row(1990, 10, 1, "First", 500),
        archive_row(1992, 11, 1, "Second", 500),
    )
    assert _seats(rows) == {(1990, 10, "1", "First"), (1992, 11, "1", "Second")}


def test_a_repeat_is_an_office_repeating_itself() -> None:
    """The Senate repeating itself drops nothing of the House, and equal counts in one office's
    primary and general are no repeat: an unopposed candidate can carry one count in both."""
    rows = _rows(
        archive_row(1982, 45, None, "Senate First", 900),
        archive_row(1984, 45, None, "Senate Again", 900),
        archive_row(1984, 45, 1, "House Kept", 900),
        archive_row(1986, 46, 1, "Unopposed", 700, kind="Primary"),
        archive_row(1986, 46, 1, "Unopposed", 700),
    )
    assert _seats(rows) == {(1984, 45, "1", "House Kept"), (1986, 46, "1", "Unopposed")}


def test_a_race_filed_as_senate_is_never_refiled_and_its_mate_stays() -> None:
    """1990 LD 39: Wynne's House Position 1 race is filed under the Senate office (#585 §
    Defects 1). It stages nothing; the district's correctly labelled Position 2 stays."""
    rows = _rows(
        archive_row(1990, 39, None, "Hans Wynne", 12000),
        archive_row(1990, 39, None, "Wilson", 9000),
        archive_row(1990, 39, 2, "Position Two", 15000),
    )
    assert _seats(rows) == {(1990, 39, "2", "Position Two")}


def test_two_generals_in_one_year_are_refused_never_merged() -> None:
    """The held file has one General per year. A second, unless it repeats the first (and is
    dropped), would pool two elections' candidacies into one race: refuse, never guess."""
    wire = archive_table_workbook(
        [
            archive_row(1990, 5, 1, "First Edition", 100, election_id=24),
            archive_row(1990, 5, 1, "Other Edition", 120, election_id=99),
        ]
    )
    with pytest.raises(WorkbookUnreadable, match="1990"):
        house_general_rows(wire)


def test_a_repeated_general_in_one_year_is_dropped_not_refused() -> None:
    rows = _rows(
        archive_row(1990, 5, 1, "Kept", 100, election_id=24),
        archive_row(1990, 5, 1, "Kept Again", 100, election_id=99),
    )
    assert _seats(rows) == {(1990, 5, "1", "Kept")}


def test_columns_are_found_by_header_not_position() -> None:
    header = tuple(reversed(ARCHIVE_HEADER))
    wire = archive_table_workbook([archive_row(1990, 1, 2, "Grace Cole", 17863)], header=header)
    assert _seats(house_general_rows(wire)) == {(1990, 1, "2", "Grace Cole")}


def test_a_workbook_without_the_archive_columns_is_unreadable() -> None:
    wire = archive_table_workbook([], header=("ElectionID", "Votes"))
    with pytest.raises(WorkbookUnreadable, match="archive"):
        house_general_rows(wire)


class TestWinners:
    """``archive_house_winners``: staged rows → ``{year: {LD: [HousePosition]}}``, winners only,
    through the shared reduction (:func:`~usa_wa_adapter_sos.results.normalize.house_winners`)."""

    def test_winners_only(self) -> None:
        """#585 Recommendation 2: fed the losers, five members publish at a seat they lost."""
        by_year = archive_house_winners(
            _rows(
                archive_row(1992, 31, 1, "Winner One", 20000),
                archive_row(1992, 31, 1, "Les Thomas", 15000),
            )
        )
        assert position_for(by_year[1992], 31, fold_token("Winner"), None) == "Position 1"
        assert position_for(by_year[1992], 31, fold_token("Thomas"), None) is None

    def test_frame_rows_read_a_null_count_as_missing(self) -> None:
        """The dbt model hands rows back through a frame, where a null ``votes`` BIGINT is
        ``NaN``. It reads as a missing count: a sole candidacy is still seated, a contested
        race with one is never ranked."""

        def row(ld: int, candidate: str, votes: float) -> dict[str, object]:
            return {
                "election_year": 1990,
                "ld": ld,
                "position": "1",
                "candidate": candidate,
                "party": "Democratic",
                "votes": votes,
            }

        nan = float("nan")
        by_year = archive_house_winners(
            [row(1, "Nancy Rust", nan), row(2, "Counted One", 10), row(2, "Blank Two", nan)]
        )
        assert position_for(by_year[1990], 1, "rust", None) == "Position 1"
        assert position_for(by_year[1990], 2, "counted", None) is None

    def test_the_curated_alias_positions_its_own_race(self) -> None:
        """Without it Thibaudeau publishes at LD 43 Position 2 for 1995-96, her 1993-94 seat
        carried forward, where Chopp sits: a wrong seat."""
        by_year = archive_house_winners(
            _rows(archive_row(1994, 43, 1, "Patricia (Pat) Thibadeau", 29992))
        )
        assert position_for(by_year[1994], 43, "thibaudeau", None) == "Position 1"

    def test_an_alias_fires_on_its_own_race_only(self) -> None:
        by_year = archive_house_winners(
            _rows(archive_row(1996, 43, 1, "Patricia (Pat) Thibadeau", 29992))
        )
        assert position_for(by_year[1996], 43, "thibaudeau", None) is None

    def test_the_alias_table_is_the_three_measured_house_variants(self) -> None:
        """#585 § 5: the House variants against WSL in the 1990-2006 generals. Never fuzzy."""
        assert BALLOT_ALIASES == {
            (1994, 43, "thibadeau"): "thibaudeau",
            (1998, 18, "penninton"): "pennington",
            (1998, 4, "shindler"): "schindler",
        }

    def test_a_position_outside_the_seat_model_is_skipped(self) -> None:
        """LD 42's third seat (1966-70) has no ``seat:house:ld-42:position-3`` (#585 § 3)."""
        by_year = archive_house_winners(_rows(archive_row(1966, 42, 3, "Veroske", 10)))
        assert by_year.get(1966, {}) == {}
