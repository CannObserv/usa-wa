"""Cross-layer pin for the canonical legislative span-kind constants (issue #114).

The seat-kind strings (``chamber-senate`` / ``chamber-house`` / ``committee``) and
the ``party`` span kind are defined **once** in the Layer-2 domain
(:mod:`clearinghouse_domain_legislative.span_kinds`); the Layer-3 builders import
them rather than re-declaring literals. That makes the drift #114 worried about
(``SEAT_KINDS`` silently diverging from a renamed builder constant) structurally
impossible.

Tests may import across layers, so this is the one place we assert the equivalence
end-to-end — a regression tripwire against anyone re-introducing a hardcoded literal
in an adapter. ``usa-wa-adapter-sos`` is the only package that depends on all three
adapters plus the domain, so it is the sole home for the unified assertion.
"""

from clearinghouse_domain_legislative.span_kinds import (
    KIND_COMMITTEE,
    KIND_HOUSE,
    KIND_PARTY,
    KIND_SENATE,
    SEAT_KINDS,
)


def test_seat_kinds_is_the_seat_constant_subset():
    assert SEAT_KINDS == (KIND_SENATE, KIND_HOUSE, KIND_COMMITTEE)


def test_operator_events_reexports_the_same_seat_kinds():
    from clearinghouse_domain_legislative.operator_events import SEAT_KINDS as oe_seat_kinds

    assert oe_seat_kinds is SEAT_KINDS


def test_adapter_span_kinds_are_the_domain_objects():
    from usa_wa_adapter_legislature.membership.projector import (
        KIND_COMMITTEE as leg_committee,
    )
    from usa_wa_adapter_legislature.sponsors.projector import (
        KIND_PARTY as leg_party,
    )
    from usa_wa_adapter_legislature.sponsors.projector import (
        KIND_SENATE as leg_senate,
    )
    from usa_wa_facts_seats.house.projector import KIND_HOUSE as projector_house

    # Identity, not just equality: the hyphenated literals are not auto-interned, so
    # ``is`` proves the adapters import the constant instead of re-declaring it.
    assert leg_party is KIND_PARTY
    assert leg_senate is KIND_SENATE
    assert leg_committee is KIND_COMMITTEE
    assert projector_house is KIND_HOUSE


def test_the_elect_kinds_are_neither_single_holder_nor_seat_kinds():
    """#600 spec § 2.1: a re-elected incumbent holds chamber-house AND its elect kind at
    once, so the clip must never read the pair as a chamber move; and no operator
    seated/vacated names an elect kind as a seat."""
    from clearinghouse_domain_legislative.span_kinds import (
        ELECT_KINDS,
        KIND_HOUSE_ELECT,
        KIND_SENATE_ELECT,
        SINGLE_HOLDER_KINDS,
    )

    assert ELECT_KINDS == (KIND_SENATE_ELECT, KIND_HOUSE_ELECT)
    assert (KIND_SENATE_ELECT, KIND_HOUSE_ELECT) == ("chamber-senate-elect", "chamber-house-elect")
    assert not set(ELECT_KINDS) & set(SINGLE_HOLDER_KINDS)
    assert not set(ELECT_KINDS) & set(SEAT_KINDS)


def test_the_officer_kinds_are_neither_single_holder_nor_seat_kinds():
    """#650: a committee officer is observed, not seated — two holders of one title overlap
    across a mid-session change, so the clip must never read them, and no operator
    seated/vacated names an officer title as a seat."""
    from clearinghouse_domain_legislative.span_kinds import (
        KIND_COMMITTEE_ASSISTANT_RANKING_MEMBER,
        KIND_COMMITTEE_CHAIR,
        KIND_COMMITTEE_RANKING_MEMBER,
        KIND_COMMITTEE_VICE_CHAIR,
        OFFICER_KINDS,
        SINGLE_HOLDER_KINDS,
    )

    assert OFFICER_KINDS == (
        KIND_COMMITTEE_CHAIR,
        KIND_COMMITTEE_VICE_CHAIR,
        KIND_COMMITTEE_RANKING_MEMBER,
        KIND_COMMITTEE_ASSISTANT_RANKING_MEMBER,
    )
    assert not set(OFFICER_KINDS) & set(SINGLE_HOLDER_KINDS)
    assert not set(OFFICER_KINDS) & set(SEAT_KINDS)
    assert KIND_COMMITTEE not in OFFICER_KINDS


def test_the_president_kind_is_its_own():
    """#479: the President of the Senate is observed from the members PDF, one span per
    session, and two holders of one session follow each other (1909, 1919) — never a seat,
    never a committee title, and never clipped as a seat would be."""
    from clearinghouse_domain_legislative.span_kinds import (
        ELECT_KINDS,
        KIND_PRESIDENT,
        OFFICER_KINDS,
        SINGLE_HOLDER_KINDS,
    )

    assert KIND_PRESIDENT == "president"
    for kinds in (SINGLE_HOLDER_KINDS, SEAT_KINDS, OFFICER_KINDS, ELECT_KINDS):
        assert KIND_PRESIDENT not in kinds


def test_the_projected_officer_kinds_mirror_the_officer_kinds():
    """#676: a caucus-named officer before day one is a PROJECTED role (Chair-elect, owner
    2026-12-08), one projected kind per officer title, in the officer kinds' order — never an
    officer kind itself (the chamber has not voted), never a seat, never single-holder (two
    vice chairs-elect of one committee hold one role at once)."""
    from clearinghouse_domain_legislative.span_kinds import (
        ELECT_KINDS,
        KIND_PRESIDENT,
        OFFICER_KINDS,
        PROJECTED_OFFICER_KIND,
        PROJECTED_OFFICER_KINDS,
        SINGLE_HOLDER_KINDS,
    )

    assert PROJECTED_OFFICER_KINDS == tuple(f"{kind}-elect" for kind in OFFICER_KINDS)
    assert PROJECTED_OFFICER_KIND == dict(zip(OFFICER_KINDS, PROJECTED_OFFICER_KINDS))
    for kinds in (SINGLE_HOLDER_KINDS, SEAT_KINDS, OFFICER_KINDS, ELECT_KINDS):
        assert not set(PROJECTED_OFFICER_KINDS) & set(kinds)
    assert KIND_PRESIDENT not in PROJECTED_OFFICER_KINDS
