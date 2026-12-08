"""A legislature email checked by its ARC chain before it is archived (#704)."""

import hashlib
from datetime import UTC, datetime

import dkim
import pytest
from caucus_email_fakes import (
    LEG_DOMAIN,
    LEG_SELECTOR,
    LIST_ADDRESS,
    MESSAGE_ID,
    RECIPIENT,
    SUBJECT,
    append_to_body,
    arc_key_txt,
    govdelivery_message,
    slate_email,
)

from usa_wa_adapter_legislature.caucus.signed_email import (
    UnverifiedEmail,
    verify_legislature_email,
)


def _dns(name, timeout=5):
    assert name.decode().rstrip(".") == "arc-test._domainkey.google.com"
    return arc_key_txt()


class TestAVerifiedEmail:
    def test_its_signed_facts_are_read(self) -> None:
        email = verify_legislature_email(slate_email(), arc_key_txt())

        assert email.subject == SUBJECT
        assert email.sent_at == datetime(2026, 12, 7, 20, 41, 44, tzinfo=UTC)
        assert email.from_domain == LEG_DOMAIN
        assert email.dkim_domain == LEG_DOMAIN
        assert email.dkim_selector == LEG_SELECTOR
        assert email.arc_sealer == "google.com"
        assert email.arc_selector == "arc-test"
        assert email.arc_instances == 2
        assert email.arc_key_sha256 == hashlib.sha256(arc_key_txt()).hexdigest()

    def test_the_message_id_is_kept_only_as_a_digest(self) -> None:
        """It's per recipient: the bounce address and every tracking link carry it."""
        email = verify_legislature_email(slate_email(), arc_key_txt())
        bare = MESSAGE_ID.strip("<>")
        assert email.message_id_sha256 == hashlib.sha256(bare.encode()).hexdigest()
        assert not hasattr(email, "message_id")

    def test_the_hosts_its_body_links_to_are_read_through_tracking_links(self) -> None:
        email = verify_legislature_email(slate_email(), arc_key_txt())
        assert "housedemocrats.wa.gov" in email.linked_hosts
        assert email.govdelivery_accounts == ("WALEGHDCMEDIA",)

    def test_the_archived_bytes_drop_the_trace_headers(self) -> None:
        email = verify_legislature_email(slate_email(), arc_key_txt())
        assert RECIPIENT.encode() not in email.archived
        for name in (b"Delivered-To:", b"Received:", b"Return-Path:"):
            assert name not in email.archived
        # The MIME structure stays, so the slate can be read (#676).
        assert b"Content-Type: multipart/alternative" in email.archived

    def test_the_archived_bytes_still_verify(self) -> None:
        email = verify_legislature_email(slate_email(), arc_key_txt())
        assert dkim.arc_verify(email.archived, dnsfunc=_dns)[0] == b"pass"

    def test_a_second_copy_reduces_to_the_same_bytes(self) -> None:
        first = verify_legislature_email(slate_email(), arc_key_txt())
        again = verify_legislature_email(first.archived, arc_key_txt())
        assert again.archived == first.archived

    def test_the_list_address_survives_only_in_the_signed_bytes(self) -> None:
        """It is in the signed To and body: no verifiable copy can drop it, and no field the
        manifest is built from carries it."""
        email = verify_legislature_email(slate_email(), arc_key_txt())
        assert LIST_ADDRESS.encode() in email.archived
        fields = {k: v for k, v in vars(email).items() if k != "archived"}
        assert LIST_ADDRESS not in repr(fields)
        assert RECIPIENT not in repr(fields)


class TestARefusedEmail:
    def test_an_unsealed_message_is_refused(self) -> None:
        with pytest.raises(UnverifiedEmail, match="ARC"):
            verify_legislature_email(govdelivery_message(), arc_key_txt())

    def test_bytes_that_are_not_an_email_are_refused(self) -> None:
        with pytest.raises(UnverifiedEmail):
            verify_legislature_email(b"%PDF-1.7\n", arc_key_txt())

    def test_a_body_changed_after_the_last_seal_is_refused(self) -> None:
        forged = slate_email().replace(b"Cortes", b"Someone")
        with pytest.raises(UnverifiedEmail, match="chain"):
            verify_legislature_email(forged, arc_key_txt())

    def test_another_key_is_refused(self) -> None:
        with pytest.raises(UnverifiedEmail, match="chain"):
            verify_legislature_email(slate_email(), arc_key_txt(selector="arc-other"))

    def test_a_body_changed_between_the_hops_is_refused(self) -> None:
        """The chain passes, since the last hop sealed the footer in. But the first hop's
        body hash, the only tie to what the legislature signed, no longer matches."""
        footered = slate_email(between_hops=lambda m: append_to_body(m, b"-- a list footer"))
        with pytest.raises(UnverifiedEmail, match="body"):
            verify_legislature_email(footered, arc_key_txt())

    @pytest.mark.parametrize(
        "first_hop",
        [
            f"dkim=fail header.i=@{LEG_DOMAIN}",
            "dkim=pass header.i=@example.org",
            "dkim=pass header.d=leg.wa.gov.example.org",
            "spf=pass",
        ],
    )
    def test_a_first_hop_without_a_legislature_dkim_pass_is_refused(self, first_hop) -> None:
        with pytest.raises(UnverifiedEmail, match="leg.wa.gov"):
            verify_legislature_email(slate_email(first_hop=first_hop), arc_key_txt())

    def test_a_sender_off_the_legislature_is_refused(self) -> None:
        message = govdelivery_message(from_addr="Press <press@example.org>")
        with pytest.raises(UnverifiedEmail, match="From"):
            verify_legislature_email(slate_email(message=message), arc_key_txt())

    def test_a_sealer_we_do_not_trust_is_refused(self) -> None:
        with pytest.raises(UnverifiedEmail, match="sealer"):
            verify_legislature_email(slate_email(second_sealer="relay.example"), arc_key_txt())

    def test_seals_under_two_selectors_are_refused(self) -> None:
        """One recorded key covers one selector."""
        with pytest.raises(UnverifiedEmail, match="selector"):
            verify_legislature_email(slate_email(second_selector="arc-other"), arc_key_txt())

    def test_a_last_seal_that_leaves_the_subject_unsigned_is_refused(self) -> None:
        """The manifest records the subject: a relay could have rewritten an unsigned one."""
        unsigned = slate_email(last_hop_signs=[b"from", b"to", b"date", b"message-id"])
        with pytest.raises(UnverifiedEmail, match="subject"):
            verify_legislature_email(unsigned, arc_key_txt())

    def test_a_from_naming_two_addresses_is_refused(self) -> None:
        message = govdelivery_message(from_addr=f"a@{LEG_DOMAIN}, b@example.org")
        with pytest.raises(UnverifiedEmail, match="From names 2 addresses"):
            verify_legislature_email(slate_email(message=message), arc_key_txt())


def test_a_date_without_a_zone_is_read_as_utc() -> None:
    """CR 1: RFC 5322's ``-0000`` is UTC with no local zone, never the host's time."""
    message = govdelivery_message().replace(b"+0000", b"-0000")
    email = verify_legislature_email(slate_email(message=message), arc_key_txt())
    assert email.sent_at == datetime(2026, 12, 7, 20, 41, 44, tzinfo=UTC)
