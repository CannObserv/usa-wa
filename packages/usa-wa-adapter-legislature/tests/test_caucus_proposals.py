"""The caucus Committee-on-Committees proposals' pure readers (#676)."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml
from caucus_email_fakes import govdelivery_message

from clearinghouse_domain_legislative.membership_types import MEMBERSHIP_PRINCIPAL
from clearinghouse_domain_legislative.span_kinds import (
    KIND_COMMITTEE_CHAIR,
    KIND_COMMITTEE_RANKING_MEMBER,
    KIND_COMMITTEE_VICE_CHAIR,
)
from usa_wa_adapter_legislature.caucus.proposals import (
    REFUSAL_LINE_UNPLACED,
    REFUSAL_TITLE_UNRECOGNIZED,
    ProposedOfficer,
    committee_name,
    read_proposal,
    slate_officers,
    table_officers,
)

REPO = Path(__file__).resolve().parents[3]
CASSETTE = REPO / "docs/research/cassettes/643/sdc_committee_membership_2027_pdf.yaml"

#: The House Democrats' 2027-28 slate's shape (site post and email alike, 2026-12-07): a
#: committee line, then one line per officer. Trimmed to four committees.
SLATE_HTML = """<html><body><nav><a href="/">Home</a></nav>
<div class="entry-content">
<p>OLYMPIA &#8211; House Democrats have confirmed committee chairs and vice chairs.</p>
<p>There are a total of 18 House committees. The committee names and their respective chairs
and vice chairs for 2027 &#8211; 2028 are:</p>
<p><strong>Agriculture &amp; Natural Resources Committee</strong><br>
Rep. Adison Richards (D-Gig Harbor), Chair<br>
Rep. Adam Bernbaum (D-Port Angeles), Vice Chair<br>
Rep.-elect Diana Perez (D-Vancouver), Vice Chair</p>
<p><strong>Early Learning &amp; Human Services</strong><br>
Rep. Steve Bergquist (D-Renton), Chair<br>
Rep.-elect Renee Hernandez Greenfield (D-Port Orchard), Vice Chair</p>
<p><strong>Rules</strong><br>
Speaker Laurie Jinkins (D-Tacoma), Chair</p>
<p><strong>Transportation</strong><br>
Rep. Jake Fey (D-Tacoma), Chair<br>
Rep. Julia Reed (D-Seattle), Floor Captain</p>
<p>The 2027 legislative session commences on Monday, January 11, 2027.</p>
</div><footer>Rep. Nobody</footer></body></html>"""


def _officer(rows: list[ProposedOfficer], printed: str) -> ProposedOfficer:
    (row,) = [r for r in rows if r.printed_name == printed]
    return row


@pytest.fixture(scope="module")
def sdc_2027() -> list[ProposedOfficer]:
    """The Senate Democrats' 2027 proposal, read from the #643 cassette's bytes."""
    cassette = yaml.safe_load(CASSETTE.read_text())
    return read_proposal(cassette["interactions"][0]["response"]["body"]["string"])


class TestSlate:
    def test_each_officer_line_is_read_under_the_committee_line_before_it(self) -> None:
        rows = read_proposal(SLATE_HTML.encode())
        assert [(r.committee_name, r.printed_name) for r in rows][:4] == [
            ("Agriculture & Natural Resources", "Adison Richards"),
            ("Agriculture & Natural Resources", "Adam Bernbaum"),
            ("Agriculture & Natural Resources", "Diana Perez"),
            ("Early Learning & Human Services", "Steve Bergquist"),
        ]
        assert len(rows) == 8

    def test_a_line_is_split_into_honorific_first_name_surname_party_city_and_title(
        self,
    ) -> None:
        row = _officer(read_proposal(SLATE_HTML.encode()), "Renee Hernandez Greenfield")
        assert row.honorific == "Rep.-elect"
        assert row.member_elect is True
        assert (row.first_name, row.surname, row.initials) == (
            "Renee",
            "Hernandez Greenfield",
            None,
        )
        assert (row.party, row.city) == ("D", "Port Orchard")
        assert (row.position, row.officer_kind) == ("Vice Chair", KIND_COMMITTEE_VICE_CHAIR)
        assert row.membership_type == MEMBERSHIP_PRINCIPAL
        assert row.refusal is None

    def test_the_speaker_is_read_as_the_printed_chair(self) -> None:
        """Rules is chaired by the Speaker (#676): the chair is projected; the Speaker's own
        office is #231's, so the honorific is kept and nothing more is made of it."""
        row = _officer(read_proposal(SLATE_HTML.encode()), "Laurie Jinkins")
        assert (row.committee_name, row.honorific, row.member_elect) == ("Rules", "Speaker", False)
        assert (row.first_name, row.surname, row.officer_kind) == (
            "Laurie",
            "Jinkins",
            KIND_COMMITTEE_CHAIR,
        )

    def test_a_title_outside_the_officer_vocabulary_is_refused_and_named(self) -> None:
        row = _officer(read_proposal(SLATE_HTML.encode()), "Julia Reed")
        assert row.refusal == REFUSAL_TITLE_UNRECOGNIZED
        assert (row.position, row.officer_kind) == ("Floor Captain", None)

    def test_the_email_copy_reads_as_its_html_body(self) -> None:
        email = govdelivery_message(body_html=SLATE_HTML)
        assert read_proposal(email) == read_proposal(SLATE_HTML.encode())

    def test_a_per_member_announcement_is_no_slate(self) -> None:
        post = (
            "<p>OLYMPIA &#8211; Rep. Mari Leavitt (D-University Place) has been selected by "
            "her colleagues to chair the House State, Tribal &amp; Veterans&#8217; Affairs "
            "Committee for the 2027-28 legislative biennium.</p>"
        )
        assert read_proposal(post.encode()) == []

    def test_prose_naming_a_member_in_the_row_shape_is_no_row(self) -> None:
        """The Ortiz-Self post (2026-12-07) prints ``…, Rep. Lillian Ortiz-Self (D-Mukilteo),
        will serve as the new chair …`` on one line: an officer line opens with an honorific."""
        post = (
            "<h1>Ortiz-Self to Chair House Labor &amp; Workplace Standards Committee</h1>"
            "<p>OLYMPIA &#8211; Former Majority Caucus Chair, Rep. Lillian Ortiz-Self "
            "(D-Mukilteo), will serve as the new chair of the Labor &amp; Workplace Standards "
            "Committee.</p>"
        )
        assert read_proposal(post.encode()) == []

    def test_a_member_line_is_no_officer(self) -> None:
        rows = slate_officers(["Finance", "Rep. A B (D-X), Chair", "Rep. C D (D-Y), Member"])
        assert [r.printed_name for r in rows] == ["A B"]


class TestTable:
    def test_the_2027_proposal_reads_every_officer(self, sdc_2027) -> None:
        """14 committees; 14 chairs (Rules' is the Lt. Governor) and 19 vice chairs."""
        assert len({r.committee_name for r in sdc_2027}) == 14
        kinds = [r.officer_kind for r in sdc_2027]
        assert (kinds.count(KIND_COMMITTEE_CHAIR), kinds.count(KIND_COMMITTEE_VICE_CHAIR)) == (
            14,
            19,
        )
        assert all(r.refusal is None for r in sdc_2027)

    def test_a_committee_line_drops_its_size_note(self, sdc_2027) -> None:
        names = {r.committee_name for r in sdc_2027}
        assert "Housing & Local Government" in names
        assert "Business, Trade & Economic Development" in names

    def test_a_slash_qualifies_the_title(self, sdc_2027) -> None:
        row = _officer(sdc_2027, "Lovelett")
        assert (row.officer_kind, row.qualifier, row.qualifier_slug) == (
            KIND_COMMITTEE_VICE_CHAIR,
            "Local Government",
            "local-government",
        )
        assert _officer(sdc_2027, "Stanford").qualifier_slug == "operating"

    def test_a_printed_initial_is_kept_apart_from_the_surname(self, sdc_2027) -> None:
        rows = [r for r in sdc_2027 if r.surname == "Wilson"]
        assert {(r.printed_name, r.initials, r.first_name) for r in rows} == {
            ("Wilson, C.", "C", None)
        }

    def test_the_rules_chair_is_read_as_printed(self, sdc_2027) -> None:
        (row,) = [
            r
            for r in sdc_2027
            if r.committee_name == "Rules" and r.officer_kind == KIND_COMMITTEE_CHAIR
        ]
        assert row.printed_name == "Lt. Governor"

    def test_a_line_inside_a_block_that_reads_as_no_row_is_refused(self) -> None:
        rows = table_officers(
            [
                "Committee on Committees Proposal",
                "Finance (Current size: 9 - 5/4)",
                "Member Position",
                "Smith Chair",
                "Jones Floor Captain",
                "Brown Ranking Member",
            ]
        )
        assert [(r.printed_name, r.refusal) for r in rows] == [
            ("Smith", None),
            ("Jones Floor Captain", REFUSAL_LINE_UNPLACED),
            ("Brown", None),
        ]
        assert rows[2].officer_kind == KIND_COMMITTEE_RANKING_MEMBER


@pytest.mark.parametrize(
    ("printed", "name"),
    [
        ("Agriculture & Natural Resources Committee", "Agriculture & Natural Resources"),
        ("Labor & Commerce (Current size: 9 - 5/4) – new size: 7 - 4/3", "Labor & Commerce"),
        ("  Rules  ", "Rules"),
    ],
)
def test_a_committee_line_is_read_to_its_name(printed: str, name: str) -> None:
    assert committee_name(printed) == name
