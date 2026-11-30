"""person_initial_variants (#383): the pairs `person_name_collisions` cannot see.

Thin adapter over usa_wa_pipeline.conformed.namesakes.initial_variant_rows: a
roster-only entity against a WSL/PDC-keyed one, same surname, first given name
equal or an initial of the other, folds different. The rule, the pair-keyed
allowlist and its evidence live in the package beside their tests.

A python model for the collision gate's reason: the name half is
`identity_fold` and its tokens, Python in usa-wa-adapter-legislature, and
re-deriving them in SQL is the second implementation CR 155 consolidated away.

NOT published, but materialized: gated at zero, the table is empty on a clean
build and the hand-review work order on any other.
"""

from usa_wa_pipeline.conformed.namesakes import INITIAL_VARIANT_SCHEMA, initial_variant_rows
from usa_wa_pipeline.frames import typed_relation


def model(dbt, session):
    dbt.config(materialized="table")
    rows = initial_variant_rows(
        dbt.ref("persons").df().to_dict("records"),
        dbt.ref("person_crosswalk").df().to_dict("records"),
    )
    return typed_relation(session, rows, INITIAL_VARIANT_SCHEMA)
