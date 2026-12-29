"""Conformed persons + organizations (#309): survivorship over staging.

Stateless joins of the registry crosswalk against staging attributes:

- **persons** — one row per LIVE entity (merge tombstones drop out here; the
  crosswalk dataset still carries them). Name survivorship per the spec:
  roster > WSL > PDC — the roster's display names are curated print, WSL's
  are live-web, PDC's are filing-office ALLCAPS (title-cased as a last
  resort). Within a source, the newest attestation wins (a marriage rename
  takes the latest roster/biennium form) — but only among rows that actually
  carry a name (:func:`_name`, #364).
- **organizations** — committee attributes from the newest biennium's roster
  wire; bodies only ever seen in meeting wires (Joint/`Other`, #39) fall back
  to their newest meeting window's ref (#797). Names go through the same
  :func:`_name` screen as a person's (CR 5): a committee wire has never answered
  blank, but an organization's name is published under the same contract. ``active`` (#428)
  is "attested in the current biennium" on whichever wire the org has — the
  roster wire for a committee, a meeting window for a Joint/`Other` body — and
  the declared vocabulary flag for a structural anchor — and false, whatever the
  wire says, for a succeeded or merged predecessor (INV2, #447).
"""

from __future__ import annotations

from collections.abc import Set as AbstractSet
from datetime import date
from typing import Any

from usa_wa_adapter_legislature.coverage import WSL_SOURCE_SLUG
from usa_wa_adapter_legislature.roster_pdf.coverage import ROSTER_SOURCE_SLUG
from usa_wa_adapter_legislature.roster_pdf.identity import (
    identity_fold,
    identity_keys,
    split_part,
    strip_position_suffix,
)
from usa_wa_adapter_pdc.coverage import PDC_KEY_NAMESPACE
from usa_wa_common.legislative_calendar import filing_biennium_on
from usa_wa_common.names import strip_tenure_notes
from usa_wa_common.orgs import PROVISIONAL_COMMITTEES, STRUCTURAL_ORGS
from usa_wa_pipeline.conformed.crosswalk import merge_map, resolve_merged
from usa_wa_pipeline.conformed.own_names import OWN_NAMES, OwnName, own_name_for
from usa_wa_pipeline.stubs import named

PERSON_SCHEMA = {
    "entity_id": "VARCHAR",
    "name_full": "VARCHAR",
    "name_source": "VARCHAR",
    # usa-wa#384 / #501 D9 (persons 2.1.0): her own name where the roster prints a
    # married-name form; null everywhere else. Appended for a positional reader.
    "name_own": "VARCHAR",
}
PERSON_COLUMNS = list(PERSON_SCHEMA)

#: ``name_source`` when a roster key's name wins survivorship. Both sides of a roster split
#: publish it, which is how the split stale check tells them from a stranger (#663).
NAME_SOURCE_ROSTER = "roster"

ORG_SCHEMA = {
    "entity_id": "VARCHAR",
    "name": "VARCHAR",
    "long_name": "VARCHAR",
    "acronym": "VARCHAR",
    "agency": "VARCHAR",
    "org_type": "VARCHAR",
    "first_biennium": "VARCHAR",
    "last_biennium": "VARCHAR",
    "active": "BOOLEAN",
}
ORG_COLUMNS = list(ORG_SCHEMA)

#: Canonical's classification: House/Senate standing committees are
#: ``committee``; Joint/`Other` bodies (the #39 meeting-derived class) are
#: ``other``.
_COMMITTEE_TYPES = {"House": "committee", "Senate": "committee"}


def _name(value: Any) -> str | None:
    """A source's name field as a NAME, or ``None`` — blank is absent (#364).

    Two upstream shapes, one rule. `GetSponsors` returns a name-blanked STUB
    for a superseded / departed (member, chamber-tenure) — a real ``Id``, a
    single-space ``Name``, no first/last, no district (the shape
    `member_rows.is_person` has always screened on the canonical path).
    Truthiness does not screen it: ``' '`` is truthy, so the stub read as the
    member's newest attestation and four sitting legislators — Tina Orwall,
    Tim Sheldon, Robert Sutherland, Simon Sefzik — published ``' '`` as their
    legal name until power-map#497 found it downstream (#364).

    Second, real names arrive untrimmed (WSL's ``'Marlo Braun '``, PDC's
    ``'MICHAEL JAMES BAUMGARTNER '``), and the stored name is the name.

    Third, a value that is not a string is not a name (CR 1, CR 9). These rows
    come from ``.df().to_dict("records")``, where a null in a non-object column
    arrives as one of pandas' three null objects — and ``str()`` renders them
    ``'nan'``, ``'<NA>'``, ``'NaT'``, each a perfectly plausible name. Screening
    on the TYPE rather than testing for each of them is what makes this total:
    the identity trick ``value != value`` catches ``NaN`` and then RAISES on
    ``pd.NA`` (its truth value is ambiguous), which traded a silent wrong name
    for an uncaught abort of the nightly build. Every name field in all three
    sources is VARCHAR by construction, so nothing legitimate is turned away.
    Today's nulls arrive as ``None`` and none of this can fire; it is guarded
    because a silent wrong name is what #364 exists to end.

    Applied to all three sources, not just WSL's. Precedence is a chain, so a
    blank winning at any link publishes whitespace just the same; and skipping
    it here rather than dropping the row keeps survivorship's meaning — a
    source that has no name for someone does not veto the sources below it.

    Deliberately at the conformed tier, not in staging: staging re-parses the
    archive and holds no policy (`staging.wsl.meeting_rows` says so out loud),
    and nulling the stub there would erase the evidence that the wire answered
    with one. What a name IS is a survivorship question, and this is where
    survivorship lives.
    """
    if not isinstance(value, str):
        return None
    text = value.strip()
    return text or None


def _live_entities(crosswalk: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    """entity_id → its keys, tombstones RESOLVED to the survivor (#366).

    A merge re-points, it does not delete: the loser's keys still name the same
    real person or body, now under the survivor's ULID, and the tombstone is the
    published crosswalk's only re-point signal. So the loser's rows are
    attributed to whoever it merged into rather than dropped — otherwise the
    survivor is published stripped of exactly the identity the merge gave it.

    This is the rule `spans.entity_index` and `citations._key_index` already
    apply; this function was the one consumer that did not, and the first real
    merge showed what that costs. Denny Heck's 1977-85 party span and his roster
    citation followed the merge; his NAME did not, because his roster key lived
    on the tombstoned row — so `persons` stopped publishing "Dennis L. Heck" and
    published nothing for him instead, which is worse than the duplicate the
    merge was resolving.

    Chains resolve transitively, through the one shared walk
    (:mod:`usa_wa_pipeline.conformed.crosswalk`) rather than a local copy — four
    copies of this rule is what #366 WAS.
    """
    merges = merge_map(crosswalk)
    out: dict[str, list[dict[str, Any]]] = {}
    for row in crosswalk:
        out.setdefault(resolve_merged(merges, str(row["entity_id"])), []).append(row)
    return out


def _display_name(value: Any) -> str | None:
    """A source's name field as a name fit to PUBLISH (#378, #367).

    :func:`_name` answers "is this a name at all" (#364); this drops the two
    things the roster prints inside its name column that are not name:

    - **tenure annotations** — service events like ``(Resgnd Dec. 31, 1982)``
      (#378);
    - **the seat designator** — ``John Wynne – 39A``, #229's Position signal for
      the split districts LD-19 and LD-39 (#367).

    Both are kept separate from the fold input on purpose: ``identity_fold``
    already ignores parentheticals AND already runs ``strip_position_suffix``
    via ``clean_name``, so stripping here changes what is published and nothing
    about which registry key a row resolves to. For 8 rows power-map anchors on,
    re-keying would have been the one outcome worse than the wrong name.

    Order is load-bearing: ``strip_position_suffix`` anchors on end-of-string, so
    a name carrying both only loses the suffix once the note that follows it is
    gone.

    The seat strip is not a new rule — ``strip_position_suffix`` has been public
    since CR #88 precisely "so the display-name minter shares one definition of
    what counts as seat metadata", and this is the minter that never called it.
    power-map#499 found the consequence downstream: 8 of its 26 person-name
    disagreements were this artifact, and a consumer's only answer to one is a
    curation overlay asserting a name that is properly the producer's.

    Screened **again after stripping** (CR 151), because a name that is nothing
    but an annotation strips to ``''`` — and ``''`` is the #364 shape this whole
    path exists to keep out, not a fix for it. Returning it would satisfy the
    ``str | None`` annotation while breaking the contract the name half of that
    union carries, and the only thing standing between that and a published
    blank is that two of the three call sites happen to test truthiness.
    """
    name = _name(value)
    if not name:
        return name
    return _name(strip_position_suffix(strip_tenure_notes(name)))


def _split_side_of_keys(rows: list[tuple[str, int]]) -> dict[str, bool]:
    """Roster key value → its split side, over the ``(name, year)`` rows of the
    adjudicated split folds — ``identity_keys`` keys them as the resolver mints.

    Only split folds are asked: every other fold keeps the fold-only lookup it
    has always had, which matches a registered key whatever its year half says."""
    keys = identity_keys(rows)
    return {
        key: bool(split_part(identity_fold(name), name, year))
        for key, (name, year) in zip(keys, rows, strict=True)
    }


def person_rows(
    crosswalk: list[dict[str, Any]],
    *,
    sponsors: list[dict[str, Any]],
    roster: list[dict[str, Any]],
    pdc: list[dict[str, Any]],
    officers: list[dict[str, Any]] | tuple[()] = (),
    own_names: tuple[OwnName, ...] = OWN_NAMES,
) -> list[dict[str, Any]]:
    """One conformed person per live registry entity; ``name_own`` from ``own_names``
    (:mod:`~usa_wa_pipeline.conformed.own_names`).

    ``officers`` (``stg_roster_officers``, #479) names a roster key no member row does: a
    President of the Senate who never sat, whom the same members PDF prints only in its
    officers table. A fallback after the member rows, by the same fold, so a legislator's
    published name never turns on the officers table, and the source is still the roster's."""
    wsl_latest: dict[str, tuple[str, str]] = {}
    # #755: a stub is no attestation, newest or not (#364's blank screen stays behind it)
    for row in named(sponsors):
        member_id, name = row.get("member_id"), _display_name(row.get("name"))
        if member_id and name:
            current = wsl_latest.get(member_id)
            if current is None or row["biennium"] > current[0]:
                wsl_latest[member_id] = (row["biennium"], name)

    # Keyed by (fold, split side). The side is None for every fold but an
    # adjudicated split's, whose two people share the fold: keyed by fold alone,
    # both read its newest row, and Jurie B. Smith published his widow's name
    # (#525). `_split_side_of_keys` says which side a registry key holds.
    roster_latest: dict[tuple[str, bool | None], tuple[int, str]] = {}
    split_rows: list[tuple[str, int]] = []
    for row in roster:
        name = _name(row.get("name"))
        if not name:
            continue
        # The fold reads the RAW printed name — the registry keys were minted
        # from it, so a screen applied before this would re-key the person
        # (#378). Only what gets published is stripped.
        fold = identity_fold(name)
        display = _display_name(name)
        if display is None:
            # All annotation, no name. Skipped rather than stored, because this
            # is the ONE source whose selection below does not guard on
            # truthiness — it takes `roster_latest[fold][1]` outright — so a
            # blank here publishes as `('', 'roster')` and fails the nightly
            # `persons_named` gate (CR 151). Reachable: such a name folds to
            # `''` too, and a registry key of `:<year>` selects it.
            continue
        year = int(row["year"])
        side = split_part(fold, name, year)
        if side is not None:
            split_rows.append((name, year))
        current = roster_latest.get((fold, side))
        if current is None or year > current[0]:
            roster_latest[(fold, side)] = (year, display)
    split_side = _split_side_of_keys(split_rows)

    officer_latest: dict[str, tuple[int, str]] = {}
    for row in officers:
        name = _name(row.get("name"))
        display = _display_name(name) if name else None
        if not name or display is None:
            continue
        fold, year = identity_fold(name), int(row["year"])
        if fold not in officer_latest or year > officer_latest[fold][0]:
            officer_latest[fold] = (year, display)

    pdc_names = {
        row["person_id"]: _display_name(row.get("filer_name"))
        for row in pdc
        if row.get("person_id")
    }

    rows = []
    for entity_id, keys in sorted(_live_entities(crosswalk).items()):
        name_full: str | None = None
        name_source: str | None = None
        for key in keys:
            if key["key_namespace"] == ROSTER_SOURCE_SLUG:
                fold = key["key_value"].rsplit(":", 1)[0]
                hit = roster_latest.get((fold, split_side.get(key["key_value"])))
                if hit:
                    name_full, name_source = hit[1], NAME_SOURCE_ROSTER
                    break
        if name_full is None:
            for key in keys:
                if key["key_namespace"] == ROSTER_SOURCE_SLUG:
                    hit = officer_latest.get(key["key_value"].rsplit(":", 1)[0])
                    if hit:
                        name_full, name_source = hit[1], NAME_SOURCE_ROSTER
                        break
        if name_full is None:
            for key in keys:
                if key["key_namespace"] == WSL_SOURCE_SLUG:
                    hit = wsl_latest.get(key["key_value"])
                    if hit:
                        name_full, name_source = hit[1], "wsl"
                        break
        if name_full is None:
            for key in keys:
                if key["key_namespace"] == PDC_KEY_NAMESPACE:
                    raw = pdc_names.get(key["key_value"])
                    if raw:
                        name_full, name_source = raw.title(), "pdc"
                        break
        rows.append(
            {
                "entity_id": entity_id,
                "name_full": name_full,
                "name_source": name_source,
                "name_own": own_name_for(keys, name_full, own_names),
            }
        )
    return rows


def _window_biennium(window: Any) -> str | None:
    """A ``<begin>:<end>`` meeting window → the biennium its begin day falls in, on the
    filing calendar (#597). A filing window opens on the first Monday in December of the
    year before its biennium; the calendar-year windows archived before #597 open on Jan 1
    of it, which the same rule also names correctly.

    The window is this repo's own resource id, not an upstream string, but a
    malformed one attests nothing rather than aborting the nightly build.
    """
    if not isinstance(window, str):
        return None
    try:
        return filing_biennium_on(date.fromisoformat(window.split(":", 1)[0]))
    except ValueError:
        return None


def _newest_ref(refs: list[dict[str, Any]]) -> dict[str, Any] | None:
    """The meeting ref that names a Joint/`Other` body: its newest window's, among refs that
    carry a name (#364's rule).

    Ranked here, not taken in row order (#797): staging yields windows oldest first, so
    archiving an older window would otherwise rename a body to what it used to be called. A
    window that does not parse ranks below every one that does. Windows are ISO dates, so
    they sort as text, by the day they open. The two that overlap (#597's 2024-12-02 filing
    window and the 2025 calendar one) are both frozen and name every body alike.
    """

    def rank(ref: dict[str, Any]) -> tuple[bool, str]:
        window = ref.get("meeting_window")
        dated = window if _window_biennium(window) else ""
        return _name(ref.get("committee_name")) is not None, dated

    return max(refs, key=rank, default=None)


def org_rows(
    crosswalk: list[dict[str, Any]],
    *,
    committees: list[dict[str, Any]],
    meetings: list[dict[str, Any]],
    current_biennium: str,
    retired: AbstractSet[str] = frozenset(),
) -> list[dict[str, Any]]:
    """One conformed organization per live registry entity.

    ``current_biennium`` is the assignments model's (``spans.current_biennium``):
    the same clock decides which spans stay open and which orgs are active, so a
    rollover flips both together and INV1 (#428) cannot fire on the calendar.

    ``retired`` — the entities a ``succeeded_by`` / ``merged_with`` link names as
    predecessor (``lineage.retired_entities``, #447) — read inactive whatever
    their wire attests: INV2, derived. A wire can say a body met this biennium;
    only the link says it has since been succeeded (Civic Health 35341, which
    expired in January 2026 and read active until the rollover).

    A declared provisional committee (#722) is a ``committee`` no WSL roster lists: named as
    proposed, never active, its bienniums null because they are the roster's.
    """
    by_committee: dict[str, list[dict[str, Any]]] = {}
    for row in committees:
        if row.get("committee_id"):
            by_committee.setdefault(row["committee_id"], []).append(row)
    meeting_refs: dict[str, list[dict[str, Any]]] = {}
    met_in: dict[str, set[str]] = {}
    for row in meetings:
        cid = row.get("committee_id")
        if cid:
            meeting_refs.setdefault(cid, []).append(row)
        if cid and (biennium := _window_biennium(row.get("meeting_window"))):
            met_in.setdefault(cid, set()).add(biennium)

    rows = []
    for entity_id, keys in sorted(_live_entities(crosswalk).items()):
        committee_ids = [k["key_value"] for k in keys if k["key_namespace"] == WSL_SOURCE_SLUG]
        structural = next(
            (STRUCTURAL_ORGS[cid] for cid in committee_ids if cid in STRUCTURAL_ORGS), None
        )
        if structural is not None:
            rows.append(
                {
                    "entity_id": entity_id,
                    "name": structural.name,
                    "long_name": None,
                    "acronym": None,
                    "agency": None,
                    "org_type": structural.org_type,
                    "first_biennium": None,
                    "last_biennium": None,
                    "active": structural.active and entity_id not in retired,
                }
            )
            continue
        attested = sorted(
            (r for cid in committee_ids for r in by_committee.get(cid, [])),
            key=lambda r: r["biennium"],
        )
        if attested:
            latest = attested[-1]
            rows.append(
                {
                    "entity_id": entity_id,
                    "name": _name(latest.get("name")),
                    "long_name": _name(latest.get("long_name")),
                    # NOT screened (CR 8): 35 committee acronyms are space-padded
                    # in the wire (`'AG  '`), so trimming here would change 35
                    # published values in a column this review never looked at.
                    # An acronym is not a name; that is its own decision.
                    "acronym": latest.get("acronym"),
                    "agency": latest.get("agency"),
                    "org_type": _COMMITTEE_TYPES.get(latest.get("agency"), "other"),
                    "first_biennium": attested[0]["biennium"],
                    "last_biennium": latest["biennium"],
                    "active": entity_id not in retired
                    and any(r["biennium"] == current_biennium for r in attested),
                }
            )
            continue
        provisional = next(
            (PROVISIONAL_COMMITTEES[cid] for cid in committee_ids if cid in PROVISIONAL_COMMITTEES),
            None,
        )
        if provisional is not None:
            rows.append(
                {
                    "entity_id": entity_id,
                    "name": provisional.name,
                    "long_name": None,
                    "acronym": None,
                    "agency": provisional.agency,
                    "org_type": _COMMITTEE_TYPES[provisional.agency],
                    "first_biennium": None,
                    "last_biennium": None,
                    "active": False,
                }
            )
            continue
        ref = _newest_ref([r for cid in committee_ids for r in meeting_refs.get(cid, [])])
        rows.append(
            {
                "entity_id": entity_id,
                "name": _name(ref.get("committee_name")) if ref else None,
                "long_name": None,
                "acronym": None,
                "agency": ref.get("committee_agency") if ref else None,
                "org_type": "other",
                "first_biennium": None,
                "last_biennium": None,
                "active": entity_id not in retired
                and any(current_biennium in met_in.get(cid, ()) for cid in committee_ids),
            }
        )
    return rows
