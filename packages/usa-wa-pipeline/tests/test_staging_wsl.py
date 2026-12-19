"""Legislature staging row-builders (#306): raw store wires → natural-key rows.

The logic under the dbt Python models (docs/PIPELINE.md § TDD — models are thin
adapters over these). Parsers are injected; the real offline SOAP parse is the
adapter's contract, cassette-tested there.
"""

from datetime import datetime

from clearinghouse_core.rawstore import RawStore
from usa_wa_pipeline.staging import wsl

BIENNIUM = "2025-26"


def _store_with(tmp_path, resources: dict[str, bytes]) -> RawStore:
    store = RawStore(tmp_path, "usa_wa_legislature")
    run = store.open_run()
    for resource_id, body in resources.items():
        run.record(resource_id, body, url="u")
    run.close()
    return store


def test_committee_rows_from_latest_roster_wires(tmp_path) -> None:
    store = _store_with(
        tmp_path,
        {
            f"committees-roster:{BIENNIUM}": b"wire-a",
            "committees-roster:2023-24": b"wire-b",
            f"sponsors:{BIENNIUM}": b"ignored",
        },
    )

    def parse(wire: bytes):
        return {
            b"wire-a": [{"Id": 1, "Agency": "House", "Name": "Ag", "LongName": "Agriculture"}],
            b"wire-b": [{"Id": 9, "Agency": "Senate", "Name": "WM", "LongName": "Ways"}],
        }[wire]

    rows = wsl.committee_rows(store, parse=parse)
    assert {(r["biennium"], r["committee_id"]) for r in rows} == {
        (BIENNIUM, "1"),
        ("2023-24", "9"),
    }
    [row] = [r for r in rows if r["biennium"] == BIENNIUM]
    assert row["agency"] == "House"
    assert row["name"] == "Ag"
    assert row["long_name"] == "Agriculture"


def test_committee_rows_use_latest_wire_per_resource(tmp_path) -> None:
    """Two runs of the same biennium: only the newest wire is parsed."""
    store = _store_with(tmp_path, {f"committees-roster:{BIENNIUM}": b"old"})
    run = store.open_run()
    run.record(f"committees-roster:{BIENNIUM}", b"new", url="u")
    run.close()

    seen: list[bytes] = []

    def parse(wire: bytes):
        seen.append(wire)
        return []

    wsl.committee_rows(store, parse=parse)
    assert seen == [b"new"]


def test_sponsor_rows(tmp_path) -> None:
    store = _store_with(tmp_path, {f"sponsors:{BIENNIUM}": b"wire"})

    def parse(wire: bytes):
        return [
            {
                "Id": 27992,
                "Name": "Whitfield",
                "LongName": "Dana Whitfield",
                "Agency": "House",
                "Party": "D",
                "District": "14",
                "FirstName": "Dana",
                "LastName": "Whitfield",
            }
        ]

    [row] = wsl.sponsor_rows(store, parse=parse)
    assert row["biennium"] == BIENNIUM
    assert row["member_id"] == "27992"
    assert row["agency"] == "House"
    assert row["party"] == "D"
    assert row["district"] == "14"
    assert row["long_name"] == "Dana Whitfield"
    assert row["stub"] is False


#: ``GetSponsors``' name-blanked stub for a superseded or departed (member, chamber) tenure:
#: a real ``Id``, ``Name`` one space, ``LongName`` the bare title, the rest empty (#364, #755).
def _stub(member_id: int, agency: str = "Senate") -> dict:
    title = "Senator " if agency == "Senate" else "Representative "
    return {
        "Id": member_id,
        "Name": " ",
        "LongName": title,
        "Agency": agency,
        "Party": None,
        "District": None,
        "FirstName": None,
        "LastName": None,
    }


def _named(member_id: int, first: str, last: str, agency: str = "Senate") -> dict:
    return {
        "Id": member_id,
        "Name": f"{first} {last}",
        "LongName": f"Senator {last}",
        "Agency": agency,
        "Party": "D",
        "District": "42",
        "FirstName": first,
        "LastName": last,
    }


def test_a_name_blanked_listing_stages_flagged_a_stub(tmp_path) -> None:
    """#755: the stub stays (#364: staging keeps the wire's evidence) and says what it is. A
    chamber mover has two rows that biennium: the stub in the old chamber, named in the new."""
    store = _store_with(tmp_path, {"sponsors:2023-24": b"wire"})
    wire = [_stub(394), _stub(29108, "House"), _named(29108, "Sharon", "Shewmake")]
    rows = wsl.sponsor_rows(store, parse=lambda _: wire)
    assert [(r["member_id"], r["agency"], r["stub"]) for r in rows] == [
        ("394", "Senate", True),
        ("29108", "House", True),
        ("29108", "Senate", False),
    ]


def test_a_blank_first_or_last_name_alone_is_a_stub(tmp_path) -> None:
    """The adapter's ``is_person`` rule: a named legislator has both names, trimmed."""
    store = _store_with(tmp_path, {"sponsors:2023-24": b"wire"})
    wire = [_named(1, "Ann", "  "), _named(2, " ", "Lee"), _named(3, "Ann", "Lee")]
    rows = wsl.sponsor_rows(store, parse=lambda _: wire)
    assert [r["stub"] for r in rows] == [True, True, False]


def test_committee_member_rows_key_from_resource_id(tmp_path) -> None:
    rid = f"committee-members-hist:{BIENNIUM}:42:House:Agriculture"
    store = _store_with(
        tmp_path, {rid: b"wire", f"committee-members-hist:{BIENNIUM}:7:Senate:Ways": b""}
    )

    def parse(wire: bytes):
        return [{"Id": 100, "Name": "W.", "LongName": "Dana Whitfield"}] if wire else []

    rows = wsl.committee_member_rows(store, parse=parse)
    [row] = rows  # the empty wire (benign fault archive) contributes nothing
    assert row["biennium"] == BIENNIUM
    assert row["committee_id"] == "42"
    assert row["committee_agency"] == "House"
    assert row["committee_name"] == "Agriculture"
    assert row["member_id"] == "100"


def test_meeting_rows_flatten_committee_refs(tmp_path) -> None:
    store = _store_with(tmp_path, {"committee-meetings:2025-01-01:2026-12-31": b"wire"})

    def parse(wire: bytes):
        return [
            {
                "Agency": "Joint",
                "Committees": {"Committee": {"Id": 5, "Agency": "Joint", "Name": "JTC"}},
            },
            {
                "Agency": "House",
                "Committees": {"Committee": [{"Id": 6, "Agency": "House", "Name": "Ag"}]},
            },
            {"Agency": "Other", "Committees": None},
        ]

    rows = wsl.meeting_rows(store, parse=parse)
    assert {(r["committee_id"], r["committee_agency"]) for r in rows} == {
        ("5", "Joint"),
        ("6", "House"),
    }
    assert all(r["meeting_window"] == "2025-01-01:2026-12-31" for r in rows)


def _run(store: RawStore, when: str, resources: dict[str, bytes | None]) -> None:
    run = store.open_run(run_id=when)
    for resource_id, body in resources.items():
        run.record(
            resource_id,
            body,
            url="u",
            status="ok" if body is not None else "err",
            fetched_at=datetime.fromisoformat(when),
        )
    run.close()


def test_first_seen_keeps_each_members_earliest_listing_across_runs(tmp_path) -> None:
    """#600: the first-evidence date of a member-elect. Staging is latest-wire only,
    so this walks every manifest; an identical refetch never moves a date, and each
    distinct wire is parsed once."""
    store = RawStore(tmp_path, "usa_wa_legislature")
    _run(store, "2026-11-25T08:04:00+00:00", {"sponsors:2027-28": b"one"})
    _run(store, "2026-11-26T08:04:00+00:00", {"sponsors:2027-28": b"one"})  # unchanged
    _run(
        store,
        "2026-11-27T08:04:00+00:00",
        {"sponsors:2027-28": b"two", "committees-roster:2027-28": b"ignored"},
    )
    _run(store, "2026-11-28T08:04:00+00:00", {"sponsors:2027-28": None})  # an error
    parsed: list[bytes] = []

    def parse(wire: bytes):
        parsed.append(wire)
        return {b"one": [{"Id": 1}], b"two": [{"Id": 1}, {"Id": 35476}]}[wire]

    rows = wsl.first_seen_rows(store, parse=parse)
    assert sorted(parsed) == [b"one", b"two"]
    by_member = {r["member_id"]: r for r in rows}
    assert by_member["1"]["first_seen_at"] == "2026-11-25T08:04:00.000000Z"
    assert by_member["35476"]["first_seen_at"] == "2026-11-27T08:04:00.000000Z"
    assert by_member["35476"]["biennium"] == "2027-28"
    assert by_member["35476"]["first_sha256"] == store.put_object(b"two")[0]
    assert by_member["35476"]["resource_id"] == "sponsors:2027-28"
    assert by_member["35476"]["source"] == "usa_wa_legislature"
    assert set(rows[0]) == set(wsl.FIRST_SEEN_SCHEMA)


def test_first_seen_flags_a_member_the_biennium_never_names(tmp_path) -> None:
    """#755: first_seen has no chamber, so a mover's House stub and Senate listing are one
    row, named; a departed member's stub is the only sighting, and a stub."""
    store = RawStore(tmp_path, "usa_wa_legislature")
    _run(store, "2026-07-16T15:30:00+00:00", {"sponsors:2023-24": b"one"})
    wire = [_stub(394), _stub(29108, "House"), _named(29108, "Sharon", "Shewmake")]
    rows = wsl.first_seen_rows(store, parse=lambda _: wire)
    assert [(r["member_id"], r["stub"]) for r in rows] == [("29108", False), ("394", True)]


def test_a_stub_sighting_never_dates_a_named_listing(tmp_path) -> None:
    """A member-elect's first evidence is their first NAMED listing: a stub seen earlier is
    no listing (#755). None in the archive today; every mixed case is one wire."""
    store = RawStore(tmp_path, "usa_wa_legislature")
    _run(store, "2026-11-25T08:04:00+00:00", {"sponsors:2027-28": b"one"})
    _run(store, "2026-11-27T08:04:00+00:00", {"sponsors:2027-28": b"two"})
    wires = {b"one": [_stub(35476, "House")], b"two": [_named(35476, "Hillary", "Pham", "House")]}
    [row] = wsl.first_seen_rows(store, parse=wires.__getitem__)
    assert (row["first_seen_at"], row["stub"]) == ("2026-11-27T08:04:00.000000Z", False)
    assert row["first_sha256"] == store.put_object(b"two")[0]


# ---- committee officers (#650) --------------------------------------------------------


def _action(committee_id, hearing, *signers, agency="House", name="Judiciary"):
    return {
        "HearingDate": hearing,
        "Committee": {"Id": committee_id, "Agency": agency, "Name": name},
        "CommitteeRecommendations": {
            "CommitteeRecommendation": [
                {
                    "Signatures": {
                        "Signature": [
                            {"MemberId": member, "Name": signed, "Position": position}
                            for member, signed, position in signers
                        ]
                    }
                }
            ]
        },
    }


def _officer_rows(tmp_path, wires):
    """``wires``: resource suffix → list of actions; the fake parse returns them."""
    by_body = {f"w{i}".encode(): actions for i, actions in enumerate(wires.values())}
    store = _store_with(
        tmp_path,
        {
            f"committee-exec-actions:{suffix}": body
            for suffix, body in zip(wires, by_body, strict=True)
        },
    )
    return wsl.committee_officer_rows(store, parse=lambda wire: by_body.get(wire, []))


def test_committee_officer_rows_are_one_row_per_officer_biennium(tmp_path) -> None:
    """Every sighting of one (committee, member, title) in a biennium folds into one row:
    first and last sighting, how many signatures, and the wires that carry each end."""
    rows = _officer_rows(
        tmp_path,
        {
            f"{BIENNIUM}:1001": [
                _action(
                    902,
                    datetime(2025, 1, 20, 13, 30),
                    (2159, "Lantz", "Chair"),
                    (619, "Campbell", "Member"),
                )
            ],
            f"{BIENNIUM}:1002": [_action(902, datetime(2025, 3, 2, 8), (2159, "Lantz", "Chair"))],
            f"{BIENNIUM}:1003": [_action(902, datetime(2025, 2, 1, 8), (2159, "Lantz", "Chair"))],
        },
    )
    [row] = rows  # the plain member is no officer
    assert row["biennium"] == BIENNIUM
    assert (row["committee_id"], row["committee_agency"], row["committee_name"]) == (
        "902",
        "House",
        "Judiciary",
    )
    assert (row["member_id"], row["name"]) == ("2159", "Lantz")
    assert (row["officer_kind"], row["qualifier"], row["qualifier_slug"]) == (
        "committee-chair",
        None,
        None,
    )
    assert row["refusal"] is None
    assert row["first_sighted"].isoformat() == "2025-01-20"
    assert row["last_sighted"].isoformat() == "2025-03-02"
    assert row["signatures"] == 3
    assert row["resource_id"] == f"committee-exec-actions:{BIENNIUM}:1001"
    assert row["last_resource_id"] == f"committee-exec-actions:{BIENNIUM}:1002"
    assert row["source"] == "usa_wa_legislature"


def test_a_qualified_title_is_its_own_row_and_keeps_the_source_spelling(tmp_path) -> None:
    rows = _officer_rows(
        tmp_path,
        {
            f"{BIENNIUM}:5167": [
                _action(
                    4024,
                    datetime(2025, 3, 27),
                    (15809, "Stanford", "Vice Chair, Operating"),
                    (20732, "Trudeau", "Vice Chair,  Capital"),
                    agency="Senate",
                    name="Ways & Means",
                )
            ]
        },
    )
    assert sorted((r["member_id"], r["qualifier"], r["qualifier_slug"]) for r in rows) == [
        ("15809", "Operating", "operating"),
        ("20732", "Capital", "capital"),
    ]


def test_respellings_of_one_title_fold_into_one_row(tmp_path) -> None:
    """Case and spacing never split a title; the latest sighting's spelling is kept."""
    rows = _officer_rows(
        tmp_path,
        {
            f"{BIENNIUM}:1": [
                _action(4024, datetime(2025, 1, 30), (1, "A", "vice chair, operating"))
            ],
            f"{BIENNIUM}:2": [
                _action(4024, datetime(2025, 2, 9), (1, "A", "Vice Chair, Operating"))
            ],
        },
    )
    [row] = rows
    assert (row["position"], row["qualifier"], row["signatures"]) == (
        "Vice Chair, Operating",
        "Operating",
        2,
    )


def test_an_unrecognized_title_is_staged_with_its_refusal(tmp_path) -> None:
    """Refused, never guessed — and never dropped silently: the row stays, named."""
    rows = _officer_rows(
        tmp_path,
        {f"{BIENNIUM}:9": [_action(902, datetime(2025, 2, 1), (5, "Doe", "Co-Secretary"))]},
    )
    [row] = rows
    assert row["officer_kind"] is None
    assert row["refusal"] == "title_unrecognized"
    assert row["position"] == "Co-Secretary"


def test_an_undated_sighting_still_attests_the_title(tmp_path) -> None:
    rows = _officer_rows(
        tmp_path,
        {
            f"{BIENNIUM}:1": [_action(902, None, (5, "Doe", "Chair"))],
            f"{BIENNIUM}:2": [_action(902, datetime(2025, 2, 1), (5, "Doe", "Chair"))],
        },
    )
    [row] = rows
    assert row["signatures"] == 2
    assert row["first_sighted"].isoformat() == row["last_sighted"].isoformat() == "2025-02-01"


def test_officer_rows_read_only_exec_action_wires(tmp_path) -> None:
    store = _store_with(
        tmp_path,
        {
            f"committee-reported:{BIENNIUM}:2025-01-13:2025-04-27:902:House:Judiciary": b"list",
            f"committee-exec-actions:{BIENNIUM}:1": b"",
        },
    )
    seen = []
    wsl.committee_officer_rows(store, parse=lambda wire: seen.append(wire) or [])
    assert seen == [b""]


def test_wsl_s_null_hearing_date_is_no_date(tmp_path) -> None:
    """WSL renders a missing ``HearingDate`` as 0001-01-01 (Senate Ways & Means, 2009-10):
    no evidence of when, so it narrows nothing — never a sighting in year 1."""
    rows = _officer_rows(
        tmp_path,
        {
            f"{BIENNIUM}:1": [_action(456, datetime(1, 1, 1), (337, "Prentice", "Chair"))],
            f"{BIENNIUM}:2": [_action(456, datetime(2025, 2, 3), (337, "Prentice", "Chair"))],
        },
    )
    [row] = rows
    assert row["signatures"] == 2
    assert row["first_sighted"].isoformat() == "2025-02-03"
    assert row["resource_id"] == f"committee-exec-actions:{BIENNIUM}:2"


def test_a_co_chair_stages_qualified_by_its_prefix(tmp_path) -> None:
    rows = _officer_rows(
        tmp_path,
        {f"{BIENNIUM}:1": [_action(438, datetime(2025, 1, 21), (13199, "King", "Co-Chair"))]},
    )
    [row] = rows
    assert (row["officer_kind"], row["qualifier"], row["qualifier_slug"]) == (
        "committee-chair",
        "Co",
        "co",
    )
    assert row["membership_type"] == "principal" and row["refusal"] is None


def test_an_acting_chair_stages_acting_unless_it_also_signed_as_chair(tmp_path) -> None:
    """A member who signed both as Acting Chair and as Chair held the chair: one row, the
    principal holding — the acting one only where every sighting says acting."""
    acting = _officer_rows(
        tmp_path / "a",
        {
            f"{BIENNIUM}:1": [
                _action(27462, datetime(2025, 1, 26), (14208, "Angel", "Acting Chair"))
            ]
        },
    )
    assert [(r["officer_kind"], r["membership_type"]) for r in acting] == [
        ("committee-chair", "acting")
    ]
    both = _officer_rows(
        tmp_path / "b",
        {
            f"{BIENNIUM}:1": [
                _action(27462, datetime(2025, 1, 26), (14208, "Angel", "Acting Chair"))
            ],
            f"{BIENNIUM}:2": [_action(27462, datetime(2025, 2, 9), (14208, "Angel", "Chair"))],
        },
    )
    [row] = both
    assert (row["membership_type"], row["signatures"]) == ("principal", 2)


def test_a_cabinet_stages_as_no_officer_not_a_refusal(tmp_path) -> None:
    rows = _officer_rows(
        tmp_path,
        {
            f"{BIENNIUM}:1": [
                _action(456, datetime(2025, 2, 1), (17226, "Mullet", "Capital Budget Cabinet"))
            ]
        },
    )
    [row] = rows
    assert row["officer_kind"] is None
    assert row["refusal"] == "not_an_officer"
