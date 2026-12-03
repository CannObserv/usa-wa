"""Pre-1991 roster identity resolution (#228, epic #219 Phase 3b). Pure.

The roster carries no member ids: identity must come from the names themselves, and the
design (``docs/specs/2026-08-20-pre-1991-identity-design.md``) settles how. This module is
that design as code, recalibrated by the #252 parse corrections:

* **The identity fold** strips what is not a name before applying the shared
  ``usa-wa-common`` fold: position suffixes (``– 19B`` — seat metadata printed into names on
  the early split districts), parenthetical segments (``(Mrs. Joseph E.)`` marital forms,
  ``(Judy)`` nicknames), quoted nicknames (``“L.L.”`` appears in some of Westfall's listings
  and not others), and honorific tokens. Each class was measured splitting a real person's
  tenure into two folds. Generational suffixes stay — ``Jr`` distinguishes real people.
* **Grouping is fold modulo the checked-in adjudication tables, with no heuristic
  splitter.** The spec's candidate splitter — same-session-year records on different seats —
  measures as **44 chamber movers and roughly zero true simultaneities**: the roster indexes
  rows by *term-start* year, so a mid-term successor legitimately appears under two seats in
  one session year (Ted Haley's 1977 House row and 1977-term Senate appointment are one
  career). A rule that split on it would fork ~44 real people to catch ~0 impostors.
* **Odd evidence refuses; it never merges and never splits silently.** A group whose
  consecutive listing years gap more than :data:`WIDE_GAP_YEARS` with no adjudicated split
  is refused with its subject named — 15 groups measured, adjudicable by hand. Two-person
  folds are split by :data:`IDENTITY_SPLITS` — ``elmerejohnston`` (an 1899 Populist in LD44
  and a 1947-65 Republican in LD6) and ``tombrown`` (#548: a death in 1921, a namesake in
  1937, inside the gap); a widow printed under her
  husband's name (``juriebsmith``, #525) by :data:`IDENTITY_WIDOW_SPLITS`. Both go through
  :func:`split_part`, the one rule every downstream reader of a row's identity asks.
* **A fold crossing the 1991 floor joins the existing WSL member** — the roster key is a
  fallback for identities with no WSL counterpart, never a rival space. The join is
  seat-scoped surname match over the group's 1991+ rows, then the #240 given-name-initial
  guard, then the year-corroboration tie-breaker (**at least two** distinct session years
  *and* strictly more than any rival — without the floor the rule accepts ``1 > 0``, which
  is exactly the #240 shape), then :data:`JOIN_ADJUDICATIONS`. The guard's failure mode
  inverts here relative to #226: a false rejection in its resolver (deleted in #471) refused
  an event, here it mints a duplicate Person for someone who already has a WSL identity.

**The adjudication tables are versioned data, deliberately in code.** The spec's
re-derivability argument — a rebuild from the archive reproduces the same ids — holds
only because the decisions that are *not* in the archive are checked in beside it.

Nothing here touches a database. The write side belonged to the Phase B builder
(``roster_pdf.build``, deleted in #412 PR F); the pipeline's conformed spans read it now.
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace

from usa_wa_adapter_legislature.roster_pdf.audit import TERM_YEARS
from usa_wa_adapter_legislature.roster_pdf.normalize import RosterRecord
from usa_wa_common.names import (
    fold_token,
    folded_tokens,
    split_by_given_name,
    strip_non_name_parts,
    surname_match_set,
)

#: First session year of the WSL sponsor archive — the identity floor. Records from this
#: year on already have WSL-sourced Persons; the roster mints identities only below it.
ROSTER_IDENTITY_FLOOR = 1991

#: A consecutive-listing gap wider than this refuses the group (absent an adjudicated
#: split). Calibrated on the corrected corpus: every real career break measures ≤ 4 years;
#: the 15 groups beyond 20 are all disjoint-lineage and belong to human adjudication.
WIDE_GAP_YEARS = 20

#: Corroboration accepts a guard-rejected candidate only at this many distinct session
#: years or more. Load-bearing: without it the tie-breaker accepts one candidate seen once —
#: possibly the wrong person, the #240 shape.
CORROBORATION_FLOOR = 2

# Dispositions.
IDENTITY_MINTED = "minted"
IDENTITY_WSL = "wsl"

# Refusal reasons — report-don't-drop, as everywhere in this source. A reason also becomes a
# *ledger and log key* downstream (``refusals_<reason>`` in the deleted Phase B build's counters,
# passed as logging ``extra``), so keep them snake_case and short; the prefix is what keeps a
# new reason from colliding with a reserved LogRecord attribute (CR #97 — ``created`` is the
# precedent that made this a rule).
REFUSED_WIDE_GAP = "wide_gap"
REFUSED_JOIN_UNRESOLVED = "join_unresolved"
REFUSED_JOIN_AMBIGUOUS = "join_ambiguous"

#: Spelling variants the source itself contains, variant fold → canonical fold. Measured by
#: the adjacent-same-seat-same-surname sweep on the corrected corpus; each entry is one
#: person the fold alone would split. The genuine spousal/family successions that sweep also
#: surfaces (Joseph → Margaret Hurley, the Swayzes) are correctly distinct folds and are
#: deliberately NOT here.
#:
#: **Adjudicated and rejected**, recorded because a near-duplicate-fold sweep resurfaces them
#: every time and the evidence is otherwise buried in the PDF:
#:
#: * ``nelsanderson`` (1909) / ``nilsanderson`` (1923) — the strongest-looking candidate on the
#:   corpus and still two people. Same chamber, neighbouring districts, and Nels/Nils is one
#:   Norwegian name — but one listing each **14 years apart**, party flipped R → D, and
#:   different seats: Nels holds LD51 (Skagit, three members) at ``ord=3``, which passes to
#:   W. W. Conner in 1911; Nils holds LD50 (Island, one member), which came from James
#:   Zylstra. The two districts share PDF p.151, and until #588 the parse filed LD50 under
#:   LD51, which made them look like one district. Both rosters carry Norwegian names (Frostad
#:   in LD50; Moldstad, Rudene, Knutzen in LD51), and two men named Nels and Nils Anderson is
#:   the likeliest genuine collision the corpus can produce. Every entry above is
#:   an *adjacent* tenure spelled two ways; this is not that shape, and merging on the name
#:   alone is the #240 error (a surname match is not identity).
#: * ``nbatkinson`` (1919-21) / ``npatkinson`` (1939) — five independent differences: House vs
#:   Senate, LD13 vs LD32, R vs D, 18 years apart, and a different middle initial printed
#:   consistently across N. B.'s two listings, so not a one-off typo.
IDENTITY_ALIASES: dict[str, str] = {
    "phillipmcdonough": "philipmcdonough",  # LD25 House, one tenure spelled both ways
    "josepharrasmith": "josephwarrasmith",  # LD7 House 1891-93, middle initial comes and goes
    "frankgmarzano": "frankmarzano",  # LD27 House 1965-71
    "jamesaweir": "jamesweir",  # LD44 House 1903-09
    "linneuslwestfall": "linneuslincolnwestfall",  # LD2/LD3, middle name vs initial
}

#: Adjudicated splits: fold → boundary session year. Records before the boundary form one
#: identity, records at or after it another — each keyed by its *own* earliest year.
#: A listed fold raises unless its pre-floor rows sit on both sides of the boundary (#663):
#: an edition that drops or re-dates one side must not mint the fold as one person while
#: :func:`split_folds` still says two.
IDENTITY_SPLITS: dict[str, int] = {
    # An 1899 Populist in LD44 and a 1947-65 Republican in LD6: a 48-year gap, fully
    # disjoint seat lineage, and a party era apart. Near-certainly two people.
    "elmerejohnston": 1947,
    # A Republican in LD53 1915-21, 'Deceased March 27, 1921' on his 1921 row, and a
    # Democrat in LD25 in 1937 (#548): a dead man's later span, inside WIDE_GAP_YEARS.
    "tombrown": 1937,
}

#: Adjudicated widow splits: fold → evidence. Inside a listed fold, the rows whose printed
#: name **leads with the** ``Mrs.`` **honorific** are his widow's identity, keyed by her own
#: earliest year; the rest stay his (#525). The roster prints a widow appointed to her
#: husband's seat under his name, and the fold strips the honorific — so a year boundary
#: cannot separate them where one session year lists both: his row carrying the death, hers
#: the appointment.
#:
#: Read only for a listed fold. Measured on edition 2025-06-05 with this module's fold: 20
#: rows lead with ``Mrs.`` across 8 folds, and ``juriebsmith`` is the only one mixing them
#: with rows that do not — the other seven are one woman each (``OWN_NAMES`` in the
#: pipeline). A listed fold raises unless his rows all precede-or-share her first year and
#: both sides are present (:func:`_widow_shape_holds`): a new edition that drops the
#: honorific from all of her rows, or from a later one, must not hand them back to him
#: silently. A dropped honorific on her FIRST row is not caught — it reads as his last.
IDENTITY_WIDOW_SPLITS: dict[str, str] = {
    "juriebsmith": (
        "LD-32 House: Jurie B. Smith 'Deceased November 17, 1942' on his 1943 row; "
        "Mrs. Jurie B. Smith 'Appointed to serve unexpired term' on hers, re-elected 1945 "
        "(web.leg.wa.gov WomenInTheLegislature SmithNL)"
    ),
}

_WIDOW_HONORIFIC = "mrs"


def leads_with_widow_honorific(name: str) -> bool:
    """Whether the printed name **leads with** ``Mrs.`` — the widow split's evidence.

    Public so the #548 multi-person folds probe reads the widow shape by the same rule
    the split partitions on. A ``Mrs.`` inside a parenthetical (``(Mrs. Joseph E.)``, a
    marital form) is not leading and does not count."""
    tokens = name.split()
    return bool(tokens) and fold_token(tokens[0]) == _WIDOW_HONORIFIC


#: The §3 join residue, adjudicated: fold → WSL member id, or ``None`` to mint a roster
#: Person. These are the crossing names the guard rejects and the corroboration floor
#: (correctly) declines to rescue.
JOIN_ADJUDICATIONS: dict[str, str | None] = {
    "billdayjr": "103",  # William Day — LD3 House, sole 'day' on that seat 1991-92
    "bobbasich": "23",  # Robert Basich — LD19 House, sole 'basich' on that seat 1991-96
    "shirleygalloway": None,  # absent from the WSL sponsor index entirely; mint
}

#: Seat metadata printed into names on the early split districts (LD19/LD39, 1983-91):
#: ``Bob Basich – 19B``. The suffix is #229's Position signal, not part of the name.
_POSITION_SUFFIX = re.compile(r"\s*[–—-]\s*\d{1,2}\s*[AB]?\s*$")


def strip_position_suffix(name: str) -> str:
    """``"Bob Basich – 19B"`` → ``"Bob Basich"``. Public so the display-name minter
    (:mod:`persons`) shares one definition of what counts as seat metadata (CR #88)."""
    return _POSITION_SUFFIX.sub("", name)


def clean_name(name: str) -> str:
    """The printed name with everything that is not a name removed.

    The position suffix, plus everything :func:`~usa_wa_common.names.strip_non_name_parts`
    removes — quoted nicknames, parentheticals and honorific tokens. Public because the #240
    given-name-initial guard must read the *same* string the fold does: a roster row can
    carry its annotation inside the name — ``Myron "Mike" Kreidler (On leave of absence for
    military duty …)`` — and taking initials from the raw string put ``l`` (from "leave") in
    the set, making **L**ela Kreidler a compatible candidate alongside **M**ike on the same
    1991 seat. Two compatible candidates where the evidence names exactly one.

    The honorific half arrived with the move onto the shared helper (#256 CR): the guard's
    initial set changes for the 38 corpus names carrying one — ``Dr. A. C. Wingrove`` yields
    ``{a, c}`` rather than ``{d, a, c}`` — which is the same defect as the annotation above,
    a token that is not a given name admitting a wrong same-surname candidate. Every one of
    the 38 is pre-floor, so no join outcome moved; the fold is unchanged corpus-wide.
    """
    return strip_position_suffix(strip_non_name_parts(name))


def identity_fold(name: str) -> str:
    """The identity key's name half: the shared fold over the cleaned name.

    No honorific filter of its own — :func:`clean_name` already drops them, and a second
    local copy of the set is the fork ``usa_wa_common.names`` exists to prevent (#256 CR).
    Verified equal to the two-stage form over all 2,494 minted roster names."""
    return "".join(folded_tokens(clean_name(name)))


def split_folds() -> frozenset[str]:
    """Every fold an adjudication mints as two identities — year and widow splits alike."""
    return frozenset(IDENTITY_SPLITS) | frozenset(IDENTITY_WIDOW_SPLITS)


def split_part(
    fold: str,
    name: str,
    year: int,
    *,
    splits: Mapping[str, int] = IDENTITY_SPLITS,
    widow_splits: Mapping[str, str] = IDENTITY_WIDOW_SPLITS,
) -> bool | None:
    """Which side of its fold's adjudicated split a row falls on, or ``None`` when the fold
    has none. ``True`` is the later person: at or after a year boundary, or the widow.

    The one statement of the rule: the resolver mints by it, and every reader that must
    find a row's identity again — the departures probe, ``persons`` survivorship, the citer
    — asks here rather than restating a boundary (#525)."""
    if fold in widow_splits:
        return leads_with_widow_honorific(name)
    if fold in splits:
        return year >= splits[fold]
    return None


def identity_keys(
    rows: Iterable[tuple[str, int]],
    *,
    aliases: Mapping[str, str] = IDENTITY_ALIASES,
    splits: Mapping[str, int] = IDENTITY_SPLITS,
    widow_splits: Mapping[str, str] = IDENTITY_WIDOW_SPLITS,
) -> list[str]:
    """Each ``(printed name, year)``'s roster key value, ``<fold>:<first year>``, aligned
    with ``rows``: aliased folds group as one person, and each side of a split is keyed by
    its own earliest year — as :func:`resolve_identities` mints them.

    The first year is taken over the rows given, so pass the whole corpus: a caller holding
    one person's rows only would key them by that slice's minimum. The resolver's own
    minimum is over pre-floor rows, which agrees for every fold that mints."""
    parts: list[tuple[str, bool | None]] = []
    first: dict[tuple[str, bool | None], int] = {}
    for name, year in rows:
        fold = identity_fold(name)
        fold = aliases.get(fold, fold)
        part = (fold, split_part(fold, name, year, splits=splits, widow_splits=widow_splits))
        parts.append(part)
        first[part] = min(year, first.get(part, year))
    return [f"{fold}:{first[(fold, side)]}" for fold, side in parts]


@dataclass(frozen=True)
class Seating:
    """One WSL member holding one chamber+LD in one calendar year — a row of the join index.

    Built from the archived WSL sponsor roster, which is per *biennium*;
    ``usa_wa_pipeline.conformed.spans.seatings_from_sponsors`` expands each biennium into its
    two years so a roster row can be matched by the year it was listed in. Lived in the
    deleted ``roster_pdf.resolve`` until #471.
    """

    member_id: str
    chamber: str
    district: int
    year: int
    surname: str
    #: The member's WSL ``FirstName``, when the roster carries one. Empty is common enough
    #: that its absence must never be read as evidence against a match (#240).
    given_name: str = ""


@dataclass(frozen=True)
class RosterIdentity:
    """One resolved pre-1991 identity: minted under a roster key, or joined to WSL."""

    disposition: str
    fold: str
    #: ``<fold>:<first-session-year>`` when minted; ``None`` when joined (the WSL Person
    #: already has its id and the roster asserts nothing about it).
    key: str | None
    wsl_member_id: str | None
    #: Pre-floor records only. 1991+ rows belong to the WSL sponsor era and are consumed
    #: here solely as join evidence.
    records: tuple[RosterRecord, ...]


@dataclass(frozen=True)
class RefusedIdentity:
    """A group that cannot be resolved yet, with its subject named (oracle item 2)."""

    reason: str
    fold: str
    records: tuple[RosterRecord, ...]
    detail: str


@dataclass(frozen=True)
class IdentityReport:
    """Identities plus refusals. Every pre-floor input record lands in exactly one."""

    identities: tuple[RosterIdentity, ...]
    refused: tuple[RefusedIdentity, ...]


def _wide_gap(years: list[int]) -> tuple[int, int] | None:
    """The first consecutive-listing gap wider than :data:`WIDE_GAP_YEARS`, if any."""
    for a, b in zip(years, years[1:], strict=False):
        if b - a > WIDE_GAP_YEARS:
            return (a, b)
    return None


class _Join:
    """The 1991 join for one crossing group: guard, then corroboration, then refusal."""

    def __init__(self, seatings: Iterable[Seating]) -> None:
        self._by_seat: dict[tuple[str, int, int], list[Seating]] = defaultdict(list)
        for seating in seatings:
            self._by_seat[(seating.chamber, seating.district, seating.year)].append(seating)

    def resolve(self, post_rows: list[RosterRecord]) -> tuple[str | None, str | None]:
        """``(member_id, refusal_reason)`` — exactly one is non-``None``.

        Applies :func:`~usa_wa_common.names.split_by_given_name` (#240, #277): a surname match
        whose given name agrees with nothing in the roster row is *rejected*, not matched —
        the single surviving surname match may be a different person. The rule was single-
        sourced while the succession resolver (deleted in #471) asked the same question.
        Rejected candidates then get the corroboration tie-breaker: accepted only at
        :data:`CORROBORATION_FLOOR` distinct session years or more AND strictly ahead of
        every rival.
        """
        compatible: set[str] = set()
        rejected_years: dict[str, set[int]] = defaultdict(set)
        for row in post_rows:
            keys = surname_match_set(row.name)
            matches = [
                seating
                for seating in self._by_seat.get((row.chamber, row.district, row.year), ())
                if fold_token(seating.surname) in keys
            ]
            # One member can hold the seat across several listings; every one of them is
            # evidence about the same person, so their given names union (#277 CR 43).
            given: dict[str, set[str]] = defaultdict(set)
            for seating in matches:
                given[seating.member_id] |= set(folded_tokens(seating.given_name))
            # The CLEANED name (#259 CR): an annotation embedded in the printed name would
            # otherwise contribute initials and admit a wrong same-surname candidate. This
            # guard reads the same string the fold does.
            row_compatible, row_rejected = split_by_given_name(
                folded_tokens(clean_name(row.name)),
                given,
                ignore_full={fold_token(seating.surname) for seating in matches},
            )
            compatible |= row_compatible
            for member_id in row_rejected:
                rejected_years[member_id].add(row.year)
        if len(compatible) == 1:
            return compatible.pop(), None
        if len(compatible) > 1:
            return None, REFUSED_JOIN_AMBIGUOUS
        if rejected_years:
            ranked = sorted(rejected_years.items(), key=lambda kv: len(kv[1]), reverse=True)
            best_id, best_years = ranked[0]
            runner_up = len(ranked[1][1]) if len(ranked) > 1 else 0
            if len(best_years) >= CORROBORATION_FLOOR and len(best_years) > runner_up:
                return best_id, None
        return None, REFUSED_JOIN_UNRESOLVED

    def describe(self, post_rows: list[RosterRecord]) -> str:
        """The candidate landscape, for an actionable refusal detail."""
        rejected_years: dict[str, set[int]] = defaultdict(set)
        for row in post_rows:
            keys = surname_match_set(row.name)
            for seating in self._by_seat.get((row.chamber, row.district, row.year), ()):
                if fold_token(seating.surname) in keys:
                    rejected_years[seating.member_id].add(row.year)
        if not rejected_years:
            return "no seat-scoped WSL candidate"
        parts = [f"{mid}: {len(years)} yr" for mid, years in sorted(rejected_years.items())]
        return "candidates " + ", ".join(parts)


def _widow_shape_holds(his: list[RosterRecord], hers: list[RosterRecord]) -> bool:
    """The adjudicated widow shape: both sides present, and none of his rows listed after
    her first (CR 1). His death and her appointment may share a year (Smith's 1943); a row
    of his past that is one of hers printed without the ``Mrs.`` — total loss empties a
    side, partial loss lands here."""
    return bool(his) and bool(hers) and max(r.year for r in his) <= min(r.year for r in hers)


def _boundary_probes(pre: list[RosterRecord], floor: int) -> list[RosterRecord]:
    """Rows to ask the join about when a fold has no listing at or above ``floor`` (#259).

    The floor is a *listing-year* floor, but tenure crosses it. The roster indexes a row by
    the year the term **begins**, so a member whose final term started below the floor and
    ran past it has no listing there at all — while WSL, which covers the biennium, holds
    them. Keying the join on "has a post-floor listing" therefore misses them and mints a
    duplicate of an identity WSL already has: the §2 fork.

    A term at ``year`` covers ``[year, year + TERM_YEARS[chamber])``, so it reaches the floor
    iff ``year + TERM_YEARS > floor``. With the 1991 floor that admits exactly the 1989
    Senate terms (1989 + 4 = 1993 > 1991) and excludes 1989 House terms (1989 + 2 = 1991,
    ending the year the floor begins) and 1987 Senate terms (1987 + 4 = 1991, likewise) —
    all 14 measured cases are 1989 senators, and the rule is the term length rather than a
    hardcoded year.

    An unrecognised chamber raises rather than defaulting to a zero-length term (CR #107):
    the audit oracle already refuses to default one when the consequence is only a wrong
    match rate, and here the quiet consequence is a silently minted duplicate.

    Each surviving row is projected onto the floor year, on its own seat, so
    :meth:`_Join.resolve` can index it against the WSL seatings there. The projection is a
    *probe*, never an identity record: it carries no party and is discarded after the join.
    """
    return [replace(row, year=floor) for row in pre if row.year + TERM_YEARS[row.chamber] > floor]


def resolve_identities(
    records: Iterable[RosterRecord],
    *,
    seatings: Iterable[Seating],
    aliases: Mapping[str, str] = IDENTITY_ALIASES,
    splits: Mapping[str, int] = IDENTITY_SPLITS,
    widow_splits: Mapping[str, str] = IDENTITY_WIDOW_SPLITS,
    adjudications: Mapping[str, str | None] = JOIN_ADJUDICATIONS,
    floor: int = ROSTER_IDENTITY_FLOOR,
) -> IdentityReport:
    """Resolve every pre-``floor`` record to an identity, or refuse it with a tally.

    ``records`` should be the whole parse: rows at or above the floor are consumed as join
    evidence for their fold group and are never carried in an identity.

    Raises ``ValueError`` for a widow split whose rows no longer hold the adjudicated
    shape (:func:`_widow_shape_holds`), for a year split whose pre-``floor`` rows fall on
    only one side of its boundary (#663: the same both-sides rule), and for any split whose
    two sides share a first year — both would mint as one ``<fold>:<year>`` key. A listed
    fold with no pre-``floor`` rows at all raises nothing: ``records`` may be any slice.

    The raise reaches two nightly stages, both before anything is written: the registrar
    rebuilds the span families before its first registry write (#655), and the conformed
    ``dbt build`` aborts before publish (``conformed/spans.py``).
    """
    groups: dict[str, list[RosterRecord]] = defaultdict(list)
    for record in records:
        fold = identity_fold(record.name)
        groups[aliases.get(fold, fold)].append(record)

    join = _Join(seatings)
    identities: list[RosterIdentity] = []
    refused: list[RefusedIdentity] = []

    def mint(fold: str, rows: list[RosterRecord]) -> None:
        first = min(r.year for r in rows)
        identities.append(
            RosterIdentity(
                disposition=IDENTITY_MINTED,
                fold=fold,
                key=f"{fold}:{first}",
                wsl_member_id=None,
                records=tuple(rows),
            )
        )

    for fold, rows in sorted(groups.items()):
        pre = [r for r in rows if r.year < floor]
        post = [r for r in rows if r.year >= floor]
        if not pre:
            continue  # entirely WSL-era; nothing for the roster to identify

        if fold in splits or fold in widow_splits:
            # A split group never reaches the 1991 join: both parts mint. Correct for the
            # shipped entries (no Johnston and no Smith crosses the floor); a future split on
            # a *crossing* fold would need join handling per part first, or its post-floor
            # rows silently anchor to nothing and the minted half duplicates a WSL identity —
            # the §2 fork (CR #80).
            sides: dict[bool, list[RosterRecord]] = {False: [], True: []}
            for r in pre:
                side = split_part(fold, r.name, r.year, splits=splits, widow_splits=widow_splits)
                sides[bool(side)].append(r)
            if fold in widow_splits and not _widow_shape_holds(sides[False], sides[True]):
                raise ValueError(
                    f"widow split {fold!r} finds his rows "
                    f"{sorted(r.year for r in sides[False])} and her 'Mrs.' rows "
                    f"{sorted(r.year for r in sides[True])} — the edition no longer prints "
                    "the adjudicated shape; re-adjudicate IDENTITY_WIDOW_SPLITS"
                )
            if fold in splits and not (sides[False] and sides[True]):
                # #663: the widow guard's both-sides rule, for a year split. One side left
                # would mint ONE person here while `split_folds()` still tells the collision
                # gate, the roster↔WSL join and the citer that the fold holds two.
                present = "at or after" if sides[True] else "before"
                years = sorted(r.year for part in sides.values() for r in part)
                raise ValueError(
                    f"year split {fold!r} finds pre-floor rows only {present} its "
                    f"{splits[fold]} boundary {years} — the edition prints one person where "
                    "the table adjudicates two; re-adjudicate IDENTITY_SPLITS"
                )
            firsts = [min(r.year for r in part) for part in sides.values() if part]
            if len(firsts) != len(set(firsts)):
                # A key is `<fold>:<first year>`: two sides first listed in one year would
                # put two people behind one registry key (CR 2). A year split cannot; a
                # widow whose husband died in his first term can.
                raise ValueError(
                    f"split {fold!r} mints both sides as {fold}:{firsts[0]} — two people "
                    "under one key; adjudicate a distinguishable key before splitting"
                )
            for part in sides.values():
                if part:
                    mint(fold, part)
            continue

        gap = _wide_gap(sorted({r.year for r in pre}))
        if gap is not None:
            refused.append(
                RefusedIdentity(
                    reason=REFUSED_WIDE_GAP,
                    fold=fold,
                    records=tuple(pre),
                    detail=(
                        f"consecutive listings {gap[0]} -> {gap[1]} "
                        f"({gap[1] - gap[0]} years apart), no adjudicated split"
                    ),
                )
            )
            continue

        if not post:
            # No post-floor listing — but a term that began below the floor may still have
            # run past it (#259). Probe WSL with those rows projected onto the floor year;
            # anything else is a genuine pre-floor-only identity.
            probes = _boundary_probes(pre, floor)
            member_id, reason = join.resolve(probes) if probes else (None, None)
            if reason == REFUSED_JOIN_AMBIGUOUS:
                # Two compatible WSL candidates on the seat. "No candidate" is a retirement
                # and mints; this is a guess, and the guess is the §2 fork (CR #108).
                refused.append(
                    RefusedIdentity(
                        reason=REFUSED_JOIN_AMBIGUOUS,
                        fold=fold,
                        records=tuple(pre),
                        detail=(
                            f"boundary probe at {floor}: {join.describe(probes)} "
                            "— no basis to choose"
                        ),
                    )
                )
            elif member_id is None:
                mint(fold, pre)
            else:
                identities.append(
                    RosterIdentity(
                        disposition=IDENTITY_WSL,
                        fold=fold,
                        key=None,
                        wsl_member_id=member_id,
                        records=tuple(pre),
                    )
                )
            continue

        # A crossing fold: the pre-floor rows belong to an identity WSL may already hold.
        if fold in adjudications:
            member_id = adjudications[fold]
            if member_id is None:
                mint(fold, pre)
            else:
                identities.append(
                    RosterIdentity(
                        disposition=IDENTITY_WSL,
                        fold=fold,
                        key=None,
                        wsl_member_id=member_id,
                        records=tuple(pre),
                    )
                )
            continue

        member_id, reason = join.resolve(post)
        if member_id is not None:
            identities.append(
                RosterIdentity(
                    disposition=IDENTITY_WSL,
                    fold=fold,
                    key=None,
                    wsl_member_id=member_id,
                    records=tuple(pre),
                )
            )
        else:
            refused.append(
                RefusedIdentity(
                    reason=reason or REFUSED_JOIN_UNRESOLVED,
                    fold=fold,
                    records=tuple(pre),
                    detail=join.describe(post),
                )
            )

    return IdentityReport(identities=tuple(identities), refused=tuple(refused))
