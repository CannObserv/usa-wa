"""Roles and seats as deterministic structural keys (#309 part 2, increment 4).

A **Role** is a named slot within an Organization; an **Assignment** binds one
in time (ONTOLOGY.md § 2). The span already carries the slot's identity as
``(kind, discriminator)`` — this module derives the *key* the Postgres tier
minted from that pair, so a published assignment can name its role and a
consumer joins a real dimension instead of re-deriving one from a string.

**Structural, not registered.** Unlike persons and organizations, a role needs
no registry: its key is a pure function of the seat it names, identical on
every run and in every deployment. That is the whole point of the increment —
``seat:house:ld-5:position-1`` means the same thing to us and to a consumer
reading the CSV, with no ULID mediation (the first subscriber matches seats on
it — an alignment, not a constraint). Only the *organization* the slot belongs to is registered, and
that comes in from the crosswalk.

Every key function is imported UNCHANGED — ``party_role_source_id``,
``committee_member_role_source_id`` and the committee officer keys (#650) from the adapter's
``role_keys``, and
``senate_seat_role_source_id``, ``house_seat_role_source_id`` and
``parse_house_span_discriminator`` from the WA vocabulary. Re-deriving any of
them here would fork the seat identity from the one already published.
They left the adapter's member normalizer in #412, because that module was the
Postgres write path this package may not import (deleted in PR F).
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any

from clearinghouse_domain_legislative.membership_types import MEMBERSHIP_ACTING
from clearinghouse_domain_legislative.span_kinds import (
    KIND_COMMITTEE,
    KIND_COMMITTEE_ASSISTANT_RANKING_MEMBER,
    KIND_COMMITTEE_ASSISTANT_RANKING_MEMBER_ELECT,
    KIND_COMMITTEE_CHAIR,
    KIND_COMMITTEE_CHAIR_ELECT,
    KIND_COMMITTEE_RANKING_MEMBER,
    KIND_COMMITTEE_RANKING_MEMBER_ELECT,
    KIND_COMMITTEE_VICE_CHAIR,
    KIND_COMMITTEE_VICE_CHAIR_ELECT,
    KIND_HOUSE,
    KIND_HOUSE_ELECT,
    KIND_PARTY,
    KIND_PRESIDENT,
    KIND_SENATE,
    KIND_SENATE_ELECT,
)
from clearinghouse_domain_legislative.tenure_spans import TenureSpan
from usa_wa_adapter_legislature.coverage import WSL_SOURCE_SLUG
from usa_wa_adapter_legislature.role_keys import (
    chamber_officer_role_source_id,
    committee_member_role_source_id,
    committee_officer_role_source_id,
    committee_officer_span_discriminator,
    parse_committee_officer_span_discriminator,
    party_role_source_id,
)
from usa_wa_common.seats import (
    house_seat_elect_role_source_id,
    house_seat_role_source_id,
    parse_house_span_discriminator,
    senate_seat_elect_role_source_id,
    senate_seat_role_source_id,
)

#: The source every role key is asserted under — roles are WSL-space slots even
#: when the tenure filling them came from the roster PDF.
SOURCE = WSL_SOURCE_SLUG

#: Structural org source_ids the seats hang from.
HOUSE_ORG = "usa_wa_house"
SENATE_ORG = "usa_wa_senate"

ROLE_SCHEMA = {
    "entity_id": "VARCHAR",
    "role_key": "VARCHAR",
    "role_type": "VARCHAR",
    "name": "VARCHAR",
    "span_kind": "VARCHAR",
    "span_discriminator": "VARCHAR",
    "org_source_id": "VARCHAR",
    "org_entity_id": "VARCHAR",
    "district": "BIGINT",
    "qualifier": "VARCHAR",
}
ROLE_COLUMNS = list(ROLE_SCHEMA)

#: #650: each committee officer kind's ``role_type`` and display name, and #676's projected
#: ones. ``Ranking Member`` stands for the House's ``Ranking Minority Member`` too: one title,
#: two spellings.
OFFICER_ROLES = {
    KIND_COMMITTEE_CHAIR: ("committee_chair", "Chair"),
    KIND_COMMITTEE_VICE_CHAIR: ("committee_vice_chair", "Vice Chair"),
    KIND_COMMITTEE_RANKING_MEMBER: ("committee_ranking_member", "Ranking Member"),
    KIND_COMMITTEE_ASSISTANT_RANKING_MEMBER: (
        "committee_assistant_ranking_member",
        "Assistant Ranking Member",
    ),
    # #676: the projected officers a caucus names before day one (owner, 2026-12-08: rendered
    # Chair-elect, Vice Chair-elect, whatever verb the source uses)
    KIND_COMMITTEE_CHAIR_ELECT: ("committee_chair_elect", "Chair-elect"),
    KIND_COMMITTEE_VICE_CHAIR_ELECT: ("committee_vice_chair_elect", "Vice Chair-elect"),
    KIND_COMMITTEE_RANKING_MEMBER_ELECT: (
        "committee_ranking_member_elect",
        "Ranking Member-elect",
    ),
    KIND_COMMITTEE_ASSISTANT_RANKING_MEMBER_ELECT: (
        "committee_assistant_ranking_member_elect",
        "Assistant Ranking Member-elect",
    ),
}


@dataclass(frozen=True)
class Role:
    """One named slot: its deterministic key, its type, and the org it sits in."""

    role_key: str
    role_type: str
    name: str
    span_kind: str
    span_discriminator: str
    org_source_id: str
    district: int | None = None
    qualifier: str | None = None


def role_for_span(span_kind: str, span_discriminator: str) -> Role:
    """``(kind, discriminator)`` → the Role that pair names.

    Raises ``ValueError`` for a kind with no mapping, or a discriminator the
    mapped key function cannot parse. Both are refusals rather than skips: a
    published assignment names its role, so an unmapped kind would point at a
    dimension row nothing defines — and guessing a key would fork the seat
    identity from the tier that already publishes it.
    """
    try:
        if span_kind == KIND_PARTY:
            return Role(
                role_key=party_role_source_id(span_discriminator),
                role_type="party_member",
                name="Member",
                span_kind=span_kind,
                span_discriminator=span_discriminator,
                org_source_id=f"party-{span_discriminator}",
            )
        if span_kind == KIND_COMMITTEE:
            return Role(
                role_key=committee_member_role_source_id(span_discriminator),
                role_type="committee_member",
                name="Member",
                span_kind=span_kind,
                span_discriminator=span_discriminator,
                # the committee is its own org — not a structural one
                org_source_id=span_discriminator,
            )
        if span_kind in OFFICER_ROLES:
            role_type, name = OFFICER_ROLES[span_kind]
            committee_source_id, _ = parse_committee_officer_span_discriminator(span_discriminator)
            return Role(
                role_key=committee_officer_role_source_id(span_kind, span_discriminator),
                role_type=role_type,
                name=name,
                span_kind=span_kind,
                span_discriminator=span_discriminator,
                # the committee is the org, as for its members; the qualifier the source
                # prints is the build's to supply (`officer_qualifiers`), never invented here
                org_source_id=committee_source_id,
            )
        if span_kind == KIND_PRESIDENT:
            # #479: the office sits on the chamber org the discriminator names
            return Role(
                role_key=chamber_officer_role_source_id(span_kind, span_discriminator),
                role_type="president_of_the_senate",
                name="President of the Senate",
                span_kind=span_kind,
                span_discriminator=span_discriminator,
                org_source_id=span_discriminator,
            )
        if span_kind == KIND_SENATE:
            ld = int(span_discriminator)
            return Role(
                role_key=senate_seat_role_source_id(ld),
                role_type="state_senator",
                name=f"Washington State Senator, LD-{ld}",
                span_kind=span_kind,
                span_discriminator=span_discriminator,
                org_source_id=SENATE_ORG,
                district=ld,
            )
        if span_kind == KIND_HOUSE:
            ld, qualifier = parse_house_span_discriminator(span_discriminator)
            return Role(
                role_key=house_seat_role_source_id(ld, qualifier),
                role_type="state_representative",
                name=f"Washington State Representative, LD-{ld}, {qualifier}",
                span_kind=span_kind,
                span_discriminator=span_discriminator,
                org_source_id=HOUSE_ORG,
                district=ld,
                qualifier=qualifier,
            )
        if span_kind == KIND_SENATE_ELECT:
            ld = int(span_discriminator)
            return Role(
                role_key=senate_seat_elect_role_source_id(ld),
                role_type="state_senator_elect",
                name=f"Washington State Senator-elect, LD-{ld}",
                span_kind=span_kind,
                span_discriminator=span_discriminator,
                org_source_id=SENATE_ORG,
                district=ld,
            )
        if span_kind == KIND_HOUSE_ELECT:
            ld, qualifier = parse_house_span_discriminator(span_discriminator)
            return Role(
                role_key=house_seat_elect_role_source_id(ld, qualifier),
                role_type="state_representative_elect",
                name=f"Washington State Representative-elect, LD-{ld}, {qualifier}",
                span_kind=span_kind,
                span_discriminator=span_discriminator,
                org_source_id=HOUSE_ORG,
                district=ld,
                qualifier=qualifier,
            )
    except (IndexError, ValueError) as exc:
        raise ValueError(
            f"unparseable span discriminator {span_discriminator!r} for kind {span_kind!r}: "
            "the role key cannot be derived, and guessing one would publish an assignment "
            f"pointing at a role nothing defines ({exc})"
        ) from exc
    raise ValueError(
        f"no role mapping for span kind {span_kind!r} — a new kind must be given one "
        "deliberately, not defaulted"
    )


def span_slots(families: Mapping[str, Sequence[TenureSpan]]) -> list[dict[str, str]]:
    """Every span of every family → the ``(span_kind, span_discriminator)`` rows
    :func:`role_rows` reads, whether or not the span's person is registered.

    A slot exists whether or not its holder is (CR 86): read off the
    crosswalk-joined assignments instead, a person gap hides the roles only that
    person's spans name. ``registry_coverage`` derives the roles it gates from
    these, and the registrar the roles it registers (#655), so the two agree.
    """
    return [
        {"span_kind": span.kind, "span_discriminator": span.discriminator}
        for family in families.values()
        for span in family
    ]


def role_natural_keys(families: Mapping[str, Sequence[TenureSpan]]) -> list[str]:
    """The registry natural key, ``<source>:<role_key>``, of every slot a span names.

    What the registrar registers roles from (#655). Before, it read the built
    ``roles`` model, which holds only roles a *published* assignment names — so a
    first-seen person who is the only holder of a first-seen role had no
    assignment, the role no row, and the role waited a night behind its person
    while ``registry_coverage`` failed the nightly over it (2026-12-01).
    """
    return sorted(
        {
            f"{SOURCE}:{role_for_span(slot['span_kind'], slot['span_discriminator']).role_key}"
            for slot in span_slots(families)
        }
    )


def _order(candidate: tuple[bool, str, str, str | None]) -> tuple[bool, str, str, str]:
    principal, biennium, qualifier, title = candidate
    return principal, biennium, qualifier, title or ""


def officer_qualifiers(
    officers: Iterable[Mapping[str, Any]],
    *,
    adopted: Iterable[Mapping[str, Any]] = (),
    listed: Iterable[Mapping[str, Any]] = (),
) -> dict[str, tuple[str, str | None]]:
    """Each qualified officer role's key → ``(qualifier, title)`` as WSL prints them (#650).

    The key carries the qualifier folded (case, spacing, punctuation), so it is one role
    however the source respells it; the published ``qualifier`` is the source's own text, and
    the role's ``name`` the title it printed around it (``Co-Chair``, ``2nd Vice Chair``,
    ``Vice Chair, Operating``), spacing collapsed — ``None`` where staging has no ``position``.
    Both come from the latest biennium staging holds for the role (ties: the greater text, so
    the choice is deterministic), a principal's printing before an acting one's: ``acting`` is
    how a holder holds the title, not what the slot is called (CR 8), so an acting holder's
    printing never names it, and a role only acting holders signed is named from its title
    and qualifier. Read from ``stg_wsl_committee_officers``.

    ``adopted`` (the day-one Journals' adoptions, joined to ids, #675) names only a role no
    CAS row does: a Journal abbreviates (``Asst.``), and a role's published name must not
    turn on which source printed it last. ``listed`` (the directories' listings, joined to
    ids, #678) names only a role neither CAS nor a Journal does, by the same rule."""
    return {
        **_printed_qualifiers(listed),
        **_printed_qualifiers(adopted),
        **_printed_qualifiers(officers),
    }


def _printed_qualifiers(
    officers: Iterable[Mapping[str, Any]],
) -> dict[str, tuple[str, str | None]]:
    """One source's qualified officer roles: key → ``(qualifier, title)`` as it prints them."""
    latest: dict[str, tuple[bool, str, str, str | None]] = {}
    for row in officers:
        kind, qualifier, slug = (
            row.get("officer_kind"),
            row.get("qualifier"),
            row.get("qualifier_slug"),
        )
        if not isinstance(kind, str) or not isinstance(qualifier, str) or not isinstance(slug, str):
            continue
        discriminator = committee_officer_span_discriminator(str(row["committee_id"]), slug)
        key = committee_officer_role_source_id(kind, discriminator)
        principal = row.get("membership_type") != MEMBERSHIP_ACTING
        position = row.get("position")
        title = " ".join(position.split()) if principal and isinstance(position, str) else None
        candidate = (principal, str(row["biennium"]), qualifier, title)
        # ordered on all three, so the frame's row order can never pick between spellings
        if key not in latest or _order(candidate) > _order(latest[key]):
            latest[key] = candidate
    return {key: (qualifier, title) for key, (_, _, qualifier, title) in sorted(latest.items())}


def role_rows(
    assignments: list[dict[str, Any]],
    org_by_key: dict[str, str],
    role_by_key: dict[str, str],
    *,
    qualifiers: Mapping[str, tuple[str, str | None]] | None = None,
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """Published assignments → the role dimension they point at, deduplicated.

    One row per slot, not per tenure: two members holding one seat across time
    are one role. Two crosswalks join here — ``role_by_key`` gives the role its
    own ULID (#313), ``org_by_key`` the organization it sits in — and **neither
    is allowed to drop a row**. That asymmetry with
    :func:`~usa_wa_pipeline.conformed.spans.assignment_rows` is deliberate: an
    assignment with no person is headless and must drop, but a seat exists
    whether or not the registry has reached it, and dropping it would delete the
    dimension row a published assignment already names. The registrar runs
    before the conformed build (#661), so a brand-new seat is bound in the build
    that first sees it; a null ``entity_id`` is a seat it did not bind, and the
    counters are what make that visible rather than silent.

    ``role_key`` stays first-class beside ``entity_id``: it is what a subscriber
    matches a seat on, and mediating it away is exactly what #309 refused.

    ``qualifiers`` (:func:`officer_qualifiers`, #650) gives a qualified committee officer
    role the qualifier WSL prints, in ``qualifier``, and the title it printed, as ``name``.
    """
    seen: dict[str, Role] = {}
    for row in assignments:
        role = role_for_span(str(row["span_kind"]), str(row["span_discriminator"]))
        seen.setdefault(role.role_key, role)

    rows: list[dict[str, Any]] = []
    counters = {"roles": len(seen), "unregistered_orgs": 0, "unregistered_roles": 0}
    for role in sorted(seen.values(), key=lambda r: r.role_key):
        entity_id = org_by_key.get(f"{SOURCE}:{role.org_source_id}")
        if entity_id is None:
            counters["unregistered_orgs"] += 1
        role_entity_id = role_by_key.get(f"{SOURCE}:{role.role_key}")
        if role_entity_id is None:
            counters["unregistered_roles"] += 1
        printed = (qualifiers or {}).get(role.role_key)
        if printed is not None:
            qualifier, title = printed
            role = replace(role, name=title or f"{role.name}, {qualifier}", qualifier=qualifier)
        rows.append(
            {
                "entity_id": role_entity_id,
                "role_key": role.role_key,
                "role_type": role.role_type,
                "name": role.name,
                "span_kind": role.span_kind,
                "span_discriminator": role.span_discriminator,
                "org_source_id": role.org_source_id,
                "org_entity_id": entity_id,
                "district": role.district,
                "qualifier": role.qualifier,
            }
        )
    return rows, counters
