"""Archive transport (#638): href resolution from the landing page, and the first conditional
fetch in the repo, replayed from cassettes (two recorded, one synthetic 200)."""

from __future__ import annotations

import pytest
from archive_fakes import archive_workbook
from vcr.errors import CannotOverwriteExistingCassetteException

from usa_wa_adapter_sos.archive.transport import (
    ARCHIVE_LANDING_URL,
    GENERIC_USER_AGENT,
    ArchiveClient,
    WorkbookUnlocatable,
    workbook_hrefs,
)

#: The href the #585 audit resolved, and the 2026-12-08 probe again.
WORKBOOK_URL = (
    "https://www.sos.wa.gov/sites/default/files/2026-04/"
    "Washington%20State%20Elections%20Results%20Archive.xlsx"
)
ETAG = '"69ded51b-263345"'
LAST_MODIFIED = "Wed, 15 Apr 2026 00:00:27 GMT"


class TestWorkbookHrefs:
    """Keyed on the extension of an anchor's path, never on the file's name (ARCHITECTURE.md)."""

    def test_one_relative_href(self) -> None:
        html = '<a href="/sites/default/files/2026-04/A%20B.xlsx">Download</a>'
        assert workbook_hrefs(html) == ["/sites/default/files/2026-04/A%20B.xlsx"]

    def test_extension_case_and_a_query_string(self) -> None:
        html = '<a href="/f/Archive.XLSX?v=2">x</a>'
        assert workbook_hrefs(html) == ["/f/Archive.XLSX?v=2"]

    def test_duplicates_collapse_and_order_holds(self) -> None:
        html = '<a href="/b.xlsx">1</a><a href="/a.xlsx">2</a><a href="/b.xlsx">3</a>'
        assert workbook_hrefs(html) == ["/b.xlsx", "/a.xlsx"]

    def test_other_links_and_bare_text_are_ignored(self) -> None:
        html = '<a href="/x.pdf">pdf</a><p>results.xlsx</p><link href="/s.xlsx"><a>none</a>'
        assert workbook_hrefs(html) == []


class TestResolve:
    async def test_the_recorded_landing_page_names_the_audited_workbook(self, archive_vcr) -> None:
        with archive_vcr.use_cassette("sos_results_archive_landing.yaml"):
            async with ArchiveClient() as client:
                assert await client.resolve_workbook_url() == WORKBOOK_URL

    @pytest.mark.parametrize("count", [0, 2])
    async def test_none_or_several_workbooks_is_unlocatable(self, count) -> None:
        hrefs = [f"/f/{i}.xlsx" for i in range(count)]
        with pytest.raises(WorkbookUnlocatable) as raised:
            ArchiveClient.choose_href(hrefs)
        assert raised.value.hrefs == tuple(hrefs)


class TestFetch:
    async def test_a_conditional_fetch_on_the_audits_validators_is_a_304(self, archive_vcr) -> None:
        """The recorded answer to the audit's ETag and Last-Modified: no body (#638 probe)."""
        with archive_vcr.use_cassette("sos_results_archive_workbook_304.yaml"):
            async with ArchiveClient() as client:
                fetched = await client.fetch_workbook(
                    WORKBOOK_URL, etag=ETAG, last_modified=LAST_MODIFIED
                )
        assert fetched.not_modified
        assert fetched.wire is None
        assert (fetched.etag, fetched.last_modified) == (ETAG, LAST_MODIFIED)
        assert fetched.url == WORKBOOK_URL

    async def test_an_unconditional_fetch_returns_the_body_and_its_validators(
        self, archive_vcr
    ) -> None:
        with archive_vcr.use_cassette("sos_results_archive_workbook_200_synthetic.yaml"):
            async with ArchiveClient() as client:
                fetched = await client.fetch_workbook(WORKBOOK_URL)
        assert not fetched.not_modified
        assert fetched.wire == archive_workbook()
        assert (fetched.etag, fetched.last_modified) == (ETAG, LAST_MODIFIED)
        assert fetched.content_type.endswith("spreadsheetml.sheet")

    async def test_the_validators_are_sent_only_when_given(self, archive_vcr) -> None:
        """An unconditional fetch never meets the 304 cassette (the matcher keys on them)."""
        with archive_vcr.use_cassette("sos_results_archive_workbook_304.yaml"):
            async with ArchiveClient() as client:
                with pytest.raises(CannotOverwriteExistingCassetteException):
                    await client.fetch_workbook(WORKBOOK_URL)


def test_the_user_agent_names_no_project_and_no_person() -> None:
    assert GENERIC_USER_AGENT == "archival-fetcher/1.0"
    assert ARCHIVE_LANDING_URL.startswith("https://www.sos.wa.gov/")
