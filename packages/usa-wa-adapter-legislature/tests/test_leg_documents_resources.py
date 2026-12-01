"""Resource ids for the Legislature's frozen documents (#648): one per edition or issue."""

from __future__ import annotations

import pytest

from usa_wa_adapter_legislature.leg_documents.resources import (
    DIRECTORY_RESOURCE_PREFIX,
    JOURNAL_RESOURCE_PREFIX,
    document_stem,
    parse_resource_id,
    resource_id,
)

SHA_A = "d7e025565c75b668719dff7bc18ed1a528ed30b7eed2e7538a0379b9f0c18525"
SHA_B = "ba94c12d3d3941359970a9319920a5a2599fb70e6c34094098fb04996140f3a7"


def test_the_id_is_the_stem_plus_a_digest_prefix() -> None:
    assert resource_id(JOURNAL_RESOURCE_PREFIX, "sj_25_001", SHA_A) == (
        "legjournal:sj_25_001:d7e025565c75"
    )
    assert resource_id(DIRECTORY_RESOURCE_PREFIX, "1929-telephone-directory", SHA_B) == (
        "legdir:1929-telephone-directory:ba94c12d3d39"
    )


def test_a_reissue_is_a_new_resource() -> None:
    """Same document, new bytes: a second id, never an overwrite of the first."""
    first = resource_id(JOURNAL_RESOURCE_PREFIX, "sj_25_001", SHA_A)
    second = resource_id(JOURNAL_RESOURCE_PREFIX, "sj_25_001", SHA_B)
    assert first != second
    assert parse_resource_id(first).stem == parse_resource_id(second).stem == "sj_25_001"


def test_parse_round_trips() -> None:
    rid = resource_id(DIRECTORY_RESOURCE_PREFIX, "1977-79-1978-telephone-directory", SHA_A)
    parsed = parse_resource_id(rid)
    assert parsed.prefix == DIRECTORY_RESOURCE_PREFIX
    assert parsed.stem == "1977-79-1978-telephone-directory"
    assert parsed.sha12 == SHA_A[:12]


@pytest.mark.parametrize(
    "bad",
    ["legroster:2025-06-05", "legdir:onlystem", "legdir:a:XYZ", "legdir::d7e025565c75", ""],
)
def test_parse_refuses_a_malformed_id(bad: str) -> None:
    with pytest.raises(ValueError):
        parse_resource_id(bad)


@pytest.mark.parametrize(
    ("stem", "sha"),
    [("sj_25_001", "not-a-digest"), ("a:b", SHA_A), ("", SHA_A), ("Has Space", SHA_A)],
)
def test_resource_id_refuses_bad_parts(stem: str, sha: str) -> None:
    with pytest.raises(ValueError):
        resource_id(JOURNAL_RESOURCE_PREFIX, stem, sha)


def test_resource_id_refuses_an_unknown_prefix() -> None:
    with pytest.raises(ValueError):
        resource_id("legroster:", "sj_25_001", SHA_A)


@pytest.mark.parametrize(
    ("url", "stem"),
    [
        ("https://leg.wa.gov/media/2mzngh1i/sj_25_001.pdf", "sj_25_001"),
        (
            "https://leg.wa.gov/media/D2XDWQPQ/1937-Telphone-Directory.PDF",
            "1937-telphone-directory",
        ),
        ("/media/mwtia4e4/2005-telephone-directory-rev.pdf", "2005-telephone-directory-rev"),
        # CR 1: a name outside the id alphabet still yields a valid stem.
        ("/media/x/2027-28%20Directory%20(Rev).pdf", "2027-28-directory-rev"),
        ("/media/x/2027 – directory.pdf", "2027-directory"),
    ],
)
def test_the_stem_is_the_filename_without_its_media_key(url: str, stem: str) -> None:
    """The media key changes on every re-upload; the stem is the edition's own label."""
    assert document_stem(url) == stem


def test_every_stem_makes_a_valid_id() -> None:
    """CR 1: whatever the site names a file, its id can be formed."""
    stem = document_stem("https://leg.wa.gov/media/x/__2027 (rev)!!.pdf")
    assert resource_id(DIRECTORY_RESOURCE_PREFIX, stem, SHA_A).startswith("legdir:2027-rev:")


def test_document_stem_refuses_a_url_with_no_file() -> None:
    with pytest.raises(ValueError):
        document_stem("https://leg.wa.gov/media/")
