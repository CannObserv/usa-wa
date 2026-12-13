"""stg_caucus_committee_officers: each caucus proposal revision → its proposed officers (#676)."""

from __future__ import annotations

from datetime import UTC, date, datetime
from pathlib import Path

import yaml

from clearinghouse_core.rawstore import RawStore
from usa_wa_adapter_legislature.caucus.coverage import HDC, SDC
from usa_wa_adapter_legislature.caucus.proposals import ProposedOfficer
from usa_wa_pipeline.staging import caucus

PROJECT_DIR = Path(__file__).resolve().parents[1] / "dbt"

_SLATE = "coc:2027-28:2026-12-07:7704e150407a:email/b60ee96c3e91cfd6"
_POST = "coc:2027-28:2026-12-08:ccb3ba687ad3:blog/2026/12/07/rep-stonier-to-chair-education"
_PDF = "coc:2027-28:2026-12-01:39866ab3cefc:wp-content/uploads/2026/11/Membership2027.pdf"


def _store(root: Path, slug: str, wires: dict[str, bytes]) -> RawStore:
    store = RawStore(root, slug)
    for minute, (resource_id, wire) in enumerate(wires.items()):
        run = store.open_run()
        run.record(
            resource_id, wire, url="u", fetched_at=datetime(2026, 12, 9, 9, minute, tzinfo=UTC)
        )
        run.close()
    return store


def _officer(committee: str, name: str, position: str = "Chair", **kw) -> ProposedOfficer:
    kind = {"Chair": "committee-chair", "Vice Chair": "committee-vice-chair"}.get(position)
    return ProposedOfficer(
        committee_name=committee,
        printed_name=name,
        position=position,
        officer_kind=kind,
        surname=name.split()[-1],
        **kw,
    )


_READINGS = {
    b"slate": [
        _officer("Education", "Monica Stonier", first_name="Monica", honorific="Rep."),
        _officer(
            "Education",
            "David Berg",
            "Vice Chair",
            first_name="David",
            honorific="Rep.-elect",
            member_elect=True,
            party="D",
            city="Puyallup",
        ),
    ],
    b"post": [],
    b"pdf": [_officer("Ways & Means", "Robinson")],
}


def _rows(tmp_path, hdc=None, sdc=None):
    stores = [
        (HDC, _store(tmp_path, HDC.slug, hdc or {})),
        (SDC, _store(tmp_path, SDC.slug, sdc or {})),
    ]
    return caucus.caucus_officer_rows(stores, read=_READINGS.__getitem__)


def test_an_empty_store_stages_nothing(tmp_path):
    assert _rows(tmp_path) == []


def test_each_officer_stages_with_its_revision_and_caucus(tmp_path):
    rows = _rows(tmp_path, hdc={_SLATE: b"slate"})
    assert [(r["printed_name"], r["officer_kind"]) for r in rows] == [
        ("Monica Stonier", "committee-chair"),
        ("David Berg", "committee-vice-chair"),
    ]
    berg = rows[1]
    assert {k: berg[k] for k in ("caucus", "chamber", "biennium", "seen_on", "document")} == {
        "caucus": "hdc",
        "chamber": "House",
        "biennium": "2027-28",
        "seen_on": date(2026, 12, 7),
        "document": "email/b60ee96c3e91cfd6",
    }
    assert (berg["first_name"], berg["surname"], berg["member_elect"], berg["city"]) == (
        "David",
        "Berg",
        True,
        "Puyallup",
    )
    assert (berg["source"], berg["resource_id"]) == (HDC.slug, _SLATE)
    assert set(berg) == set(caucus.CAUCUS_OFFICER_COLUMNS)


def test_a_document_that_reads_no_officer_stages_nothing(tmp_path):
    """A per-member announcement is prose: no revision of the proposal."""
    assert _rows(tmp_path, hdc={_POST: b"post"}) == []


def test_every_caucus_is_read_and_ordered_by_caucus_then_revision(tmp_path):
    rows = _rows(tmp_path, hdc={_SLATE: b"slate"}, sdc={_PDF: b"pdf"})
    assert [(r["caucus"], r["chamber"], r["printed_name"]) for r in rows] == [
        ("hdc", "House", "Monica Stonier"),
        ("hdc", "House", "David Berg"),
        ("sdc", "Senate", "Robinson"),
    ]


def test_a_resource_of_another_shape_is_passed_over(tmp_path):
    assert _rows(tmp_path, hdc={"committees:2027-28": b"slate"}) == []


def test_a_name_printed_twice_under_one_title_is_refused_each_time(tmp_path):
    """A doubled line would break the model's key and abort the nightly."""
    twice = [
        _officer("Rules", "A Smith"),
        _officer("Rules", "A Smith"),
        _officer("Rules", "B Jones"),
    ]
    stores = [(HDC, _store(tmp_path, HDC.slug, {_SLATE: b"twice"}))]
    rows = caucus.caucus_officer_rows(stores, read={b"twice": twice}.__getitem__)
    assert [(r["printed_name"], r["refusal"]) for r in rows] == [
        ("A Smith", caucus.REFUSAL_LISTED_TWICE),
        ("A Smith", caucus.REFUSAL_LISTED_TWICE),
        ("B Jones", None),
    ]


def test_dbt_accepts_exactly_the_refusals_staging_can_write():
    schema = yaml.safe_load((PROJECT_DIR / "models" / "staging" / "schema.yml").read_text())
    [model] = [m for m in schema["models"] if m["name"] == "stg_caucus_committee_officers"]
    [column] = [c for c in model["columns"] if c["name"] == "refusal"]
    [test] = column["data_tests"]
    assert set(test["accepted_values"]["arguments"]["values"]) == set(caucus.REFUSALS)
