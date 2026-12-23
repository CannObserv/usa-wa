"""The text harvest's ids and URLs (#748)."""

import pytest

from usa_wa_adapter_legislature.bill_text.resources import file_url, parse_text_id, text_id


def test_an_id_names_the_biennium_the_class_and_the_document() -> None:
    assert text_id("2025-26", "Bills", "1217-S") == "bill-text:2025-26:Bills:1217-S"


@pytest.mark.parametrize(
    "name", ["1002 AMH SCHM MCCB 034", "6828 AMH  FRAS 53", "a:b", "1028 #206"]
)
def test_a_name_survives_the_round_trip_exactly(name) -> None:
    """Names are WSL's own: 145 hold a double space, and nothing normalizes them."""
    rid = text_id("1991-92", "Amendments", name)
    assert parse_text_id(rid) == ("1991-92", "Amendments", name)


@pytest.mark.parametrize("rid", ["bill-documents:2025-26", "bill-text:2025-26:Bills", "bill-text:"])
def test_a_foreign_id_is_refused(rid) -> None:
    with pytest.raises(ValueError):
        parse_text_id(rid)


def test_a_hash_in_a_file_name_reaches_the_server() -> None:
    """18 amendments of 1991-92: left raw, everything from the ``#`` on is a fragment and is
    never sent (audit, finding 2)."""
    listed = "http://lawfilesext.leg.wa.gov/biennium/1991-92/Htm/Amendments/House/1028 #206.htm"
    assert file_url(listed) == (
        "https://lawfilesext.leg.wa.gov/biennium/1991-92/Htm/Amendments/House/1028%20%23206.htm"
    )


@pytest.mark.parametrize(
    ("raw", "sent"),
    [
        ("4613-Washington & Taiwan.htm", "4613-Washington%20%26%20Taiwan.htm"),
        ("4610-House rules, permanent.htm", "4610-House%20rules%2C%20permanent.htm"),
        ("what?.htm", "what%3F.htm"),
        ("50%.htm", "50%25.htm"),
    ],
)
def test_every_reserved_character_is_encoded_once(raw, sent) -> None:
    base = "lawfilesext.leg.wa.gov/biennium/2021-22/Htm/Bills/"
    assert file_url(f"http://{base}{raw}") == f"https://{base}{sent}"


@pytest.mark.parametrize(
    "url",
    [
        "https://app.leg.wa.gov/documents/1.htm",
        "http://lawfilesext.leg.wa.gov.example/1.htm",
        "lawfilesext.leg.wa.gov/1.htm",
        "",
    ],
)
def test_another_host_is_refused(url) -> None:
    with pytest.raises(ValueError):
        file_url(url)
