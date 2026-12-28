"""The citations artifact (#313): every published entity → the wires that attest it.

The replacement for the Postgres ``Citation`` chain that ``/provenance`` read
until #412 PR F. Same question — *how do we know this?* — answered as a **stateless join**
rather than an append-only ledger, which is the whole #302 posture: a citation
the archive no longer supports simply stops being emitted, exactly as a span the
archive no longer asserts simply stops being published (retraction-as-absence).

**The chain.** Every staging row now carries the raw coordinates of the wire it
was read from (:func:`usa_wa_pipeline.staging.common.provenance`), and
``stg_raw_fetches`` carries what is known about each of those resources. So a
citation is just ``(entity_type, entity_id, source, resource_id)`` — the digest,
the fetch time and the URL are one join away and are not duplicated onto ~10^5
citation rows.

**Per entity kind:**

- **person** — every staging row carrying one of the entity's natural keys.
  Merge tombstones are followed: a citation pointing at a retired entity is a
  dangling one, and the tombstone is the only re-point signal a consumer gets.
- **organization** — the committee-roster, committee-membership and meeting
  wires that name the committee; for a provisional committee (#722), which no WSL
  wire names, the caucus revision that first prints it.
- **assignment** — **one citation per biennium the span covers**, at the wire
  that attests that biennium. This is the incumbent rule unchanged: it is what
  ``span_emit._ensure_citations`` did at emit time, moved to build time. The
  assignment is addressed by its 4-part span ``source_id``, which is its
  published identity — the serving tier keys assignments structurally, not by a
  ULID.

  Two deliberate departures from a naive biennium join, each measured against
  the real corpus rather than assumed:

  1. **A roster span is cited at the revision that lists the member, with no
     year filter.** The roster projector's §5 truncation bound derives a term
     from the *next* listing on a seat, so a span's bienniums routinely do not
     contain the listing year that attests it — Gary M. Odegaard's 1987-88
     Senate span rests on a 1985 listing. Filtering on the span's own years
     dropped 49 such spans to zero citations. The roster is one resource per
     revision anyway, so the filter could only ever turn one citation into none.
  2. **A WSL-family span that starts before the WSL archive's own earliest
     biennium, and that no wire reaches, falls back to the roster.** Those are
     the #228-deepened spans: the archive begins in 1991 and the roster is the
     source of record before it. The floor is read off the sponsor corpus, not
     hardcoded, and the fallback is whole-span rather than per-biennium so it
     states one thing — *the WSL archive attests none of this span; the roster
     does* — instead of mixing evidence. It resolves by the member's registered
     roster fold where the registry carries one, and otherwise at every roster
     wire: the fold that deepened such a span is the *resolver's*, and the
     roster↔WSL link rule only proposes folds with a 1991+ listing, so a member
     who left before then has no roster key to join on. Staging keeps only the
     newest revision, so "every roster wire" is a single resource — what is
     lost is which listing attests it, never which document.
- **projected officer** (#676) — every caucus revision that printed the projection, never
  the member's listing (it names the member, not the projection); and, where a curated
  decision dates its start (#727, ``projected.CAUCUS_DECISIONS``), the source that dates it.
- **role** — the union of its assignments' citations: a seat is attested by the
  wires that named someone sitting in it. Roles have no staging rows of their
  own (``role_for_span`` is a pure function of the seat), so there is nothing
  else honest to cite.

**One stated gap.** The SOS corroboration tier (``stg_sos_results``, and since #140 the
results archive's ``stg_sos_archive_house``; the ``stg_sos_filings`` model retired in #333) is
not per-entity addressable — its rows carry ballot names and races, never a member id — so a
House-Position span corroborated by SOS is cited at its WSL evidence only. Under-citing is the
safe direction; inventing a name match to close the gap is not.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from datetime import date
from typing import Any

from clearinghouse_domain_legislative.boundary_basis import BASIS_DATED
from clearinghouse_domain_legislative.membership_types import MEMBERSHIP_EX_OFFICIO
from clearinghouse_domain_legislative.span_kinds import (
    KIND_COMMITTEE,
    KIND_PRESIDENT,
    OFFICER_KINDS,
    PROJECTED_OFFICER_KINDS,
)
from clearinghouse_domain_legislative.terms import bienniums_in_range
from usa_wa_adapter_legislature.coverage import WSL_SOURCE_SLUG
from usa_wa_adapter_legislature.role_keys import (
    committee_officer_span_discriminator,
    parse_committee_officer_span_discriminator,
)
from usa_wa_adapter_legislature.roster_pdf.coverage import ROSTER_SOURCE_SLUG
from usa_wa_adapter_legislature.roster_pdf.identity import (
    identity_fold,
    identity_keys,
    split_folds,
)
from usa_wa_adapter_pdc.coverage import PDC_KEY_NAMESPACE
from usa_wa_common.orgs import STRUCTURAL_ORGS
from usa_wa_pipeline.conformed.cells import day as cell_day
from usa_wa_pipeline.conformed.crosswalk import merge_map, resolve_merged
from usa_wa_pipeline.conformed.presidents import president_wires
from usa_wa_pipeline.stubs import named

#: The published shape. ``entity_id`` is a registry ULID for person/organization
#: /role and a span ``source_id`` for assignment — see the module docstring.
CITATION_SCHEMA = {
    "entity_type": "VARCHAR",
    "entity_id": "VARCHAR",
    "source": "VARCHAR",
    "resource_id": "VARCHAR",
}
CITATION_COLUMNS = list(CITATION_SCHEMA)

ENTITY_PERSON = "person"
ENTITY_ORG = "organization"
ENTITY_ROLE = "role"
ENTITY_ASSIGNMENT = "assignment"

#: The WSL archive's numeric-member-id space; the roster-PDF's minted one.
SOURCE = WSL_SOURCE_SLUG
ROSTER_SOURCE = ROSTER_SOURCE_SLUG

#: Natural-key namespaces, per the registry the crosswalks publish.
_ROSTER_NAMESPACE = ROSTER_SOURCE


@dataclass(frozen=True)
class CitationInputs:
    """Everything the join reads: two crosswalks, two dimensions, the staging sets, and
    what the officer builds join from them (adoptions, listings, presiding chairs and the
    caucus projections, #676)."""

    person_crosswalk: list[dict[str, Any]] = field(default_factory=list)
    org_crosswalk: list[dict[str, Any]] = field(default_factory=list)
    roles: list[dict[str, Any]] = field(default_factory=list)
    assignments: list[dict[str, Any]] = field(default_factory=list)
    sponsors: list[dict[str, Any]] = field(default_factory=list)
    committee_members: list[dict[str, Any]] = field(default_factory=list)
    committees: list[dict[str, Any]] = field(default_factory=list)
    meetings: list[dict[str, Any]] = field(default_factory=list)
    pdc: list[dict[str, Any]] = field(default_factory=list)
    roster: list[dict[str, Any]] = field(default_factory=list)
    #: #650: ``stg_wsl_committee_officers``, the officer spans' only evidence.
    committee_officers: list[dict[str, Any]] = field(default_factory=list)
    #: #675: the day-one Journals' adoptions, joined to ids (``conformed.adopted``): what
    #: dates an adopted officer's start.
    adopted_officers: list[dict[str, Any]] = field(default_factory=list)
    #: #678: the directories' listings, joined to ids (``conformed.listed``): each edition
    #: that lists an officer's tenure.
    listed_officers: list[dict[str, Any]] = field(default_factory=list)
    #: #479: ``stg_roster_officers``, the Presidents of the Senate table: each President span's
    #: and each President's evidence.
    roster_officers: list[dict[str, Any]] = field(default_factory=list)
    #: #479: ``(committee id, biennium) → wires`` of the listings that print a presiding
    #: officer as a committee's chair (``presidents.presiding_wires``): the ex-officio chair's.
    presiding_wires: dict[tuple[str, str], set[tuple[str, str]]] = field(default_factory=dict)
    #: #695: ``stg_journal_presiding_officers``, the day-one Senate Journals' presiding
    #: Presidents: a biennium's President span's evidence where the table prints no session.
    journal_presiding: list[dict[str, Any]] = field(default_factory=list)
    #: #676: ``(member id, kind, discriminator, start biennium) → wires`` of the caucus
    #: revisions that printed each projected officer (``projected.projected_wires``).
    projected_wires: dict[tuple[str, str, str, str], set[tuple[str, str]]] = field(
        default_factory=dict
    )
    #: #722: each provisional committee's id → the caucus revision that first prints it
    #: (``projected.provisional_wires``).
    provisional_wires: dict[str, tuple[str, str]] = field(default_factory=dict)


def _text(value: Any) -> str | None:
    """A staging cell as text; pandas' NaN and the empty string both read as absent."""
    if value is None:
        return None
    if isinstance(value, float) and value != value:  # NaN
        return None
    text = str(value)
    return text or None


def _wire(row: dict[str, Any], *, what: str) -> tuple[str, str]:
    """The raw coordinates a staging row carries, refused if it lost them.

    Loud rather than silent: a row with no provenance would otherwise leave its
    entity uncited, and an uncited entity reads as a coverage gap in the archive
    rather than as the plumbing bug it is.
    """
    source, resource_id = _text(row.get("source")), _text(row.get("resource_id"))
    if not source or not resource_id:
        raise ValueError(
            f"{what} row carries no source/resource_id: {row!r} — staging rows must name "
            "the wire they were read from (#313), or the entities they feed become uncitable"
        )
    return source, resource_id


def _resolve_tombstones(crosswalk: Iterable[dict[str, Any]]) -> dict[str, str]:
    """``entity_id → the entity it now resolves to``, following merges to a fixed point.

    The walk is the shared one (CR 12): this module's own copy was one of four,
    and the divergence between them is what #366 was.
    """
    merges = merge_map(list(crosswalk))
    return {entity_id: resolve_merged(merges, entity_id) for entity_id in merges}


def _key_index(crosswalk: list[dict[str, Any]]) -> dict[str, str]:
    """``natural_key → the LIVE entity it belongs to`` (tombstones followed)."""
    resolved = _resolve_tombstones(crosswalk)
    return {
        row["natural_key"]: resolved.get(row["entity_id"], row["entity_id"]) for row in crosswalk
    }


def _roster_folds(crosswalk: list[dict[str, Any]]) -> tuple[dict[str, str], int]:
    """``fold → entity``, dropping folds two entities share (the Jr/Sr signature).

    A roster staging row carries a printed name, not a natural key, so the fold
    is the only join available — and where it is ambiguous, citing either half
    of a Jr/Sr pair would attribute one man's career to the other.

    An adjudicated split's fold is shared on purpose and is not counted: its rows
    cite through their own keys (:func:`_split_row_entities`, #525).
    """
    by_fold: dict[str, set[str]] = {}
    resolved = _resolve_tombstones(crosswalk)
    for row in crosswalk:
        if row.get("key_namespace") != _ROSTER_NAMESPACE:
            continue
        fold = str(row["key_value"]).rsplit(":", 1)[0]
        entity = resolved.get(row["entity_id"], row["entity_id"])
        by_fold.setdefault(fold, set()).add(entity)
    unique = {fold: next(iter(ids)) for fold, ids in by_fold.items() if len(ids) == 1}
    ambiguous = {fold for fold, ids in by_fold.items() if len(ids) > 1} - split_folds()
    return unique, len(ambiguous)


def _split_row_entities(
    roster: list[dict[str, Any]], person_by_key: dict[str, str]
) -> dict[int, str | None]:
    """Roster row index → entity, for the rows of adjudicated split folds only.

    The split's own rule (``identity_keys``) tells his rows from hers — or the
    1899 Elmer E. Johnston's from the 1947 one's — so the fold guard need not
    leave both people uncited (#525). Every other fold keeps the guard. A row
    whose side is unregistered maps to ``None``, never to the fold's other
    person.
    """
    split = split_folds()
    named = [
        (index, name, int(row["year"]))
        for index, row in enumerate(roster)
        if (name := _text(row.get("name"))) and identity_fold(name) in split
    ]
    keys = identity_keys((name, year) for _, name, year in named)
    return {
        index: person_by_key.get(f"{_ROSTER_NAMESPACE}:{key}")
        for (index, _, _), key in zip(named, keys, strict=True)
    }


def _span_source_id(assignment: dict[str, Any]) -> str:
    """The assignment's published identity: ``{member}:{kind}:{disc}:{start}``."""
    return ":".join(
        str(assignment[column])
        for column in ("member_id", "span_kind", "span_discriminator", "span_start_biennium")
    )


def _covered_bienniums(assignment: dict[str, Any], *, newest: str | None) -> list[str]:
    """The bienniums a span covers; an open span runs to the newest attestation."""
    start = _text(assignment.get("span_start_biennium"))
    if start is None:
        return []
    end = _text(assignment.get("span_end_biennium")) or newest
    if end is None or end < start:
        return [start]
    return bienniums_in_range(start, end)


def citation_rows(inputs: CitationInputs) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """The whole citations table plus its counters. Pure; deterministic order.

    A name-blanked sponsor stub (#755) attests nothing, so it cites no one: screened once,
    here, before the person and the assignment citations both read the listing."""
    inputs = replace(inputs, sponsors=named(inputs.sponsors))
    cited: set[tuple[str, str, str, str]] = set()

    def cite(entity_type: str, entity_id: str, wire: tuple[str, str]) -> None:
        cited.add((entity_type, entity_id, *wire))

    # ---- persons -------------------------------------------------------
    person_by_key = _key_index(inputs.person_crosswalk)
    folds, ambiguous_folds = _roster_folds(inputs.person_crosswalk)

    for rows, what, key_of in (
        (inputs.sponsors, "sponsor", lambda r: f"{SOURCE}:{_text(r.get('member_id'))}"),
        (
            inputs.committee_members,
            "committee member",
            lambda r: f"{SOURCE}:{_text(r.get('member_id'))}",
        ),
        (inputs.pdc, "pdc winner", lambda r: f"{PDC_KEY_NAMESPACE}:{_text(r.get('person_id'))}"),
    ):
        for row in rows:
            wire = _wire(row, what=what)
            entity = person_by_key.get(key_of(row))
            if entity:
                cite(ENTITY_PERSON, entity, wire)

    split_rows = _split_row_entities(inputs.roster, person_by_key)
    for index, row in enumerate(inputs.roster):
        wire = _wire(row, what="roster")
        name = _text(row.get("name"))
        if not name:
            continue
        entity = split_rows[index] if index in split_rows else folds.get(identity_fold(name))
        if entity:
            cite(ENTITY_PERSON, entity, wire)

    # #479: the Presidents of the Senate table names each holder, by the curated map.
    presidents = president_wires(inputs.roster_officers, inputs.journal_presiding)
    for (source, member, _), wires in presidents.items():
        entity = person_by_key.get(f"{source}:{member}")
        if entity:
            for wire in wires:
                cite(ENTITY_PERSON, entity, wire)

    # ---- organizations -------------------------------------------------
    org_by_key = _key_index(inputs.org_crosswalk)
    for rows, what in (
        (inputs.committees, "committee"),
        (inputs.committee_members, "committee member"),
        (inputs.meetings, "meeting"),
    ):
        for row in rows:
            wire = _wire(row, what=what)
            entity = org_by_key.get(f"{SOURCE}:{_text(row.get('committee_id'))}")
            if entity:
                cite(ENTITY_ORG, entity, wire)
    for source_id, wire in inputs.provisional_wires.items():
        entity = org_by_key.get(f"{SOURCE}:{source_id}")
        if entity:
            cite(ENTITY_ORG, entity, wire)

    # ---- assignments ---------------------------------------------------
    # Indexed by exactly the key each family's spans are keyed on, so an
    # assignment's citations are a lookup per covered biennium rather than a
    # scan of the whole staging corpus.
    sponsor_wires: dict[tuple[str, str], set[tuple[str, str]]] = {}
    for row in inputs.sponsors:
        wire = _wire(row, what="sponsor")
        member, biennium = _text(row.get("member_id")), _text(row.get("biennium"))
        if member and biennium:
            sponsor_wires.setdefault((member, biennium), set()).add(wire)

    membership_wires: dict[tuple[str, str, str], set[tuple[str, str]]] = {}
    for row in inputs.committee_members:
        wire = _wire(row, what="committee member")
        member = _text(row.get("member_id"))
        committee = _text(row.get("committee_id"))
        biennium = _text(row.get("biennium"))
        if member and committee and biennium:
            membership_wires.setdefault((member, committee, biennium), set()).add(wire)

    # #650: an officer span is one staged row (one title, one biennium), cited by the wires
    # that date its published interval — the first sighting's always, the last sighting's
    # once the span is closed (an open span publishes no valid_to_earliest). Citing every
    # sighting would re-mint this dataset each session night a report is signed.
    officer_wires: dict[tuple[str, str, str, str], tuple[tuple[str, str], tuple[str, str]]] = {}
    for row in inputs.committee_officers:
        first = _wire(row, what="committee officer")
        last = (first[0], _text(row.get("last_resource_id")) or first[1])
        kind, member = _text(row.get("officer_kind")), _text(row.get("member_id"))
        biennium = _text(row.get("biennium"))
        if not (kind and member and biennium):
            continue  # a refused title builds no span, so nothing cites it
        try:
            discriminator = committee_officer_span_discriminator(
                _text(row.get("committee_id")) or "", _text(row.get("qualifier_slug"))
            )
        except ValueError:
            continue  # a malformed committee id is refused by the span build too
        officer_wires[(member, kind, discriminator, biennium)] = (first, last)

    # #675: the Journal that adopted an officer is cited where it dated the published start
    # (`start_basis` dated, on the adoption's own day) and nowhere else: a citation says how
    # we know, and an adoption a sighting preceded, or the build refused, dated nothing.
    adoption_wires: dict[tuple[str, str, str, str], dict[date, tuple[str, str]]] = {}
    for row in inputs.adopted_officers:
        wire = _wire(row, what="adopted officer")
        kind, member = _text(row.get("officer_kind")), _text(row.get("member_id"))
        biennium, adopted_on = _text(row.get("biennium")), cell_day(row.get("adopted_on"))
        if not (kind and member and biennium and adopted_on):
            continue
        try:
            discriminator = committee_officer_span_discriminator(
                _text(row.get("committee_id")) or "", _text(row.get("qualifier_slug"))
            )
        except ValueError:
            continue  # refused by the span build too
        adoption_wires.setdefault((member, kind, discriminator, biennium), {})[adopted_on] = wire

    # #678: an edition is cited on every tenure it lists, sighted or not: it says who held
    # the title in its biennium, and the published row rests on that whichever source built
    # it. A listing of another title, or of a tenure the build refused, cites nothing.
    listing_wires: dict[tuple[str, str, str, str], set[tuple[str, str]]] = {}
    for row in inputs.listed_officers:
        wire = _wire(row, what="listed officer")
        kind, member = _text(row.get("officer_kind")), _text(row.get("member_id"))
        biennium = _text(row.get("biennium"))
        if not (kind and member and biennium):
            continue
        try:
            discriminator = committee_officer_span_discriminator(
                _text(row.get("committee_id")) or "", _text(row.get("qualifier_slug"))
            )
        except ValueError:
            continue  # refused by the span build too
        listing_wires.setdefault((member, kind, discriminator, biennium), set()).add(wire)

    roster_wires: dict[str, set[tuple[str, str]]] = {}
    for row in inputs.roster:
        wire = _wire(row, what="roster")
        name = _text(row.get("name"))
        if name:
            roster_wires.setdefault(identity_fold(name), set()).add(wire)

    # entity → the roster folds registered to it, for the deepening fallback: a
    # pre-1991 WSL-family span is attested by the roster listing of the SAME
    # person, which only the crosswalk can connect to a numeric member id.
    folds_by_entity: dict[str, set[str]] = {}
    for fold, entity in folds.items():
        folds_by_entity.setdefault(entity, set()).add(fold)

    # The WSL archive's own reach, read off the corpus rather than hardcoded as
    # 1991: a span starting before its earliest biennium cannot have a sponsor
    # wire, so the roster is the only thing that could attest it.
    archive_bienniums = {biennium for _, biennium in sponsor_wires}
    archive_floor = min(archive_bienniums, default=None)
    newest_biennium = max(archive_bienniums, default=None)
    every_roster_wire = {wire for wires in roster_wires.values() for wire in wires}
    by_role_key: dict[str, set[tuple[str, str]]] = {}
    uncited_assignments = 0
    for assignment in inputs.assignments:
        source_id = _span_source_id(assignment)
        member = _text(assignment.get("member_id"))
        wires: set[tuple[str, str]] = set()
        kind = _text(assignment.get("span_kind"))
        start = _text(assignment.get("span_start_biennium")) or ""
        if kind == KIND_PRESIDENT:
            # #479: the table row of the holder's session, in either family
            source = _text(assignment.get("source")) or ""
            wires = set(presidents.get((source, member or "", start), set()))
        elif (
            kind in OFFICER_KINDS
            and _text(assignment.get("membership_type")) == MEMBERSHIP_EX_OFFICIO
        ):
            # #479: the President's Rules chair, by the listings that print it
            committee, _ = parse_committee_officer_span_discriminator(
                _text(assignment.get("span_discriminator")) or ""
            )
            wires = set(inputs.presiding_wires.get((committee, start), set()))
        elif kind in PROJECTED_OFFICER_KINDS:
            # #676: the caucus revisions that printed the projection, never the listing
            key = (
                member or "",
                kind,
                _text(assignment.get("span_discriminator")) or "",
                start,
            )
            wires = set(inputs.projected_wires.get(key, set()))
        elif _text(assignment.get("source")) == ROSTER_SOURCE:
            # A roster identity is `<fold>:<first-session-year>`; the fold half
            # is the join. No year filter — see the module docstring.
            wires = set(roster_wires.get((member or "").rsplit(":", 1)[0], set()))
        elif _text(assignment.get("span_kind")) in OFFICER_KINDS:
            key = (
                member or "",
                _text(assignment.get("span_kind")) or "",
                _text(assignment.get("span_discriminator")) or "",
                _text(assignment.get("span_start_biennium")) or "",
            )
            if key in officer_wires:
                first, last = officer_wires[key]
                closed = _text(assignment.get("valid_to")) not in (None, "NaT")
                wires = {first, last} if closed else {first}
            if _text(assignment.get("start_basis")) == BASIS_DATED:
                adopted = adoption_wires.get(key, {}).get(cell_day(assignment.get("valid_from")))
                if adopted is not None:
                    wires.add(adopted)
            wires |= listing_wires.get(key, set())
        elif member:
            for biennium in _covered_bienniums(assignment, newest=newest_biennium):
                if _text(assignment.get("span_kind")) == KIND_COMMITTEE:
                    key = (member, _text(assignment.get("span_discriminator")) or "", biennium)
                    wires |= membership_wires.get(key, set())
                else:
                    wires |= sponsor_wires.get((member, biennium), set())
            start = _text(assignment.get("span_start_biennium"))
            deepened = start is not None and archive_floor is not None and start < archive_floor
            if not wires and deepened:
                # The #228 deepening: the roster is the source of record here.
                # By the member's REGISTERED fold when the registry carries one
                # — and otherwise at every roster wire, because the fold that
                # deepened this span is the resolver's, and the roster↔WSL link
                # rule only proposes folds with a 1991+ listing, so a member who
                # left before then has no roster key at all. Staging keeps only
                # the newest revision, so "every roster wire" is one resource:
                # the precision lost is which listing, not which document.
                for fold in folds_by_entity.get(_text(assignment.get("entity_id")) or "", set()):
                    wires |= roster_wires.get(fold, set())
                wires = wires or set(every_roster_wire)
        if not wires:
            uncited_assignments += 1
        for wire in wires:
            cite(ENTITY_ASSIGNMENT, source_id, wire)
        role_key = _text(assignment.get("role_key"))
        if role_key:
            by_role_key.setdefault(role_key, set()).update(wires)

    # ---- roles ---------------------------------------------------------
    unregistered_roles = 0
    for role in inputs.roles:
        entity = _text(role.get("entity_id"))
        if not entity:
            unregistered_roles += 1
            continue
        for wire in by_role_key.get(_text(role.get("role_key")) or "", set()):
            cite(ENTITY_ROLE, entity, wire)

    rows = [dict(zip(CITATION_COLUMNS, row, strict=True)) for row in sorted(cited)]
    uncited_persons = set(person_by_key.values()) - {
        row["entity_id"] for row in rows if row["entity_type"] == ENTITY_PERSON
    }
    # The structural orgs (the Legislature, the two chambers, the eight parties)
    # are DEFINITIONAL — `usa_wa_common.orgs.STRUCTURAL_ORGS`, not read off any
    # wire — so they are uncitable by construction and counted apart. Folding
    # them into `uncited_organizations` would put a permanent floor of 11 under
    # a counter whose whole use is to be gated at zero.
    structural = {
        entity for key, entity in org_by_key.items() if key.partition(":")[2] in STRUCTURAL_ORGS
    }
    uncited_orgs = (
        set(org_by_key.values())
        - structural
        - {row["entity_id"] for row in rows if row["entity_type"] == ENTITY_ORG}
    )
    counters = {
        "citations": len(rows),
        "uncited_persons": len(uncited_persons),
        "uncited_organizations": len(uncited_orgs),
        "structural_organizations": len(structural),
        "uncited_assignments": uncited_assignments,
        "unregistered_roles": unregistered_roles,
        "ambiguous_roster_folds": ambiguous_folds,
    }
    return rows, counters
