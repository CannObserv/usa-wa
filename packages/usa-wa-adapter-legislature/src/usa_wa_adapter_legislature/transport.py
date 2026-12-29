"""Transport — thin ``zeep`` wrapper for the WSL SOAP services.

A :class:`WSLClient` instance caches one ``zeep.Client`` per ``service`` name
(e.g. ``CommitteeService``, ``LegislationService``) lazily on first call and
serializes responses to plain Python dicts so downstream normalizers don't
depend on zeep's typed-object model.

zeep itself is synchronous (uses ``requests`` under the hood), so the public
methods here are ``async`` and dispatch the blocking work via
``asyncio.to_thread``. Callers in async contexts (the raw harvest, the
write-free probes) never block the event loop. Tests stub out the
network via vcrpy cassettes.
"""

from __future__ import annotations

import asyncio
import functools
import hashlib
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Any, Literal

from zeep import Client
from zeep.exceptions import Fault, XMLParseError
from zeep.helpers import serialize_object
from zeep.transports import Transport
from zeep.wsdl import Document

from clearinghouse_core.logging import get_logger
from usa_wa_adapter_legislature.ratelimit import RateLimiter, env_float

logger = get_logger(__name__)

WSL_BASE_URL = "https://wslwebservices.leg.wa.gov"

#: The services' WSDLs, vendored verbatim as package data (#563; ``CommitteeActionService``
#: since #649): what the offline
#: parse binds to, so a Phase-B parse never GETs ``?wsdl``. Each is self-contained — inline
#: schema, no ``import``/``schemaLocation`` — so the file is the whole binding.
WSDL_DIR = Path(__file__).parent / "wsdl"


def vendored_wsdl(service: str) -> Path:
    """The vendored WSDL for ``service`` — raises if none is vendored, never falls back live."""
    path = WSDL_DIR / f"{service}.wsdl"
    if not path.is_file():
        raise FileNotFoundError(f"no vendored WSDL for {service!r} under {WSDL_DIR}")
    return path


def _binding_fingerprint(document: Document) -> str:
    """sha256 over the **parsed** binding: the namespace prefixes, every global element and
    type signature, and every service/port operation signature, each line sorted.

    Keyed on what zeep built, never on the document's text (ARCHITECTURE rule 2): whitespace,
    line endings, attribute order and documentation cannot move it; a field added, dropped,
    renamed or retyped, or an operation's shape changing, does. Signatures carry names, types
    and list-ness — not facets such as ``minOccurs`` or the SOAPAction, which the reply parse
    does not read."""
    types = document.types
    lines = [f"prefix {prefix} {ns}" for prefix, ns in types.prefix_map.items()]
    lines += [f"element {element.signature(schema=types)}" for element in types.elements]
    lines += [f"type {type_.signature(schema=types)}" for type_ in types.types]
    for service in document.services.values():
        for port in service.ports.values():
            lines += [
                f"operation {service.name}/{port.name} {operation}"
                for operation in port.binding.all().values()
            ]
    return hashlib.sha256("\n".join(sorted(lines)).encode()).hexdigest()


def binding_drift(clients: Iterable[WSLClient]) -> dict[str, list[str]]:
    """Compare each client's **already-loaded** binding with its vendored WSDL's (#563).

    The harvest's live clients loaded their WSDL from WSL for the night's pulls; this reuses
    those bindings, so the check costs no request. ``wsdl_drift`` names the services whose
    live binding differs from the vendored one the offline parse uses — the vendored copy is
    stale and the parse may be dropping or mistyping fields. ``wsdl_unchecked`` names those
    that never loaded (an outage before the first call): nothing to compare, not drift."""
    drifted: list[str] = []
    unchecked: list[str] = []
    for client in clients:
        live = client.binding_fingerprint()
        if live is None:
            unchecked.append(client.service)
            continue
        if live != _vendored_fingerprint(client.service):
            drifted.append(client.service)
    return {"wsdl_drift": drifted, "wsdl_unchecked": unchecked}


@functools.cache
def _vendored_fingerprint(service: str) -> str:
    """The vendored binding's fingerprint — a package file, so computed once per process."""
    return _binding_fingerprint(
        WSLClient(service, wsdl=vendored_wsdl(service))._ensure_client().wsdl
    )


#: The ``LegislativeDocumentService`` class that lists amendment documents (#719 Q7), as
#: ``GetDocumentClasses`` names it from 1991-92 on.
AMENDMENT_DOCUMENT_CLASS = "Amendments"
#: The class of every bill text: each version, session laws and resolutions included (#748).
BILL_DOCUMENT_CLASS = "Bills"


#: Courtesy floor between **any two** WSL SOAP operation calls, across all `WSLClient`
#: instances/services (WSL is a single upstream host). A global min-interval gate so no
#: caller — the nightly raw harvest's fan-out, the write-free probes — can burst
#: against a vital upstream. Env-tunable; :func:`configure_wsl_rate_limit` overrides it
#: in-process. Default 0.5s (≤2 req/s); set 0 to disable.
DEFAULT_WSL_MIN_REQUEST_INTERVAL = 0.5


def _env_min_interval() -> float:
    """Read `USA_WA_WSL_MIN_REQUEST_INTERVAL` (default on unset/malformed)."""
    return env_float("USA_WA_WSL_MIN_REQUEST_INTERVAL", DEFAULT_WSL_MIN_REQUEST_INTERVAL)


#: The one shared limiter every WSL SOAP POST passes through (see `_CapturingTransport`).
_WSL_LIMITER = RateLimiter(_env_min_interval())


def configure_wsl_rate_limit(min_interval: float) -> None:
    """Override the global WSL request min-interval (seconds).

    No production caller since #412 PR F deleted the harvests whose `--pause-seconds` it
    mapped; kept (#471) as the seam the test suite's autouse fixture zeroes the limiter
    through, and as the in-process twin of `USA_WA_WSL_MIN_REQUEST_INTERVAL` that the live
    `roster_pdf.transport.configure_leg_rate_limit` still is for its host."""
    _WSL_LIMITER.set_interval(min_interval)


#: Seconds any one WSL request may wait, per read (#669): the connect, then each socket read,
#: of the ``?wsdl`` load and of every SOAP operation. zeep's defaults bound only the load, at
#: 300 s, and leave operations unbounded, so a WSL that accepts and never answers hung the
#: caller. Measured from the raw manifests: the slowest of 28,725 replies took at most 6.1 s.
#: 30 s, not more, because a fully hung nightly pays it once per call (up to 39 calls) inside
#: the pipeline unit's ``TimeoutStartSec=1800`` — docs/MODULES-LEGISLATURE.md § WSL timeout.
DEFAULT_WSL_OPERATION_TIMEOUT = 30.0


def _env_operation_timeout() -> float:
    """Read `USA_WA_WSL_OPERATION_TIMEOUT` (default on unset/malformed, and on a value ≤ 0:
    ``requests`` refuses 0, and "0 disables" would bring the hang back)."""
    value = env_float("USA_WA_WSL_OPERATION_TIMEOUT", DEFAULT_WSL_OPERATION_TIMEOUT)
    return value if value > 0 else DEFAULT_WSL_OPERATION_TIMEOUT


#: WSL committee data floors at 1991; ``GetCommittees`` for an earlier (or malformed)
#: biennium raises a SOAP Fault rather than returning empty. Treating that as "no
#: committees" lets the floor probe / harvest stop cleanly at the boundary instead of
#: crashing. Matched narrowly on the message so an unrelated Fault still propagates.
_BIENNIUM_OUT_OF_RANGE_MARKER = "valid biennium"


def _is_biennium_out_of_range(exc: Fault) -> bool:
    return _BIENNIUM_OUT_OF_RANGE_MARKER in str(exc).lower()


#: ``GetCommitteeMembers`` (the historical roster op, #82) raises a Fault rather than
#: returning empty for the two benign "nothing here" cases the harvest sweep provokes:
#: a committee that didn't exist that biennium, and a biennium below the ~1999-00 floor
#: (whose truncated old committee names don't resolve). Both mean "no roster" — the
#: fan-out skips and continues. Matched on the **specific** messages, not their shared
#: "valid biennium" advice tail, so an unrelated Fault still propagates.
_EMPTY_ROSTER_MARKERS = (
    "no committee members have been found",
    "no committee was found",
)


def _is_empty_committee_roster(exc: Fault) -> bool:
    message = str(exc).lower()
    return any(marker in message for marker in _EMPTY_ROSTER_MARKERS)


@dataclass(frozen=True)
class WireFetch:
    """An archival fetch result: the pristine wire bytes plus the derived parse.

    ``wire`` is the raw SOAP-XML response body WSL actually sent — the provenance
    source of truth that gets archived and hashed (#54). ``records`` is the derived
    dict parse (zeep → ``serialize_object``) of whatever the operation returned —
    committee rows for ``GetActiveCommittees``, committee-bearing meetings for
    ``GetCommitteeMeetings`` — saved so a caller doesn't re-parse the
    envelope. Treat ``records`` as derivative: if the two ever disagree, ``wire``
    is authoritative.
    """

    records: list[dict[str, Any]]
    wire: bytes
    content_type: str


class _StoredResponse:
    """Minimal response shim for re-deserializing an **archived** SOAP envelope offline.

    ``zeep``'s ``Binding.process_reply`` reads only ``content`` / ``status_code`` / ``headers``
    off the response object — so an archived wire body can be replayed through the live
    operation binding without a network round-trip (#56's cache path). Using the *same* binding
    means the re-parse can't diverge from the live parse (a #54 provenance-fidelity concern),
    and avoids depending on ``requests``-internal mutation.

    This (and :meth:`WSLClient._parse_committee_meetings_sync`) leans on zeep internals
    (``service._binding``, ``binding.get(...)``, ``process_reply``). The regression guard is
    ``test_parse_committee_meetings_round_trips_archived_wire`` — **re-run the transport cassette
    suite after any zeep bump**; a private-API change surfaces there, not in a typecheck."""

    def __init__(self, content: bytes, *, content_type: str = "text/xml; charset=utf-8") -> None:
        self.content = content
        self.status_code = 200
        self.headers = {"Content-Type": content_type}
        self.encoding: str | None = None


class _CapturingTransport(Transport):
    """zeep transport that stashes the last operation response's raw bytes.

    SOAP operation calls route through :meth:`Transport.post`; the WSDL load uses
    ``get``/``load``. Overriding ``post`` therefore captures exactly the
    operation response envelope — the wire form we archive — without the WSDL GET
    bleeding in. Single-threaded by contract: one logical fetch at a time per
    client (the async wrappers serialize via ``asyncio.to_thread``), so the
    last-write attributes are safe to read immediately after the call returns.
    """

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.last_wire: bytes | None = None
        self.last_content_type: str | None = None

    def post(self, address: str, message: Any, headers: dict[str, str]) -> Any:
        self.last_wire = self.last_content_type = None  # a request nobody answers leaves none
        _WSL_LIMITER.acquire()  # central courtesy gate — every SOAP operation POST passes here
        response = super().post(address, message, headers)
        self.last_wire = response.content
        self.last_content_type = response.headers.get("Content-Type")
        return response


class WSLClient:
    """Per-service zeep client with lazy WSDL load.

    Construct with a service name; the underlying ``zeep.Client`` is built
    on first call. Re-using a single instance amortises the WSDL fetch.

    ``timeout`` bounds each read of the WSDL load and of every operation (#669); ``None``
    reads `USA_WA_WSL_OPERATION_TIMEOUT` (:data:`DEFAULT_WSL_OPERATION_TIMEOUT`). A call
    that exceeds it raises ``requests.exceptions.Timeout``.
    """

    def __init__(
        self,
        service: str,
        *,
        base_url: str = WSL_BASE_URL,
        wsdl: Path | None = None,
        timeout: float | None = None,
    ) -> None:
        self.service = service
        self._wsdl_url = str(wsdl) if wsdl is not None else f"{base_url}/{service}.asmx?wsdl"
        if timeout is not None and not timeout > 0:
            raise ValueError(f"WSLClient timeout must be > 0 seconds, got {timeout!r}")
        bound = _env_operation_timeout() if timeout is None else timeout
        self._transport = _CapturingTransport(timeout=bound, operation_timeout=bound)
        self._client: Client | None = None
        #: Re-parses a wire this client's binding rejects (``offline`` clients only).
        self._fallback: WSLClient | None = None
        #: Operations whose fallback has already been logged — one warning each per client.
        self._fell_back: set[str] = set()

    @classmethod
    def offline(
        cls, service: str, *, fallback: WSLClient | None | Literal["live"] = "live"
    ) -> WSLClient:
        """A parse-only client bound to the **vendored** WSDL (#563): building its binding
        reads a package file, so re-parsing an archived wire needs no network. The same
        ``zeep`` binding the live client builds from the same document, so the parse is
        identical; a drifted live WSDL is :func:`binding_drift`'s to catch.

        A wire the vendored binding **rejects** (``XMLParseError``: an element WSL added since
        the copy was vendored) is re-parsed through ``fallback`` — by default a lazily built
        live-URL client, which is the pre-#563 behaviour for exactly that wire. Never a
        lenient parse: zeep's non-strict mode nulls every field after an unknown mid-sequence
        element. ``None`` makes the rejection raise."""
        client = cls(service, wsdl=vendored_wsdl(service))
        client._fallback = cls(service) if fallback == "live" else fallback
        return client

    def binding_fingerprint(self) -> str | None:
        """The loaded binding's structural hash (:func:`_binding_fingerprint`); ``None`` until
        a call has loaded the WSDL — reading it never triggers the load, so never a fetch."""
        if self._client is None:
            return None
        return _binding_fingerprint(self._client.wsdl)

    @property
    def last_wire(self) -> bytes | None:
        """What WSL answered the newest operation with, whether or not it parsed (#797);
        ``None`` when that request got no answer, or before the first."""
        return self._transport.last_wire

    def _ensure_client(self) -> Client:
        """Build the zeep client on first call; cache it for the lifetime.

        Built on a :class:`_CapturingTransport` so the archival fetch path can
        recover the pristine response wire (#54) — a no-op cost for the
        non-archival reads that ignore it.
        """
        if self._client is None:
            self._client = Client(self._wsdl_url, transport=self._transport)
        return self._client

    def _replay(self, operation_name: str, wire: bytes) -> list[dict[str, Any]]:
        """Re-deserialize an archived ``operation_name`` reply through this client's binding;
        on a schema-level rejection, through ``_fallback``'s (see :meth:`offline`). A
        malformed wire is a ``TransportError``, not a rejection: it raises either way. So
        does a binding that fails to *load*: only the wire is a reason to reach WSL."""
        self._ensure_client()  # outside the try: an unloadable vendored copy never falls back
        try:
            return self._replay_through_own_binding(operation_name, wire)
        except XMLParseError:
            if self._fallback is None:
                raise
            if operation_name not in self._fell_back:
                self._fell_back.add(operation_name)
                logger.warning(
                    "wsl_parse_live_wsdl_fallback",
                    extra={
                        "service": self.service,
                        "operation": operation_name,
                        "issue": "#563",
                        "detail": "the vendored WSDL rejected an archived wire; replace it",
                    },
                )
            return self._fallback._replay(operation_name, wire)

    def _replay_through_own_binding(self, operation_name: str, wire: bytes) -> list[dict[str, Any]]:
        client = self._ensure_client()
        binding = client.service._binding
        operation = binding.get(operation_name)
        result = binding.process_reply(client, operation, _StoredResponse(wire))
        serialized = serialize_object(result, dict)
        return list(serialized) if serialized is not None else []

    def _fetch_active_committees_sync(self) -> WireFetch:
        result = self._ensure_client().service.GetActiveCommittees()
        serialized = serialize_object(result, dict)
        committees = list(serialized) if serialized is not None else []
        return WireFetch(
            records=committees,
            wire=self._transport.last_wire or b"",
            content_type=self._transport.last_content_type or "text/xml",
        )

    def _fetch_committee_meetings_sync(self, begin: datetime, end: datetime) -> WireFetch:
        result = self._ensure_client().service.GetCommitteeMeetings(beginDate=begin, endDate=end)
        serialized = serialize_object(result, dict)
        records = list(serialized) if serialized is not None else []
        return WireFetch(
            records=records,
            wire=self._transport.last_wire or b"",
            content_type=self._transport.last_content_type or "text/xml",
        )

    def _fetch_committee_meeting_items_sync(self, agenda_id: int) -> WireFetch:
        result = self._ensure_client().service.GetCommitteeMeetingItems(agendaId=agenda_id)
        serialized = serialize_object(result, dict)
        return WireFetch(
            records=list(serialized) if serialized is not None else [],
            wire=self._transport.last_wire or b"",
            content_type=self._transport.last_content_type or "text/xml",
        )

    def _parse_committee_meetings_sync(self, wire: bytes) -> list[dict[str, Any]]:
        return self._replay("GetCommitteeMeetings", wire)

    def _parse_committee_meeting_items_sync(self, wire: bytes) -> list[dict[str, Any]]:
        return self._replay("GetCommitteeMeetingItems", wire)

    def _parse_committees_sync(self, wire: bytes) -> list[dict[str, Any]]:
        return self._replay("GetCommittees", wire)

    def _get_committees_sync(self, biennium: str) -> list[dict[str, Any]]:
        try:
            result = self._ensure_client().service.GetCommittees(biennium)
        except Fault as exc:
            if _is_biennium_out_of_range(exc):
                return []  # below WSL's 1991 floor — the walk's stop signal
            raise
        serialized = serialize_object(result, dict)
        if serialized is None:
            return []
        return list(serialized)

    def _get_sponsors_sync(self, biennium: str) -> list[dict[str, Any]]:
        result = self._ensure_client().service.GetSponsors(biennium)
        serialized = serialize_object(result, dict)
        return list(serialized) if serialized is not None else []

    def _get_active_committee_members_sync(
        self, agency: str, committee_name: str
    ) -> list[dict[str, Any]]:
        result = self._ensure_client().service.GetActiveCommitteeMembers(
            agency=agency, committeeName=committee_name
        )
        serialized = serialize_object(result, dict)
        return list(serialized) if serialized is not None else []

    def _fetch_sponsors_sync(self, biennium: str) -> WireFetch:
        result = self._ensure_client().service.GetSponsors(biennium)
        serialized = serialize_object(result, dict)
        records = list(serialized) if serialized is not None else []
        return WireFetch(
            records=records,
            wire=self._transport.last_wire or b"",
            content_type=self._transport.last_content_type or "text/xml",
        )

    def _parse_sponsors_sync(self, wire: bytes) -> list[dict[str, Any]]:
        return self._replay("GetSponsors", wire)

    def _fetch_historical_committee_members_sync(
        self, biennium: str, agency: str, committee_name: str
    ) -> WireFetch:
        try:
            result = self._ensure_client().service.GetCommitteeMembers(
                biennium=biennium, agency=agency, committeeName=committee_name
            )
        except Fault as exc:
            if _is_empty_committee_roster(exc):
                return WireFetch(records=[], wire=b"", content_type="text/xml")
            raise
        serialized = serialize_object(result, dict)
        records = list(serialized) if serialized is not None else []
        return WireFetch(
            records=records,
            wire=self._transport.last_wire or b"",
            content_type=self._transport.last_content_type or "text/xml",
        )

    def _parse_historical_committee_members_sync(self, wire: bytes) -> list[dict[str, Any]]:
        return self._replay("GetCommitteeMembers", wire)

    def _fetch_committees_sync(self, biennium: str) -> WireFetch:
        try:
            result = self._ensure_client().service.GetCommittees(biennium)
        except Fault as exc:
            if _is_biennium_out_of_range(exc):
                return WireFetch(records=[], wire=b"", content_type="text/xml")
            raise
        serialized = serialize_object(result, dict)
        committees = list(serialized) if serialized is not None else []
        return WireFetch(
            records=committees,
            wire=self._transport.last_wire or b"",
            content_type=self._transport.last_content_type or "text/xml",
        )

    async def get_committees(self, biennium: str) -> list[dict[str, Any]]:
        """Call ``CommitteeService.GetCommittees(biennium)`` off the event loop.

        The **parameterized historical** form of the committee pull: returns the
        flat ``Committee`` list for an explicit biennium (``"2023-24"`` style),
        as opposed to :meth:`fetch_active_committees`' implicit-current pull. This
        is the explicit-membership source for biennium-absence retirement (#44) —
        diffing the produced cohort against a *named* biennium's roster makes
        "absent from biennium N" a deliberate diff, not a function of run timing.

        Same dict shape (``Id, Name, LongName, Agency, Acronym, Phone``) and same
        ``asyncio.to_thread`` dispatch as :meth:`fetch_active_committees`.
        """
        if self.service != "CommitteeService":
            raise ValueError(
                f"get_committees requires service='CommitteeService', got {self.service!r}"
            )
        return await asyncio.to_thread(self._get_committees_sync, biennium)

    async def fetch_committees(self, biennium: str) -> WireFetch:
        """Archival pull of an explicit biennium's **full** committee roster.

        The archival sibling of :meth:`get_committees` and the historical counterpart
        of :meth:`fetch_active_committees`: calls ``GetCommittees(biennium)`` (the full
        roster for a named biennium, not the implicit-current *active* set) and returns
        a :class:`WireFetch` — the derived ``Committee`` dicts plus the pristine
        response envelope bytes for archival + hashing (#54). This is the source the
        sub-project-3 harvest archives under ``committees-roster:<biennium>`` (a
        distinct resource id from the daily ``committees:<biennium>`` GetActiveCommittees
        archive — a different operation, so the wire genuinely differs). Same
        ``asyncio.to_thread`` dispatch as the sibling pulls.
        """
        if self.service != "CommitteeService":
            raise ValueError(
                f"fetch_committees requires service='CommitteeService', got {self.service!r}"
            )
        return await asyncio.to_thread(self._fetch_committees_sync, biennium)

    async def get_sponsors(self, biennium: str) -> list[dict[str, Any]]:
        """Call ``SponsorService.GetSponsors(biennium)`` off the event loop.

        The non-archival parsed-dict pull of a biennium's **sponsors** — every entity WSL lets
        sponsor legislation, which is a superset of legislators: it also includes
        institutional/committee sponsors that carry a blank ``Name``, no ``District`` and no
        ``Party`` (:func:`~usa_wa_adapter_legislature.member_rows.is_person` filters those out).
        Each row is a serialized ``Member`` (``Id, Name, LongName, Agency, Acronym, Party,
        District, Phone, Email, FirstName, LastName``). This is the write-free sibling the
        member-identity probe (P1b step 0) uses; the archival ``fetch_sponsors`` (step 1) keeps
        the wire. Same ``asyncio.to_thread`` dispatch as :meth:`get_committees`.
        """
        if self.service != "SponsorService":
            raise ValueError(
                f"get_sponsors requires service='SponsorService', got {self.service!r}"
            )
        return await asyncio.to_thread(self._get_sponsors_sync, biennium)

    async def fetch_sponsors(self, biennium: str) -> WireFetch:
        """Archival pull of a biennium's sponsors, keeping the pristine wire (#54).

        The archival sibling of :meth:`get_sponsors`: calls ``SponsorService.GetSponsors``
        and returns a :class:`WireFetch` — the derived ``Member`` dicts on ``records``
        plus the raw SOAP response envelope bytes for archival + hashing, so the
        archived object holds what WSL sent rather than our re-serialization. The
        archive the pipeline's sponsor staging reads. Same ``asyncio.to_thread``
        dispatch as the sibling pulls.
        """
        if self.service != "SponsorService":
            raise ValueError(
                f"fetch_sponsors requires service='SponsorService', got {self.service!r}"
            )
        return await asyncio.to_thread(self._fetch_sponsors_sync, biennium)

    async def parse_sponsors(self, wire: bytes) -> list[dict[str, Any]]:
        """Re-deserialize an **archived** ``GetSponsors`` envelope offline (#56 cache path).

        The sponsor analog of :meth:`parse_committees`: replays an archived
        wire body through the **same** ``GetSponsors`` binding
        :meth:`fetch_sponsors` uses, yielding the identical derived ``Member`` dicts — so
        a re-parse can't drift from the live parse (#54 fidelity). Only network cost is
        the one-time WSDL load (binding type info), not the data pull. Guarded by the
        cassette round-trip test.
        """
        if self.service != "SponsorService":
            raise ValueError(
                f"parse_sponsors requires service='SponsorService', got {self.service!r}"
            )
        return await asyncio.to_thread(self._parse_sponsors_sync, wire)

    async def get_active_committee_members(
        self, agency: str, committee_name: str
    ) -> list[dict[str, Any]]:
        """Call ``CommitteeService.GetActiveCommitteeMembers(agency, committeeName)``.

        The non-archival parsed-dict roster of one active committee's members;
        ``committee_name`` is the committee's short ``Name`` (e.g. ``"Rules"``), not
        the ``LongName``. Each row is a serialized ``Member`` — same shape as
        :meth:`get_sponsors`, but the committee endpoint spells party in full
        (``"Democrat"``/``"Republican"``) where the sponsor endpoint uses ``"D"``/``"R"``.

        **The probe's op, and only the probe's.** Nothing archives this operation: #82
        retired the ``committee-members:`` resource once ``GetCommitteeMembers(current, …)``
        was shown to return the identical set, so the archival roster pull is
        :meth:`fetch_historical_committee_members` (one uniform archive, current + history).
        This write-free sibling survives for the member-identity probe (P1b step 0), which
        needs a second *endpoint* — not a second biennium — to cross-check ``Id`` stability.
        """
        if self.service != "CommitteeService":
            raise ValueError(
                "get_active_committee_members requires service='CommitteeService', "
                f"got {self.service!r}"
            )
        return await asyncio.to_thread(
            self._get_active_committee_members_sync, agency, committee_name
        )

    async def fetch_historical_committee_members(
        self, biennium: str, agency: str, committee_name: str
    ) -> WireFetch:
        """Archival pull of one committee's roster **for a given biennium** (#82).

        The historical sibling of :meth:`fetch_committee_members`: calls
        ``CommitteeService.GetCommitteeMembers(biennium, agency, committeeName)`` — a
        distinct SOAP op from the (biennium-less, current-only)
        ``GetActiveCommitteeMembers`` — and returns a :class:`WireFetch` (the derived
        ``Member`` dicts + the raw envelope for archival/hashing, #54). The response shape
        matches the active op: a flat member roster, with the committee supplied as query
        context rather than carried on each row.

        ``committee_name`` is the committee's short ``Name`` (``"Appropriations"``);
        ``LongName`` faults. A committee absent from that biennium — or a biennium below
        the ~1999-00 floor, where truncated old names don't resolve — raises a benign Fault
        that is swallowed into an **empty** :class:`WireFetch`, so the harvest fan-out skips
        and continues instead of crashing.
        """
        if self.service != "CommitteeService":
            raise ValueError(
                "fetch_historical_committee_members requires service='CommitteeService', "
                f"got {self.service!r}"
            )
        return await asyncio.to_thread(
            self._fetch_historical_committee_members_sync, biennium, agency, committee_name
        )

    async def parse_historical_committee_members(self, wire: bytes) -> list[dict[str, Any]]:
        """Re-deserialize an **archived** ``GetCommitteeMembers`` envelope offline (#82).

        Replays an archived wire body through the **same** ``GetCommitteeMembers``
        binding :meth:`fetch_historical_committee_members` uses, so the offline parse (the
        pipeline staging's path) can't drift from the live one. Guarded by the
        cassette round-trip test.
        """
        if self.service != "CommitteeService":
            raise ValueError(
                "parse_historical_committee_members requires service='CommitteeService', "
                f"got {self.service!r}"
            )
        return await asyncio.to_thread(self._parse_historical_committee_members_sync, wire)

    async def fetch_active_committees(self) -> WireFetch:
        """Archival pull of the *currently active* committees, keeping the wire.

        The implicit-current-biennium pull (``GetActiveCommittees()`` — the WSDL
        signature has no biennium parameter), wrapped in ``asyncio.to_thread`` so
        the event loop stays responsive while WSL replies. Returns a
        :class:`WireFetch`: the derived ``Committee`` dicts (``Id, Name, LongName,
        Agency, Acronym, Phone`` — zeep flattens the WSDL complexType into one
        dict) plus the raw response envelope bytes for archival + hashing (#54).
        This is the form the raw harvest uses so the archived object holds what WSL
        sent, not our re-serialization.
        """
        if self.service != "CommitteeService":
            raise ValueError(
                f"fetch_active_committees requires service='CommitteeService', got {self.service!r}"
            )
        return await asyncio.to_thread(self._fetch_active_committees_sync)

    async def fetch_committee_meetings(self, begin: datetime, end: datetime) -> WireFetch:
        """Archival pull of committee meetings in ``[begin, end]``, keeping the wire.

        ``CommitteeMeetingService.GetCommitteeMeetings(beginDate, endDate)`` is the
        **only** source of Joint/``Other`` committee orgs (#39): each meeting carries
        a nested ``Committees.Committee[]`` list (``Id, Name, LongName, Agency,
        Acronym, Phone``). Returns a :class:`WireFetch` — the derived meeting dicts on
        ``records`` plus the raw response envelope bytes for archival + hashing (#54),
        so the archived object holds what WSL sent rather than our re-serialization.
        Dedup/parenting of the committee refs is the pipeline staging's job; this method
        only fetches and archives. ``begin``/``end`` are UTC-naive ``datetime``s
        (WSDL ``s:dateTime``), wrapped in ``asyncio.to_thread`` like the sibling pulls.
        """
        if self.service != "CommitteeMeetingService":
            raise ValueError(
                "fetch_committee_meetings requires service='CommitteeMeetingService', "
                f"got {self.service!r}"
            )
        return await asyncio.to_thread(self._fetch_committee_meetings_sync, begin, end)

    async def fetch_committee_meeting_items(self, agenda_id: int) -> WireFetch:
        """Archival pull of one meeting's agenda (#67): ``GetCommitteeMeetingItems(agendaId)``,
        the only form WSL offers. An item has no id and its ``Order`` repeats, so its place in
        ``records`` is its identity. A cancelled meeting answers an empty list, wire kept.
        Same ``asyncio.to_thread`` dispatch as the sibling pulls."""
        if self.service != "CommitteeMeetingService":
            raise ValueError(
                "fetch_committee_meeting_items requires service='CommitteeMeetingService', "
                f"got {self.service!r}"
            )
        return await asyncio.to_thread(self._fetch_committee_meeting_items_sync, agenda_id)

    async def parse_committee_meetings(self, wire: bytes) -> list[dict[str, Any]]:
        """Re-deserialize an **archived** ``GetCommitteeMeetings`` envelope offline (#56 cache).

        Replays an archived wire body through the **same** operation binding the live
        :meth:`fetch_committee_meetings` uses, yielding the identical derived meeting dicts — so
        a closed window's cohort is read from the archive the raw harvest already wrote, instead
        of re-pulling ~1.5 MB of immutable SOAP every run. The only network cost is the one-time
        WSDL load (to build the binding's type info), not the data pull. Same
        ``asyncio.to_thread`` dispatch as the live pulls; ``wire`` is the pristine archived
        bytes."""
        if self.service != "CommitteeMeetingService":
            raise ValueError(
                "parse_committee_meetings requires service='CommitteeMeetingService', "
                f"got {self.service!r}"
            )
        return await asyncio.to_thread(self._parse_committee_meetings_sync, wire)

    def _require_committee_actions(self, method: str) -> None:
        if self.service != "CommitteeActionService":
            raise ValueError(
                f"{method} requires service='CommitteeActionService', got {self.service!r}"
            )

    def _fetch_committee_executive_actions_sync(self, biennium: str, bill_number: int) -> WireFetch:
        result = self._ensure_client().service.GetCommitteeExecutiveActionsByBill(
            biennium=biennium, billNumber=bill_number
        )
        serialized = serialize_object(result, dict)
        return WireFetch(
            records=list(serialized) if serialized is not None else [],
            wire=self._transport.last_wire or b"",
            content_type=self._transport.last_content_type or "text/xml",
        )

    def _fetch_legislation_reported_out_of_committee_sync(
        self, committee_name: str, agency: str, begin: datetime, end: datetime
    ) -> WireFetch:
        result = self._ensure_client().service.GetLegislationReportedOutOfCommittee(
            committeeName=committee_name, agency=agency, beginDate=begin, endDate=end
        )
        serialized = serialize_object(result, dict)
        return WireFetch(
            records=list(serialized) if serialized is not None else [],
            wire=self._transport.last_wire or b"",
            content_type=self._transport.last_content_type or "text/xml",
        )

    def _parse_committee_executive_actions_sync(self, wire: bytes) -> list[dict[str, Any]]:
        return self._replay("GetCommitteeExecutiveActionsByBill", wire)

    def _parse_legislation_reported_out_of_committee_sync(
        self, wire: bytes
    ) -> list[dict[str, Any]]:
        return self._replay("GetLegislationReportedOutOfCommittee", wire)

    async def fetch_committee_executive_actions(self, biennium: str, bill_number: int) -> WireFetch:
        """Archival pull of one bill's committee executive actions (#649).

        ``CommitteeActionService.GetCommitteeExecutiveActionsByBill(biennium, billNumber)``:
        each ``CommitteeAction`` carries its ``HearingDate``, ``Committee`` and
        ``CommitteeRecommendations`` → ``Signatures[]`` (``MemberId, Name, Position,
        PositionSort``) — the dated sightings of committee officers (#643). A bill with no
        recorded action, every bill below the 2003-04 floor included, answers an **empty**
        result rather than a fault: ``records`` is ``[]`` and the wire is kept. Returns a
        :class:`WireFetch`; same ``asyncio.to_thread`` dispatch as the sibling pulls."""
        self._require_committee_actions("fetch_committee_executive_actions")
        return await asyncio.to_thread(
            self._fetch_committee_executive_actions_sync, biennium, bill_number
        )

    async def parse_committee_executive_actions(self, wire: bytes) -> list[dict[str, Any]]:
        """Re-deserialize an **archived** ``GetCommitteeExecutiveActionsByBill`` envelope
        through the same binding :meth:`fetch_committee_executive_actions` uses (#649)."""
        self._require_committee_actions("parse_committee_executive_actions")
        return await asyncio.to_thread(self._parse_committee_executive_actions_sync, wire)

    async def fetch_legislation_reported_out_of_committee(
        self, committee_name: str, agency: str, begin: datetime, end: datetime
    ) -> WireFetch:
        """Archival pull of the bills one committee reported out in ``[begin, end]`` (#649).

        ``GetLegislationReportedOutOfCommittee(committeeName, agency, beginDate, endDate)``
        returns ``LegislationInfo`` rows, one per report (a bill reported twice appears
        twice) — the bill list the executive-action pulls fan out over. WSL refuses a null
        committee or agency, and a window that crosses its biennium edge; ``begin``/``end``
        are naive ``datetime``s like :meth:`fetch_committee_meetings`'."""
        self._require_committee_actions("fetch_legislation_reported_out_of_committee")
        return await asyncio.to_thread(
            self._fetch_legislation_reported_out_of_committee_sync,
            committee_name,
            agency,
            begin,
            end,
        )

    async def parse_legislation_reported_out_of_committee(
        self, wire: bytes
    ) -> list[dict[str, Any]]:
        """Re-deserialize an **archived** ``GetLegislationReportedOutOfCommittee`` envelope
        through the same binding the fetch uses (#649)."""
        self._require_committee_actions("parse_legislation_reported_out_of_committee")
        return await asyncio.to_thread(self._parse_legislation_reported_out_of_committee_sync, wire)

    async def parse_committees(self, wire: bytes) -> list[dict[str, Any]]:
        """Re-deserialize an **archived** ``GetCommittees`` envelope offline (sub-project 3).

        The committee-roster analog of :meth:`parse_committee_meetings`: replays a stored
        ``committees-roster:<biennium>`` body through the **same**
        ``GetCommittees`` binding :meth:`fetch_committees` uses, yielding the identical
        derived ``Committee`` dicts — so the pipeline's staging can read each closed
        biennium's roster from the archive the harvest already wrote, without re-pulling
        WSL. Only network cost is the one-time WSDL load (binding type info), not data.
        Guarded by the cassette round-trip test so the offline parse can't drift from the
        live one (#54 fidelity)."""
        if self.service != "CommitteeService":
            raise ValueError(
                f"parse_committees requires service='CommitteeService', got {self.service!r}"
            )
        return await asyncio.to_thread(self._parse_committees_sync, wire)

    # --- LegislationService (#28) ---------------------------------------------------------
    #
    # One archival fetch and one offline parse per operation the legislation harvest calls.
    # ``GetSponsors`` here is the per-**version** list, ``(biennium, billId)``; the member
    # roster of the same name is ``SponsorService``'s, and the service guard keeps the two
    # apart. A fault (a biennium below the 1991-92 floor, an ``IL26-…`` initiative id handed
    # to ``GetSponsors``) propagates: the harvest contains and counts it.

    def _require_legislation(self, method: str) -> None:
        if self.service != "LegislationService":
            raise ValueError(
                f"{method} requires service='LegislationService', got {self.service!r}"
            )

    def _archived(self, result: Any) -> WireFetch:
        """The just-returned operation's derived rows plus the wire it came from."""
        serialized = serialize_object(result, dict)
        return WireFetch(
            records=list(serialized) if serialized is not None else [],
            wire=self._transport.last_wire or b"",
            content_type=self._transport.last_content_type or "text/xml",
        )

    def _status_changes_operation(self) -> Any:
        """The binding's ``GetLegislativeStatusChanges``, refused unless it is the
        ``ByDateRange`` overload (#28 C5): zeep keeps one of the three under the shared name,
        and a different choice would send a date range to a per-bill operation."""
        operation = self._ensure_client().service._binding.get("GetLegislativeStatusChanges")
        if not operation.soapaction.endswith("/GetLegislativeStatusChangesByDateRange"):
            raise RuntimeError(
                f"zeep bound GetLegislativeStatusChanges to {operation.soapaction!r}, "
                "not the ByDateRange overload"
            )
        return operation

    def _fetch_legislation_types_sync(self) -> WireFetch:
        return self._archived(self._ensure_client().service.GetLegislationTypes())

    def _fetch_legislation_by_year_sync(self, year: int) -> WireFetch:
        return self._archived(self._ensure_client().service.GetLegislationByYear(year=year))

    def _fetch_legislation_sync(self, biennium: str, bill_number: int) -> WireFetch:
        return self._archived(
            self._ensure_client().service.GetLegislation(biennium=biennium, billNumber=bill_number)
        )

    def _fetch_legislation_introduced_since_sync(self, since: date) -> WireFetch:
        return self._archived(
            self._ensure_client().service.GetLegislationIntroducedSince(
                sinceDate=datetime(since.year, since.month, since.day)
            )
        )

    def _fetch_prefiled_legislation_sync(self) -> WireFetch:
        return self._archived(self._ensure_client().service.GetPrefiledLegislation())

    def _fetch_legislative_status_changes_sync(
        self, biennium: str, begin: date, end: date
    ) -> WireFetch:
        self._status_changes_operation()
        return self._archived(
            self._ensure_client().service.GetLegislativeStatusChanges(
                biennium=biennium,
                beginDate=datetime(begin.year, begin.month, begin.day),
                endDate=datetime(end.year, end.month, end.day),
            )
        )

    def _fetch_bill_sponsors_sync(self, biennium: str, bill_id: str) -> WireFetch:
        return self._archived(
            self._ensure_client().service.GetSponsors(biennium=biennium, billId=bill_id)
        )

    async def fetch_legislation_types(self) -> WireFetch:
        """``GetLegislationTypes()``: the type vocabulary (seven codes on 2026-12-13)."""
        self._require_legislation("fetch_legislation_types")
        return await asyncio.to_thread(self._fetch_legislation_types_sync)

    async def fetch_legislation_by_year(self, year: int) -> WireFetch:
        """``GetLegislationByYear(year)``: the ``LegislationInfo`` of every version with status
        history in ``year`` (#641 Q1: from 1991; inactive versions are missing)."""
        self._require_legislation("fetch_legislation_by_year")
        return await asyncio.to_thread(self._fetch_legislation_by_year_sync, year)

    async def fetch_legislation(self, biennium: str, bill_number: int) -> WireFetch:
        """``GetLegislation(biennium, billNumber)``: every version of one number, both
        measures where an initiative shares a House bill's number (#641 Q2.3)."""
        self._require_legislation("fetch_legislation")
        return await asyncio.to_thread(self._fetch_legislation_sync, biennium, bill_number)

    async def fetch_legislation_introduced_since(self, since: date) -> WireFetch:
        """``GetLegislationIntroducedSince(sinceDate)``: the bulk ``Legislation`` records of
        every version introduced on or after ``since``, across bienniums (#641 Q1)."""
        self._require_legislation("fetch_legislation_introduced_since")
        return await asyncio.to_thread(self._fetch_legislation_introduced_since_sync, since)

    async def fetch_prefiled_legislation(self) -> WireFetch:
        """``GetPrefiledLegislation()``: the coming biennium's prefiled ``Legislation`` records,
        the only list of them before the session opens (#28 C6). ``IntroducedDate`` is the
        0001-01-01 sentinel until a bill is introduced (the 2026-12-16 recording)."""
        self._require_legislation("fetch_prefiled_legislation")
        return await asyncio.to_thread(self._fetch_prefiled_legislation_sync)

    async def fetch_legislative_status_changes(
        self, biennium: str, begin: date, end: date
    ) -> WireFetch:
        """``GetLegislativeStatusChangesByDateRange(biennium, beginDate, endDate)``: the
        ``LegislativeStatus`` rows of ``biennium`` dated in ``[begin, end]``, loosely (#641 Q5:
        a row outside the window can come back). Complete from 2001-02; empty before."""
        self._require_legislation("fetch_legislative_status_changes")
        return await asyncio.to_thread(
            self._fetch_legislative_status_changes_sync, biennium, begin, end
        )

    async def fetch_bill_sponsors(self, biennium: str, bill_id: str) -> WireFetch:
        """``LegislationService.GetSponsors(biennium, billId)``: one version's sponsor list."""
        self._require_legislation("fetch_bill_sponsors")
        return await asyncio.to_thread(self._fetch_bill_sponsors_sync, biennium, bill_id)

    async def _parse_legislation_wire(self, method: str, operation: str, wire: bytes) -> list:
        self._require_legislation(method)
        return await asyncio.to_thread(self._replay, operation, wire)

    async def parse_legislation_types(self, wire: bytes) -> list[dict[str, Any]]:
        """Re-deserialize an archived ``GetLegislationTypes`` envelope offline."""
        return await self._parse_legislation_wire(
            "parse_legislation_types", "GetLegislationTypes", wire
        )

    async def parse_legislation_by_year(self, wire: bytes) -> list[dict[str, Any]]:
        """Re-deserialize an archived ``GetLegislationByYear`` envelope offline."""
        return await self._parse_legislation_wire(
            "parse_legislation_by_year", "GetLegislationByYear", wire
        )

    async def parse_legislation(self, wire: bytes) -> list[dict[str, Any]]:
        """Re-deserialize an archived ``GetLegislation`` envelope offline."""
        return await self._parse_legislation_wire("parse_legislation", "GetLegislation", wire)

    async def parse_legislation_introduced_since(self, wire: bytes) -> list[dict[str, Any]]:
        """Re-deserialize an archived ``GetLegislationIntroducedSince`` envelope offline."""
        return await self._parse_legislation_wire(
            "parse_legislation_introduced_since", "GetLegislationIntroducedSince", wire
        )

    async def parse_prefiled_legislation(self, wire: bytes) -> list[dict[str, Any]]:
        """Re-deserialize an archived ``GetPrefiledLegislation`` envelope offline."""
        return await self._parse_legislation_wire(
            "parse_prefiled_legislation", "GetPrefiledLegislation", wire
        )

    async def parse_legislative_status_changes(self, wire: bytes) -> list[dict[str, Any]]:
        """Re-deserialize an archived ``…ByDateRange`` envelope offline, through the collapsed
        ``GetLegislativeStatusChanges`` operation (pinned to that overload by a test)."""
        return await self._parse_legislation_wire(
            "parse_legislative_status_changes", "GetLegislativeStatusChanges", wire
        )

    async def parse_bill_sponsors(self, wire: bytes) -> list[dict[str, Any]]:
        """Re-deserialize an archived ``LegislationService.GetSponsors`` envelope offline."""
        return await self._parse_legislation_wire("parse_bill_sponsors", "GetSponsors", wire)

    # --- AmendmentService and LegislativeDocumentService (#719) ----------------------------
    #
    # ``GetAmendments(year)`` is the amendment lifecycle, one row per floor offering; the
    # ``Amendments`` class of ``GetAllDocumentsByClass(biennium, documentClass)`` is one row per
    # amendment document, whose ``Type`` is the chamber a committee amendment's wire lacks. The
    # class name is an argument WSL defines, sent as listed by ``GetDocumentClasses``.

    def _require_service(self, service: str, method: str) -> None:
        if self.service != service:
            raise ValueError(f"{method} requires service={service!r}, got {self.service!r}")

    def _fetch_amendments_sync(self, year: int) -> WireFetch:
        return self._archived(self._ensure_client().service.GetAmendments(year=year))

    def _fetch_documents_sync(self, biennium: str, document_class: str) -> WireFetch:
        return self._archived(
            self._ensure_client().service.GetAllDocumentsByClass(
                biennium=biennium, documentClass=document_class
            )
        )

    def _get_document_classes_sync(self, biennium: str) -> list[str]:
        result = self._ensure_client().service.GetDocumentClasses(biennium=biennium)
        serialized = serialize_object(result, dict)
        return [str(value) for value in serialized or []]

    async def fetch_amendments(self, year: int) -> WireFetch:
        """``AmendmentService.GetAmendments(year)``: every amendment row of ``year``'s sessions,
        regular and special (#719 Q1: from 2003; 2001–2002 answer empty, no fault)."""
        self._require_service("AmendmentService", "fetch_amendments")
        return await asyncio.to_thread(self._fetch_amendments_sync, year)

    async def fetch_amendment_documents(self, biennium: str) -> WireFetch:
        """``GetAllDocumentsByClass(biennium, "Amendments")``: one ``LegislativeDocument`` per
        amendment of ``biennium`` (#719 Q7: from 1991-92), with its chamber and dates."""
        self._require_service("LegislativeDocumentService", "fetch_amendment_documents")
        return await asyncio.to_thread(
            self._fetch_documents_sync, biennium, AMENDMENT_DOCUMENT_CLASS
        )

    async def fetch_bill_documents(self, biennium: str) -> WireFetch:
        """``GetAllDocumentsByClass(biennium, "Bills")``: one ``LegislativeDocument`` per bill
        text of ``biennium`` (#748), every version, session law and resolution, with its file's
        URL and the time the file last changed."""
        self._require_service("LegislativeDocumentService", "fetch_bill_documents")
        return await asyncio.to_thread(self._fetch_documents_sync, biennium, BILL_DOCUMENT_CLASS)

    async def get_document_classes(self, biennium: str) -> list[str]:
        """``GetDocumentClasses(biennium)``: the document class names WSL lists. Not archived:
        a probe's read, never a harvest's."""
        self._require_service("LegislativeDocumentService", "get_document_classes")
        return await asyncio.to_thread(self._get_document_classes_sync, biennium)

    async def parse_amendments(self, wire: bytes) -> list[dict[str, Any]]:
        """Re-deserialize an archived ``GetAmendments`` envelope offline."""
        self._require_service("AmendmentService", "parse_amendments")
        return await asyncio.to_thread(self._replay, "GetAmendments", wire)
