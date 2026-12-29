"""Which Internet Archive folder a caucus re-check asks for, and how old its last read is (#816).

SRC and HRC are read through the Archive's index, one WordPress upload folder
(``wp-content/uploads/<yyyy>/<mm>/``) at a time. The index fails about a quarter of our
queries, and after one busy answer the run stops asking (#708). So which folder goes first
decides what is read at all.

Until #816 a caucus counted as read only when every month answered in the same run, the
oldest month went first, and the caucus unread longest led every day. One failing folder
then hid the others: HRC was not asked at all on 2026-12-26, 12-27 or 12-28. Now **each folder
stands on its own**:

- **Live folders are asked every run:** the current month's, and an earlier one's for
  :data:`LIVE_DAYS` after its month ended, since the Archive captures a file days after its
  upload. **A closed folder is asked weekly** (:data:`CLOSED_EVERY_DAYS`), after every live
  one: HRC's 2020/12 file was first captured on 2021-01-26.
- **The caucus asked least recently leads,** so no caucus goes unasked two runs in a row.
  Within a caucus, so does the folder asked least recently, and the current month on a tie.
- **An alert is the age of a folder's last good read,** not a count of failed runs:
  :data:`ALERT_AFTER_DAYS` for a live folder, and as long past its weekly turn for a closed
  one, which by then takes its turn with the live ones. A folder the run never reached isn't
  a failure. It only ages.

Pure: the history is the job's own finished runs' counters
(:func:`clearinghouse_core.runs.recent_counters`), newest first.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, timedelta
from itertools import chain, zip_longest

from usa_wa_adapter_legislature.caucus.resources import CaptureCycle

#: Days since a live folder's last good read that make an alert (owner, 2026-12-29).
ALERT_AFTER_DAYS = 5

#: Days past its month's end that a folder is still asked every run. Two weeks keeps
#: December live through day one, when its late uploads matter most.
LIVE_DAYS = 14

#: Days between two good reads of a closed folder.
CLOSED_EVERY_DAYS = 7

#: What a run did with a folder that was due, as the ledger's counters record it.
READ = "read"
BUSY = "busy"
REFUSED = "refused"
NOT_ASKED = "not_asked"

#: How many runs ago a folder never asked was asked.
_NEVER = 1_000_000


@dataclass(frozen=True, order=True)
class Folder:
    """One caucus's WordPress upload folder for one month."""

    code: str
    year: int
    month: int

    @property
    def label(self) -> str:
        """``2026/12``: the folder's path, and its key in the counters."""
        return f"{self.year}/{self.month:02d}"

    @property
    def first_day(self) -> date:
        """The first day an upload can be filed here."""
        return date(self.year, self.month, 1)


@dataclass(frozen=True)
class FolderHistory:
    """What the finished runs say of each folder."""

    #: The day of the last good read whose finds were kept.
    read: Mapping[Folder, date] = field(default_factory=dict)
    #: How many runs ago the folder was last asked, whatever came back (0 = the newest run).
    asked: Mapping[Folder, int] = field(default_factory=dict)

    def days_unread(self, folder: Folder, today: date) -> int:
        """Days since ``folder``'s last good read, or since its month began."""
        return (today - self.read.get(folder, folder.first_day)).days

    def is_stale(self, folder: Folder, today: date) -> bool:
        """Whether ``folder`` has gone unread long enough to alert."""
        turn = 0 if is_live(folder, today) else CLOSED_EVERY_DAYS
        return self.days_unread(folder, today) >= turn + ALERT_AFTER_DAYS

    def runs_ago(self, folder: Folder) -> int:
        """How many runs ago ``folder`` was asked; a large number for never."""
        return self.asked.get(folder, _NEVER)


def _states(outcome: Mapping, code: str, day: date, cycle: CaptureCycle) -> dict[Folder, str]:
    """What one run did with each of a caucus's folders."""
    if "folders" in outcome:
        states = {}
        for label, state in outcome["folders"].items():
            year, month = label.split("/")
            states[Folder(code, int(year), int(month))] = state
        return states
    # Before #816 a run said only whether the caucus was readable: a good one had read every
    # month started by then, and a failed one threw its other answers away.
    reason = outcome.get("unreadable")
    if reason and reason.startswith("ArchiveBusy"):
        return {}
    return {folder: BUSY if reason else READ for folder in _started(code, cycle, day)}


def folder_history(
    history: Sequence[Mapping],
    codes: Iterable[str],
    cycle: CaptureCycle,
    *,
    root: str | None = None,
) -> FolderHistory:
    """Each folder's last good read and last ask, from the job's finished runs' counters,
    newest first. A row that isn't a re-check (an operator file or email, a closed cycle)
    says nothing. A good read is one whose finds this store (``root``) has: a dry run, or a
    run into another ``--root``, only asked. A row naming no root is taken as this store's."""
    read: dict[Folder, date] = {}
    asked: dict[Folder, int] = {}
    codes = tuple(codes)
    for runs_ago, counters in enumerate(history):
        if not counters.get("today"):
            continue
        day = date.fromisoformat(counters["today"])
        kept = not counters.get("dry_run") and (counters.get("root") or root) == root
        for code in codes:
            outcome = (counters.get("caucuses") or {}).get(code)
            if outcome is None:
                continue
            for folder, state in _states(outcome, code, day, cycle).items():
                if state != NOT_ASKED:
                    asked.setdefault(folder, runs_ago)
                if state == READ and kept:
                    read[folder] = max(day, read.get(folder, day))
    return FolderHistory(read=read, asked=asked)


def _started(code: str, cycle: CaptureCycle, today: date) -> list[Folder]:
    """The cycle's folders whose month has begun (#708): WordPress files an upload by its
    day, so a month still to come holds nothing."""
    folders = [Folder(code, year, month) for year, month in cycle.months()]
    return [folder for folder in folders if folder.first_day <= today]


def is_live(folder: Folder, today: date) -> bool:
    """Whether ``folder`` is asked every run: its month is current, or ended within
    :data:`LIVE_DAYS`."""
    next_month = (folder.first_day + timedelta(days=32)).replace(day=1)
    return today < next_month + timedelta(days=LIVE_DAYS)


def _interleave(folders: Iterable[Sequence[Folder]]) -> list[Folder]:
    """The first of each caucus, then the second of each, and so on."""
    return [f for f in chain.from_iterable(zip_longest(*folders)) if f is not None]


def turns(
    codes: Iterable[str], cycle: CaptureCycle, today: date, known: FolderHistory
) -> list[Folder]:
    """The folders due today, in the order to ask them (the module docstring)."""
    live: dict[str, list[Folder]] = {}
    closed: dict[str, list[Folder]] = {}
    codes = sorted(codes)
    for code in codes:
        started = sorted(
            _started(code, cycle, today),
            key=lambda f: (-known.runs_ago(f), -f.first_day.toordinal()),
        )
        # A stale closed folder joins the live ones: asked last, a busy one hides it daily.
        live[code] = [f for f in started if is_live(f, today) or known.is_stale(f, today)]
        closed[code] = [
            f
            for f in started
            if f not in live[code]
            and (f not in known.read or known.days_unread(f, today) >= CLOSED_EVERY_DAYS)
        ]
    # A tie takes turns by day, so the sort below, which is stable, starts elsewhere each day.
    turn = today.toordinal() % len(codes) if codes else 0
    order = sorted(
        codes[turn:] + codes[:turn],
        key=lambda code: (
            -min((known.runs_ago(f) for f in live[code]), default=_NEVER),
            -max((known.days_unread(f, today) for f in live[code]), default=0),
        ),
    )
    return _interleave([live[c] for c in order]) + _interleave([closed[c] for c in order])
