"""Every published dataset's declared contract matches the one it would publish (#385).

`publish.py` declares, per dataset, a history of `ContractRelease`es — a version,
the ordered column list it describes, and why it exists. This builds the dbt
project hermetically and checks the current release against the shape the build
actually produces.

Its value is the failure mode, not the pass: change a published model's columns
and this goes red, and the only way to green it is appending a new release — so
the bump falls out of the mechanism rather than depending on a reviewer noticing
one was owed.

**Names, not types.** The declaration carries names and order, which this tier
observes exactly — verified against the live build: on 2026-09-18 all sixteen
datasets agreed column-for-column. Types are declared on the models themselves
and pinned by `test_model_schemas` (#361); an unbumped type change is the
publisher's own gate's to catch, against what was last published.
"""

import duckdb
import pytest
import yaml

import usa_wa_pipeline
from clearinghouse_domain_legislative.boundary_basis import BOUNDARY_BASES, START_BASES
from clearinghouse_domain_legislative.membership_types import MEMBERSHIP_TYPES
from clearinghouse_domain_legislative.span_kinds import (
    ELECT_KINDS,
    KIND_COMMITTEE,
    KIND_HOUSE,
    KIND_HOUSE_ELECT,
    KIND_PARTY,
    KIND_PRESIDENT,
    KIND_SENATE,
    OFFICER_KINDS,
    PROJECTED_OFFICER_KINDS,
)
from usa_wa_pipeline.conformed.amendments import SPONSOR_RESOLUTIONS
from usa_wa_pipeline.conformed.capacity import MAX_HOLDERS_BASES
from usa_wa_pipeline.conformed.documents import DOCUMENT_CLASSES, DOCUMENT_VERSION_SCHEMA
from usa_wa_pipeline.conformed.legislation import (
    BILL_NAMESPACES,
    SPONSOR_KINDS,
    SPONSOR_OBSERVATIONS,
    SPONSOR_TYPES,
)
from usa_wa_pipeline.conformed.ocrfiles import (
    CHAPTER_SCHEMA,
    CODE_PUBLICATION_SCHEMA,
    SECTION_SCHEMA,
    STATUTE_PUBLICATION_SCHEMA,
    TITLE_SCHEMA,
)
from usa_wa_pipeline.conformed.roles import OFFICER_ROLES
from usa_wa_pipeline.publish import PUBLISHED_DATASETS
from usa_wa_pipeline.staging.caucus import CAUCUS_OFFICER_SCHEMA
from usa_wa_pipeline.staging.directory import DIRECTORY_OFFICER_SCHEMA
from usa_wa_pipeline.staging.journal import JOURNAL_OFFICER_SCHEMA


@pytest.fixture(scope="module")
def built_columns(hermetic_build):
    """Every published dataset's column list, as the build produces it.

    A dataset the build does not produce maps to ``None`` rather than raising
    (CR 2). Raising here would end every test in this module in fixture setup,
    so the one test whose subject IS the missing dataset could never report its
    name — the failure would read as an opaque `CatalogException` in whichever
    test happened to run first.
    """
    con = duckdb.connect(str(hermetic_build))
    try:
        built = {}
        for dataset in PUBLISHED_DATASETS:
            try:
                rows = con.execute(f'describe "{dataset.name}"').fetchall()
            except duckdb.CatalogException:
                built[dataset.name] = None
            else:
                built[dataset.name] = tuple(col[0] for col in rows)
        return built
    finally:
        con.close()


@pytest.mark.filterwarnings("ignore::DeprecationWarning")
def test_every_declared_contract_matches_the_build(built_columns) -> None:
    """The drift check, and the reason the version means anything.

    A red here says a published dataset's shape moved while its
    `PUBLISHED_DATASETS` entry stood still. The fix is never to edit the standing
    release: append a new `ContractRelease` carrying the next version and the
    columns printed below, so the history stays a log of what was published.
    """
    drifted = {
        dataset.name: (dataset.schema_version, dataset.columns, built_columns[dataset.name])
        for dataset in PUBLISHED_DATASETS
        if built_columns[dataset.name] is not None
        and dataset.columns != built_columns[dataset.name]
    }
    assert not drifted, "declared contract ≠ built contract:\n" + "\n".join(
        f"  {name} (declared at {version})\n    declared: {declared}\n    built:    {actual}"
        for name, (version, declared, actual) in drifted.items()
    )


@pytest.mark.filterwarnings("ignore::DeprecationWarning")
def test_every_published_dataset_is_in_the_build(built_columns) -> None:
    """A dataset the build does not produce refuses the whole nightly publish
    (`table missing from the build`). Catching that here makes it a red test
    rather than a wedged timer and an operator email."""
    missing = [name for name, columns in built_columns.items() if columns is None]
    assert not missing, f"published but not built: {missing}"


def test_a_dataset_declares_at_least_one_release() -> None:
    """A dataset with no release has no version to publish. Cheap, and it fails
    without paying for the build fixture."""
    for dataset in PUBLISHED_DATASETS:
        assert dataset.releases, f"{dataset.name}: no ContractRelease declared"
        assert dataset.columns, f"{dataset.name}: declares no columns"


def test_release_histories_are_append_only_in_version_order() -> None:
    """A history is a log, so it reads forward. Versions strictly increase, and
    no version is declared twice — a repeated number would mean two different
    contracts published under one, which is the defect #385 filed."""
    for dataset in PUBLISHED_DATASETS:
        versions = [release.version for release in dataset.releases]
        parsed = [tuple(int(part) for part in v.split(".")) for v in versions]
        assert parsed == sorted(parsed), f"{dataset.name}: releases out of order: {versions}"
        assert len(set(versions)) == len(versions), f"{dataset.name}: duplicate version: {versions}"


def test_every_release_explains_itself() -> None:
    """The note is why the number moved, kept beside the number. A changelog
    living anywhere else drifts from the entries it describes — which is how the
    catalog-wide log #385 replaced managed to be accurate and useless at once."""
    for dataset in PUBLISHED_DATASETS:
        for release in dataset.releases:
            assert release.note.strip(), f"{dataset.name} {release.version}: no note"


def test_the_transition_froze_each_dataset_at_the_version_it_was_publishing() -> None:
    """#385's transition: freeze in place, do not renumber.

    These are the values the live catalog carried on 2026-09-18, the day before
    per-dataset versions landed. Resetting them to a clean 1.0.0 would DOWNGRADE
    four datasets on the wire and refuse for the consumer who had just re-pinned
    to major 2; renumbering everything up to 2.0.0 would assert a major change
    for twelve datasets that had none, which is the sin #385 filed. So the
    starting values are arbitrary and harmless — a major is only ever compared
    within a dataset.

    Pinned as data because it is a historical fact about the archive: these
    numbers are the join between what was published before the cutover and what
    is published after, and nothing else records it. It is a statement about
    THESE sixteen, so a dataset published after the cutover is skipped rather
    than failing a lookup (CR 3) — it has no pre-#385 number to have been frozen
    at, and adding one is an ordinary act this test has no opinion about.
    """
    frozen = {
        "stg_wsl_committees": "1.4.0",
        "stg_wsl_sponsors": "1.4.0",
        "stg_wsl_committee_members": "1.4.0",
        "stg_wsl_meetings": "1.6.0",
        "stg_roster_members": "1.4.0",
        "stg_pdc_winners": "1.4.0",
        "stg_sos_results": "1.4.0",
        "stg_sos_filings": "1.4.0",  # delisted by #333; the record of what it published
        "stg_raw_fetches": "2.0.0",
        "person_crosswalk": "2.0.0",
        "org_crosswalk": "1.2.0",
        "persons": "2.0.0",
        "organizations": "1.0.0",
        "assignments": "1.7.0",
        "roles": "1.3.0",
        "citations": "2.0.0",
    }
    for dataset in PUBLISHED_DATASETS:
        if dataset.name not in frozen:
            continue  # published after the cutover: no pre-#385 number to freeze
        baseline = dataset.releases[0]
        assert baseline.version == frozen[dataset.name], (
            f"{dataset.name}: the frozen baseline is {frozen[dataset.name]}, "
            f"not {baseline.version} — the cutover does not renumber"
        )


# usa-wa#501 D8: one vocabulary, three places — the Python constant, the dbt
# `accepted_values`, and the datapackage's `constraints.enum` — pinned together.

_SCHEMA_YML = usa_wa_pipeline.PROJECT_DIR / "models" / "conformed" / "schema.yml"

#: dataset.column → the constant its enum came from.
DECLARED_ENUMS = {
    ("assignments", "start_basis"): START_BASES,
    ("assignments", "end_basis"): BOUNDARY_BASES,
    ("assignments", "membership_type"): MEMBERSHIP_TYPES,
    ("role_periods", "max_holders_basis"): MAX_HOLDERS_BASES,
    ("bills", "namespace"): BILL_NAMESPACES,
    ("bill_sponsorships", "observation"): SPONSOR_OBSERVATIONS,
    ("bill_sponsorships", "sponsor_type"): SPONSOR_TYPES,
    ("bill_sponsorships", "sponsor_kind"): SPONSOR_KINDS,
    ("amendments", "sponsor_kind"): SPONSOR_KINDS,
    ("amendments", "sponsor_resolution"): SPONSOR_RESOLUTIONS,
    ("legislative_document_versions", "document_class"): DOCUMENT_CLASSES,
}

#: The #28 datasets (D1), each one resource per biennium (D1b S2).
LEGISLATION_DATASETS = (
    "bills",
    "bill_versions",
    "bill_sponsorships",
    "bill_actions",
    "bill_companions",
)


#: The RCW and WAC index (#761), P1's eight.
OCR_DATASETS = tuple(
    f"{code}_{table}"
    for code in ("statute", "code")
    for table in ("titles", "chapters", "sections", "publications")
)


def _accepted_values(model: str, column: str) -> tuple[str, ...]:
    schema = yaml.safe_load(_SCHEMA_YML.read_text())
    (entry,) = [m for m in schema["models"] if m["name"] == model]
    (col,) = [c for c in entry["columns"] if c["name"] == column]
    (values,) = [
        t["accepted_values"]["arguments"]["values"]
        for t in col.get("data_tests", [])
        if isinstance(t, dict) and "accepted_values" in t
    ]
    return tuple(values)


def _dataset(name: str):
    (dataset,) = [d for d in PUBLISHED_DATASETS if d.name == name]
    return dataset


@pytest.mark.parametrize(("dataset", "column"), sorted(DECLARED_ENUMS))
def test_each_enum_is_one_vocabulary_in_three_places(dataset: str, column: str) -> None:
    constant = DECLARED_ENUMS[(dataset, column)]
    assert _dataset(dataset).fields[column].enum == constant
    assert _accepted_values(dataset, column) == constant


def test_only_the_new_vocabularies_declare_an_enum() -> None:
    """An enum is contract: one on a standing column moves a hash no bump covers."""
    declared = {
        (d.name, column)
        for d in PUBLISHED_DATASETS
        for column, doc in d.fields.items()
        if doc.enum is not None
    }
    assert declared == set(DECLARED_ENUMS)


@pytest.mark.parametrize(
    "name",
    [
        "persons",
        "assignments",
        "roles",
        "role_periods",
        *LEGISLATION_DATASETS,
        "amendments",
        "committee_meetings",
        "committee_meeting_committees",
        "committee_meeting_agendas",
        "committee_meeting_items",
        *OCR_DATASETS,
        "legislative_document_versions",
        "stg_wsl_sponsors",
        "stg_wsl_first_seen",
    ],
)
def test_every_field_of_the_release_is_described(name: str) -> None:
    dataset = _dataset(name)
    assert set(dataset.fields) == set(dataset.columns)
    assert all(doc.description.strip() for doc in dataset.fields.values())


@pytest.mark.parametrize("name", LEGISLATION_DATASETS)
def test_the_legislation_datasets_are_conformed_first_releases_one_file_per_biennium(
    name: str,
) -> None:
    dataset = _dataset(name)
    assert (dataset.tier, dataset.schema_version) == ("conformed", "1.0.0")
    assert dataset.partition_by == "biennium"
    assert dataset.min_rows


def test_amendments_is_a_conformed_first_release_one_file_per_biennium() -> None:
    """#719 D2: partitioned like #28's datasets, with a floor."""
    dataset = _dataset("amendments")
    assert (dataset.tier, dataset.schema_version) == ("conformed", "1.0.0")
    assert dataset.partition_by == "biennium"
    assert dataset.min_rows


@pytest.mark.parametrize(
    ("name", "floor"), [("committee_meetings", 24860), ("committee_meeting_committees", 25260)]
)
def test_the_meeting_datasets_are_conformed_one_file_per_biennium(name: str, floor: int) -> None:
    """#67 (owner, 2026-12-26): meetings, and the committees each names, joined on agenda_id.
    1999 to 2022 (#797) is a minor, rows alone, and its floor is about 95% of the build that
    holds them: at the old one, losing all twelve backfilled bienniums would pass. WSL's
    biennium (owner, 2026-12-29) is a minor too: rows change file, no column does."""
    dataset = _dataset(name)
    assert (dataset.tier, dataset.schema_version) == ("conformed", "1.2.0")
    assert len({release.columns for release in dataset.releases}) == 1
    assert "second Monday in January" in dataset.fields["biennium"].description
    assert dataset.partition_by == "biennium"
    assert dataset.min_rows == floor


def test_the_meeting_fields_say_what_the_old_rows_lack() -> None:
    """#797: 1999 to 2022 was asked for once, so nothing withdrawn from it can be known, and
    its agency and committee_type are not the closed lists 2023 on holds to."""
    fields = _dataset("committee_meetings").fields
    assert "1999-01-01" in fields["biennium"].description
    assert "2023-01-01" not in fields["biennium"].description
    assert "Null" in fields["agency"].description
    assert "free text" in fields["committee_type"].description
    assert "null" in fields["committee_type"].description
    assert "2023-01-01" in fields["withdrawn"].description


def test_the_meeting_staging_is_not_published() -> None:
    """``stg_wsl_meetings``, the raw refs, is the one meeting staging dataset published."""
    names = {d.name for d in PUBLISHED_DATASETS}
    assert not {n for n in names if n.startswith("stg_wsl_committee_meeting")}


@pytest.mark.parametrize(
    ("name", "version", "floor"),
    [("committee_meeting_agendas", "1.0.0", 1490), ("committee_meeting_items", "1.1.0", 8650)],
)
def test_the_agenda_datasets_are_conformed_one_file_per_biennium(
    name: str, version: str, floor: int
) -> None:
    """#67 (owner, 2026-12-29): published once the backfill holds a biennium, with a floor of
    about 95% of that build. The backfill adds one a night, so the floor is raised at its end."""
    dataset = _dataset(name)
    assert (dataset.tier, dataset.schema_version) == ("conformed", version)
    assert dataset.partition_by == "biennium"
    assert dataset.min_rows == floor


def test_an_items_inferred_version_is_a_minor_release() -> None:
    """#828: one column more than the first release, which a consumer pinned to it can ignore."""
    first, second = _dataset("committee_meeting_items").releases
    assert set(second.columns) - set(first.columns) == {"bill_version_inferred"}
    fields = _dataset("committee_meeting_items").fields
    assert "bill_version_inferred" in fields["bill_version_entity_id"].description
    assert "engrossing" in fields["bill_version_inferred"].description


def test_the_agenda_fields_say_whose_biennium_and_whose_agenda() -> None:
    """A consumer joins an item's bill on its own label, never on the file it is in, and reads
    each agenda as it now stands, one not yet asked for being absent rather than empty."""
    items = _dataset("committee_meeting_items").fields
    assert "bill_versions" in items["item_biennium"].description
    assert "second Monday in January" in items["biennium"].description
    assert "agenda_id" in items["position"].description
    agendas = _dataset("committee_meeting_agendas").fields
    assert "no row" in agendas["agenda_id"].description
    assert "cancelled" in agendas["item_count"].description


def test_the_agenda_staging_is_not_published() -> None:
    """As for the meetings': staging is the lineage surface."""
    names = {d.name for d in PUBLISHED_DATASETS}
    assert not {n for n in names if n.startswith("stg_wsl_meeting_agenda")}


def test_the_amendment_staging_is_not_published() -> None:
    """As for #28: staging is the lineage surface, and every row carries its resource id."""
    names = {d.name for d in PUBLISHED_DATASETS}
    assert not {n for n in names if n.startswith("stg_wsl_amendment")}


@pytest.mark.parametrize("name", OCR_DATASETS)
def test_the_ocr_index_is_a_conformed_first_release_in_one_file(name: str) -> None:
    """#761, spec § Dataset contracts. Unpartitioned: the statute_/code_ split divides them
    already, and Observo reads ``<name>/<version>/data.csv`` (observo#1087)."""
    dataset = _dataset(name)
    assert (dataset.tier, dataset.schema_version) == ("conformed", "1.0.0")
    assert dataset.partition_by is None


def test_the_ocr_releases_are_the_models_columns() -> None:
    tables = {
        "titles": TITLE_SCHEMA,
        "chapters": CHAPTER_SCHEMA,
        "sections": SECTION_SCHEMA,
    }
    schemas = {f"{code}_{t}": s for code in ("statute", "code") for t, s in tables.items()}
    schemas["statute_publications"] = STATUTE_PUBLICATION_SCHEMA
    schemas["code_publications"] = CODE_PUBLICATION_SCHEMA
    assert set(schemas) == set(OCR_DATASETS)
    for name, schema in schemas.items():
        assert _dataset(name).columns == tuple(schema), name


def test_the_ocr_staging_and_its_gate_are_not_published() -> None:
    """Staging keeps the retired rows and the verdicts, as the lineage surface; the gate's
    table is a work order."""
    names = {d.name for d in PUBLISHED_DATASETS}
    assert not {n for n in names if n.startswith(("stg_statute_", "stg_code_"))}
    assert "published_chapters_gone" not in names


def test_the_statute_floors_are_the_first_complete_build_less_a_margin() -> None:
    """The RCW of 2026-12-09, complete: 101 titles, 2,785 chapters, 52,037 sections (#472: about
    95%). A publications table only grows, so its floor is that there is one."""
    floors = {d.name: d.min_rows for d in PUBLISHED_DATASETS if d.name.startswith("statute_")}
    assert floors == {
        "statute_titles": 95,
        "statute_chapters": 2640,
        "statute_sections": 49400,
        "statute_publications": 1,
    }
    assert _dataset("code_publications").min_rows == 1


def test_the_document_versions_are_a_conformed_first_release_one_file_per_biennium() -> None:
    """#748, spec § The dataset. Its floor is held by
    ``test_every_published_dataset_declares_a_floor``, as every dataset's is."""
    dataset = _dataset("legislative_document_versions")
    assert (dataset.tier, dataset.schema_version) == ("conformed", "1.0.0")
    assert dataset.partition_by == "biennium"
    assert dataset.columns == tuple(DOCUMENT_VERSION_SCHEMA)


def test_the_document_version_docs_say_what_a_reader_would_get_wrong() -> None:
    """#748: which clock each of the five times is, that the bill is a link, and that a
    document can have no open row."""
    fields = _dataset("legislative_document_versions").fields
    said = {column: doc.description for column, doc in fields.items()}
    assert "this service first fetched" in said["captured_at"]
    assert "no open row" in said["superseded_at"]
    assert "a link, not an identity" in said["bill_key"] and "Null" in said["bill_key"]
    assert "creation date" in said["document_created_at"]
    assert "change date" in said["listed_modified_at"]
    assert "Last-Modified" in said["served_modified_at"]
    assert all(
        "UTC" in said[column]
        for column, type_ in DOCUMENT_VERSION_SCHEMA.items()
        if type_ == "TIMESTAMP"
    )


def test_the_document_version_staging_is_not_published() -> None:
    """Staging holds versions the bucket isn't confirmed to have, with no address."""
    names = {d.name for d in PUBLISHED_DATASETS}
    assert not names & {"stg_bill_text_versions", "stg_wsl_bill_documents"}


def test_the_legislation_staging_is_not_published() -> None:
    """D1: the staging models are the lineage surface; a published copy would double the
    bytes, and every conformed row carries ``source`` and ``resource_id``."""
    names = {d.name for d in PUBLISHED_DATASETS}
    assert not {n for n in names if n.startswith(("stg_wsl_legislation", "stg_wsl_bill_"))}


def test_the_release_versions() -> None:
    """The 2.1.0 release (#501 Q2) moved persons and assignments and added role_periods.
    The 2027 rollover release (#598, owner Q2: a minor) moved assignments and role_periods
    on semantics alone: observed edges are statutory term days. The member-elects (#600)
    are minors too: new kinds, role types and seat-elect periods, no field moved. So are
    the committee officers (#650): four kinds, four role types, their uncapped periods. The
    day-one Journals (#675) date an officer's start: assignments alone moves, on semantics.
    So do the directories (#678): officers listed 1991-92 on, and an officer role's period
    opening on its earliest tenure moves earlier with them (role_periods), no field moved.
    The Presidents of the Senate (#479) move four, each a minor: nine persons who never sat,
    a span kind and its role type, the first ex_officio rows, an uncapped period. A day-one
    Journal's presiding President (#695) opens a biennium no members PDF prints yet:
    assignments alone moves, on semantics, and its staging is internal, as the table's is.
    The caucuses' projected officers (#676) move three, each a minor: four projected kinds,
    their role types and periods, no field moved; their staging publishes, as the
    Journals' and directories' do. A caucus decision a source dates (#727) moves two, each a
    minor: a projected officer's start and its role's period, no field moved."""
    versions = {d.name: d.schema_version for d in PUBLISHED_DATASETS}
    assert (versions["persons"], versions["assignments"], versions["role_periods"]) == (
        "2.2.0",
        "1.17.0",
        "1.7.0",
    )
    assert "stg_journal_presiding_officers" not in versions
    assert "stg_roster_officers" not in versions
    assert versions["roles"] == "1.7.0"
    assert versions["stg_wsl_committee_officers"] == "1.0.0"
    assert versions["stg_journal_committee_officers"] == "1.0.0"
    assert versions["stg_directory_committee_officers"] == "1.0.0"
    assert versions["stg_caucus_committee_officers"] == "1.0.0"


def test_the_journal_staging_release_is_the_models_columns() -> None:
    """#675: the published field list is the staging schema, in its order."""
    assert _dataset("stg_journal_committee_officers").columns == tuple(JOURNAL_OFFICER_SCHEMA)


def test_the_directory_staging_release_is_the_models_columns() -> None:
    """#678: the published field list is the staging schema, in its order."""
    assert _dataset("stg_directory_committee_officers").columns == tuple(DIRECTORY_OFFICER_SCHEMA)


def test_the_caucus_staging_release_is_the_models_columns() -> None:
    """#676: the published field list is the staging schema, in its order."""
    caucus = _dataset("stg_caucus_committee_officers")
    assert caucus.columns == tuple(CAUCUS_OFFICER_SCHEMA)
    assert caucus.tier == "staging"


def test_the_projected_officer_vocabularies_are_accepted_and_described() -> None:
    """#676: the four projected kinds and their role types, accepted by dbt and named by the
    field docs; not datapackage enums, so no contract hash moves."""
    kinds = _dataset("assignments").fields["span_kind"].description
    assert all(kind in kinds for kind in PROJECTED_OFFICER_KINDS)
    projected = {t for k, (t, _) in OFFICER_ROLES.items() if k in PROJECTED_OFFICER_KINDS}
    assert len(projected) == len(PROJECTED_OFFICER_KINDS)
    assert projected <= set(_accepted_values("roles", "role_type"))
    role_types = _dataset("roles").fields["role_type"].description
    assert all(role_type in role_types for role_type in projected)
    assert "Chair-elect" in _dataset("roles").fields["name"].description


def test_the_one_date_rule_is_scoped_to_projected_committee_officers() -> None:
    """#736: the one-date reading (#727) is for ``committee-*-elect`` alone. A member-elect
    (#600) is dated from election day, and its ``valid_from_latest`` is the first evidence, not
    a decision still to come: a consumer that took the rule for every ``-elect`` kind would
    re-date the member-elects. Keyed on the kinds, never on "member-elect", which the projected
    ranking-member kinds contain."""
    sentences = _dataset("assignments").fields["valid_from_latest"].description.split(". ")
    one_date = [s for s in sentences if "takes valid_from_latest" in s]
    assert len(one_date) == 1
    assert "committee-*-elect" in one_date[0]
    assert not any(kind in one_date[0] for kind in ELECT_KINDS)
    assert "#600" not in one_date[0]
    member_elect = [s for s in sentences if KIND_HOUSE_ELECT in s]
    assert len(member_elect) == 1
    assert all(kind in member_elect[0] for kind in ELECT_KINDS)
    assert "election day" in member_elect[0]
    assert "first evidence" in member_elect[0]


def test_a_dated_officer_start_is_described() -> None:
    """#675: start_basis says where an officer's dated start comes from."""
    assert "Journal" in _dataset("assignments").fields["start_basis"].description


def test_a_presidents_dated_start_is_described() -> None:
    """#695: a President span a day-one Journal opens is dated at the day it presided."""
    assert "President" in _dataset("assignments").fields["start_basis"].description


@pytest.mark.parametrize("name", ["assignments", "role_periods", "roles"])
def test_the_semantic_releases_move_no_field(name: str) -> None:
    """#598 and #600 are semantics only: the columns are the release before's, so the hash
    holds."""
    dataset = _dataset(name)
    assert dataset.releases[-1].columns == dataset.releases[-2].columns


def test_the_member_elect_vocabularies_are_accepted() -> None:
    """#600: not enums in the datapackage (no hash moves), but dbt's accepted_values."""
    assert set(_accepted_values("assignments", "span_kind")) == {
        KIND_PARTY,
        KIND_SENATE,
        KIND_COMMITTEE,
        KIND_HOUSE,
        *ELECT_KINDS,
        *OFFICER_KINDS,
        KIND_PRESIDENT,
        *PROJECTED_OFFICER_KINDS,
    }
    assert {"state_senator_elect", "state_representative_elect"} <= set(
        _accepted_values("roles", "role_type")
    )


def test_the_committee_officer_vocabularies_are_accepted() -> None:
    """#650: the four officer kinds and their role types, accepted by dbt and named by the
    roles' field doc; not datapackage enums, so no contract hash moves."""
    assert set(OFFICER_KINDS) <= set(_accepted_values("assignments", "span_kind"))
    role_types = {role_type for role_type, _ in OFFICER_ROLES.values()}
    assert role_types <= set(_accepted_values("roles", "role_type"))
    described = _dataset("roles").fields["role_type"].description
    assert all(role_type in described for role_type in role_types)


@pytest.mark.parametrize("name", ["persons"])
def test_the_persons_release_moves_no_field(name: str) -> None:
    """#479: nine persons join; no column moves, so the hash holds."""
    dataset = _dataset(name)
    assert dataset.releases[-1].columns == dataset.releases[-2].columns


def test_the_president_vocabularies_are_accepted_and_described() -> None:
    """#479: the span kind and role type, accepted by dbt and named by the field docs; the
    membership type ex_officio no longer reads as unpopulated."""
    assert KIND_PRESIDENT in _accepted_values("assignments", "span_kind")
    assert "president_of_the_senate" in _accepted_values("roles", "role_type")
    assert "president_of_the_senate" in _dataset("roles").fields["role_type"].description
    assert KIND_PRESIDENT in _dataset("assignments").fields["span_kind"].description
    membership = _dataset("assignments").fields["membership_type"].description
    assert "not yet populated" not in membership and "Lt. Governor" in membership


def test_the_fetch_ledger_publishes_one_file_per_fetch_month() -> None:
    """#28 D1 (owner, 12-17): the backfill grows ``stg_raw_fetches`` to ~170k rows, and a ledger
    re-minted whole every night would cost ~2 G a month. Months only move forward, so a closed
    one is hard-linked. The layout is contract: a major, with the columns unmoved."""
    dataset = _dataset("stg_raw_fetches")
    assert dataset.schema_version == "3.0.0"
    assert (dataset.partition_by, dataset.partition_grain) == ("fetched_at", "month")
    assert dataset.columns == dataset.releases[-2].columns


@pytest.mark.parametrize(
    ("name", "version"), [("stg_wsl_sponsors", "1.5.0"), ("stg_wsl_first_seen", "1.1.0")]
)
def test_the_stub_flag_is_a_minor_release_that_says_what_a_stub_is(name, version) -> None:
    """#755: additive, so minor; the description is how a subscriber learns the shape."""
    dataset = _dataset(name)
    assert dataset.schema_version == version
    assert dataset.columns[-3:] == ("stub", "source", "resource_id")
    assert "name-blanked" in dataset.fields["stub"].description
