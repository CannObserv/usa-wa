"""Listed committee officers (#678): a directory edition's printed names → WSL ids.

``stg_directory_committee_officers`` holds what each telephone directory edition prints: a
committee's name, a member's surname with the initials that tell two members apart, a title,
the printed year and its biennium. This joins each row to the committee's WSL ``Id`` and the
member's WSL ``MemberId`` (``conformed.printed_names``, the joins #675's Journals use), so the
officer build (``conformed.officers``) can fold a listing with the CAS sightings and Journal
adoptions of the same role, holder and biennium into one tenure.

**Exact or refused, never fuzzy** (#650, #643). The edition names a committee as it was then,
and WSL's roster for that biennium by its own spelling (``Ag/Ecology``, ``Law & Justice
(H)``); where they differ, :data:`DIRECTORY_COMMITTEES` joins them, curated. A surname the
OCR misread, or a member renamed since, joins through :data:`DIRECTORY_NAME_ALIASES`,
curated. A surname two members share, printed with no initial, is refused: which one the
edition meant is never guessed.

Every row that joins nothing is refused and named (:class:`ListingReport`):

- a staging refusal, kept as staged (``size_mismatch``, ``entry_unreadable``, …);
- ``presiding_officer`` — the listed chair of Senate Rules, which the Lt. Governor chairs by
  rule (``printed_names.PRESIDING_OFFICER_CHAIRS``), checked first: the edition prints the
  Lt. Governor (``Pritchard``, ``Lt. Gov. Owen``), never a senator, however it reads;
- ``committee_not_listed`` / ``committee_ambiguous`` — no roster committee, or several,
  under the name;
- ``member_not_listed`` / ``name_ambiguous`` — no member, or several, under the name.

A title staged as deliberately no officer (``not_an_officer``) is counted apart, under
``excluded``. The officer build adds its own refusals to the same report, and counts what each
joined listing did: ``confirmed`` a tenure a sighting or an adoption builds, or built one
alone (``listed_only``).
"""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

from usa_wa_pipeline.conformed import printed_names
from usa_wa_pipeline.conformed.adopted import PRINTED_NAME_ALIASES
from usa_wa_pipeline.conformed.cells import text as _text

REFUSAL_COMMITTEE_NOT_LISTED = printed_names.REFUSAL_COMMITTEE_NOT_LISTED
REFUSAL_COMMITTEE_AMBIGUOUS = printed_names.REFUSAL_COMMITTEE_AMBIGUOUS
REFUSAL_PRESIDING_OFFICER = printed_names.REFUSAL_PRESIDING_OFFICER
REFUSAL_MEMBER_NOT_LISTED = printed_names.REFUSAL_MEMBER_NOT_LISTED
REFUSAL_NAME_AMBIGUOUS = printed_names.REFUSAL_NAME_AMBIGUOUS
#: Not a refusal: a title staged as deliberately no officer (a budget cabinet, #650).
EXCLUDED_NOT_AN_OFFICER = "not_an_officer"

#: Curated: ``(biennium, chamber, printed name, folded) → WSL committee Id``, for a committee
#: an edition names other than WSL's roster for that biennium does (#678, measured
#: 2026-12-04). From 1999-00, each is the committee whose WSL roster that biennium holds the
#: officers the edition prints beside it (``n/n``); before, WSL lists no membership, and the
#: name alone joins (an abbreviation or the chamber's tag).
DIRECTORY_COMMITTEES: dict[tuple[str, str, str], str] = {
    # WSL ``Agr/Rural De`` / ``Agr/Rural Dev``
    ("1991-92", "House", "agriculture-and-rural-development"): "874",
    ("1993-94", "House", "agriculture-and-rural-development"): "874",
    ("1995-96", "House", "agriculture-and-ecology"): "1626",  # WSL ``Ag/Ecology``
    ("1995-96", "House", "law-and-justice"): "1629",  # WSL ``Law & Justice (H)``
    ("1997-98", "House", "law-and-justice"): "1629",
    # WSL ``Agriculture & Agriculture Trade & Development``
    ("1995-96", "Senate", "agriculture-and-agricultural-trade-and-development"): "1",
    # WSL ``Agriculture & Rural Economic Development``; no 1999-00 roster lists its members,
    # nor ``Senate Energy, …`` and ``Senate Natural Resources, …`` (WSL prefixes the chamber)
    ("1999-00", "Senate", "agricultural-and-rural-economic-development"): "1",
    ("1999-00", "Senate", "energy-technology-and-telecommunications"): "125",
    ("1999-00", "Senate", "natural-resources-parks-and-recreation"): "126",
    # ``fl)``: the OCR's reading of a mark before the head; 1/4 on a roster of 6 (1999-00's
    # rosters are partial)
    ("1999-00", "House", "fl-financial-institutions-and-insurance"): "892",
    ("2001-02", "House", "children-and-fam-ly-services"): "1627",  # OCR; 3/3
    ("2001-02", "House", "community-security-select-committee"): "7505",  # 3/3
    # WSL ``Select Committee on Elections``, which lists no member in 2001-02
    ("2001-02", "House", "select-on-elections"): "6419",
    # WSL ``General Government Appropriations``; 4/4
    ("2009-10", "House", "general-governmentappropriations"): "12175",
    # WSL ``Community & Economic Development & Housing``; 8/8
    ("2011-12", "House", "community-development-and-housing"): "15965",
    # WSL ``… General Government & Information Technology``; 2/2
    ("2013-14", "House", "appropriations-subcommittee-on-general-government"): "12175",
    ("2015-16", "House", "labor"): "20902",  # WSL ``Labor & Workplace Standards``; 4/4
    # WSL ``Agriculture, Water, Natural Resources & Parks``; 3/3
    ("2017-18", "Senate", "agriculture-water-natural-resource-and-parks"): "28239",
    # the 2023 House, renamed in WSL since: ``Community Safety`` 4/4, ``Early Learning &
    # Human Services`` 5/5, ``Technology, Economic Development, & Veterans`` 5/5
    ("2023-24", "House", "community-safety-justice-and-reentry"): "31647",
    ("2023-24", "House", "human-services-youth-and-early-learning"): "31631",
    ("2023-24", "House", "innovation-community-and-economic-development-and-veterans"): "31632",
    # the Journal's own (``adopted.DAY_ONE_COMMITTEES``); 3/3
    ("2025-26", "Senate", "business-financial-services-and-trade"): "29195",
}

#: Curated: ``(biennium, chamber, printed surname, folded) → WSL MemberId``, for a surname an
#: edition prints other than the sponsors wire carries it (#678, measured 2026-12-04): the
#: OCR's reading (``Hom`` for Horn, ``rn`` read ``m``) or the edition's own spelling, each the
#: one sponsor of that biennium and chamber it reads as. Every rename the Journals carry
#: (``adopted.PRINTED_NAME_ALIASES``) is carried too: a member's name changes for every list.
DIRECTORY_NAME_ALIASES: dict[tuple[str, str, str], str] = {
    **PRINTED_NAME_ALIASES,
    **{(b, "House", "quail"): "649" for b in ("1993-94", "1995-96", "1997-98")},  # Quall
    **{(b, "House", "quail"): "649" for b in ("1999-00", "2001-02", "2003-04")},
    ("1995-96", "House", "hom"): "198",  # Horn
    **{(b, "Senate", "hom"): "198" for b in ("1997-98", "1999-00", "2001-02", "2003-04")},
    ("1991-92", "House", "raybum"): "349",  # Rayburn
    ("1993-94", "House", "ebenole"): "121",  # Ebersole
    ("1993-94", "House", "vaile"): "442",  # Valle
    ("1993-94", "House", "zellinski"): "484",  # Zellinsky, misspelled in print
    ("1993-94", "Senate", "jesemig"): "211",  # Jesernig
    ("1997-98", "House", "rcgala"): "1595",  # Regala
    ("1999-00", "House", "carines"): "1572",  # Cairnes
    ("2001-02", "House", "clement"): "1587",  # Clements
    ("2003-04", "House", "ahem"): "5159",  # Ahern
    ("2003-04", "House", "dameille"): "5156",  # Darneille
    # renamed since: WSL lists each under the later name
    ("1995-96", "Senate", "kohl"): "644",  # Kohl-Welles
    ("1997-98", "Senate", "kohl"): "644",
    ("2017-18", "House", "mccabe"): "20759",  # Gina McCabe, now Mosbrucker
}


@dataclass
class ListingReport:
    """What the build did with each staged listing, per edition: how many were staged,
    joined to ids, and refused (by reason, each by name); and what each joined one did to a
    tenure — ``confirmed`` one a sighting or an adoption builds, or built one alone
    (``listed_only``)."""

    staged: Counter = field(default_factory=Counter)
    joined: Counter = field(default_factory=Counter)
    confirmed: Counter = field(default_factory=Counter)
    listed_only: Counter = field(default_factory=Counter)
    excluded: Counter = field(default_factory=Counter)
    refused: dict[str, Counter] = field(default_factory=lambda: defaultdict(Counter))
    refusals: list[dict[str, Any]] = field(default_factory=list)

    def refuse(self, row: dict[str, Any], reason: str) -> None:
        """Count and name one listing that builds nothing. ``row`` is staged or joined."""
        edition = str(row["edition"])
        self.refused[edition][reason] += 1
        self.refusals.append(
            {
                "edition": edition,
                "biennium": _text(row.get("biennium")),
                "chamber": _text(row.get("chamber")) or _text(row.get("committee_agency")),
                "committee_name": _text(row.get("committee_name")),
                "printed_name": _text(row.get("printed_name")) or _text(row.get("name")),
                "position": _text(row.get("position")),
                "reason": reason,
            }
        )

    def counters(self, *, sample: int | None = None) -> dict[str, Any]:
        """The report as plain data: per-edition counts, and the refusals — the first
        ``sample`` of them when a nightly log line must stay bounded."""
        editions = sorted(
            set(self.staged)
            | set(self.excluded)
            | set(self.refused)
            | set(self.confirmed)
            | set(self.listed_only)
        )
        return {
            "staged": sum(self.staged.values()),
            "joined": sum(self.joined.values()),
            "confirmed": sum(self.confirmed.values()),
            "listed_only": sum(self.listed_only.values()),
            "refused": len(self.refusals),
            "editions": {
                e: {
                    "staged": self.staged[e],
                    "joined": self.joined[e],
                    "confirmed": self.confirmed[e],
                    "listed_only": self.listed_only[e],
                    "refused": dict(sorted(self.refused[e].items())),
                    "excluded": self.excluded[e],
                }
                for e in editions
            },
            "refusals": self.refusals if sample is None else self.refusals[:sample],
        }


def _joined(row: dict[str, Any], committee: str, member: str) -> dict[str, Any]:
    """A staged listing with its ids: the shape the officer build folds with a CAS row."""
    return {
        "biennium": str(row["biennium"]),
        "committee_id": committee,
        "committee_agency": str(row["chamber"]),
        "committee_name": _text(row.get("committee_name")),
        "member_id": member,
        "name": _text(row.get("printed_name")),
        "position": _text(row.get("position")),
        "officer_kind": _text(row.get("officer_kind")),
        "qualifier": _text(row.get("qualifier")),
        "qualifier_slug": _text(row.get("qualifier_slug")),
        "membership_type": _text(row.get("membership_type")),
        "edition": str(row["edition"]),
        "source": _text(row.get("source")),
        "resource_id": _text(row.get("resource_id")),
    }


def list_officers(
    rows: Iterable[dict[str, Any]],
    *,
    sponsors: Iterable[dict[str, Any]],
    committees: Iterable[dict[str, Any]],
    report: ListingReport | None = None,
) -> list[dict[str, Any]]:
    """Staged listings → the ones that name a WSL committee and member, in staged order.

    ``report`` (a caller that reports passes one) receives the per-edition counts and every
    refusal. A caller that only needs the joined rows (the roles and citations models) passes
    none."""
    report = report if report is not None else ListingReport()
    committees_by_name = printed_names.committee_index(committees)
    members_by_name = printed_names.member_index(sponsors)
    joined: list[dict[str, Any]] = []
    for row in rows:
        edition = str(row["edition"])
        staged_refusal = _text(row.get("refusal"))
        if staged_refusal == EXCLUDED_NOT_AN_OFFICER:
            report.excluded[edition] += 1
            continue
        report.staged[edition] += 1
        if printed_names.presiding_chair(row):
            report.refuse(row, REFUSAL_PRESIDING_OFFICER)
            continue
        if staged_refusal:
            report.refuse(row, staged_refusal)
            continue
        committee, refusal = printed_names.committee_for(
            row, committees_by_name, curated=DIRECTORY_COMMITTEES
        )
        if committee is None:
            report.refuse(row, refusal or REFUSAL_COMMITTEE_NOT_LISTED)
            continue
        member, refusal = printed_names.member_for(
            row, members_by_name, aliases=DIRECTORY_NAME_ALIASES
        )
        if member is None:
            report.refuse(row, refusal or REFUSAL_MEMBER_NOT_LISTED)
            continue
        report.joined[edition] += 1
        joined.append(_joined(row, committee, member))
    return joined
