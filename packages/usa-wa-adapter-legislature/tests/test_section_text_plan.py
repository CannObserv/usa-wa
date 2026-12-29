"""What the section-text harvest asks for (#762): which chapters to list, and in what order."""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta

from ocrfiles_fakes import ocr_header, ocr_recording, ocr_url, ocr_wire
from section_text_fakes import FakeWac

from clearinghouse_core.rawstore import RawStore
from usa_wa_adapter_legislature.bill_text.plan import reached
from usa_wa_adapter_legislature.ocrfiles.coverage import CODE
from usa_wa_adapter_legislature.ocrfiles.listing import chapter_contents, parse_listing
from usa_wa_adapter_legislature.ocrfiles.resources import chapter_listing_id
from usa_wa_adapter_legislature.ocrfiles.snapshot import (
    ATTEMPT_ABSENT,
    ATTEMPT_OK,
    Attempt,
    CodeState,
)
from usa_wa_adapter_legislature.section_text import plan as plan_module
from usa_wa_adapter_legislature.section_text.plan import (
    LIST_MOVED,
    LIST_NEW,
    LIST_SWEEP,
    ListedSection,
    listed_chapters,
    site_time,
    why_list,
)

AT = datetime(2026, 12, 29, 8, 3, tzinfo=UTC)
STAMP = "2026-12-29T09:00:00.000000Z"


def _state(tmp_path, wac: FakeWac, *, at: datetime = AT, **over) -> CodeState:
    wac.hold_index(tmp_path, at=at, **over)
    return CodeState.load(RawStore(tmp_path, CODE.slug), CODE)


def _wac() -> FakeWac:
    wac = FakeWac()
    wac.write("314-55-005")
    wac.write("314-01-005")
    return wac


def _listed(state: CodeState, chapter, *, at: str = STAMP, status: str = ATTEMPT_OK) -> None:
    """Note that ``chapter``'s directory was listed at ``at``, as of its present date."""
    held = state.history(chapter_listing_id("wac", "314-01")).newest_ok
    run = state.store.open_run()
    body = b"<pre>[To Parent Directory]</pre>"
    sha256 = run.record("wac-x", body, url="u").sha256 if held is None else held.sha256
    run.close()
    state.add(
        Attempt(
            resource_id=chapter.resource_id,
            fetched_at=at,
            status=status,
            sha256=sha256 if status == ATTEMPT_OK else None,
            url=chapter.url,
            listed_modified=chapter.modified.isoformat(),
        )
    )


def test_the_chapters_are_those_the_newest_title_listings_name(tmp_path) -> None:
    wac = _wac()
    wac.write("98-08-010")
    chapters, unlisted = listed_chapters(_state(tmp_path, wac))
    assert [c.chapter for c in chapters] == ["314-55", "314-01", "98-08"]
    assert unlisted == []
    first = chapters[0]
    assert first.resource_id == "wac-chapter:314-55"
    assert first.url.endswith("/WAC%20%20314%20-%2055%20%20CHAPTER/")
    assert first.list_fetched_at == "2026-12-29T08:03:00.000000Z"


def test_a_leftover_directory_is_no_chapter(tmp_path) -> None:
    wac = _wac()
    wac.leftovers = {"314-01"}
    chapters, _unlisted = listed_chapters(_state(tmp_path, wac))
    assert [c.chapter for c in chapters] == ["314-55"]


def test_no_index_is_said(tmp_path) -> None:
    assert listed_chapters(CodeState.load(RawStore(tmp_path, CODE.slug), CODE)) is None


def test_a_directorys_date_is_the_same_in_winter_and_in_summer(tmp_path) -> None:
    """The server prints July's change an hour early in December; nothing has moved."""
    wac = _wac()
    winter, _ = listed_chapters(_state(tmp_path / "w", wac))
    summer, _ = listed_chapters(_state(tmp_path / "s", wac, at=datetime(2027, 4, 1, 8, tzinfo=UTC)))
    assert winter[0].modified == summer[0].modified == datetime(2024, 7, 12, 8, 18)


def test_a_chapter_never_listed_is_new_then_quiet_until_its_date_moves(tmp_path) -> None:
    wac = _wac()
    state = _state(tmp_path, wac)
    chapter = listed_chapters(state)[0][0]
    assert why_list(state, chapter) == LIST_NEW
    _listed(state, chapter)
    assert why_list(state, chapter) is None
    wac.write("314-55-005", at=datetime(2026, 12, 30, 20, tzinfo=UTC))
    wac.hold_index(tmp_path, at=AT + timedelta(days=2))
    later = CodeState.load(RawStore(tmp_path, CODE.slug), CODE)
    _listed(later, chapter)
    assert why_list(later, listed_chapters(later)[0][0]) == LIST_MOVED


def test_a_publication_sweeps_every_chapter_once_its_titles_are_listed(
    tmp_path, monkeypatch
) -> None:
    wac = _wac()
    state = _state(tmp_path, wac)
    chapter = listed_chapters(state)[0][0]
    _listed(state, chapter, at="2026-12-28T09:00:00.000000Z")
    assert why_list(state, chapter) == LIST_SWEEP
    monkeypatch.setattr(plan_module, "PROVEN_DIRECTORY_DATES", frozenset({"wac"}))
    assert why_list(state, chapter) is None


def test_the_sweep_waits_for_a_title_listing_of_the_new_publication(tmp_path) -> None:
    state = _state(tmp_path, _wac())
    chapter = listed_chapters(state)[0][0]
    _listed(state, chapter)
    run = state.store.open_run()
    info = b"<SearchBase><CurrencyDate>January 6, 2027</CurrencyDate></SearchBase>"
    run.record("wac-publish", info, url="u", fetched_at=AT + timedelta(days=1))
    run.close()
    state = CodeState.load(state.store, CODE)
    _listed(state, chapter)
    assert state.anchor().at > chapter.list_fetched_at
    assert why_list(state, chapter) is None


def test_a_directory_answered_404_is_asked_until_it_answers(tmp_path) -> None:
    state = _state(tmp_path, _wac())
    chapter = listed_chapters(state)[0][0]
    for day in (29, 30, 31):
        _listed(state, chapter, status=ATTEMPT_ABSENT, at=f"2026-12-{day}T09:00:00.000000Z")
        assert why_list(state, chapter) == LIST_NEW


def test_a_real_files_listed_time_agrees_with_its_last_modified() -> None:
    """The recorded listings and pages (#762's audit): the time printed,
    read at the offset of the asking, is the page's ``Last-Modified`` to the minute."""
    for code, chapter, cite in (
        ("wac", "308-14", "308-14-200"),
        ("wac", "314-55", "314-55-083"),
        ("rcw", "43.24", "43.24.150"),
    ):
        listing = f"{code}_chapter_{re.sub('[-.]', '_', chapter)}_listing"
        entries = parse_listing(ocr_wire(listing), ocr_url(listing))
        entry = dict(chapter_contents(entries, code.upper(), chapter).sections)[cite]
        asked = datetime.strptime(ocr_header(listing, "date"), "%a, %d %b %Y %H:%M:%S GMT").replace(
            tzinfo=UTC
        )
        section = ListedSection.from_entry(code, chapter, cite, entry, asked.isoformat())
        recording = f"{code}_section_{re.sub('[-.]', '_', cite)}"
        assert section.url == ocr_recording(recording)["request"]["uri"]
        served = ocr_header(recording, "last-modified")
        assert reached(section.modified, served)
        assert not reached(section.modified + timedelta(minutes=1), served)


def test_a_listed_time_is_kept_as_the_sites_own() -> None:
    december, june = "2026-12-30T02:00:00.000000Z", "2027-06-30T02:00:00.000000Z"
    assert site_time("2024-07-12T07:18", december) == datetime(2024, 7, 12, 8, 18)
    assert site_time("2024-07-12T08:18", june) == datetime(2024, 7, 12, 8, 18)


def test_one_file_holds_every_version_of_an_rcw_section() -> None:
    """43.24.150 was amended twice in 2025: two rows in its digest, one file (#762's audit)."""
    body = ocr_wire("rcw_section_43_24_150")
    assert b"as amended by 2025 c 232" in body
    assert b"as amended by 2025 c 424" in body


def test_an_article_chapters_files_read_and_its_markers_do_not_count() -> None:
    listing = "rcw_chapter_62a_9a_listing"
    contents = chapter_contents(parse_listing(ocr_wire(listing), ocr_url(listing)), "RCW", "62A.9A")
    assert (len(contents.sections), contents.unread) == (149, ())
    assert contents.sections[0][0] == "62A.9A-101"
