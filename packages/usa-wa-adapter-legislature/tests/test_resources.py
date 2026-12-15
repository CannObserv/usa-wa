"""The WSL archive's resource ids (#412): builders and parsers round-trip.

The two #649 ``CommitteeActionService`` keys lead with the biennium and end on the request's
own arguments, so epic #642's legislation build can read the same wires by (biennium, bill)
rather than fetch them again (the **For #641** note on CannObserv/usa-wa#641).
"""

from datetime import date

import pytest

from clearinghouse_core.rawstore import RESEARCH_RESOURCE_PREFIX
from usa_wa_adapter_legislature.meetings.windows import COMMITTEE_MEETINGS_RESOURCE_PREFIX
from usa_wa_adapter_legislature.resources import (
    COMMITTEE_EXEC_ACTIONS_RESOURCE_PREFIX,
    COMMITTEE_MEMBERS_HIST_RESOURCE_PREFIX,
    COMMITTEE_REPORTED_RESOURCE_PREFIX,
    COMMITTEES_RESOURCE_PREFIX,
    COMMITTEES_ROSTER_RESOURCE_PREFIX,
    SPONSORS_RESOURCE_PREFIX,
    committee_exec_actions_resource_id,
    committee_reported_resource_id,
    parse_committee_exec_actions_resource_id,
    parse_committee_reported_resource_id,
)


def test_exec_actions_id_is_biennium_then_bill() -> None:
    rid = committee_exec_actions_resource_id("2025-26", 5167)
    assert rid == "committee-exec-actions:2025-26:5167"
    assert parse_committee_exec_actions_resource_id(rid) == ("2025-26", 5167)


def test_reported_id_names_the_window_and_the_committee() -> None:
    rid = committee_reported_resource_id(
        "2025-26", date(2025, 1, 13), date(2026, 12, 31), "456", "Senate", "Ways & Means"
    )
    assert rid == "committee-reported:2025-26:2025-01-13:2026-12-31:456:Senate:Ways & Means"
    assert parse_committee_reported_resource_id(rid) == (
        "2025-26",
        date(2025, 1, 13),
        date(2026, 12, 31),
        "456",
        "Senate",
        "Ways & Means",
    )


def test_a_colon_in_a_committee_name_round_trips() -> None:
    rid = committee_reported_resource_id(
        "2003-04", date(2003, 1, 13), date(2004, 12, 31), "1", "House", "A: B"
    )
    assert parse_committee_reported_resource_id(rid)[-1] == "A: B"


@pytest.mark.parametrize(
    "parse", [parse_committee_exec_actions_resource_id, parse_committee_reported_resource_id]
)
def test_a_foreign_id_is_refused(parse) -> None:
    with pytest.raises(ValueError):
        parse("committees-roster:2025-26")


def test_no_prefix_is_a_prefix_of_another() -> None:
    """Staging selects wires by ``startswith`` (``staging.common``): a new prefix that began
    with an old one would leak its wires into that model, and change a published dataset."""
    prefixes = [
        COMMITTEES_RESOURCE_PREFIX,
        COMMITTEES_ROSTER_RESOURCE_PREFIX,
        SPONSORS_RESOURCE_PREFIX,
        COMMITTEE_MEMBERS_HIST_RESOURCE_PREFIX,
        COMMITTEE_MEETINGS_RESOURCE_PREFIX,
        COMMITTEE_EXEC_ACTIONS_RESOURCE_PREFIX,
        COMMITTEE_REPORTED_RESOURCE_PREFIX,
        # #728: imported research recordings share this slug and must stay out of every model.
        RESEARCH_RESOURCE_PREFIX,
    ]
    for a in prefixes:
        for b in prefixes:
            assert a == b or not b.startswith(a), (a, b)
