"""Offline archived-wire parsers, as module-level sync functions (#306).

The #302 pipeline's parse seam: staging models re-deserialize archived SOAP
wires through the same operation bindings the live pulls use — never a
re-implementation keyed on upstream strings, and no network call: each
module-singleton client binds to its service's **vendored** WSDL (#563), so a
WSL outage during the nightly cannot fail ``dbt build`` over wires already in
the raw store. Only a wire the vendored binding rejects is re-parsed through the
live WSDL (``WSLClient.offline``); the harvest's binding-drift check
(``transport.binding_drift``) mails when the copy needs replacing. This module exists
so `usa_wa_pipeline` depends on *parsing* without importing `transport`
directly — the layer contract forbids a pipeline module naming the transport
and driving the wire; a parse-only facade that owns its client internally is
the same "provider owns its transport" seam the cohort providers used.

An empty wire is the archived form of a benign fault (an absent committee
roster, #82) — parsed as an empty list, not an error.
"""

from __future__ import annotations

import threading
from typing import Any
from xml.etree import ElementTree

from zeep.exceptions import Error as ZeepError

from usa_wa_adapter_legislature.transport import WSLClient


class UnreadableWireError(ValueError):
    """An archived wire neither binding reads: cut short, or of a shape the vendored WSDL
    rejects and the live one rejects too, or can't be asked about."""


# One lock over every parse call: the shared WSLClient singletons are
# single-threaded by contract (transport.py), and zeep binding internals are
# not vetted for concurrency — dbt's threads:1 relies on this seam staying
# serialized even if a future consumer parallelizes (#302 CR).
_parse_lock = threading.Lock()

_committee_client = WSLClient.offline("CommitteeService")
_meeting_client = WSLClient.offline("CommitteeMeetingService")
_sponsor_client = WSLClient.offline("SponsorService")
_action_client = WSLClient.offline("CommitteeActionService")


def parse_committees(wire: bytes) -> list[dict[str, Any]]:
    """Archived ``GetCommittees`` envelope → committee dicts."""
    if not wire:
        return []
    with _parse_lock:
        return _committee_client._parse_committees_sync(wire)


def parse_committee_members(wire: bytes) -> list[dict[str, Any]]:
    """Archived ``GetCommitteeMembers`` envelope → member dicts."""
    if not wire:
        return []
    with _parse_lock:
        return _committee_client._parse_historical_committee_members_sync(wire)


def parse_sponsors(wire: bytes) -> list[dict[str, Any]]:
    """Archived ``GetSponsors`` envelope → sponsor dicts."""
    if not wire:
        return []
    with _parse_lock:
        return _sponsor_client._parse_sponsors_sync(wire)


def parse_committee_meetings(wire: bytes) -> list[dict[str, Any]]:
    """Archived ``GetCommitteeMeetings`` envelope → meeting dicts."""
    if not wire:
        return []
    with _parse_lock:
        return _meeting_client._parse_committee_meetings_sync(wire)


def parse_committee_meeting_items(wire: bytes) -> list[dict[str, Any]]:
    """Archived ``GetCommitteeMeetingItems`` envelope → its items (#67), in the answer's order,
    which is the only place that holds the agenda's outline.

    Raises :class:`UnreadableWireError`: the capture keeps answers it can't read, so a reader of
    every one of them has to be able to go on past one."""
    if not wire:
        return []
    with _parse_lock:
        try:
            return _meeting_client._parse_committee_meeting_items_sync(wire)
        # OSError: the live WSDL a rejected wire falls back to may not answer either.
        # TypeError, IndexError: zeep's own on an envelope whose Body is missing or empty.
        except (ZeepError, OSError, TypeError, IndexError) as exc:
            raise UnreadableWireError(str(exc)) from exc


def parse_meeting_agenda_ids(wire: bytes) -> frozenset[int]:
    """The ``AgendaId`` of every meeting an archived ``GetCommitteeMeetings`` envelope lists
    (#67): what a reader needs to replay every archived wire, at a fraction of a parse."""
    if not wire:
        return frozenset()
    # expat (2.4+) caps entity expansion and ElementTree resolves no external entities.
    root = ElementTree.fromstring(wire)  # noqa: S314
    return frozenset(int(node.text) for node in root.findall(".//{*}AgendaId"))


def parse_committee_executive_actions(wire: bytes) -> list[dict[str, Any]]:
    """Archived ``GetCommitteeExecutiveActionsByBill`` envelope → ``CommitteeAction`` dicts
    (#649). A bill with no action is an empty *result*, not an empty wire: both parse to
    ``[]``."""
    if not wire:
        return []
    with _parse_lock:
        return _action_client._parse_committee_executive_actions_sync(wire)


def parse_legislation_reported_out_of_committee(wire: bytes) -> list[dict[str, Any]]:
    """Archived ``GetLegislationReportedOutOfCommittee`` envelope → ``LegislationInfo`` dicts,
    one per report (#649)."""
    if not wire:
        return []
    with _parse_lock:
        return _action_client._parse_legislation_reported_out_of_committee_sync(wire)


# --- LegislationService (#28) ---------------------------------------------------------------

_legislation_client = WSLClient.offline("LegislationService")


def _legislation(operation: str, wire: bytes) -> list[dict[str, Any]]:
    if not wire:
        return []
    with _parse_lock:
        return _legislation_client._replay(operation, wire)


def parse_legislation_types(wire: bytes) -> list[dict[str, Any]]:
    """Archived ``GetLegislationTypes`` envelope → ``LegislationType`` dicts."""
    return _legislation("GetLegislationTypes", wire)


def parse_legislation_by_year(wire: bytes) -> list[dict[str, Any]]:
    """Archived ``GetLegislationByYear`` envelope → ``LegislationInfo`` dicts."""
    return _legislation("GetLegislationByYear", wire)


def parse_legislation(wire: bytes) -> list[dict[str, Any]]:
    """Archived ``GetLegislation`` envelope → ``Legislation`` dicts, repeats included."""
    return _legislation("GetLegislation", wire)


def parse_legislation_introduced_since(wire: bytes) -> list[dict[str, Any]]:
    """Archived ``GetLegislationIntroducedSince`` envelope → ``Legislation`` dicts, possibly of
    several bienniums: each row names its own."""
    return _legislation("GetLegislationIntroducedSince", wire)


def parse_prefiled_legislation(wire: bytes) -> list[dict[str, Any]]:
    """Archived ``GetPrefiledLegislation`` envelope → ``Legislation`` dicts."""
    return _legislation("GetPrefiledLegislation", wire)


def parse_legislative_status_changes(wire: bytes) -> list[dict[str, Any]]:
    """Archived ``GetLegislativeStatusChangesByDateRange`` envelope → ``LegislativeStatus``
    dicts, in wire order (the order is the only sequence a day's actions have, #641 Q5)."""
    return _legislation("GetLegislativeStatusChanges", wire)


def parse_bill_sponsors(wire: bytes) -> list[dict[str, Any]]:
    """Archived ``LegislationService.GetSponsors`` envelope → one version's ``Sponsor`` dicts."""
    return _legislation("GetSponsors", wire)


# --- AmendmentService and LegislativeDocumentService (#719) --------------------------------

_amendment_client = WSLClient.offline("AmendmentService")
_document_client = WSLClient.offline("LegislativeDocumentService")


def parse_amendments(wire: bytes) -> list[dict[str, Any]]:
    """Archived ``GetAmendments`` envelope → ``Amendment`` dicts, in wire order, repeats
    included (#719 Q2: 13 exact repeats in 2003–2026; staging collapses them)."""
    if not wire:
        return []
    with _parse_lock:
        return _amendment_client._replay("GetAmendments", wire)


def _documents(wire: bytes) -> list[dict[str, Any]]:
    if not wire:
        return []
    with _parse_lock:
        return _document_client._replay("GetAllDocumentsByClass", wire)


def parse_amendment_documents(wire: bytes) -> list[dict[str, Any]]:
    """Archived ``GetAllDocumentsByClass(…, "Amendments")`` envelope → ``LegislativeDocument``
    dicts."""
    return _documents(wire)


def parse_bill_documents(wire: bytes) -> list[dict[str, Any]]:
    """Archived ``GetAllDocumentsByClass(…, "Bills")`` envelope → ``LegislativeDocument``
    dicts (#748)."""
    return _documents(wire)
