"""Every dbt Python model builds with its declared column types (#361).

The hermetic build reads empty sources, so every model in it is empty — which is
exactly the case duckdb's type inference gets wrong (an ``object`` column with
no values reads ``INTEGER``). If the empty build carries the declared types,
the types are the model's, not the rows'. A model that gains a column without
declaring it, or returns a bare frame again, goes red here rather than
resurfacing as a dbt test that cannot bind.
"""

import duckdb
import pytest

import usa_wa_pipeline
from usa_wa_pipeline.conformed import agendas as conformed_agendas
from usa_wa_pipeline.conformed import meetings as conformed_meetings
from usa_wa_pipeline.conformed import ocrfiles as conformed_ocrfiles
from usa_wa_pipeline.conformed.amendments import AMENDMENTS_SCHEMA
from usa_wa_pipeline.conformed.capacity import ROLE_PERIOD_SCHEMA
from usa_wa_pipeline.conformed.citations import CITATION_SCHEMA
from usa_wa_pipeline.conformed.documents import DOCUMENT_VERSION_SCHEMA
from usa_wa_pipeline.conformed.entities import ORG_SCHEMA, PERSON_SCHEMA
from usa_wa_pipeline.conformed.legislation import (
    BILL_ACTION_SCHEMA,
    BILL_COMPANION_SCHEMA,
    BILL_SCHEMA,
    BILL_SPONSORSHIP_SCHEMA,
    BILL_VERSION_SCHEMA,
)
from usa_wa_pipeline.conformed.lineage import CYCLE_SCHEMA, LINEAGE_SCHEMA
from usa_wa_pipeline.conformed.namesakes import (
    COLLISION_SCHEMA,
    INITIAL_VARIANT_SCHEMA,
    STALE_ENTRY_SCHEMA,
    STALE_NAMESAKE_SCHEMA,
)
from usa_wa_pipeline.conformed.published_chapters import GONE_SCHEMA
from usa_wa_pipeline.conformed.roles import ROLE_SCHEMA
from usa_wa_pipeline.conformed.spans import ASSIGNMENT_SCHEMA
from usa_wa_pipeline.conformed.winners import SEAT_WINNER_SCHEMA
from usa_wa_pipeline.matching.roster_wsl import LINK_SCHEMA
from usa_wa_pipeline.registry_read import CROSSWALK_SCHEMA
from usa_wa_pipeline.staging import agendas as staged_agendas
from usa_wa_pipeline.staging import meetings as staged_meetings
from usa_wa_pipeline.staging import ocrfiles as staged_ocrfiles
from usa_wa_pipeline.staging.amendments import (
    AMENDMENT_DOCUMENT_SCHEMA,
    AMENDMENT_SCHEMA,
    BILL_DOCUMENT_SCHEMA,
)
from usa_wa_pipeline.staging.bill_text import VERSION_SCHEMA
from usa_wa_pipeline.staging.caucus import CAUCUS_OFFICER_SCHEMA
from usa_wa_pipeline.staging.directory import DIRECTORY_OFFICER_SCHEMA
from usa_wa_pipeline.staging.fetches import FETCH_SCHEMA
from usa_wa_pipeline.staging.journal import JOURNAL_OFFICER_SCHEMA
from usa_wa_pipeline.staging.journal_presiding import PRESIDING_SCHEMA
from usa_wa_pipeline.staging.legislation import (
    ACTION_SCHEMA,
    BILL_SPONSOR_SCHEMA,
    COMPANION_SCHEMA,
    LEGISLATION_SCHEMA,
    LEGISLATION_TYPE_SCHEMA,
)
from usa_wa_pipeline.staging.pdc import WINNER_SCHEMA
from usa_wa_pipeline.staging.roster import ROSTER_OFFICER_SCHEMA, ROSTER_SCHEMA
from usa_wa_pipeline.staging.sos import ARCHIVE_HOUSE_SCHEMA, ELECTION_SCHEMA, RESULT_SCHEMA
from usa_wa_pipeline.staging.wsl import (
    COMMITTEE_MEMBER_SCHEMA,
    COMMITTEE_OFFICER_SCHEMA,
    COMMITTEE_SCHEMA,
    FIRST_SEEN_SCHEMA,
    MEETING_SCHEMA,
    SPONSOR_SCHEMA,
)

MODEL_SCHEMAS = {
    "stg_bill_text_versions": VERSION_SCHEMA,
    "stg_directory_committee_officers": DIRECTORY_OFFICER_SCHEMA,
    "stg_journal_committee_officers": JOURNAL_OFFICER_SCHEMA,
    "stg_journal_presiding_officers": PRESIDING_SCHEMA,
    "stg_caucus_committee_officers": CAUCUS_OFFICER_SCHEMA,
    "stg_pdc_winners": WINNER_SCHEMA,
    "stg_raw_fetches": FETCH_SCHEMA,
    "stg_roster_members": ROSTER_SCHEMA,
    "stg_roster_officers": ROSTER_OFFICER_SCHEMA,
    "stg_sos_archive_house": ARCHIVE_HOUSE_SCHEMA,
    "stg_sos_election": ELECTION_SCHEMA,
    "stg_sos_results": RESULT_SCHEMA,
    "stg_wsl_amendment_documents": AMENDMENT_DOCUMENT_SCHEMA,
    "stg_wsl_amendments": AMENDMENT_SCHEMA,
    "stg_wsl_bill_actions": ACTION_SCHEMA,
    "stg_wsl_bill_companions": COMPANION_SCHEMA,
    "stg_wsl_bill_documents": BILL_DOCUMENT_SCHEMA,
    "stg_wsl_bill_sponsors": BILL_SPONSOR_SCHEMA,
    "stg_wsl_committee_meeting_committees": staged_meetings.MEETING_COMMITTEE_SCHEMA,
    "stg_wsl_committee_meetings": staged_meetings.COMMITTEE_MEETING_SCHEMA,
    "stg_wsl_committee_members": COMMITTEE_MEMBER_SCHEMA,
    "stg_wsl_committee_officers": COMMITTEE_OFFICER_SCHEMA,
    "stg_wsl_committees": COMMITTEE_SCHEMA,
    "stg_wsl_first_seen": FIRST_SEEN_SCHEMA,
    "stg_wsl_legislation": LEGISLATION_SCHEMA,
    "stg_wsl_legislation_types": LEGISLATION_TYPE_SCHEMA,
    "stg_wsl_meeting_agenda_items": staged_agendas.AGENDA_ITEM_SCHEMA,
    "stg_wsl_meeting_agendas": staged_agendas.AGENDA_SCHEMA,
    "stg_wsl_meetings": MEETING_SCHEMA,
    "stg_wsl_sponsors": SPONSOR_SCHEMA,
    "match_roster_wsl": LINK_SCHEMA,
    "amendments": AMENDMENTS_SCHEMA,
    "assignments": ASSIGNMENT_SCHEMA,
    "bill_actions": BILL_ACTION_SCHEMA,
    "bill_companions": BILL_COMPANION_SCHEMA,
    "bill_sponsorships": BILL_SPONSORSHIP_SCHEMA,
    "bill_versions": BILL_VERSION_SCHEMA,
    "bills": BILL_SCHEMA,
    "citations": CITATION_SCHEMA,
    "committee_meeting_committees": conformed_meetings.MEETING_COMMITTEE_SCHEMA,
    "committee_meeting_agendas": conformed_agendas.AGENDA_SCHEMA,
    "committee_meeting_items": conformed_agendas.AGENDA_ITEM_SCHEMA,
    "committee_meetings": conformed_meetings.COMMITTEE_MEETING_SCHEMA,
    "legislative_document_versions": DOCUMENT_VERSION_SCHEMA,
    "org_crosswalk": CROSSWALK_SCHEMA,
    "organizations": ORG_SCHEMA,
    "org_lineage": LINEAGE_SCHEMA,
    "org_lineage_cycles": CYCLE_SCHEMA,
    "person_crosswalk": CROSSWALK_SCHEMA,
    "person_initial_variant_stale_entries": STALE_ENTRY_SCHEMA,
    "person_initial_variants": INITIAL_VARIANT_SCHEMA,
    "person_name_collisions": COLLISION_SCHEMA,
    "person_namesake_stale_entries": STALE_NAMESAKE_SCHEMA,
    "persons": PERSON_SCHEMA,
    "published_chapters_gone": GONE_SCHEMA,
    "roles": ROLE_SCHEMA,
    "role_periods": ROLE_PERIOD_SCHEMA,
    "seat_winners": SEAT_WINNER_SCHEMA,
    **{
        f"stg_{code}_{table}": schema
        for code in ("statute", "code")
        for table, schema in {
            "titles": staged_ocrfiles.TITLE_SCHEMA,
            "chapters": staged_ocrfiles.CHAPTER_SCHEMA,
            "sections": staged_ocrfiles.SECTION_SCHEMA,
            "publications": staged_ocrfiles.PUBLICATION_SCHEMA,
        }.items()
    },
    **{
        f"{code}_{table}": schema
        for code in ("statute", "code")
        for table, schema in {
            "titles": conformed_ocrfiles.TITLE_SCHEMA,
            "chapters": conformed_ocrfiles.CHAPTER_SCHEMA,
            "sections": conformed_ocrfiles.SECTION_SCHEMA,
        }.items()
    },
    "statute_publications": conformed_ocrfiles.STATUTE_PUBLICATION_SCHEMA,
    "code_publications": conformed_ocrfiles.CODE_PUBLICATION_SCHEMA,
}


def test_every_python_model_declares_a_schema() -> None:
    """The drift guard: a new Python model is covered, or this says which is not."""
    models = {path.stem for path in (usa_wa_pipeline.PROJECT_DIR / "models").rglob("*.py")}
    assert models == set(MODEL_SCHEMAS)


@pytest.mark.filterwarnings("ignore::DeprecationWarning")
@pytest.mark.parametrize("model", sorted(MODEL_SCHEMAS))
def test_the_empty_build_carries_the_declared_types(hermetic_build, model) -> None:
    con = duckdb.connect(str(hermetic_build))
    try:
        built = [(name, type_) for name, type_, *_ in con.execute(f'describe "{model}"').fetchall()]
    finally:
        con.close()
    assert built == list(MODEL_SCHEMAS[model].items())
