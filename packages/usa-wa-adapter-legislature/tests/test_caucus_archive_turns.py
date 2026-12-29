"""Which Internet Archive folder a run asks for, in what order, and how old its last good
read is (#816)."""

from __future__ import annotations

from datetime import date, timedelta

import pytest

from usa_wa_adapter_legislature.caucus.archive_turns import (
    ALERT_AFTER_DAYS,
    BUSY,
    CLOSED_EVERY_DAYS,
    NOT_ASKED,
    READ,
    REFUSED,
    Folder,
    FolderHistory,
    folder_history,
    is_live,
    turns,
)
from usa_wa_adapter_legislature.caucus.resources import CYCLE_2027_28 as CYCLE

CODES = ("src", "hrc")
NOV, DEC, JAN = (2026, 11), (2026, 12), (2027, 1)


def _run(day: date, *, dry_run: bool = False, **folders: dict[str, str]) -> dict:
    """One finished run's counters in the #816 shape: ``src={"2026/12": "read"}``."""
    return {
        "today": day.isoformat(),
        "dry_run": dry_run,
        "caucuses": {code: {"unreadable": None, "folders": f} for code, f in folders.items()},
    }


#: A recent read of November's closed folder: it isn't due again until 12-31.
NOVEMBER_READ = _run(date(2026, 12, 24), src={"2026/11": READ}, hrc={"2026/11": READ})


def _old_run(day: date, **unreadable: str | None) -> dict:
    """One finished run's counters as written before #816: no ``folders``."""
    return {
        "today": day.isoformat(),
        "dry_run": False,
        "caucuses": {code: {"unreadable": why} for code, why in unreadable.items()},
    }


def _turns(today: date, history: list[dict]) -> list[str]:
    known = folder_history(history, CODES, CYCLE)
    return [f"{f.code} {f.label}" for f in turns(CODES, CYCLE, today, known)]


class TestLive:
    @pytest.mark.parametrize(
        ("month", "today", "live"),
        [
            (DEC, date(2026, 12, 1), True),
            (NOV, date(2026, 12, 14), True),
            (NOV, date(2026, 12, 15), False),
            (DEC, date(2027, 1, 11), True),  # day one: December's uploads still matter
            (JAN, date(2027, 1, 1), True),
        ],
    )
    def test_a_folder_is_live_until_two_weeks_past_its_month(self, month, today, live) -> None:
        assert is_live(Folder("src", *month), today) is live


class TestFolderHistory:
    def test_a_read_folder_keeps_its_latest_day(self) -> None:
        known = folder_history(
            [
                _run(date(2026, 12, 20), src={"2026/12": BUSY}),
                _run(date(2026, 12, 19), src={"2026/12": READ}),
                _run(date(2026, 12, 18), src={"2026/12": READ}),
            ],
            CODES,
            CYCLE,
        )
        december = Folder("src", *DEC)
        assert known.read == {december: date(2026, 12, 19)}
        assert known.asked == {december: 0}  # the busy run asked it too

    def test_a_folder_not_asked_is_neither_read_nor_asked(self) -> None:
        known = folder_history([_run(date(2026, 12, 20), src={"2026/12": NOT_ASKED})], CODES, CYCLE)
        assert known == FolderHistory()

    def test_a_refusal_was_asked(self) -> None:
        known = folder_history([_run(date(2026, 12, 20), src={"2026/12": REFUSED})], CODES, CYCLE)
        assert known.asked and not known.read

    def test_a_dry_run_asked_but_kept_nothing(self) -> None:
        """Its finds were not archived, so it can't stand as the folder's last good read."""
        known = folder_history(
            [_run(date(2026, 12, 20), dry_run=True, src={"2026/12": READ})], CODES, CYCLE
        )
        assert known.asked and not known.read

    def test_a_run_into_another_store_is_no_good_read(self) -> None:
        """``--root /tmp/check`` is the same job in the same ledger, but production never got
        what it found. A row from before the root was recorded is taken as this store's."""
        day = date(2026, 12, 20)
        elsewhere = {**_run(day, src={"2026/12": READ}), "root": "/tmp/check"}
        here = {**_run(day - timedelta(days=1), src={"2026/12": READ}), "root": "/raw"}
        known = folder_history([elsewhere, here], CODES, CYCLE, root="/raw")
        assert known.read == {Folder("src", *DEC): day - timedelta(days=1)}
        assert known.asked == {Folder("src", *DEC): 0}

    def test_a_run_from_before_816_read_every_month_or_none(self) -> None:
        """#708's rows say only whether the caucus was readable: a good one had read every
        month started by then; a failed one threw its other answers away."""
        known = folder_history(
            [
                _old_run(date(2026, 12, 26), src="503", hrc="ArchiveBusy: not asked: busy"),
                _old_run(date(2026, 12, 25), src="503", hrc=None),
                _old_run(date(2026, 12, 24), src=None, hrc="504"),
            ],
            CODES,
            CYCLE,
        )
        assert known.read == {
            Folder("src", *NOV): date(2026, 12, 24),
            Folder("src", *DEC): date(2026, 12, 24),
            Folder("hrc", *NOV): date(2026, 12, 25),
            Folder("hrc", *DEC): date(2026, 12, 25),
        }
        assert known.asked[Folder("src", *DEC)] == 0
        assert known.asked[Folder("hrc", *DEC)] == 1  # 12-26 never reached it

    def test_a_row_that_is_not_a_recheck_is_passed_over(self) -> None:
        rows = [
            {"caucus": "hdc", "resource_id": "coc:x", "unchanged": False},
            {},
            {"caucuses": {}, "cycle_closed": True, "today": "2027-01-12"},
            {"caucuses": {"src": {"unreadable": None}}},  # no date to credit
        ]
        assert folder_history(rows, CODES, CYCLE) == FolderHistory()


class TestDaysUnread:
    def test_it_counts_from_the_last_good_read(self) -> None:
        december = Folder("src", *DEC)
        known = FolderHistory(read={december: date(2026, 12, 24)})
        assert known.days_unread(december, date(2026, 12, 29)) == 5

    def test_a_folder_never_read_counts_from_its_months_first_day(self) -> None:
        january = Folder("src", *JAN)
        assert FolderHistory().days_unread(january, date(2027, 1, 1)) == 0
        assert FolderHistory().days_unread(january, date(2027, 1, 6)) == ALERT_AFTER_DAYS


class TestStale:
    """The age at which an unread folder is an alert."""

    def test_a_live_folder_is_stale_at_five_days(self) -> None:
        december = Folder("src", *DEC)
        known = FolderHistory(read={december: date(2026, 12, 24)})
        assert not known.is_stale(december, date(2026, 12, 28))
        assert known.is_stale(december, date(2026, 12, 29))

    def test_a_closed_folder_is_stale_five_days_past_its_weekly_turn(self) -> None:
        """Closing a folder must not silence it: a late-November upload the Archive captured
        after the last read would otherwise be missed for good, with every run exit 0."""
        november = Folder("hrc", *NOV)
        known = FolderHistory(read={november: date(2026, 12, 8)})
        limit = CLOSED_EVERY_DAYS + ALERT_AFTER_DAYS
        assert not known.is_stale(november, date(2026, 12, 8) + timedelta(days=limit - 1))
        assert known.is_stale(november, date(2026, 12, 8) + timedelta(days=limit))


class TestTurns:
    def test_a_stale_closed_folder_takes_its_turn_with_the_live_ones(self) -> None:
        """Asked last, a busy live folder would hide it every day."""
        asked = _turns(
            date(2026, 12, 27),
            [
                _run(date(2026, 12, 26), src={"2026/12": READ, "2026/11": NOT_ASKED}),
                _run(date(2026, 12, 15), src={"2026/12": READ, "2026/11": READ}),
            ],
        )
        assert asked.index("src 2026/11") < asked.index("src 2026/12")

    def test_the_current_month_is_asked_first(self) -> None:
        good = {"2026/11": READ, "2026/12": READ}
        asked = _turns(date(2026, 12, 11), [_run(date(2026, 12, 10), src=good, hrc=good)])
        assert [a.split()[1] for a in asked] == ["2026/12", "2026/12", "2026/11", "2026/11"]

    def test_from_january_first_that_is_january(self) -> None:
        good = {"2026/12": READ}
        asked = _turns(date(2027, 1, 1), [_run(date(2026, 12, 31), src=good, hrc=good)])
        assert [a.split()[1] for a in asked[:2]] == ["2027/01", "2027/01"]
        assert "2027/01" not in " ".join(_turns(date(2026, 12, 31), []))

    def test_a_closed_month_is_asked_weekly_and_last(self) -> None:
        def on(day: date) -> list[str]:
            return _turns(
                day,
                [
                    _run(date(2026, 12, 20), src={"2026/12": READ}, hrc={"2026/12": READ}),
                    _run(
                        date(2026, 12, 15),
                        src={"2026/11": READ, "2026/12": READ},
                        hrc={"2026/11": READ, "2026/12": READ},
                    ),
                ],
            )

        assert not [a for a in on(date(2026, 12, 21)) if a.endswith("2026/11")]
        assert [a.split()[1] for a in on(date(2026, 12, 22))] == ["2026/12"] * 2 + ["2026/11"] * 2

    def test_the_caucus_asked_least_recently_goes_first(self) -> None:
        """The 12-26 to 12-28 case: SRC failed, so HRC was never asked, three days running."""
        asked = _turns(
            date(2026, 12, 27),
            [
                _run(date(2026, 12, 26), src={"2026/12": BUSY}, hrc={"2026/12": NOT_ASKED}),
                _run(date(2026, 12, 25), src={"2026/12": BUSY}, hrc={"2026/12": READ}),
                NOVEMBER_READ,
            ],
        )
        assert asked[0] == "hrc 2026/12"

    def test_a_tie_goes_to_the_older_good_read_then_takes_turns_by_day(self) -> None:
        both = _run(date(2026, 12, 26), src={"2026/12": BUSY}, hrc={"2026/12": READ})
        assert _turns(date(2026, 12, 27), [both, NOVEMBER_READ])[0] == "src 2026/12"
        firsts = {_turns(date(2026, 12, day), [])[0] for day in (1, 2)}
        assert firsts == {"src 2026/12", "hrc 2026/12"}

    def test_a_live_folder_left_out_yesterday_comes_before_one_asked(self) -> None:
        asked = _turns(
            date(2027, 1, 5),
            [
                _run(
                    date(2027, 1, 4),
                    src={"2027/01": READ, "2026/12": READ},
                    hrc={"2027/01": BUSY, "2026/12": NOT_ASKED},
                ),
                _run(date(2027, 1, 3), hrc={"2027/01": READ, "2026/12": READ}),
            ],
        )
        assert asked.index("hrc 2026/12") < asked.index("hrc 2027/01")

    def test_an_archive_always_busy_still_alternates_the_caucuses(self) -> None:
        """Every query fails, so each run asks one folder. No caucus goes unasked for two
        runs in a row, and no live folder is left out for good."""
        history: list[dict] = []
        firsts = []
        for n in range(8):
            day = date(2027, 1, 2) + timedelta(days=n)
            known = folder_history(history, CODES, CYCLE)
            first, *rest = turns(CODES, CYCLE, day, known)
            folders: dict[str, dict[str, str]] = {code: {} for code in CODES}
            folders[first.code][first.label] = BUSY
            for folder in rest:
                folders[folder.code][folder.label] = NOT_ASKED
            history.insert(0, _run(day, **folders))
            firsts.append(first)
        assert all(a.code != b.code for a, b in zip(firsts, firsts[1:], strict=False))
        assert len(set(firsts[:4])) == 4
