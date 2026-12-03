"""Two published entities, one human (#378 step 4).

`persons` is seeded from namespaces that mint independently — the legislature's
numeric member id, the roster PDF's ``<fold>:<year>``, the PDC's filer id — so a
legislator present in two of them is published twice, with nothing in
`person_crosswalk` saying the ids are one person. Seventeen such pairs reached
power-map, which resolved each member-id entity to a live person and planned each
roster twin as a **create**: Patty Murray, Jack Metcalf and Ellen Craswell were
one applier run from being duplicated downstream. The merges closed those; this
is what makes the eighteenth a build failure instead of a consumer's discovery.

**Grouping is :func:`identity_fold`, called and not restated.** It is the same
fold the roster↔WSL matcher joins on, so a gate keyed on a private copy would
drift away from the thing it exists to backstop — the second implementation CR
155 consolidated out of `usa_wa_common.names`, arriving by a different door.

**What it does not catch.** The fold keeps middle initials, so `Stanley Johnson`
/ `Stanley C. Johnson` and `Gerald "Jerry" Saling` / `Gerald L. "Jerry" Saling`
— 2 of the 17 — are invisible here, as is `Mike Kreidler` against the
`Myron "Mike" Kreidler` the roster prints. 14 of the 17, not 17. The loosening
that would recover the two initials cases — first given token plus surname —
collides **42 groups over 88 rows** on the live corpus, among them
`N. B. Atkinson` / `N. P. Atkinson`, which :mod:`roster_pdf.identity` documents
as distinct on five independent grounds, and `William Bishop, Jr.` against
`William H. Price, Jr` on ``jr`` as the surname. Three defensible allowlist
entries against forty-two judgment calls to recover two of seventeen: the miss
is the bought half of a trade, and the two go to hand review instead.

**The allowlist is an adjudication, and reads what it can.** A roster split
mints two entities from one fold *on purpose*, so every adjudicated split's
fold (`split_folds`: the year and the widow tables) is a published collision by
construction — derived rather than copied, or
the next split added there would break the nightly until someone found the
second file. What is left is :data:`DISTINCT_NAMESAKES`, whose entries carry
their evidence because allowlisting a fold tells the build to stop looking at it
forever, and an unexplained entry is indistinguishable from a duplicate someone
waved through. Every allowed fold, split or namesake, adjudicates **two** people,
so it is excused only while exactly two live entities share it (#637 CR 1, CR 4):
a third is a duplicate nobody checked, and the fold collides again.

**The blind spot, probed separately (#383).** :func:`initial_variant_rows` pairs
what the fold cannot group: a roster-only entity against a WSL/PDC-keyed one,
same surname, first given name equal or an initial of the other, folds
different. Cross-namespace only, which is what keeps it clear of the 42-group
trade above: two roster-only entities are one resolver's mint and its splits'
business, and two keyed ones are WSL-internal like the namesakes here. Its
allowlist cannot be a fold, since every pair it reports has two, so
:data:`DISTINCT_INITIAL_VARIANTS` is keyed by the pair of natural keys. Nineteen
pairs on the live corpus, all adjudicated distinct on tenure-lineage dossiers
and signed off by the owner 2026-11-30. An entry the rule stops pairing is stale
(:func:`stale_initial_variant_entries`) and fails the nightly until removed.

**Both tables report their own rot.** A :data:`DISTINCT_NAMESAKES` entry whose fold
fewer than two live entities share is stale too (#637,
:func:`stale_namesake_entries`), and likewise fails the nightly until removed. Since
#663 a split fold is judged there as well, on its roster-named entities, and its row
asks for a re-adjudication rather than a removal.
"""

from __future__ import annotations

from collections import defaultdict
from typing import Any, NamedTuple

from usa_wa_adapter_legislature.coverage import WSL_SOURCE_SLUG
from usa_wa_adapter_legislature.roster_pdf.coverage import ROSTER_SOURCE_SLUG
from usa_wa_adapter_legislature.roster_pdf.identity import (
    IDENTITY_SPLITS,
    IDENTITY_WIDOW_SPLITS,
    clean_name,
    identity_fold,
    split_folds,
)
from usa_wa_common.names import folded_tokens
from usa_wa_pipeline.conformed.entities import NAME_SOURCE_ROSTER

#: The work order's shape: the grouping key first, then the row it names, so the
#: table sorts into the pairs a reviewer adjudicates.
COLLISION_SCHEMA = {
    "name_fold": "VARCHAR",
    "entity_id": "VARCHAR",
    "name_full": "VARCHAR",
    "name_source": "VARCHAR",
}
COLLISION_COLUMNS = list(COLLISION_SCHEMA)

#: Folds published under two LIVE entities that are two different people, with
#: the corpus evidence that settles each. Not roster splits — those derive from
#: ``split_folds``; these are WSL-internal, two member ids apiece.
DISTINCT_NAMESAKES: dict[str, str] = {
    # Senate LD4 1981-2010 (WSL 268, also the roster's bobmccaslin:1981) against
    # House LD4 2015-2022 (WSL 20741, also wa_pdc:147). Disjoint in time,
    # different chamber, a campaign filing on the junior only: father and son.
    "bobmccaslin": "WSL 268 Senate LD4 1981-2010 vs WSL 20741 House LD4 2015-2022; father and son",
    # Both WSL-keyed with no roster key, so both publish the bare name the
    # sponsor index prints. The roster keeps them apart: Brian JOSEPH Sullivan,
    # LD29 House 1997-2000 (WSL 2132), and Brian JAMES Sullivan, LD21 House
    # 2001-2008 (WSL 7240, "Resigned Jan. 5, 2008; Elected to the Snohomish
    # County Council"). Different middle names, districts and counties.
    "briansullivan": "WSL 2132 Brian Joseph LD29 1997-2000 vs WSL 7240 Brian James LD21 2001-08",
}


#: How many live entities one allowed fold adjudicates: the two people a namesake
#: entry's evidence names, or a split's two sides. More is an unchecked duplicate
#: (:func:`collision_rows`, error); fewer, for a namesake, a stale entry
#: (:func:`stale_namesake_entries`, warn).
ADJUDICATED_PEOPLE = 2


def allowed_folds() -> frozenset[str]:
    """Every fold two live entities may share: the adjudicated splits plus the namesakes."""
    return frozenset(DISTINCT_NAMESAKES) | split_folds()


def _fold(name: Any) -> str:
    """The row's grouping key, or ``''`` when it has none.

    Empty is NOT a key. A null name is the #366 acceptance — an entity no source
    attests — and an all-annotation name folds empty too; grouping on that would
    read every unnamed entity in the corpus as one person.
    """
    if not isinstance(name, str):
        return ""
    return identity_fold(name)


def _fold_groups(persons: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    """Every named live entity, as a collision row, under its fold; unnamed ones drop.

    The one grouping both readers share: :func:`collision_rows` reports a group of two
    or more the allowlist does not excuse, and :func:`stale_namesake_entries` an
    allowlisted fold whose group has shrunk below two.
    """
    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for person in persons:
        fold = _fold(person["name_full"])
        if not fold:
            continue
        grouped[fold].append(
            {
                "name_fold": fold,
                "entity_id": person["entity_id"],
                "name_full": person["name_full"],
                "name_source": person.get("name_source"),
            }
        )
    return grouped


def collision_rows(persons: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Every row of every un-allowlisted fold shared by two or more live entities.

    An allowed fold is excused only while it holds exactly :data:`ADJUDICATED_PEOPLE`:
    a third entity is not one its split or its evidence settled (#637 CR 1, CR 4).

    Both sides are emitted, not just a presumed loser: which id survives a merge
    is an adjudication (the 17 went roster → member-id because power-map had
    already resolved that side), and a gate that named one side would be
    presuming the answer it exists to ask for.
    """
    allowed = allowed_folds()
    return [
        row
        for fold, rows in sorted(_fold_groups(persons).items())
        if len(rows) > 1 and not (fold in allowed and len(rows) == ADJUDICATED_PEOPLE)
        for row in rows
    ]


#: The three adjudications an allowed fold can carry (#663), a stale row's ``kind``.
KIND_NAMESAKE = "namesake"
KIND_YEAR_SPLIT = "year_split"
KIND_WIDOW_SPLIT = "widow_split"

#: #637, widened in #663: one row per allowed fold whose adjudicated people fewer than
#: two live entities still are, with how many are (1 after a merge or a rename, 0 if both
#: went). On a split fold only roster-named entities count (:func:`stale_namesake_entries`).
STALE_NAMESAKE_SCHEMA = {
    "name_fold": "VARCHAR",
    "kind": "VARCHAR",
    "live_entities": "BIGINT",
    "evidence": "VARCHAR",
}
STALE_NAMESAKE_COLUMNS = list(STALE_NAMESAKE_SCHEMA)

_REKEY = "removing the entry re-keys its people, so re-adjudicate"


def _allowed_entries() -> list[tuple[str, str, str]]:
    """Every allowed fold as ``(fold, kind, evidence)``; a split's evidence says what to do."""
    return [
        *((fold, KIND_NAMESAKE, evidence) for fold, evidence in DISTINCT_NAMESAKES.items()),
        *(
            (fold, KIND_YEAR_SPLIT, f"boundary {year}; {_REKEY} IDENTITY_SPLITS")
            for fold, year in IDENTITY_SPLITS.items()
        ),
        *(
            (fold, KIND_WIDOW_SPLIT, f"{evidence}; {_REKEY} IDENTITY_WIDOW_SPLITS")
            for fold, evidence in IDENTITY_WIDOW_SPLITS.items()
        ),
    ]


def _adjudicated(kind: str, rows: list[dict[str, Any]]) -> int:
    """How many of a fold's live entities are the people its entry adjudicated.

    A namesake's are any two: its evidence names two WSL-keyed people, one of whom may
    publish the roster's name (``bobmccaslin``). A split's are roster-named only: both
    sides publish the roster's name (`persons` survivorship), and the roster↔WSL join
    withholds a split fold, so a WSL or PDC stranger on it never holds that name. A merged
    split plus a stranger is then one, not two (#663).
    """
    if kind == KIND_NAMESAKE:
        return len(rows)
    return sum(1 for row in rows if row["name_source"] == NAME_SOURCE_ROSTER)


def stale_namesake_entries(persons: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Every allowed fold whose adjudicated people two live entities no longer are.

    An entry is an adjudication that two people publish one fold. Once a later
    ``adjudicate merge`` or a corrected name leaves one entity there (or none), it
    excuses nothing today, and kept, it would wave through a future genuine twin of
    the name that nobody checked: the #360 stale-acceptance rot.

    The split folds are judged here too (#663), reversing #637 Q1's exclusion, because
    the collision gate excuses a split fold on the same count of two. Q1's reason still
    decides the fix: a split entry drives what the resolver mints, so removing it is a
    re-keying, not a cleanup, and its row says re-adjudicate. The resolver guards the
    roster side (a year split with rows on one side raises); this catches what it cannot
    see, a later merge of the two people, or a stranger standing in for one of them.
    """
    groups = _fold_groups(persons)
    rows = []
    for fold, kind, evidence in sorted(_allowed_entries()):
        live = _adjudicated(kind, groups.get(fold, []))
        if live < ADJUDICATED_PEOPLE:
            rows.append(
                {"name_fold": fold, "kind": kind, "live_entities": live, "evidence": evidence}
            )
    return rows


#: The #383 work order: one row per pair, the keyed (WSL/PDC) side then the
#: roster-only side, every live key of each so the adjudicator can pick the pair.
INITIAL_VARIANT_SCHEMA = {
    "surname": "VARCHAR",
    "keyed_entity_id": "VARCHAR",
    "keyed_name_full": "VARCHAR",
    "keyed_keys": "VARCHAR",
    "roster_entity_id": "VARCHAR",
    "roster_name_full": "VARCHAR",
    "roster_keys": "VARCHAR",
}
INITIAL_VARIANT_COLUMNS = list(INITIAL_VARIANT_SCHEMA)


def _pair(member_id: int, roster: str) -> frozenset[str]:
    """One table key: a WSL member id and a roster ``<fold>:<year>``, as natural keys."""
    return frozenset({f"{WSL_SOURCE_SLUG}:{member_id}", f"{ROSTER_SOURCE_SLUG}:{roster}"})


#: Initial-variant pairs adjudicated as two people (#383), keyed by one natural key
#: of each side. Dossiers, with every source row, on usa-wa#383 (comment
#: 7289945980); owner sign-off 2026-11-30. Evidence: the WSL seat spans and the
#: members PDF (``legroster:2025-06-05``) rows. None overlaps in time or shares a
#: seat; the gap is the years between the namesake's last service and the
#: keyed side's first. PDF years are biennium starts.
DISTINCT_INITIAL_VARIANTS: dict[frozenset[str], str] = {
    _pair(402, "aasmith:1915"): (
        "Adam Smith Senate LD33 1991-96 (resigned, to Congress) vs A. A. Smith "
        "Senate LD24 1915-18; 72 years apart"
    ),
    _pair(6, "ahanderson:1891"): (
        "Ann Anderson Senate LD42 1987-98 vs A. H. Anderson House LD29 1891-92; 94 years apart"
    ),
    _pair(6, "awanderson:1907"): (
        "Ann Anderson Senate LD42 1987-98 vs A. W. Anderson Senate LD2 1907-14; 72 years apart"
    ),
    # WSL publishes `C Louise Miller`; the PDF prints `Louise Miller`. The C is an
    # unused first initial, which is all these three pairs matched on.
    _pair(285, "ccmiller:1949"): (
        "Louise Miller House LD45 1983-94 vs C. C. Miller House LD16 1949-50; 32 years apart"
    ),
    _pair(285, "clydeamiller:1911"): (
        "Louise Miller House LD45 1983-94 vs Clyde A. Miller House LD4 1911-12; 70 years apart"
    ),
    _pair(285, "clydejmiller:1949"): (
        "Louise Miller House LD45 1983-94 vs Clyde J. Miller House LD18 1949-58, "
        "deceased Oct. 3, 1958"
    ),
    _pair(13199, "cdking:1903"): (
        "Curtis King Senate LD14 2007- vs C. D. King House LD28 1903-04; 102 years apart"
    ),
    _pair(2147, "dfanderson:1893"): (
        "Dave Anderson House LD10 1997-2000 vs D. F. Anderson House LD6 1893-94; 102 years apart"
    ),
    _pair(3972, "dhcox:1909"): (
        "Don Cox House LD9 1999-2006, 2009-10 vs D. H. Cox Senate LD12 1909-12, 1917-24; "
        "74 years apart"
    ),
    # The PDF prints `Jeanine H. Long`: the SAME middle initial as J. H. Long. A
    # shared initial is not identity; ninety years is.
    _pair(647, "jhlong:1889"): (
        "Jeanine H. Long House LD44 1983-94, Senate LD44 1995-2002 vs J. H. Long "
        "Senate LD14/15 1889-92; 90 years apart"
    ),
    _pair(3470, "jmedwards:1897"): (
        "Jeanne Edwards House LD1 1999-2004 vs J. M. Edwards House LD24 1897-98; 100 years apart"
    ),
    _pair(31537, "jivanwilson:1933"): (
        "Jeff Wilson Senate LD19 2021- vs J. Ivan Wilson House LD18 1933 Ex. S. "
        "(appointed); 87 years apart"
    ),
    _pair(17613, "johnjamessmith:1899"): (
        "John S. Smith Senate LD7 2013 (appointed) vs Dr. John James Smith House LD38 1899, "
        "Senate LD24/30 1900-06; middle names differ, 106 years apart"
    ),
    _pair(17613, "johnbsmith:1893"): (
        "John S. Smith Senate LD7 2013 (appointed) vs John B. Smith House LD17 1893-98; "
        "114 years apart"
    ),
    _pair(226, "jjking:1907"): (
        "Joseph E. King House LD49 1981-92 (Speaker) vs J. J. King House LD56 1907-08; "
        "middle initials differ, 72 years apart"
    ),
    _pair(245, "jeleonard:1909"): (
        "June Leonard House LD11 1985-94 vs J. E. Leonard House LD27 1909-12, "
        "Senate LD20 1913-16; 68 years apart"
    ),
    _pair(286, "mbmitchell:1929"): (
        "Maryann Mitchell House LD30 1991-2002 vs M. B. Mitchell House LD42 1929-32; 58 years apart"
    ),
    _pair(1594, "stsmith:1903"): (
        "Scott Smith House LD2 1995-98 vs S. T. Smith Senate LD39 1903-10; 84 years apart"
    ),
    # The one pair from neighbouring eras. WSL 103 is Bill Day, Jr.
    # (`JOIN_ADJUDICATIONS["billdayjr"]`), printed `Bill Day, Jr`; his father
    # left the Senate four years before he entered the House, in another district.
    _pair(103, "williamsday:1959"): (
        "Bill Day, Jr House LD3 1985-92 vs his father William S. Day House LD4 1959-68 "
        "(Speaker), Senate LD4 1969-80; disjoint, different district"
    ),
}


#: Trailing tokens that name a generation, not a family (CR 1): 25 live names end
#: in one, and reading it as the surname hides `Albert A. Kelly, Jr` from a keyed
#: `Albert Kelly` while pairing any two unrelated juniors on ``jr``.
_GENERATIONAL_SUFFIXES = frozenset({"jr", "sr", "ii", "iii", "iv"})


def _first_and_surname(name: Any) -> tuple[str, str] | None:
    """The first folded token and the surname: the last one that is not a generation."""
    if not isinstance(name, str):
        return None
    tokens = folded_tokens(clean_name(name))
    while len(tokens) > 2 and tokens[-1] in _GENERATIONAL_SUFFIXES:
        tokens = tokens[:-1]
    return (tokens[0], tokens[-1]) if len(tokens) >= 2 else None


def _given_compatible(first: str, other: str) -> bool:
    """Equal, or one is a bare initial of the other — #383's measured rule.

    Deliberately not :func:`usa_wa_common.names.split_by_given_name`: that tiers a
    row against competing candidates for a join, where a whole-token match beats an
    initial. This asks of one pair whether it *could* be one person, which is the
    looser question a review queue wants.
    """
    if first == other:
        return True
    shorter, longer = sorted((first, other), key=len)
    return len(shorter) == 1 and longer.startswith(shorter)


def _live_keys(crosswalk: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    keys: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in crosswalk:
        if row["merged_into"] is None:
            keys[row["entity_id"]].append(row)
    return keys


class _Side(NamedTuple):
    """One person, classified once: everything a pair test reads about it."""

    first: str
    fold: str
    roster_only: bool
    keys: list[str]
    person: dict[str, Any]


def _classify(
    person: dict[str, Any], keys: dict[str, list[dict[str, Any]]]
) -> tuple[str, _Side] | None:
    """``(surname, side)`` for a person that can be half of a pair, else ``None``.

    No name, a one-token name, or no live key (so no namespace) rules a person out.
    An entity is roster-only when every live key it has is a roster key.
    """
    parts = _first_and_surname(person["name_full"])
    own = keys.get(person["entity_id"], [])
    if parts is None or not own:
        return None
    side = _Side(
        first=parts[0],
        fold=identity_fold(person["name_full"]),
        roster_only=all(k["key_namespace"] == ROSTER_SOURCE_SLUG for k in own),
        keys=sorted(k["natural_key"] for k in own),
        person=person,
    )
    return parts[1], side


def _candidate_pairs(
    persons: list[dict[str, Any]], crosswalk: list[dict[str, Any]]
) -> list[tuple[str, _Side, _Side]]:
    """Every pair the #383 rule finds, adjudicated or not: ``(surname, keyed, roster)``.

    One roster-only entity and one WSL/PDC-keyed one, the same surname, first given
    names equal or one an initial of the other, and different folds (a shared fold
    is :func:`collision_rows`' finding).
    """
    keys = _live_keys(crosswalk)
    keyed: dict[str, list[_Side]] = defaultdict(list)
    roster: dict[str, list[_Side]] = defaultdict(list)
    for person in persons:
        classified = _classify(person, keys)
        if classified is not None:
            surname, side = classified
            (roster if side.roster_only else keyed)[surname].append(side)
    return [
        (surname, a, b)
        for surname, sides in keyed.items()
        for a in sides
        for b in roster.get(surname, [])
        if _given_compatible(a.first, b.first) and a.fold != b.fold
    ]


def _entries_naming(keyed: _Side, roster: _Side) -> set[frozenset[str]]:
    """The table entries this pair answers: any key of one side with any of the other."""
    pairs = {frozenset({a, b}) for a in keyed.keys for b in roster.keys}
    return pairs & DISTINCT_INITIAL_VARIANTS.keys()


def initial_variant_rows(
    persons: list[dict[str, Any]], crosswalk: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Every un-adjudicated initial-variant pair across the roster/keyed namespaces."""
    rows = [
        _pair_row(surname, keyed, roster)
        for surname, keyed, roster in _candidate_pairs(persons, crosswalk)
        if not _entries_naming(keyed, roster)
    ]
    return sorted(rows, key=_work_order)


#: CR 6: one row per :data:`DISTINCT_INITIAL_VARIANTS` entry no live pair answers.
STALE_ENTRY_SCHEMA = {
    "keyed_key": "VARCHAR",
    "roster_key": "VARCHAR",
    "evidence": "VARCHAR",
}
STALE_ENTRY_COLUMNS = list(STALE_ENTRY_SCHEMA)


def stale_initial_variant_entries(
    persons: list[dict[str, Any]], crosswalk: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Every table entry the rule no longer pairs, so it excuses nothing.

    An entry goes stale when either key stops being live on a live entity (a later
    ``adjudicate merge`` or ``move``, a roster key re-minted), or when the two
    entities stop meeting the rule (a corrected name). Kept, it would silently
    excuse a pair no one re-checked if the keys ever came back, the same rot the
    #360 accepted-overlap list guards against.
    """
    answered: set[frozenset[str]] = set()
    for _, keyed, roster in _candidate_pairs(persons, crosswalk):
        answered |= _entries_naming(keyed, roster)
    rows = []
    for entry, evidence in DISTINCT_INITIAL_VARIANTS.items():
        if entry in answered:
            continue
        roster_key = next(k for k in entry if k.startswith(f"{ROSTER_SOURCE_SLUG}:"))
        (keyed_key,) = entry - {roster_key}
        rows.append({"keyed_key": keyed_key, "roster_key": roster_key, "evidence": evidence})
    return sorted(rows, key=lambda r: (r["keyed_key"], r["roster_key"]))


def _work_order(row: dict[str, Any]) -> tuple[str, ...]:
    """Names first, for the reader; entity ids last, so equal names still sort one way."""
    return (
        row["keyed_name_full"],
        row["roster_name_full"],
        row["keyed_entity_id"],
        row["roster_entity_id"],
    )


def _pair_row(surname: str, keyed: _Side, roster: _Side) -> dict[str, Any]:
    """The work-order row for one keyed × roster-only pair."""
    return {
        "surname": surname,
        "keyed_entity_id": keyed.person["entity_id"],
        "keyed_name_full": keyed.person["name_full"],
        "keyed_keys": " ".join(keyed.keys),
        "roster_entity_id": roster.person["entity_id"],
        "roster_name_full": roster.person["name_full"],
        "roster_keys": " ".join(roster.keys),
    }
