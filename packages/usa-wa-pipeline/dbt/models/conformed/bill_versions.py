"""bill_versions (#28): one row per legislation version, with its registry ULID.

Thin binder over the pure, pytest-covered `usa_wa_pipeline.conformed.legislation`
(docs/PIPELINE.md § TDD policy). Reads the registry live, so it builds after the
registrar has minted (selectors.yml `conformed`).
"""

from clearinghouse_core.registry import KIND_BILL_VERSION, KIND_PERSON
from usa_wa_pipeline.conformed.legislation import BILL_VERSION_SCHEMA, bill_version_rows, records
from usa_wa_pipeline.conformed.spans import entity_index
from usa_wa_pipeline.frames import typed_relation
from usa_wa_pipeline.registry_read import crosswalk_frame


def model(dbt, session):
    dbt.config(materialized="table")
    rows, _counters = bill_version_rows(
        records(dbt.ref("stg_wsl_legislation")),
        records(dbt.ref("stg_wsl_bill_actions")),
        bill_versions=entity_index(crosswalk_frame(KIND_BILL_VERSION)),
        persons=entity_index(crosswalk_frame(KIND_PERSON)),
    )
    return typed_relation(session, rows, BILL_VERSION_SCHEMA)
