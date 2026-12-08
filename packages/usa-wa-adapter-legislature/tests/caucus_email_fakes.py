"""A synthetic caucus slate email with a real ARC chain, signed with throwaway keys (#704).

The shape of the 2026-12-07 House Democrats message, built from scratch: no byte of the
owner's copy, and no real address, reaches a fixture. GovDelivery signs it as the
legislature, Google's first hop records that DKIM pass and seals it, a mailing list strips the
original signature and Google seals again, and the last hop prepends the trace headers that
name the recipient. Verification is served the sealer's key by the DNS hook, never by DNS.
"""

from __future__ import annotations

import base64
from dataclasses import dataclass
from functools import cache

import dkim
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

SEALER = "google.com"
ARC_SELECTOR = "arc-test"
LEG_DOMAIN = "updates.leg.wa.gov"
LEG_SELECTOR = "leg-test"
SRV_ID = "mx.google.com"

#: The individual recipient and the list: they must never reach a manifest or a log.
RECIPIENT = "reader@example.net"
LIST_ADDRESS = "slates@lists.example.net"
MESSAGE_ID = "<0100abc-1234-5678@us-east-1.example-fabric.com>"
SUBJECT = "House Democrats name committee leadership for 2027-28"

BODY_HTML = (
    "<p>The House Democratic Caucus named its committee leadership. These are projected "
    "roles, confirmed by the chamber on the first day of session.</p>"
    '<p><a href="https://housedemocrats.wa.gov/">House Democrats</a> | '
    '<a href="https://links-1.govdelivery.com/CL0/https:%2F%2Fhousedemocrats.wa.gov%2Fcortes/1/x">'
    "Cortes</a></p>"
    '<p><a href="https://public.govdelivery.com/accounts/WALEGHDCMEDIA/subscriber/new">'
    "Subscribe</a></p>"
    f"<p>This email was sent to {LIST_ADDRESS} using GovDelivery.</p>"
)


@dataclass(frozen=True)
class Key:
    """A throwaway RSA key: the PEM to sign with, and the TXT record DNS would serve."""

    pem: bytes
    txt: bytes


@cache
def key(name: str) -> Key:
    """One key per name, minted once per test session."""
    private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = private.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.TraditionalOpenSSL,
        serialization.NoEncryption(),
    )
    der = private.public_key().public_bytes(
        serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    return Key(pem=pem, txt=b"v=DKIM1; k=rsa; p=" + base64.b64encode(der))


def _crlf(text: str) -> bytes:
    return text.replace("\r\n", "\n").replace("\n", "\r\n").encode()


def govdelivery_message(
    *,
    from_addr: str = f"Press Office <press@{LEG_DOMAIN}>",
    body_html: str = BODY_HTML,
) -> bytes:
    """The message as GovDelivery sends it, before any signature."""
    return _crlf(
        f"From: {from_addr}\n"
        f"To: {LIST_ADDRESS}\n"
        f"Subject: =?US-ASCII?Q?{SUBJECT.replace(' ', '_')}?=\n"
        f"Message-ID: {MESSAGE_ID}\n"
        "Date: Mon, 7 Dec 2026 20:41:44 +0000\n"
        "MIME-Version: 1.0\n"
        'Content-Type: multipart/alternative; boundary="b1"\n'
        "\n"
        "--b1\n"
        "Content-Type: text/plain; charset=utf-8\n"
        "\n"
        "House Democrats name committee leadership for 2027-28.\n"
        "--b1\n"
        "Content-Type: text/html; charset=utf-8\n"
        "\n"
        f"{body_html}\n"
        "--b1--\n"
    )


def _prepend(message: bytes, *lines: bytes) -> bytes:
    return b"".join(line if line.endswith(b"\r\n") else line + b"\r\n" for line in lines) + (
        message
    )


def dkim_sign(message: bytes, domain: str = LEG_DOMAIN, selector: str = LEG_SELECTOR) -> bytes:
    """GovDelivery's DKIM signature, as the legislature's domain."""
    signature = dkim.sign(
        message,
        selector.encode(),
        domain.encode(),
        key(f"{selector}.{domain}").pem,
        include_headers=[b"from", b"to", b"subject", b"date", b"message-id"],
    )
    return signature + message


def arc_seal(
    message: bytes,
    results: str,
    sealer: str = SEALER,
    selector: str = ARC_SELECTOR,
    include_headers: list[bytes] | None = None,
):
    """One Google hop: its Authentication-Results, then the ARC set sealing them."""
    with_ar = _prepend(message, f"Authentication-Results: {SRV_ID}; {results}".encode())
    arc_set = dkim.arc_sign(
        with_ar,
        selector.encode(),
        sealer.encode(),
        key(f"{selector}.{sealer}").pem,
        SRV_ID.encode(),
        include_headers=include_headers,
    )
    # The receiving hop's own Authentication-Results is trace: the next hop never sees it.
    return _prepend(message, *arc_set)


def strip_dkim(message: bytes) -> bytes:
    """A mailing list removing the original DKIM-Signature, as the Google Group did."""
    head, _, body = message.partition(b"\r\n\r\n")
    fields: list[bytes] = []
    for line in head.split(b"\r\n"):
        if line[:1] in (b" ", b"\t") and fields:
            fields[-1] += b"\r\n" + line
        else:
            fields.append(line)
    kept = [f for f in fields if not f.lower().startswith(b"dkim-signature:")]
    return b"\r\n".join(kept) + b"\r\n\r\n" + body


def append_to_body(message: bytes, footer: bytes) -> bytes:
    """A list footer added after the first hop."""
    return message.rstrip(b"\r\n") + b"\r\n" + footer + b"\r\n"


def with_trace(message: bytes) -> bytes:
    """The last hop's trace headers, which name the individual recipient."""
    return _prepend(
        message,
        f"Delivered-To: {RECIPIENT}".encode(),
        f"Received: by 2002:a05:1234 with SMTP id x; for <{RECIPIENT}>".encode(),
        f"Return-Path: <bounce+{RECIPIENT.replace('@', '=')}@lists.example.net>".encode(),
    )


DKIM_PASS = f"dkim=pass header.i=@{LEG_DOMAIN} header.s={LEG_SELECTOR}; spf=pass"


def slate_email(
    *,
    first_hop: str = DKIM_PASS,
    message: bytes | None = None,
    between_hops=None,
    second_sealer: str = SEALER,
    second_selector: str = ARC_SELECTOR,
    last_hop_signs: list[bytes] | None = None,
) -> bytes:
    """The whole journey, as the owner's copy made it: two Google seals, the original DKIM
    signature stripped between them, trace headers on top."""
    signed = dkim_sign(message if message is not None else govdelivery_message())
    hop1 = arc_seal(signed, first_hop)
    listed = strip_dkim(hop1)
    if between_hops is not None:
        listed = between_hops(listed)
    hop2 = arc_seal(listed, "arc=pass; dkim=none", second_sealer, second_selector, last_hop_signs)
    return with_trace(hop2)


def arc_key_txt(sealer: str = SEALER, selector: str = ARC_SELECTOR) -> bytes:
    """The TXT record an operator would record for the sealer's key."""
    return key(f"{selector}.{sealer}").txt
