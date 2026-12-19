"""#755: the one screen every pipeline reader of a WSL sponsor listing applies."""

import numpy as np
import pandas as pd

from usa_wa_pipeline.stubs import is_stub, named, named_frame, stubs_by_biennium


def test_a_row_flagged_stub_is_a_stub() -> None:
    assert is_stub({"member_id": "394", "stub": True})


def test_a_dbt_frame_flag_screens_as_its_python_twin() -> None:
    """``.df().to_dict("records")`` hands back ``numpy.bool_``, never ``bool``."""
    assert is_stub({"stub": np.True_})
    assert not is_stub({"stub": np.False_})


def test_an_unflagged_row_is_named() -> None:
    """The flag is the rule, never a blank name: a fixture without the column, or a null the
    staging ``not_null`` test already refuses, is a named row."""
    assert not is_stub({"member_id": "394", "stub": False})
    assert not is_stub({"member_id": "394"})
    assert not is_stub({"member_id": "394", "stub": None})
    assert not is_stub({"member_id": "394", "stub": float("nan")})


def test_named_keeps_the_named_rows_in_order() -> None:
    rows = [{"m": "1"}, {"m": "2", "stub": True}, {"m": "3", "stub": False}]
    assert named(rows) == [{"m": "1"}, {"m": "3", "stub": False}]


def test_named_frame_screens_a_frame_and_passes_one_without_the_column() -> None:
    frame = pd.DataFrame({"m": ["1", "2"], "stub": [False, True]})
    assert named_frame(frame)["m"].tolist() == ["1"]
    bare = pd.DataFrame({"m": ["1"]})
    assert named_frame(bare)["m"].tolist() == ["1"]


def test_stubs_by_biennium_counts_flagged_rows_in_biennium_order() -> None:
    rows = [
        {"biennium": "2025-26", "stub": True},
        {"biennium": "2023-24", "stub": np.True_},
        {"biennium": "2023-24", "stub": True},
        {"biennium": "2021-22", "stub": False},
    ]
    counts = stubs_by_biennium(rows)
    assert counts == {"2023-24": 2, "2025-26": 1}
    assert list(counts) == ["2023-24", "2025-26"]
