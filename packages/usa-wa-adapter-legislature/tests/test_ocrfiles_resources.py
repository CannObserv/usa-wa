"""Resource ids and URLs for the OCR file server (#761, spec § Layering): pure strings."""

from __future__ import annotations

import pytest

from usa_wa_adapter_legislature.ocrfiles.resources import (
    KIND_DIGEST,
    KIND_PUBLISH,
    KIND_ROOT,
    KIND_TITLE,
    KIND_TITLE_DIGEST,
    OcrResource,
    chapter_digest_id,
    https_url,
    parse_resource_id,
    publish_id,
    publish_info_url,
    root_id,
    root_url,
    title_digest_id,
    title_listing_id,
)


def test_ids_carry_the_code_so_two_sources_never_collide():
    assert publish_id("rcw") == "rcw-publish"
    assert root_id("wac") == "wac-root"
    assert title_listing_id("rcw", "9A") == "rcw-title:9A"
    assert title_digest_id("wac", "314") == "wac-title-digest:314"
    assert chapter_digest_id("rcw", "15.140") == "rcw-digest:15.140"
    assert chapter_digest_id("wac", "314-55") == "wac-digest:314-55"


def test_a_cite_is_text_never_a_number():
    """15.14 and 15.140 are different chapters; leading zeros and letters stay."""
    assert chapter_digest_id("rcw", "15.14") != chapter_digest_id("rcw", "15.140")
    assert chapter_digest_id("rcw", "15.04") == "rcw-digest:15.04"
    assert chapter_digest_id("rcw", "43.20A") == "rcw-digest:43.20A"


@pytest.mark.parametrize(
    ("builder", "code", "number"),
    [
        (title_listing_id, "rcw", "15.140"),  # a chapter where a title belongs
        (title_listing_id, "rcw", "fifteen"),
        (chapter_digest_id, "rcw", "314-55"),  # a WAC chapter under the RCW
        (chapter_digest_id, "wac", "15.140"),
        (chapter_digest_id, "rcw", "15"),
        (title_digest_id, "usc", "15"),
    ],
)
def test_a_number_of_the_wrong_shape_is_refused(builder, code, number):
    with pytest.raises(ValueError):
        builder(code, number)


@pytest.mark.parametrize(
    ("rid", "parsed"),
    [
        ("rcw-publish", OcrResource("rcw", KIND_PUBLISH, None)),
        ("wac-root", OcrResource("wac", KIND_ROOT, None)),
        ("rcw-title:9A", OcrResource("rcw", KIND_TITLE, "9A")),
        ("wac-title-digest:314", OcrResource("wac", KIND_TITLE_DIGEST, "314")),
        ("rcw-digest:69.50", OcrResource("rcw", KIND_DIGEST, "69.50")),
    ],
)
def test_parse_round_trips(rid, parsed):
    assert parse_resource_id(rid) == parsed


@pytest.mark.parametrize(
    "rid", ["rcw-digest:", "rcw-digest:15", "usc-root", "rcw-root:1", "rcw-title-digest:x"]
)
def test_parse_refuses_a_malformed_id(rid):
    with pytest.raises(ValueError):
        parse_resource_id(rid)


def test_the_two_entry_urls_are_https_on_the_file_server():
    assert publish_info_url("rcw") == (
        "https://lawfilesext.leg.wa.gov/Law/LawPublishInfo/RcwPublishInfo.xml"
    )
    assert publish_info_url("wac") == (
        "https://lawfilesext.leg.wa.gov/Law/LawPublishInfo/WacPublishInfo.xml"
    )
    assert root_url("rcw") == "https://lawfilesext.leg.wa.gov/Law/RCW/"
    assert root_url("wac") == "https://lawfilesext.leg.wa.gov/Law/WAC/"


def test_https_url_rewrites_the_scheme_and_only_the_scheme():
    """WSL's wire URLs for this host are http://, and each costs a 301 (#748's measurement)."""
    assert https_url("http://lawfilesext.leg.wa.gov/Law/RCW/") == (
        "https://lawfilesext.leg.wa.gov/Law/RCW/"
    )
    assert https_url("https://lawfilesext.leg.wa.gov/Law/") == "https://lawfilesext.leg.wa.gov/Law/"


@pytest.mark.parametrize(
    "url",
    [
        "https://app.leg.wa.gov/RCW/default.aspx?cite=15.140",  # robots: Disallow /
        "ftp://lawfilesext.leg.wa.gov/Law/",
        "https://lawfilesext.leg.wa.gov.example/Law/",
    ],
)
def test_https_url_refuses_any_other_host(url):
    with pytest.raises(ValueError):
        https_url(url)
