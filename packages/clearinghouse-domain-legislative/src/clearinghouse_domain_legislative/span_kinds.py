"""Canonical legislative span-kind discriminators (issue #114).

A tenure span's ``kind`` names the dimension it tracks — a Senate seat, a House
seat, a committee membership, or a party affiliation. These strings appear in span
``source_id``\\s, in the ``owned_kinds`` a builder scopes its operator overlay to, and in
the operator-overlay's ``seat_kind`` validation. They are a **domain** vocabulary
(Layer 2), shared by every builder that produces spans.

Defining them here, once, is what lets the domain's ``SEAT_KINDS`` guard and the
builders agree by construction: the projectors and builders *import* these constants
rather than re-declaring literals, so a rename lands in exactly one place and cannot
drift (the failure #114 was filed to prevent). See the cross-layer pin in
``usa-wa-facts-seats/tests/test_span_kinds_guard.py``.
"""

#: Party-affiliation span (the sponsor builder's ``party`` dimension). Not a seat.
KIND_PARTY = "party"

#: Senate seat span (one seat per LD; ``qualifier`` NULL).
KIND_SENATE = "chamber-senate"

#: House seat span (two seats per LD; ``qualifier`` Position 1/2).
KIND_HOUSE = "chamber-house"

#: Committee-membership span (discriminated by the committee's stable WSL ``Id``). This is
#: the tenure-span ``kind`` — a **distinct** concept from the ``Organization.org_type ==
#: "committee"`` column value (the sync reconcilers' ``_ORG_TYPE``), which happens to share
#: the literal. Do not couple the two: an org-type is what a body *is*, a span kind is what a
#: tenure *tracks*.
KIND_COMMITTEE = "committee"

#: The seats a **single** person holds at a time — the chamber seats. Party
#: affiliation and committee membership are legitimately multi-holder, so the
#: one-holder-at-a-time invariant is stated by KIND rather than assumed of every
#: seat (#359, #360). The conformed gate `assignments_seat_occupancy` scopes to
#: exactly this set; `assignments_seat_kinds_covered` fails if a `seat:*` role
#: ever carries a kind outside it, so the two cannot drift apart silently.
SINGLE_HOLDER_KINDS = (KIND_SENATE, KIND_HOUSE)

#: The seat-scoped span kinds — the seats the builders own (Senate, House, committee).
#: A seat-scoped operator event MUST name one of these (see ``operator_events``); a
#: typo would otherwise record an event the overlay silently no-ops in every builder.
SEAT_KINDS = (KIND_SENATE, KIND_HOUSE, KIND_COMMITTEE)

#: Member-elect spans (#600 spec § 2.1): elected to the seat, not yet seated — from the
#: general election to the day before the term the seat is won for begins. A separate kind,
#: never a chamber seat: a re-elected incumbent holds ``chamber-house`` and
#: ``chamber-house-elect`` at once, so neither ``SINGLE_HOLDER_KINDS`` (the clip would read the
#: pair as a chamber move) nor ``SEAT_KINDS`` (no operator ``seated``/``vacated`` names one).
#: The discriminator is the seat's own: the LD, or ``ld-{n}-position-{p}``.
KIND_SENATE_ELECT = "chamber-senate-elect"
KIND_HOUSE_ELECT = "chamber-house-elect"
ELECT_KINDS = (KIND_SENATE_ELECT, KIND_HOUSE_ELECT)

#: Committee officer spans (usa-wa#650): a member holding a committee title — chair, vice
#: chair, ranking (minority) member, assistant ranking member — on the committee org, one span
#: per biennium, never merged across bienniums (officers are re-adopted each term). OBSERVED,
#: not seated: two holders of one title overlap across a mid-session change, so neither
#: ``SINGLE_HOLDER_KINDS`` (the clip would read the pair as a succession) nor ``SEAT_KINDS``
#: (no operator ``seated``/``vacated`` names an officer title). The discriminator is the
#: committee's WSL ``Id``, with the title's folded qualifier after a hyphen where it has one
#: (``4024-operating``): a qualified title is its own role.
KIND_COMMITTEE_CHAIR = "committee-chair"
KIND_COMMITTEE_VICE_CHAIR = "committee-vice-chair"
KIND_COMMITTEE_RANKING_MEMBER = "committee-ranking-member"
KIND_COMMITTEE_ASSISTANT_RANKING_MEMBER = "committee-assistant-ranking-member"
OFFICER_KINDS = (
    KIND_COMMITTEE_CHAIR,
    KIND_COMMITTEE_VICE_CHAIR,
    KIND_COMMITTEE_RANKING_MEMBER,
    KIND_COMMITTEE_ASSISTANT_RANKING_MEMBER,
)

#: Projected committee officer spans (usa-wa#676): an officer a caucus's Committee on
#: Committees names before the session, ahead of the chamber's day-one vote — rendered
#: *Chair-elect*, *Vice Chair-elect* (owner, 2026-12-08), one kind per officer title, as
#: #600's elect kinds stand beside the seats. PROJECTED, not adopted: from the caucus
#: document's first-seen day to the eve of day one, never ``SINGLE_HOLDER_KINDS`` (a
#: committee's two vice chairs-elect hold one role at once) nor ``SEAT_KINDS``. The
#: discriminator is the officer kind's: the committee's WSL ``Id``, ``-<qualifier>`` after.
KIND_COMMITTEE_CHAIR_ELECT = "committee-chair-elect"
KIND_COMMITTEE_VICE_CHAIR_ELECT = "committee-vice-chair-elect"
KIND_COMMITTEE_RANKING_MEMBER_ELECT = "committee-ranking-member-elect"
KIND_COMMITTEE_ASSISTANT_RANKING_MEMBER_ELECT = "committee-assistant-ranking-member-elect"
PROJECTED_OFFICER_KINDS = (
    KIND_COMMITTEE_CHAIR_ELECT,
    KIND_COMMITTEE_VICE_CHAIR_ELECT,
    KIND_COMMITTEE_RANKING_MEMBER_ELECT,
    KIND_COMMITTEE_ASSISTANT_RANKING_MEMBER_ELECT,
)
#: Each officer kind → its projected kind.
PROJECTED_OFFICER_KIND = dict(zip(OFFICER_KINDS, PROJECTED_OFFICER_KINDS, strict=True))

#: The President of the Senate (usa-wa#479): the members PDF's *Presidents of the Senate*,
#: one span per session it prints, on the Senate's own role. OBSERVED from a printed table,
#: not seated: two holders of one session follow each other (1909, 1919), so it is neither a
#: ``SINGLE_HOLDER_KINDS`` seat (the clip would read the pair as a succession it must date)
#: nor a ``SEAT_KINDS`` one (no operator ``seated``/``vacated`` names the office). The
#: discriminator is the chamber org's source id, so the role key is
#: ``president-role:usa_wa_senate`` (the shipped ``<kind>-role:<org source id>`` shape, #231).
KIND_PRESIDENT = "president"
