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

from usa_wa_adapter_legislature.transport import WSLClient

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
