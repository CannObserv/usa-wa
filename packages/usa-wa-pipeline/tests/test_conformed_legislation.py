"""The conformed legislation tier (#28): the five D1 datasets from staging + the registry."""

from usa_wa_pipeline.conformed import legislation


def test_a_version_s_natural_key_is_its_biennium_and_its_opaque_id() -> None:
    assert (
        legislation.bill_version_natural_key("2025-26", "ESHB 1000")
        == "usa_wa_legislature:2025-26:ESHB 1000"
    )
