"""The registrar (#308): proposed link pairs → clusters → registry writes."""

from argparse import Namespace
from collections.abc import Sequence

import duckdb
import pytest
from staging_fakes import archive_row, ballot_row, roster_row, sponsor_row, write_staging_db

from clearinghouse_core.job import OUTCOME_DEGRADED, OUTCOME_OK, JobContext
from clearinghouse_core.registry import (
    KIND_BILL_VERSION,
    KIND_ORG,
    KIND_PERSON,
    KIND_ROLE,
    apply_decision,
    decide,
    registered_view,
)
from usa_wa_common.orgs import PROVISIONAL_COMMITTEES, STRUCTURAL_ORGS
from usa_wa_pipeline.conformed.roles import SOURCE as ROLE_SOURCE
from usa_wa_pipeline.conformed.roles import role_for_span, role_rows
from usa_wa_pipeline.conformed.spans import (
    ROSTER_SOURCE,
    SOURCE,
    SpanInputs,
    as_of_date,
    assignment_rows,
    build_families,
    current_biennium,
)
from usa_wa_pipeline.registrar import (
    _registrar_job,
    cluster_pairs,
    load_bill_version_keys,
    load_org_keys,
    load_pairs,
    load_role_keys,
    load_sponsor_keys,
    malformed_sponsor_ids,
    run_registrar,
    singleton_pairs,
    unprocessed_kinds,
)
from usa_wa_pipeline.registry_coverage import GATED_COUNTERS, _coverage_job


def test_cluster_pairs_connected_components() -> None:
    clusters = cluster_pairs(
        [("a", "b"), ("b", "c"), ("x", "y"), ("solo", "solo")],
    )
    assert sorted(sorted(c) for c in clusters) == [["a", "b", "c"], ["solo"], ["x", "y"]]


@pytest.mark.db
async def test_registrar_mints_appends_and_reports_conflicts(db_session) -> None:
    # pre-register two distinct entities the conflict pair will collide across
    a = await apply_decision(
        db_session, KIND_PERSON, decide(frozenset({"wsl:1"}), {}), registered_by="test"
    )
    b = await apply_decision(
        db_session, KIND_PERSON, decide(frozenset({"wsl:2"}), {}), registered_by="test"
    )

    summary = await run_registrar(
        db_session,
        KIND_PERSON,
        pairs=[
            ("wsl:1", "wa_pdc:100"),  # append onto a
            ("new:1", "new:2"),  # mint
            ("wsl:1", "wsl:2"),  # conflict: a vs b
        ],
    )
    assert summary["appended_clusters"] == 0  # the conflict swallowed wsl:1's component
    assert summary["conflicts"] == 1
    view = await registered_view(db_session, KIND_PERSON)
    # conflict wrote nothing: the pdc key rode the conflicted component
    assert "wa_pdc:100" not in view
    assert view["wsl:1"] == a
    assert view["wsl:2"] == b
    assert view["new:1"] == view["new:2"]
    assert summary["minted"] == 1


@pytest.mark.db
async def test_registrar_clean_append(db_session) -> None:
    a = await apply_decision(
        db_session, KIND_PERSON, decide(frozenset({"wsl:1"}), {}), registered_by="test"
    )
    summary = await run_registrar(db_session, KIND_PERSON, pairs=[("wsl:1", "wa_pdc:100")])
    assert summary["appended_clusters"] == 1
    assert (await registered_view(db_session, KIND_PERSON))["wa_pdc:100"] == a


@pytest.mark.db
async def test_registrar_idempotent(db_session) -> None:
    await run_registrar(db_session, KIND_PERSON, pairs=[("a:1", "b:2")])
    summary = await run_registrar(db_session, KIND_PERSON, pairs=[("a:1", "b:2")])
    assert summary["minted"] == 0
    assert summary["noops"] == 1


def test_load_pairs_filters_on_kind(tmp_path) -> None:
    """CR 20: an org rule unioned into proposed_links must never reach the
    person registration path — load_pairs reads one kind only."""
    db_path = str(tmp_path / "m.duckdb")
    con = duckdb.connect(db_path)
    con.execute(
        "create table proposed_links as select * from (values "
        "('person', 'a', 'b', 'r', 1.0), ('org', 'x', 'y', 'r', 1.0)"
        ") t(kind, left_key, right_key, rule, score)"
    )
    con.close()
    assert load_pairs(db_path) == [("a", "b")]
    assert load_pairs(db_path, "org") == [("x", "y")]


def test_unprocessed_kinds_names_what_the_job_skips(tmp_path) -> None:
    """CR 40: pairs of a kind the job does not register must degrade, not
    vanish silently."""
    db_path = str(tmp_path / "m.duckdb")
    con = duckdb.connect(db_path)
    con.execute(
        "create table proposed_links as select * from (values "
        "('person', 'a', 'b', 'r', 1.0), ('org', 'x', 'y', 'r', 1.0)"
        ") t(kind, left_key, right_key, rule, score)"
    )
    con.close()
    assert unprocessed_kinds(db_path) == ["org"]

    con = duckdb.connect(str(tmp_path / "p.duckdb"))
    con.execute(
        "create table proposed_links as select * from (values "
        "('person', 'a', 'b', 'r', 1.0)) t(kind, left_key, right_key, rule, score)"
    )
    con.close()
    assert unprocessed_kinds(str(tmp_path / "p.duckdb")) == []


def test_unprocessed_kinds_tolerates_a_null_kind(tmp_path) -> None:
    """CR 53: a NULL kind must be reported, not crash the sort (the dbt
    not_null test guards the nightly by ordering, but this is callable alone)."""
    db_path = str(tmp_path / "n.duckdb")
    con = duckdb.connect(db_path)
    con.execute(
        "create table proposed_links as select * from (values "
        "('person', 'a', 'b', 'r', 1.0), (NULL, 'x', 'y', 'r', 1.0), ('org', 'q', 'z', 'r', 1.0)"
        ") t(kind, left_key, right_key, rule, score)"
    )
    con.close()
    assert unprocessed_kinds(db_path) == ["<null>", "org"]


def test_role_natural_keys_are_every_span_s_slot_not_the_built_dimension(tmp_path) -> None:
    """#655: roles register from every span the build derives, rebuilt from the
    built duckdb's staging (the probe's derivation, CR 86) — not from the `roles`
    model, which holds only roles a published assignment names. Here nobody is
    registered, so the built dimension is empty and every span is headless; the
    slots are all still keys, in the `<source>:<role_key>` shape the seed used."""
    db_path = _pipeline_db(tmp_path, sponsors=["100"], roles=[])
    keys = load_role_keys(db_path, events=[])
    assert "usa_wa_legislature:seat:senate:ld-14" in keys  # sponsor 100's seat
    assert "usa_wa_legislature:party-role:democratic" in keys
    assert "usa_wa_legislature:party-role:republican" in keys  # the roster stranger's
    assert keys == sorted(set(keys))


async def test_the_registrar_mints_one_entity_per_role_key(db_session) -> None:
    """A singleton cluster per role: nothing to match, nothing to merge, so the
    decision table only ever mints or no-ops. Re-running must not double-mint —
    the role dimension is rebuilt from scratch on every pipeline run."""
    keys = ["usa_wa_legislature:seat:senate:ld-14", "usa_wa_legislature:party-role:democratic"]
    summary = await run_registrar(db_session, KIND_ROLE, pairs=singleton_pairs(keys))
    assert summary["minted"] == 2
    assert summary["conflicts"] == 0

    again = await run_registrar(db_session, KIND_ROLE, pairs=singleton_pairs(keys))
    assert again["minted"] == 0
    assert again["noops"] == 2

    view = await registered_view(db_session, KIND_ROLE)
    assert sorted(view) == sorted(keys)


def _pipeline_db(
    tmp_path,
    *,
    committees: Sequence[str] = (),
    meetings: Sequence[str] = (),
    sponsors: Sequence[str] = (),
    links: Sequence[tuple[str, str]] = (),
    roster: Sequence[tuple[int, str]] = (),
    pdc: Sequence[str] = (),
    roles: Sequence[str] = (),
    versions: Sequence[tuple[str, str]] = (),
) -> str:
    """A built-pipeline stand-in: the tables the registrar job reads, plus the
    PDC staging it deliberately does not (#403).

    The six span-build staging tables hold their real staged shape, because the
    job rebuilds the span families from them (#655). Under sponsors neither the
    roster tier nor the ballot archive is ever empty — the builder refuses both,
    and so would the nightly's `dbt build` before the registrar ran — so a fixture
    naming no roster row gets one pre-1991 stranger, and every sponsored one a
    ballot row and an archive row (#140). ``roles`` is the built role dimension as
    `dbt build` left it."""
    db_path = write_staging_db(
        str(tmp_path / "pipeline.duckdb"),
        sponsors=[sponsor_row(member_id) for member_id in sponsors],
        roster=[
            roster_row(name, year=year, order=order)
            for order, (year, name) in enumerate(roster, start=1)
        ]
        or ([roster_row()] if sponsors else []),
        sos=[ballot_row()] if sponsors else [],
        archive=[archive_row()] if sponsors else [],
        committees=[{"biennium": "2025-26", "committee_id": c} for c in committees],
        legislation=[{"biennium": b, "bill_id": bill_id} for b, bill_id in versions],
    )
    tables = (
        (
            "proposed_links (kind varchar, left_key varchar, right_key varchar, "
            "rule varchar, score double)",
            "insert into proposed_links values ('person', ?, ?, 'test', 1.0)",
            [list(link) for link in links],
        ),
        ("roles (role_key varchar)", "insert into roles values (?)", [[r] for r in roles]),
        (
            "stg_wsl_meetings (meeting_window varchar, committee_id varchar)",
            "insert into stg_wsl_meetings values ('2025-01-01:2026-12-31', ?)",
            [[m] for m in meetings],
        ),
        (
            "stg_pdc_winners (person_id varchar, chamber varchar, election_year varchar)",
            "insert into stg_pdc_winners values (?, 'House', '2024')",
            [[person_id] for person_id in pdc],
        ),
    )
    con = duckdb.connect(db_path)
    for table, insert, rows in tables:
        con.execute(f"create table {table}")
        if rows:  # duckdb's executemany refuses an empty parameter list
            con.executemany(insert, rows)
    con.close()
    return db_path


def _job_context(db_session, db_path: str) -> JobContext:
    return JobContext(
        name="registrar",
        args=Namespace(db=db_path),
        session=db_session,
        session_factory=None,
        dry_run=False,
    )


def test_org_natural_keys_are_every_staged_committee_plus_the_declared_orgs(tmp_path) -> None:
    """The org universe the canonical tier held, derived in the pipeline:
    CommitteeService committees, the meeting-ref-only Joint/Other bodies no
    CommitteeService op carries (committee 36500 on 2026-09-22), and the
    declared orgs no WSL wire carries: the structural ones, and the provisional
    committees a caucus named before WSL listed them (#722)."""
    db_path = _pipeline_db(tmp_path, committees=["28240", "31640"], meetings=["31640", "36500"])
    keys = load_org_keys(db_path)
    assert keys == sorted(
        {"usa_wa_legislature:28240", "usa_wa_legislature:31640", "usa_wa_legislature:36500"}
        | {f"usa_wa_legislature:{source_id}" for source_id in STRUCTURAL_ORGS}
        | {f"usa_wa_legislature:{source_id}" for source_id in PROVISIONAL_COMMITTEES}
    )


@pytest.mark.db
async def test_the_nightly_job_registers_a_new_org(db_session, tmp_path) -> None:
    """2026-09-22: a Joint committee first seen after the #308 seed stayed
    unregistered — the job had person and role passes and no org pass, so
    `parity-registry` failed the nightly on `org_missing=1`. Orgs register like
    roles: singleton clusters, mint once, no-op thereafter."""
    db_path = _pipeline_db(tmp_path, committees=["28240"], meetings=["36500"])
    ctx = _job_context(db_session, db_path)

    result = await _registrar_job(ctx)
    assert result.counters["org_minted"] == 2 + len(STRUCTURAL_ORGS) + len(PROVISIONAL_COMMITTEES)
    assert result.counters["conflicts"] == 0
    view = await registered_view(db_session, KIND_ORG)
    assert "usa_wa_legislature:36500" in view
    assert "usa_wa_legislature:28240" in view

    again = await _registrar_job(ctx)
    assert again.counters["org_minted"] == 0
    assert again.counters["org_noops"] == 2 + len(STRUCTURAL_ORGS) + len(PROVISIONAL_COMMITTEES)


def test_bill_version_natural_keys_are_every_staged_version(tmp_path) -> None:
    """#28 D5: one key per version, ``usa_wa_legislature:<biennium>:<bill_id>`` — the
    opaque WSL id as served, spaces and all, never parsed."""
    db_path = _pipeline_db(
        tmp_path,
        versions=[("2025-26", "HB 1000"), ("2025-26", "ESHB 1000"), ("2023-24", "HB 1000")],
    )
    assert load_bill_version_keys(db_path) == [
        "usa_wa_legislature:2023-24:HB 1000",
        "usa_wa_legislature:2025-26:ESHB 1000",
        "usa_wa_legislature:2025-26:HB 1000",
    ]


@pytest.mark.db
async def test_the_nightly_job_registers_each_bill_version_once(db_session, tmp_path) -> None:
    """Versions register like orgs (#28 D5): singleton clusters, mint once, no-op after."""
    db_path = _pipeline_db(tmp_path, versions=[("2025-26", "HB 1000"), ("2025-26", "SHB 1000")])
    ctx = _job_context(db_session, db_path)

    result = await _registrar_job(ctx)
    assert result.counters["bill_version_minted"] == 2
    view = await registered_view(db_session, KIND_BILL_VERSION)
    assert (
        len(
            {
                view["usa_wa_legislature:2025-26:HB 1000"],
                view["usa_wa_legislature:2025-26:SHB 1000"],
            }
        )
        == 2
    )

    again = await _registrar_job(ctx)
    assert again.counters["bill_version_minted"] == 0
    assert again.counters["bill_version_noops"] == 2


def test_sponsor_natural_keys_are_every_staged_wsl_member(tmp_path) -> None:
    """#403: one key per WSL member id, however many biennia or chambers list
    them — the numeric upstream id is the person, not the sponsor row."""
    db_path = str(tmp_path / "s.duckdb")
    con = duckdb.connect(db_path)
    con.execute(
        "create table stg_wsl_sponsors as select * from (values "
        "('2023-24', '27992', 'House', false), ('2025-26', '27992', 'Senate', false), "
        "('2025-26', '1', 'House', false), ('2025-26', NULL, 'House', false)"
        ") t(biennium, member_id, agency, stub)"
    )
    con.close()
    assert load_sponsor_keys(db_path) == ["usa_wa_legislature:1", "usa_wa_legislature:27992"]


def test_a_stub_alone_is_never_a_key(tmp_path) -> None:
    """#755: a name-blanked stub is no listing, so an id only a stub carries mints no person
    (the registry has no delete). One listed by name too is a key as before; a null flag,
    which the staging ``not_null`` test refuses, reads as named."""
    db_path = str(tmp_path / "s.duckdb")
    con = duckdb.connect(db_path)
    con.execute(
        "create table stg_wsl_sponsors as select * from (values "
        "('2023-24', '17221', 'House', true), ('2023-24', '17221', 'Senate', false), "
        "('2023-24', '394', 'Senate', true), ('2023-24', '5', 'House', NULL)"
        ") t(biennium, member_id, agency, stub)"
    )
    con.close()
    assert load_sponsor_keys(db_path) == ["usa_wa_legislature:17221", "usa_wa_legislature:5"]


def test_a_sponsor_id_that_is_not_numeric_is_never_a_key(tmp_path) -> None:
    """#403 CR 1: a singleton mints on one upstream value alone, and the
    registry has no delete — so only the numeric ids WSL serves may do it.
    Staging's `text()` renders a blank `Id` as `''`, which `not_null` passes;
    skipped here, it surfaces as `person_missing`, never as a published
    `usa_wa_legislature:` person."""
    db_path = str(tmp_path / "s.duckdb")
    con = duckdb.connect(db_path)
    con.execute(
        "create table stg_wsl_sponsors as select * from (values "
        "('2025-26', '27992', 'House', false), ('2025-26', '', 'House', false), "
        "('2025-26', ' 7 ', 'House', false), ('2025-26', 'abc', 'Senate', false)"
        ") t(biennium, member_id, agency, stub)"
    )
    con.close()
    assert load_sponsor_keys(db_path) == ["usa_wa_legislature:27992"]


def test_a_malformed_sponsor_id_is_named_not_dropped(tmp_path) -> None:
    """#403 CR 5: CR 40's rule — nothing the registrar skips may vanish
    silently. `person_missing` was no backstop: `parity-registry` diffed the
    canonical tier, which retired. A NULL is reported too, not crashed on
    (CR 53's shape): `not_null` guards the nightly only by ordering."""
    db_path = str(tmp_path / "s.duckdb")
    con = duckdb.connect(db_path)
    con.execute(
        "create table stg_wsl_sponsors as select * from (values "
        "('2025-26', '27992', 'House'), ('2025-26', '', 'House'), "
        "('2024-25', 'abc', 'Senate'), ('2025-26', 'abc', 'House'), "
        "('2025-26', NULL, 'House')"
        ") t(biennium, member_id, agency)"
    )
    con.close()
    assert malformed_sponsor_ids(db_path) == ["", "<null>", "abc"]


@pytest.mark.db
async def test_a_malformed_sponsor_id_degrades_the_nightly_job(db_session, tmp_path) -> None:
    """#403 CR 5: the registrar still registers every well-formed sponsor, but
    degrades (exit 4, the nightly's triage signal) and names the id it would
    not mint."""
    db_path = _pipeline_db(tmp_path, sponsors=["1", ""])

    result = await _registrar_job(_job_context(db_session, db_path))
    assert result.outcome == OUTCOME_DEGRADED
    assert result.counters["malformed_sponsor_ids"] == [""]
    assert sorted(await registered_view(db_session, KIND_PERSON)) == ["usa_wa_legislature:1"]


@pytest.mark.db
async def test_the_nightly_job_registers_a_wsl_sponsor_no_rule_pairs(db_session, tmp_path) -> None:
    """#403: `proposed_links` holds only matched pairs, so a legislator no rule
    pairs (an appointee with no PDC winner row, a member newer than the roster
    PDF) never reached the registrar — unregistered, dropped from `persons`, and
    `parity-registry` + `parity-spans` fail the nightly. Every staged WSL
    sponsor now rides in as a singleton cluster; union-find leaves the matched
    components exactly as they were."""
    db_path = _pipeline_db(
        tmp_path,
        sponsors=["1", "2"],
        links=[
            ("wa_pdc:100", "usa_wa_legislature:1"),
            ("usa_wa_legislature_roster:janedoe:2021", "usa_wa_legislature:1"),
        ],
    )
    ctx = _job_context(db_session, db_path)

    result = await _registrar_job(ctx)
    assert result.outcome == OUTCOME_OK
    assert "malformed_sponsor_ids" not in result.counters
    assert result.counters["minted"] == 2
    assert result.counters["conflicts"] == 0
    view = await registered_view(db_session, KIND_PERSON)
    assert "usa_wa_legislature:2" in view  # the unpaired sponsor
    # the matched pair is still one entity: the singleton joined its component
    assert (
        view["usa_wa_legislature:1"]
        == view["wa_pdc:100"]
        == view["usa_wa_legislature_roster:janedoe:2021"]
    )
    assert view["usa_wa_legislature:2"] != view["usa_wa_legislature:1"]

    again = await _registrar_job(ctx)
    assert again.counters["minted"] == 0
    assert again.counters["appended_clusters"] == 0
    assert again.counters["noops"] == 2
    assert await registered_view(db_session, KIND_PERSON) == view


@pytest.mark.db
async def test_a_roster_key_no_rule_pairs_is_never_minted(db_session, tmp_path) -> None:
    """#403 decision (2026-09-23): WSL sponsors only. A roster key is built by
    us from a name, so after a parser or fold change a roster-only person must
    surface as `missing` and be adjudicated — never minted and published as a
    duplicate. Nor is a PDC key a standalone person: it is a crosswalk key that
    rides a WSL person's pair, so a staged PDC winner no rule pairs stays
    unregistered too (CR 3)."""
    db_path = _pipeline_db(
        tmp_path,
        roster=[(2021, "Jane Doe"), (2021, "Roster Only")],
        pdc=["7710"],
        links=[("usa_wa_legislature_roster:janedoe:2021", "usa_wa_legislature:1")],
        sponsors=["1"],
    )

    result = await _registrar_job(_job_context(db_session, db_path))
    assert result.counters["minted"] == 1
    view = await registered_view(db_session, KIND_PERSON)
    assert sorted(view) == [
        "usa_wa_legislature:1",
        "usa_wa_legislature_roster:janedoe:2021",
    ]


@pytest.mark.db
async def test_a_new_person_alone_in_a_new_seat_registers_person_and_role_in_one_run(
    db_session, tmp_path
) -> None:
    """#655 (2026-12-01 nightly): WSL listed two first-time member-elects, each the
    only holder of a seat-elect role nobody had held. The registrar minted both
    persons, but took role keys from the built `roles` model — derived from the
    published assignments, and a span whose person is not yet registered publishes
    none — so the two roles waited a night, and `registry_coverage`, which derives
    roles from every span (CR 86), failed the nightly on `unregistered_roles=2`.

    The registrar now derives role keys the probe's way, from every span: the
    person and the role register in the same run, and the probe reads zero."""
    sponsors, roster, sos = (
        [sponsor_row("100")],
        [roster_row()],
        [ballot_row()],
    )  # as `_pipeline_db`
    families = build_families(
        SpanInputs(
            sponsors=sponsors,
            committee_members=[],
            roster=roster,
            sos_results=sos,
            first_seen=[],
            elections=[],
            events=[],
        ),
        current_biennium=current_biennium(),
        as_of=as_of_date(),
    )
    # Yesterday's registry: the roster stranger (an adjudicated `register`, #514)
    # and every role his spans name. Sponsor 100 is new tonight.
    stranger = f"{ROSTER_SOURCE}:{families[ROSTER_SOURCE][0].member_id}"
    await run_registrar(db_session, KIND_PERSON, pairs=singleton_pairs([stranger]))
    # The `roles` model as `dbt build` left it: only roles a published assignment names.
    published, _join = assignment_rows(families, {stranger: "01STRANGER"})
    built_roles = [row["role_key"] for row in role_rows(published, {}, {})[0]]
    await run_registrar(
        db_session,
        KIND_ROLE,
        pairs=singleton_pairs(f"{ROLE_SOURCE}:{key}" for key in built_roles),
    )
    new_roles = {
        f"{ROLE_SOURCE}:{role_for_span(span.kind, span.discriminator).role_key}"
        for span in families[SOURCE]
        if span.member_id == "100"
    } - {f"{ROLE_SOURCE}:{key}" for key in built_roles}
    assert new_roles  # the sole holder's seat is one nobody held

    db_path = _pipeline_db(tmp_path, sponsors=["100"], roles=built_roles)
    result = await _registrar_job(_job_context(db_session, db_path))
    assert result.counters["minted"] == 1
    assert result.counters["role_minted"] == len(new_roles)
    assert new_roles <= set(await registered_view(db_session, KIND_ROLE))

    coverage = await _coverage_job(
        JobContext(
            name="registry-coverage",
            args=Namespace(db=db_path),
            session=db_session,
            session_factory=None,
            dry_run=False,
        )
    )
    assert coverage.outcome == OUTCOME_OK, coverage.counters
    assert {name: coverage.counters[name] for name in GATED_COUNTERS} == dict.fromkeys(
        GATED_COUNTERS, 0
    )


# --- #663: a degraded year split fails the registrar before any write ---------


def _degraded_split_db(tmp_path) -> str:
    """`tombrown` with only his LD-53 side left: a year split one-sided (#663)."""
    return _pipeline_db(
        tmp_path,
        committees=["28240"],
        sponsors=["1"],
        links=[("usa_wa_legislature_roster:wilburcranston:1925", "usa_wa_legislature:1")],
        roster=[(1915, "Tom Brown"), (1917, "Tom Brown"), (1925, "Wilbur Cranston")],
    )


def test_a_degraded_year_split_refuses_the_role_key_rebuild(tmp_path) -> None:
    """The registrar rebuilds the span families (#655), so the resolver's split guard is
    the registrar's too: the stage fails that night, as the conformed `dbt build` does."""
    with pytest.raises(ValueError, match="tombrown.*re-adjudicate IDENTITY_SPLITS"):
        load_role_keys(_degraded_split_db(tmp_path), [])


@pytest.mark.db
async def test_a_degraded_year_split_fails_the_registrar_before_any_write(
    db_session, tmp_path
) -> None:
    """The rebuild runs before the first registry write, so the refusal leaves the registry
    as it was: no person, org or role is minted on a night the split is in question."""
    with pytest.raises(ValueError, match="tombrown"):
        await _registrar_job(_job_context(db_session, _degraded_split_db(tmp_path)))
    for kind in (KIND_PERSON, KIND_ORG, KIND_ROLE):
        assert await registered_view(db_session, kind) == {}
