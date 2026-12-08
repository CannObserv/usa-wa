"""A legislature email checked by its ARC chain before it is archived (#704). Pure: no I/O.

A caucus can send its whole committee slate as a media-list email through the legislature's
GovDelivery service (``updates.leg.wa.gov``) and nowhere else. The copy an operator holds
came through a mailing list, which **strips the legislature's own DKIM signature**, so that
signature can't be checked. What survives is the ARC chain (RFC 8617): each Google hop sealed
what it saw, and the first hop recorded ``dkim=pass`` for the legislature's domain. So:

1. **The chain verifies** under one recorded key from a sealer we trust
   (:data:`TRUSTED_ARC_SEALERS`). The key is the TXT record an operator looked up once and
   handed over; this module never touches DNS, so a key Google later rotates still
   re-verifies the archived bytes.
2. **The first hop recorded a DKIM pass on** ``leg.wa.gov``, in its sealed
   ``ARC-Authentication-Results``.
3. **The first hop's body hash equals the body's.** The protocol validates only the newest
   message signature, so a list footer sealed in by a later hop would still pass. The first
   hop's ``bh=``, sealed by every later seal, is the tie to what the legislature signed.
4. **The signed** ``From`` **is on** ``leg.wa.gov``, and the last seal signs ``From``,
   ``Subject``, ``Date`` and ``Message-ID``, the facts the manifest records.

**What is archived** is the message reduced to the ``ARC-*`` headers, the headers the newest
seal signs and the MIME structure headers (``Content-Type`` is not always signed, but the
slate can't be read without it). The trace headers go, and with them the individual
recipient. The list address stays: the signed ``To`` and the body carry it, and no copy
without it verifies. The reduced bytes are what is verified, so what is stored is what was
checked, and two exports of one message reduce to one digest.

The ``Message-ID`` is kept only as a digest. GovDelivery's is per recipient: it is the
bounce address and is embedded in every tracking link.
"""

from __future__ import annotations

import base64
import email
import email.policy
import hashlib
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from email.header import decode_header, make_header
from email.utils import getaddresses, parsedate_to_datetime
from urllib.parse import unquote

import authres
import dkim
from dkim.canonicalization import CanonicalizationPolicy, InvalidCanonicalizationPolicyError

#: The ARC sealers whose seals we accept. Google's is the one the slate came through.
TRUSTED_ARC_SEALERS = frozenset({"google.com"})

#: The legislature's domain: a DKIM pass and the ``From`` must be on it, or under it.
LEGISLATURE_DOMAIN = "leg.wa.gov"

_ARC_HEADERS = frozenset({b"arc-seal", b"arc-message-signature", b"arc-authentication-results"})
_MIME_HEADERS = frozenset({b"content-type", b"content-transfer-encoding", b"mime-version"})
_SIGNED_FACTS = (b"from", b"subject", b"date", b"message-id")

_HOST = re.compile(r"https?://([A-Za-z0-9.-]+)")
_GOVDELIVERY_ACCOUNT = re.compile(r"govdelivery\.com/accounts/([A-Za-z0-9_]+)/")


class UnverifiedEmail(ValueError):
    """The message doesn't prove what it would be archived as. Nothing is written."""


@dataclass(frozen=True)
class VerifiedEmail:
    """A checked message: the bytes to archive, and the signed facts the manifest records."""

    archived: bytes
    subject: str
    sent_at: datetime
    from_domain: str
    message_id_sha256: str
    dkim_domain: str
    dkim_selector: str
    arc_sealer: str
    arc_selector: str
    arc_instances: int
    arc_key_sha256: str
    linked_hosts: tuple[str, ...]
    govdelivery_accounts: tuple[str, ...]


@dataclass(frozen=True)
class _Field:
    name: bytes
    raw: bytes

    @property
    def value(self) -> bytes:
        return self.raw.split(b":", 1)[1]


def _on_legislature(domain: str) -> bool:
    domain = domain.lower().rstrip(".")
    return domain == LEGISLATURE_DOMAIN or domain.endswith(f".{LEGISLATURE_DOMAIN}")


def _split(raw: bytes) -> tuple[list[_Field], bytes]:
    """Header fields, unfolded into whole fields, and the body. Line ends become CRLF."""
    wire = re.sub(rb"\r?\n", b"\r\n", raw)
    head, sep, body = wire.partition(b"\r\n\r\n")
    fields: list[_Field] = []
    for line in head.split(b"\r\n") if sep else ():
        if line[:1] in (b" ", b"\t") and fields:
            fields[-1] = _Field(fields[-1].name, fields[-1].raw + b"\r\n" + line)
        elif b":" in line and line[:1] not in (b" ", b"\t"):
            fields.append(_Field(line.split(b":", 1)[0].strip().lower(), line))
        else:
            raise UnverifiedEmail("not an email: a header line has no field name")
    if not fields:
        raise UnverifiedEmail("not an email: no header fields")
    return fields, body


def _tags(value: bytes) -> dict[str, str]:
    tags = {}
    for part in re.sub(rb"\s+", b"", value).decode("ascii", "replace").split(";"):
        if "=" in part:
            key, val = part.split("=", 1)
            tags[key.lower()] = val
    return tags


def _instance(field: _Field) -> int:
    try:
        return int(_tags(field.value)["i"])
    except (KeyError, ValueError) as exc:
        raise UnverifiedEmail(f"an {field.name.decode()} has no instance") from exc


def _seals(fields: list[_Field]) -> tuple[str, str, int, dict[int, dict[str, str]]]:
    """The one sealer and selector every seal uses, the instance count, and each message
    signature's tags by instance."""
    signed = [f for f in fields if f.name in (b"arc-seal", b"arc-message-signature")]
    if not signed:
        raise UnverifiedEmail("the message carries no ARC seal")
    keys = {(_tags(f.value).get("d", "").lower(), _tags(f.value).get("s", "")) for f in signed}
    untrusted = sorted(d for d, _ in keys if d not in TRUSTED_ARC_SEALERS)
    if untrusted:
        raise UnverifiedEmail(f"ARC sealer {untrusted} is not trusted")
    if len(keys) != 1:
        raise UnverifiedEmail(f"seals use more than one selector: {sorted(keys)}")
    [(sealer, selector)] = keys
    signatures = {
        _instance(f): _tags(f.value) for f in signed if f.name == b"arc-message-signature"
    }
    return sealer, selector, max(signatures, default=0), signatures


def _reduce(fields: list[_Field], body: bytes, newest: dict[str, str]) -> bytes:
    signed = {name.strip().lower().encode() for name in newest.get("h", "").split(":")}
    missing = [name.decode() for name in _SIGNED_FACTS if name not in signed]
    if missing:
        raise UnverifiedEmail(f"the last seal does not sign {missing}")
    keep = _ARC_HEADERS | _MIME_HEADERS | signed
    return b"\r\n".join(f.raw for f in fields if f.name in keep) + b"\r\n\r\n" + body


def _dns(sealer: str, selector: str, key: bytes) -> Callable[..., bytes | None]:
    name = f"{selector}._domainkey.{sealer}"

    def lookup(query: bytes | str, timeout: float = 5) -> bytes | None:
        asked = query.decode() if isinstance(query, bytes) else query
        return key if asked.rstrip(".").lower() == name else None

    return lookup


def _first_hop_dkim(fields: list[_Field]) -> tuple[str, str]:
    """The legislature domain and selector the first hop recorded a DKIM pass for."""
    for field in fields:
        if field.name != b"arc-authentication-results" or _instance(field) != 1:
            continue
        text = " ".join(field.value.decode("utf-8", "replace").split())
        try:
            parsed = authres.AuthenticationResultsHeader.parse_value(text.split(";", 1)[1])
        except (authres.core.AuthResError, IndexError) as exc:
            raise UnverifiedEmail("the first hop's results can't be read") from exc
        for result in parsed.results:
            if result.method != "dkim" or result.result != "pass":
                continue
            props = {(p.type, p.name): p.value for p in result.properties}
            domain = (props.get(("header", "d")) or props.get(("header", "i")) or "").lower()
            domain = domain.rsplit("@", 1)[-1]
            if _on_legislature(domain):
                return domain, props.get(("header", "s"), "")
    raise UnverifiedEmail(f"the first hop recorded no DKIM pass on {LEGISLATURE_DOMAIN}")


def _body_hash(body: bytes, tags: dict[str, str]) -> str:
    if "l" in tags:
        raise UnverifiedEmail("the first hop's body hash covers only part of the body (l=)")
    if tags.get("a", "").lower() != "rsa-sha256":
        raise UnverifiedEmail(f"the first hop signs with {tags.get('a')!r}, not rsa-sha256")
    try:
        policy = CanonicalizationPolicy.from_c_value(tags.get("c", "simple/simple").encode())
    except InvalidCanonicalizationPolicyError as exc:
        raise UnverifiedEmail(f"the first hop's c= is unreadable: {tags.get('c')!r}") from exc
    digest = hashlib.sha256(policy.canonicalize_body(body)).digest()
    return base64.b64encode(digest).decode()


def _text_parts(message: email.message.Message) -> str:
    texts = []
    for part in message.walk():
        if part.get_content_maintype() == "text":
            payload = part.get_payload(decode=True) or b""
            texts.append(payload.decode(part.get_content_charset() or "utf-8", "replace"))
    # Tracking links carry their destination percent-encoded in the path.
    return unquote("\n".join(texts))


def _one(message: email.message.Message, name: str) -> str:
    values = message.get_all(name) or []
    if len(values) != 1:
        raise UnverifiedEmail(f"the message has {len(values)} {name} headers, not one")
    return str(values[0])


def verify_legislature_email(raw: bytes, arc_key: bytes) -> VerifiedEmail:
    """Check ``raw`` by its ARC chain under ``arc_key`` (the sealer's DKIM TXT record), and
    reduce it to the bytes to archive. Raises :class:`UnverifiedEmail` on any failure."""
    fields, body = _split(raw)
    sealer, selector, newest, signatures = _seals(fields)
    archived = _reduce(fields, body, signatures.get(newest, {}))
    key = arc_key.strip()
    cv, _, reason = dkim.arc_verify(archived, dnsfunc=_dns(sealer, selector, key))
    if cv != dkim.CV_Pass:
        raise UnverifiedEmail(f"the ARC chain does not verify: {reason}")
    dkim_domain, dkim_selector = _first_hop_dkim(fields)
    first = signatures.get(1)
    if first is None or _body_hash(body, first) != first.get("bh"):
        raise UnverifiedEmail("the body changed after the first hop sealed it")
    message = email.message_from_bytes(archived, policy=email.policy.compat32)
    senders = getaddresses([_one(message, "From")])
    if len(senders) != 1:
        raise UnverifiedEmail(f"From names {len(senders)} addresses, not one")
    [(_, from_addr)] = senders
    from_domain = from_addr.rsplit("@", 1)[-1].lower() if "@" in from_addr else ""
    if not _on_legislature(from_domain):
        raise UnverifiedEmail(f"From {from_domain!r} is not on {LEGISLATURE_DOMAIN}")
    try:
        sent_at = parsedate_to_datetime(_one(message, "Date"))
    except (TypeError, ValueError) as exc:
        raise UnverifiedEmail("the Date header can't be read") from exc
    # RFC 5322's ``-0000`` is UTC with no local zone: naive here, never the host's time.
    sent_at = sent_at.replace(tzinfo=UTC) if sent_at.tzinfo is None else sent_at.astimezone(UTC)
    message_id = _one(message, "Message-ID").strip().strip("<>").strip()
    text = _text_parts(message)
    hosts = {m.lower().removeprefix("www.") for m in _HOST.findall(text)}
    return VerifiedEmail(
        archived=archived,
        subject=" ".join(str(make_header(decode_header(_one(message, "Subject")))).split()),
        sent_at=sent_at,
        from_domain=from_domain,
        message_id_sha256=hashlib.sha256(message_id.encode()).hexdigest(),
        dkim_domain=dkim_domain,
        dkim_selector=dkim_selector,
        arc_sealer=sealer,
        arc_selector=selector,
        arc_instances=newest,
        arc_key_sha256=hashlib.sha256(key).hexdigest(),
        linked_hosts=tuple(sorted(hosts)),
        govdelivery_accounts=tuple(sorted(set(_GOVDELIVERY_ACCOUNT.findall(text)))),
    )
