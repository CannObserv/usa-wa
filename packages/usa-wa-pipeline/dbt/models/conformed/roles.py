"""roles (#309): the seat/slot dimension the assignments point at.

Thin binder over the pure, pytest-covered `usa_wa_pipeline.conformed.roles`
(docs/PIPELINE.md § TDD policy). Every key function is imported unchanged from
the adapter and the WA vocabulary — a role key is structural, so it needs no
registry; only the organization it belongs to is registry-joined.
"""

from clearinghouse_core.registry import KIND_ORG, KIND_ROLE
from usa_wa_pipeline.conformed.adopted import adopt_officers
from usa_wa_pipeline.conformed.listed import list_officers
from usa_wa_pipeline.conformed.projected import projected_qualifiers
from usa_wa_pipeline.conformed.roles import ROLE_SCHEMA, officer_qualifiers, role_rows
from usa_wa_pipeline.conformed.spans import entity_index
from usa_wa_pipeline.frames import typed_relation
from usa_wa_pipeline.registry_read import crosswalk_frame


def model(dbt, session):
    dbt.config(materialized="table")
    sponsors = dbt.ref("stg_wsl_sponsors").df().to_dict("records")
    committees = dbt.ref("stg_wsl_committees").df().to_dict("records")
    # Two crosswalks: the role's own ULID (#313) and the org it sits in. The
    # role one is keyed on `role_key`, which the seed carried across from
    # `canonical.roles` so PM's 312 anchors stay valid.
    rows, _counters = role_rows(
        dbt.ref("assignments").df().to_dict("records"),
        entity_index(crosswalk_frame(KIND_ORG)),
        entity_index(crosswalk_frame(KIND_ROLE)),
        # #650: a qualified officer role shows the qualifier as WSL prints it; #675: one
        # only a day-one Journal names, as the Journal prints it; #678: one only a directory
        # names, as the edition prints it
        qualifiers={
            # #676: a qualified projected role shows the qualifier as the caucus prints it
            **projected_qualifiers(
                dbt.ref("stg_caucus_committee_officers").df().to_dict("records"),
                committees=committees,
            ),
            **officer_qualifiers(
                dbt.ref("stg_wsl_committee_officers").df().to_dict("records"),
                adopted=adopt_officers(
                    dbt.ref("stg_journal_committee_officers").df().to_dict("records"),
                    sponsors=sponsors,
                    committees=committees,
                ),
                listed=list_officers(
                    dbt.ref("stg_directory_committee_officers").df().to_dict("records"),
                    sponsors=sponsors,
                    committees=committees,
                ),
            ),
        },
    )
    # `district` is null for party/committee roles, and a plain int64 column
    # cannot hold that — pandas widens to float64, and without the declared
    # BIGINT the published CSV would read "10.0" for LD 10.
    return typed_relation(session, rows, ROLE_SCHEMA)
