"""The span build's staging inputs, read back from the built duckdb (#412 PR B, #655).

One read seam for the two jobs that rebuild the span families outside dbt — the
registrar (role keys) and ``registry_coverage`` (the gate) — so both rebuild what
the ``assignments`` model built.
"""

from staging_fakes import roster_row, sponsor_row, write_staging_db

import usa_wa_pipeline
from usa_wa_pipeline.staging_read import STAGING_INPUTS, load_staging


def test_load_staging_reads_the_tables_the_assignments_model_reads(tmp_path):
    db_path = write_staging_db(
        str(tmp_path / "pipeline.duckdb"), sponsors=[sponsor_row()], roster=[roster_row()]
    )
    staging = load_staging(db_path)
    assert set(staging) == set(STAGING_INPUTS)
    assert [row["member_id"] for row in staging["sponsors"]] == ["100"]
    assert [row["name"] for row in staging["roster"]] == ["Wilbur Cranston"]
    assert staging["committee_members"] == []
    # #650: the officer family's two inputs, empty in a build with no CAS wires
    assert staging["committee_officers"] == [] and staging["committees"] == []
    # #675: the day-one Journals' adoptions, empty with no Journal archived
    assert staging["journal_officers"] == []
    # #678: the directories' listings, empty with no edition archived
    assert staging["directory_officers"] == []
    # #479: the Presidents of the Senate, empty with no roster archived
    assert staging["roster_officers"] == []
    # #695: the day-one Journals' presiding Presidents, empty with no Journal archived
    assert staging["journal_presiding"] == []
    # #676: the caucus proposals' projected officers, empty with no proposal archived
    assert staging["caucus_officers"] == []


def test_the_staging_inputs_are_the_models_the_assignments_model_refs():
    """Same tables as the model, so a rebuild rebuilds what the build built."""
    model = (usa_wa_pipeline.PROJECT_DIR / "models" / "conformed" / "assignments.py").read_text()
    for table in STAGING_INPUTS.values():
        assert f'dbt.ref("{table}")' in model
