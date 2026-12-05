"""The President of the Senate (#479): the members PDF's table → spans on the Senate's role,
and the chair of Senate Rules the President holds ex officio.

**Who.** ``stg_roster_officers`` stages the *Presidents of the Senate* table of the members PDF
(``legroster:<revision>``): one row per holder per session, its title as printed. Each printed
holder joins a registered person through :data:`PRESIDENT_HOLDERS`, curated, **exact or the
build fails**: a holder the table adds is identified by hand, with the evidence, never by a
guessed name (#383's rule). Twelve sat in the Legislature and join the person they already
are — the PDF's *Index of Members and Officers* tags each as an officer, with their districts;
nine never sat, and are registered under the roster key the members PDF's own fold mints
(``adjudicate register``, the deploy's host step).

**What.** One ``president`` span per row, on ``president-role:usa_wa_senate``: the table's
session mapped to its biennium, never merged across sessions (one row, one citation). Edges
are ``observed`` at the term's edges, open in the current biennium. The four the table's
annotations date are curated in :data:`PRESIDENT_EDGES`, each naming the clause it reads, so a
reprinted annotation fails the build rather than keeping a date the edition no longer prints.
**A new biennium waits for its edition** (CR 3): until an archived members PDF prints the
current biennium's session, no President span is open (the last closes at its term's end,
``observed``) and that biennium's listed chair counts ``chair_no_president``. From 2027-01-11
that is Heck's 2027-28, until the edition after the 2027 session. Nothing carries a holder
forward: the table prints sessions, and a term's length is not a sighting.

**The day-one Journal, for a biennium the table does not print yet** (#695, H1). The President
calls the Senate to order on a session's first day, and the Senate Journal's opening names
them, its last page signed by them (``stg_journal_presiding_officers``). For a biennium no
edition prints a session of, that reading opens the President span: ``dated`` at the day the
Journal presided, cited to the Journal, its holder and title through the same curated maps,
exact or the build fails. **Once an edition prints the session, the table's span stands
alone** (observed at the term's edges, cited to the edition), so every biennium the table
prints reads the same way; the Journal gives way, counted ``journal_gave_way``. A Journal
President the table's session does not print fails the build (two sources disagreeing is
adjudicated, never picked between), as do two Journal Presidents in one biennium. The owner's
rule (2026-12-05): no carry-forward; "we should confirm in the daily journal".
How the holder holds the office is the title's: a Lt. Governor ``ex_officio``; the Senate's
own President (Smith, 1903) ``principal``; the Pro Tem it prints as President (Paulhamus,
1911) ``acting``. A successor's row prints no title, so its type is curated with its edges.

**The Rules chair.** Senate Rule 50 makes the Lt. Governor "the chair of the committee on
rules", and the directories print the President as its chair in every biennium from 1991-92
(#644). Those rows are refused as members (``printed_names.presiding_chair``) and are the
evidence here: for each biennium a directory edition or a day-one Journal prints the chair of
a presiding-officer committee, each of the biennium's Presidents holds ``committee-chair`` on
that committee, ``ex_officio``, on that President span's own edges (a mid-biennium succession
hands the chair on with the office). A biennium no source lists builds no chair, and one no
President span covers builds none and is counted. Before 1991-92 there is no committee org
to hold it (#681's).
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import date
from typing import Any

from clearinghouse_domain_legislative.boundary_basis import BASIS_DATED, BASIS_OBSERVED
from clearinghouse_domain_legislative.membership_types import (
    MEMBERSHIP_ACTING,
    MEMBERSHIP_EX_OFFICIO,
    MEMBERSHIP_PRINCIPAL,
)
from clearinghouse_domain_legislative.span_kinds import KIND_COMMITTEE_CHAIR, KIND_PRESIDENT
from clearinghouse_domain_legislative.tenure_spans import TenureSpan
from clearinghouse_domain_legislative.terms import biennium_for_date
from usa_wa_adapter_legislature.coverage import WSL_SOURCE_SLUG
from usa_wa_adapter_legislature.role_keys import committee_officer_span_discriminator
from usa_wa_adapter_legislature.roster_pdf.coverage import ROSTER_SOURCE_SLUG
from usa_wa_common.legislative_calendar import WA_TERMS
from usa_wa_common.names import fold_token
from usa_wa_pipeline.conformed import printed_names
from usa_wa_pipeline.conformed.adopted import DAY_ONE_COMMITTEES
from usa_wa_pipeline.conformed.cells import day as _day
from usa_wa_pipeline.conformed.cells import text as _text
from usa_wa_pipeline.conformed.listed import DIRECTORY_COMMITTEES

#: The President's office sits on the Senate (``usa_wa_common.orgs``).
SENATE_ORG = "usa_wa_senate"


@dataclass(frozen=True)
class Holder:
    """A registered person: the family their key belongs to, and the key's value."""

    source: str
    member_id: str


def _wsl(member_id: str) -> Holder:
    return Holder(WSL_SOURCE_SLUG, member_id)


def _roster(key: str) -> Holder:
    return Holder(ROSTER_SOURCE_SLUG, key)


#: Curated: the table's printed holder → the registered person (#479, measured 2026-12-05 on
#: ``legroster:2025-06-05``). A legislator's evidence is the PDF's own *Index of Members and
#: Officers*, which tags the entry as an officer and gives the districts, matching the roster
#: rows on name, chamber, district and era; never a surname alone. A holder who never sat has
#: no index district and is registered under the key their printed name folds to.
PRESIDENT_HOLDERS: dict[str, Holder] = {
    # never sat in the Legislature: registered by `adjudicate register` (#479's host step)
    "Charles E. Laughton": _roster("charleselaughton:1889"),
    "Thurston Daniels": _roster("thurstondaniels:1897"),
    "Henry McBride": _roster("henrymcbride:1901"),
    "M. E. Hay": _roster("mehay:1909"),
    "Louis F. Hart": _roster("louisfhart:1913"),
    "William J. Coyle": _roster("williamjcoyle:1921"),
    # `Meyers, Victor A.*` in the index; `Meyers, Jr., Victor A.*` (H-31) is another person,
    # `victorameyersjr:1959`
    "Victor A. Meyers": _roster("victorameyers:1933"),
    "Emmett T. Anderson": _roster("emmetttanderson:1953"),
    "John A. Cherberg": _roster("johnacherberg:1957"),
    # sat: `Luce, F. H.* (President of the Senate) S-1, S-4`
    "F. H. Luce": _roster("fhluce:1889"),
    # `Smith, Dr. John James* (President of the Senate) S-24, S-30, H-38`
    "Dr. John James Smith": _roster("johnjamessmith:1899"),
    # `Coon, Charles E.* (President of the Senate) H-33`
    "Charles E. Coon": _roster("charlesecoon:1919"),
    # `Ruth, A. S.* (President Pro Tempore) S-18, S-22`; the Pro Tem table's 1909 row
    "A.S. Ruth": _roster("asruth:1901"),
    # `Paulhamus, W. H.* (President Pro Tempore, President of the Senate) S-25`
    "W. H. Paulhamus": _roster("whpaulhamus:1907"),
    # `Carlyon, Phillip H.* (President Pro Tempore) S-22, H-28`; the Pro Tem table prints
    # `Phillip H. Carlyon` with the same annotation and residence
    "P. H. Carlyon": _roster("philliphcarlyon:1907"),
    # `Johnson, W. Lon* (President of the Senate) S-2`
    "W. Lon Johnson": _roster("wlonjohnson:1919"),
    # `Gellatly, John A.* (President of the Senate) H-56`
    "John A. Gellatly": _roster("johnagellatly:1919"),
    # `Pritchard, Joel M.* (President of the Senate) S-36, H-36`
    "Joel M. Pritchard": _roster("joelmpritchard:1959"),
    # `Owen, Brad (President of the Senate) S-35, H-24`
    "Brad Owen": _wsl("321"),
    # `Habib, Cyrus (President of the Senate) H-48, S-48`
    "Cyrus Habib": _wsl("17216"),
    # `Heck, Dennis L. (President of the Senate, Chief Clerk of the House) H-17`;
    # `dennislheck:1977` is already merged into this person
    "Denny Heck": _wsl("31656"),
}


@dataclass(frozen=True)
class CuratedEdges:
    """A session's dated edges, read from one annotation clause the session prints.

    A start or end known to a month is that month's window: ``start``/``end`` is the outer
    bound, ``start_window_end``/``end_window_start`` the inner one."""

    reads: str
    membership_type: str | None = None
    start: date | None = None
    start_window_end: date | None = None
    end: date | None = None
    end_window_start: date | None = None


#: Curated: ``(session year, printed holder)`` → the edges the table's annotations date
#: (#479). A successor's ``membership_type`` is here too: its row prints no title.
PRESIDENT_EDGES: dict[tuple[int, str], CuratedEdges] = {
    (1909, "M. E. Hay"): CuratedEdges(
        reads="named governor upon the death of Governor Cosgrave in March 1909",
        end=date(1909, 3, 31),
        end_window_start=date(1909, 3, 1),
    ),
    # "Elected President in 1909 to succeed President Hay": the month is Hay's clause's
    (1909, "A.S. Ruth"): CuratedEdges(
        reads="named governor upon the death of Governor Cosgrave in March 1909",
        membership_type=MEMBERSHIP_PRINCIPAL,
        start=date(1909, 3, 1),
        start_window_end=date(1909, 3, 31),
    ),
    (1919, "Louis F. Hart"): CuratedEdges(
        reads="named governor upon the death of Governor Lister in February 1919",
        end=date(1919, 2, 28),
        end_window_start=date(1919, 2, 1),
    ),
    # elected President 1920-03-20: no second span in one biennium (span_key), a known limit
    (1919, "P. H. Carlyon"): CuratedEdges(
        reads="Appointed Acting President February 2, 1919",
        membership_type=MEMBERSHIP_ACTING,
        start=date(1919, 2, 2),
    ),
}

#: The printed title, folded → how its holder holds the office.
_TITLE_TYPES = {
    "lt governor": MEMBERSHIP_EX_OFFICIO,
    # the day-one Journal's opening spells it out (#695)
    "lieutenant governor": MEMBERSHIP_EX_OFFICIO,
    "president": MEMBERSHIP_PRINCIPAL,
    "president pro tem": MEMBERSHIP_ACTING,
}


@dataclass
class PresidentReport:
    """What the builds did: table rows read, spans built, rows (and day-one Journal
    readings, #695) after the current biennium, spans a Journal opened (``journal_built``),
    Journal readings that gave way to a session the table prints (``journal_gave_way``),
    chairs built, and listed Rules-chair bienniums with no President span."""

    counts: Counter = field(default_factory=Counter)

    def counters(self) -> dict[str, int]:
        """The report as plain data."""
        return dict(sorted(self.counts.items()))


def _title_key(title: str) -> str:
    return " ".join(fold_token(part) for part in title.replace(".", " ").split())


def _title_membership(title: str | None, who: str) -> str:
    membership = _TITLE_TYPES.get(_title_key(title)) if title else None
    if membership is None:
        raise ValueError(
            f"{who} prints title {title!r}, which no membership type is curated for: add it "
            "to usa_wa_pipeline/conformed/presidents.py"
        )
    return membership


def _membership(row: Mapping[str, Any], curated: CuratedEdges | None) -> str:
    if curated is not None and curated.membership_type is not None:
        return curated.membership_type
    who = f"the {row.get('year')} President of the Senate {row.get('name')!r}"
    return _title_membership(_text(row.get("title")), who)


def _holder(name: str, year: int) -> Holder:
    holder = PRESIDENT_HOLDERS.get(name)
    if holder is None:
        raise ValueError(
            f"the {year} President of the Senate {name!r} is no curated person: identify them "
            "with their evidence in PRESIDENT_HOLDERS (usa_wa_pipeline/conformed/presidents.py)"
            " and register a new key with `adjudicate register`"
        )
    return holder


def _session_clauses(rows: Sequence[Mapping[str, Any]]) -> dict[int, str]:
    clauses: dict[int, list[str]] = {}
    for row in rows:
        clauses.setdefault(int(row["year"]), []).append(_text(row.get("annotation")) or "")
    return {year: " ".join(texts) for year, texts in clauses.items()}


def _span(row: Mapping[str, Any], *, current_biennium: str, clauses: dict[int, str]) -> TenureSpan:
    year, name = int(row["year"]), str(row["name"])
    biennium = biennium_for_date(date(year, 1, 1))
    curated = PRESIDENT_EDGES.get((year, name))
    if curated is not None and curated.reads not in clauses.get(year, ""):
        raise ValueError(
            f"PRESIDENT_EDGES[({year}, {name!r})] reads {curated.reads!r}, which the {year} "
            "session no longer prints: re-adjudicate it in "
            "usa_wa_pipeline/conformed/presidents.py"
        )
    start, start_basis, start_window_end = WA_TERMS.start(biennium), BASIS_OBSERVED, None
    end: date | None = WA_TERMS.end(biennium)
    end_basis, end_window_start = None, None
    if curated is not None and curated.start is not None:
        start, start_basis, start_window_end = curated.start, BASIS_DATED, curated.start_window_end
    if curated is not None and curated.end is not None:
        end, end_basis, end_window_start = curated.end, BASIS_DATED, curated.end_window_start
    elif biennium == current_biennium:
        end = None
    holder = _holder(name, year)
    return TenureSpan(
        member_id=holder.member_id,
        kind=KIND_PRESIDENT,
        discriminator=SENATE_ORG,
        start_biennium=biennium,
        end_biennium=biennium,
        valid_from=start,
        valid_to=end,
        is_active=end is None,
        start_basis=start_basis,
        end_basis=end_basis,
        membership_type=_membership(row, curated),
        start_window_end=start_window_end,
        end_window_start=end_window_start,
        terms=WA_TERMS,
    )


def _check_curated_rows_present(rows: Sequence[Mapping[str, Any]]) -> None:
    """Every curated edge of a session the table prints names a row it prints (CR 1): a
    holder lost from a session (a parse that dropped a line) fails the build, rather than
    publishing the session with one President fewer."""
    printed = {(int(row["year"]), str(row["name"])) for row in rows}
    years = {year for year, _ in printed}
    missing = sorted(key for key in PRESIDENT_EDGES if key[0] in years and key not in printed)
    if missing:
        raise ValueError(
            f"PRESIDENT_EDGES names {missing}, which the table no longer prints: a lost row, "
            "or a holder to re-adjudicate in usa_wa_pipeline/conformed/presidents.py"
        )


def _printed_holders(rows: Iterable[Mapping[str, Any]]) -> dict[str, set[Holder | None]]:
    """Each biennium the table prints a session of → the curated holders it prints for it
    (``None`` for a name no one is curated for: the span build fails on it)."""
    printed: dict[str, set[Holder | None]] = {}
    for row in rows:
        biennium = biennium_for_date(date(int(row["year"]), 1, 1))
        printed.setdefault(biennium, set()).add(PRESIDENT_HOLDERS.get(str(row["name"])))
    return printed


def journal_presidents(
    presiding: Iterable[Mapping[str, Any]], rows: Iterable[Mapping[str, Any]]
) -> tuple[dict[str, list[Mapping[str, Any]]], int]:
    """``(biennium → the Journal readings that open it, how many gave way)`` (#695, H1).

    A reading stands only for a biennium the table prints no session of. Where the table
    prints one, the reading gives way, and must name one of the session's holders: a Journal
    President the table does not print fails the build. Two Journals naming two Presidents
    in one biennium fail it too. A refused reading is no reading."""
    printed = _printed_holders(rows)
    standing: dict[str, list[Mapping[str, Any]]] = {}
    gave_way = 0
    for row in presiding:
        name = _text(row.get("printed_name"))
        if _text(row.get("refusal")) or name is None:
            continue
        biennium = str(row["biennium"])
        if biennium in printed:
            # the holder, not the printed form: one person printed two ways is no
            # disagreement (CR 1); an uncurated Journal name fails on its curation
            if _holder(name, int(biennium[:4])) not in printed[biennium]:
                raise ValueError(
                    f"the {biennium} day-one Journal ({row.get('journal')}) names {name!r} "
                    "presiding, whom the members PDF's table does not print for that session: "
                    "adjudicate the two sources"
                )
            gave_way += 1
            continue
        readings = standing.setdefault(biennium, [])
        others = {str(other["printed_name"]) for other in readings} - {name}
        if others:
            raise ValueError(
                f"the {biennium} day-one Journals name two Presidents, {sorted(others)} and "
                f"{name!r}: adjudicate them in usa_wa_pipeline/conformed/presidents.py"
            )
        readings.append(row)
    return standing, gave_way


def _journal_span(readings: Sequence[Mapping[str, Any]], *, current_biennium: str) -> TenureSpan:
    """A biennium's President from its day-one Journal: dated at the earliest day presided."""
    first = min(readings, key=lambda row: _day(row["presided_on"]) or date.max)
    biennium, name, day = (
        str(first["biennium"]),
        str(first["printed_name"]),
        _day(first["presided_on"]),
    )
    if day is None:
        raise ValueError(f"the {biennium} day-one Journal reading {dict(first)!r} has no day")
    holder = _holder(name, day.year)
    end = None if biennium == current_biennium else WA_TERMS.end(biennium)
    who = f"the {biennium} day-one Journal's President {name!r}"
    return TenureSpan(
        member_id=holder.member_id,
        kind=KIND_PRESIDENT,
        discriminator=SENATE_ORG,
        start_biennium=biennium,
        end_biennium=biennium,
        valid_from=day,
        valid_to=end,
        is_active=end is None,
        start_basis=BASIS_DATED,
        end_basis=None,
        membership_type=_title_membership(_text(first.get("title")), who),
        terms=WA_TERMS,
    )


def build_president_spans(
    rows: Iterable[Mapping[str, Any]],
    *,
    current_biennium: str,
    presiding: Iterable[Mapping[str, Any]] = (),
    report: PresidentReport | None = None,
) -> dict[str, list[TenureSpan]]:
    """One ``president`` span per staged row up to the current biennium, and one per biennium
    a day-one Journal opens that the table prints no session of (#695), keyed by family."""
    report = report if report is not None else PresidentReport()
    rows = list(rows)
    clauses = _session_clauses(rows)
    _check_curated_rows_present(rows)
    families: dict[str, list[TenureSpan]] = {WSL_SOURCE_SLUG: [], ROSTER_SOURCE_SLUG: []}
    for row in rows:
        report.counts["rows"] += 1
        if biennium_for_date(date(int(row["year"]), 1, 1)) > current_biennium:
            report.counts["future"] += 1
            continue
        span = _span(row, current_biennium=current_biennium, clauses=clauses)
        families[_holder(str(row["name"]), int(row["year"])).source].append(span)
        report.counts["built"] += 1
    standing, gave_way = journal_presidents(presiding, rows)
    if gave_way:
        report.counts["journal_gave_way"] += gave_way
    for biennium, readings in standing.items():
        if biennium > current_biennium:
            report.counts["future"] += 1
            continue
        span = _journal_span(readings, current_biennium=current_biennium)
        families[_holder(str(readings[0]["printed_name"]), span.valid_from.year).source].append(
            span
        )
        report.counts["journal_built"] += 1
    for spans in families.values():
        spans.sort(key=lambda s: (s.member_id, s.start_biennium, s.valid_from))
    return families


#: The chamber whose presiding officer this module's office is, as staging prints it.
_SENATE = "Senate"


def _wire(row: Mapping[str, Any], *, what: str) -> tuple[str, str]:
    """The row's raw coordinates, refused if it lost them (CR 9) — as ``citations._wire``
    (#313): skipping it would surface only later, as an uncited span."""
    source, resource_id = _text(row.get("source")), _text(row.get("resource_id"))
    if not source or not resource_id:
        raise ValueError(
            f"{what} row carries no source/resource_id: {dict(row)!r} — staging rows must "
            "name the wire they were read from (#313)"
        )
    return source, resource_id


def _presiding_rows(
    rows: Iterable[Mapping[str, Any]],
    committees: printed_names.CommitteeIndex,
    curated: printed_names.CommitteeMap,
) -> Iterable[tuple[str, str, tuple[str, str]]]:
    """``(committee id, biennium, wire)`` for each row printing a presiding officer's chair."""
    for row in rows:
        # The President of the Senate's only: a House presiding chair (the Speaker's) is
        # another office's (CR 11).
        if not printed_names.presiding_chair(dict(row)) or _text(row.get("chamber")) != _SENATE:
            continue
        wire = _wire(row, what="presiding chair")
        committee, _ = printed_names.committee_for(dict(row), committees, curated=curated)
        if committee is not None:
            yield committee, str(row["biennium"]), wire


def presiding_wires(
    directory_rows: Iterable[Mapping[str, Any]],
    journal_rows: Iterable[Mapping[str, Any]],
    *,
    committees: Iterable[Mapping[str, Any]],
) -> dict[tuple[str, str], set[tuple[str, str]]]:
    """``(committee id, biennium) → the wires`` of every directory edition and day-one
    Journal that prints a presiding officer as the committee's chair: the Rules chair's
    evidence, and its citations."""
    index = printed_names.committee_index(committees)
    out: dict[tuple[str, str], set[tuple[str, str]]] = {}
    for rows, curated in (
        (directory_rows, DIRECTORY_COMMITTEES),
        (journal_rows, DAY_ONE_COMMITTEES),
    ):
        for committee, biennium, wire in _presiding_rows(rows, index, curated):
            out.setdefault((committee, biennium), set()).add(wire)
    return out


def build_ex_officio_chair_spans(
    directory_rows: Iterable[Mapping[str, Any]],
    journal_rows: Iterable[Mapping[str, Any]],
    *,
    presidents: Mapping[str, Sequence[TenureSpan]],
    committees: Iterable[Mapping[str, Any]],
    report: PresidentReport | None = None,
) -> dict[str, list[TenureSpan]]:
    """The President's ex-officio chair of each presiding-officer committee, per listed
    biennium, on each President span's own edges (a mid-biennium succession hands the chair
    on with the office, CR 2), keyed by the President's family. A listed biennium no President
    span covers builds none and is counted ``chair_no_president``."""
    report = report if report is not None else PresidentReport()
    by_biennium: dict[str, list[tuple[str, TenureSpan]]] = {}
    for source, spans in presidents.items():
        for span in spans:
            by_biennium.setdefault(span.start_biennium, []).append((source, span))
    families: dict[str, list[TenureSpan]] = {WSL_SOURCE_SLUG: [], ROSTER_SOURCE_SLUG: []}
    wires = presiding_wires(directory_rows, journal_rows, committees=committees)
    for committee, biennium in sorted(wires):
        holders = by_biennium.get(biennium, [])
        if not holders:
            report.counts["chair_no_president"] += 1
            continue
        for source, president in holders:
            families[source].append(
                replace(
                    president,
                    kind=KIND_COMMITTEE_CHAIR,
                    discriminator=committee_officer_span_discriminator(committee, None),
                    membership_type=MEMBERSHIP_EX_OFFICIO,
                )
            )
            report.counts["chairs"] += 1
    return families


def president_wires(
    rows: Iterable[Mapping[str, Any]],
    presiding: Iterable[Mapping[str, Any]] = (),
) -> dict[tuple[str, str, str], set[tuple[str, str]]]:
    """``(family, member id, biennium) → the wires`` of the table rows that print each
    curated holder in a session, and of the day-one Journals that open a biennium the table
    does not print (#695, H1): a President span's citations, and the person's. A row no
    curated holder names cites nothing (the span build has already failed on it)."""
    rows = list(rows)
    out: dict[tuple[str, str, str], set[tuple[str, str]]] = {}
    for row in rows:
        wire = _wire(row, what="President of the Senate")
        holder = PRESIDENT_HOLDERS.get(str(row.get("name")))
        if holder is None:
            continue
        biennium = biennium_for_date(date(int(row["year"]), 1, 1))
        out.setdefault((holder.source, holder.member_id, biennium), set()).add(wire)
    standing, _ = journal_presidents(presiding, rows)
    for biennium, readings in standing.items():
        for row in readings:
            wire = _wire(row, what="day-one Journal President")
            holder = PRESIDENT_HOLDERS.get(str(row.get("printed_name")))
            if holder is not None:
                out.setdefault((holder.source, holder.member_id, biennium), set()).add(wire)
    return out
