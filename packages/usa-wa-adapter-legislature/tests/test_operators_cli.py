"""Operator-event CLI (#107) — validation + record + supersede + batch."""

import argparse
import json
import threading
from datetime import UTC, date, datetime
from pathlib import Path
from unittest.mock import patch

import pytest
from sqlalchemy import select

from clearinghouse_core.job import load_json_batch
from clearinghouse_core.rawstore import RAW_ROOT_ENV, RawStore
from clearinghouse_core.registry import KIND_ORG, KIND_PERSON, RegistryEntity, RegistryKey
from clearinghouse_core.testing import patch_job_runtime
from clearinghouse_domain_legislative.operator_events import OPERATOR_SOURCE_SLUG, OperatorEvent
from usa_wa_adapter_legislature.operators import cli
from usa_wa_adapter_legislature.operators.cli import (
    EventSpec,
    OperatorEventError,
    load_specs,
    retract_by_id,
    validate_and_record,
)
from usa_wa_adapter_legislature.operators.raw import PendingAttestations


@pytest.fixture
def raw(tmp_path):
    return PendingAttestations.for_operator(tmp_path)


async def _person(session, mid):
    """Register WSL member ``mid`` the way the nightly registrar does — the identity
    authority since #412 PR F dropped the canonical persons table."""
    await _register(session, mid, KIND_PERSON)


async def _committee(session, cid):
    """Register WSL committee ``cid`` — the same ``usa_wa_legislature:<id>`` namespace."""
    await _register(session, cid, KIND_ORG)


async def _roster_person(session, roster_id):
    """Register a pre-1991 roster member (``<fold>:<year>``) the way the registrar does."""
    await _register(session, roster_id, KIND_PERSON, source="usa_wa_legislature_roster")


async def _register(session, wsl_id, kind, source="usa_wa_legislature"):
    entity = RegistryEntity(kind=kind)
    session.add(entity)
    await session.flush()
    session.add(
        RegistryKey(
            kind=kind,
            natural_key=f"{source}:{wsl_id}",
            entity_id=entity.id,
            registered_by="test",
        )
    )
    await session.flush()


def _departed(member="100", d=date(2025, 4, 19)):
    return EventSpec(
        member_id=member,
        kind="departed",
        reason="died",
        effective_date=d,
        evidence_url="https://example.gov/x",
    )


async def test_records_a_valid_departed_event(db_session, raw):
    await _person(db_session, "100")
    event = await validate_and_record(db_session, _departed(), raw=raw)
    assert event.kind == "departed" and event.member_id == "100"


async def test_unknown_member_rejected(db_session, raw):
    with pytest.raises(OperatorEventError, match="resolves to no"):
        await validate_and_record(db_session, _departed(member="999"), raw=raw)


async def test_a_registered_roster_member_is_a_member(db_session, raw):
    """A pre-1991 senator exists only in the roster family, keyed ``<fold>:<year>``
    (#360 part A: McCarty, unseated 1891-01-27). The backfill that wrote the 228 live
    roster-keyed events is gone (#471), so the CLI is now the only way to date one."""
    await _roster_person(db_session, "morrismccarty:1891")
    event = await validate_and_record(db_session, _departed(member="morrismccarty:1891"), raw=raw)
    assert event.member_id == "morrismccarty:1891"


async def test_an_unregistered_roster_member_is_rejected(db_session, raw):
    """The roster namespace is checked, not trusted: a typo'd fold is the same silent
    no-op overlay as a typo'd WSL id."""
    await _roster_person(db_session, "morrismccarty:1891")
    with pytest.raises(OperatorEventError, match="resolves to no"):
        await validate_and_record(db_session, _departed(member="morismccarty:1891"), raw=raw)


async def test_a_committee_key_is_not_a_member(db_session, raw):
    """WSL committee ids share the ``usa_wa_legislature:<id>`` namespace with member ids,
    and both are small integers: only the key's kind tells a committee from a member."""
    await _committee(db_session, "100")
    with pytest.raises(OperatorEventError, match="resolves to no"):
        await validate_and_record(db_session, _departed(member="100"), raw=raw)


def _left_committee(committee_id):
    return EventSpec(
        member_id="100",
        kind="vacated",
        reason="resigned",
        effective_date=date(2025, 4, 19),
        evidence_url="https://example.gov/x",
        seat_kind="committee",
        seat_discriminator=committee_id,
    )


async def test_a_committee_seat_names_a_registered_committee(db_session, raw):
    """A committee seat's discriminator is checked against the registry the way the
    committee-succession CLI checks its ids (#445): a typo'd id would be an overlay that
    silently applies to nothing."""
    await _person(db_session, "100")
    with pytest.raises(OperatorEventError, match="no registered usa_wa_legislature committee"):
        await validate_and_record(db_session, _left_committee("31999"), raw=raw)

    await _committee(db_session, "31999")
    event = await validate_and_record(db_session, _left_committee("31999"), raw=raw)
    assert event.seat_discriminator == "31999"


async def test_records_a_vacated_defeated_event(db_session, raw):
    """A member defeated at an election vacates the seat (#152) — the reason an
    appointee's loss of the ensuing special/general election needs (Grant-Herriot, #144)."""
    await _person(db_session, "100")
    spec = EventSpec(
        member_id="100",
        kind="vacated",
        reason="defeated",
        effective_date=date(2009, 11, 3),
        evidence_url="https://example.gov/x",
        seat_kind="chamber-house",
        seat_discriminator="ld-16-position-2",
    )
    event = await validate_and_record(db_session, spec, raw=raw)
    assert event.kind == "vacated" and event.reason == "defeated"


@pytest.mark.parametrize("reason", ["defeated", "retired"])
async def test_records_a_departure_at_a_terms_end(db_session, raw, reason):
    """A legislator who leaves at a term's end — not re-elected (Jacobsen, LD25 2026) or not
    running (Conway, LD29 2026) — leaves the Legislature, so every span closes: seat, party
    and committees (#451). ``vacated``/``defeated`` closes only the seat, and WSL's
    carried-forward roster would keep the rest open into the next term."""
    await _person(db_session, "100")
    spec = EventSpec(
        member_id="100",
        kind="departed",
        reason=reason,
        effective_date=date(2027, 1, 10),
        evidence_url="https://example.gov/x",
    )
    event = await validate_and_record(db_session, spec, raw=raw)
    assert (event.kind, event.reason) == ("departed", reason)


async def test_bad_reason_for_kind_rejected(db_session, raw):
    await _person(db_session, "100")
    bad = EventSpec(
        member_id="100",
        kind="departed",
        reason="appointed",
        effective_date=date(2025, 4, 19),
        evidence_url="https://x",
    )
    with pytest.raises(OperatorEventError, match="reason"):
        await validate_and_record(db_session, bad, raw=raw)


async def test_seated_without_seat_rejected(db_session, raw):
    await _person(db_session, "100")
    bad = EventSpec(
        member_id="100",
        kind="seated",
        reason="appointed",
        effective_date=date(2025, 6, 3),
        evidence_url="https://x",
    )
    with pytest.raises(OperatorEventError, match="requires --seat"):
        await validate_and_record(db_session, bad, raw=raw)


async def test_departed_with_seat_rejected(db_session, raw):
    await _person(db_session, "100")
    bad = EventSpec(
        member_id="100",
        kind="departed",
        reason="died",
        effective_date=date(2025, 4, 19),
        evidence_url="https://x",
        seat_kind="chamber-senate",
        seat_discriminator="5",
    )
    with pytest.raises(OperatorEventError, match="must not carry a seat"):
        await validate_and_record(db_session, bad, raw=raw)


async def test_unknown_seat_kind_rejected(db_session, raw):
    await _person(db_session, "100")
    bad = EventSpec(
        member_id="100",
        kind="seated",
        reason="appointed",
        effective_date=date(2025, 6, 3),
        evidence_url="https://x",
        seat_kind="chamber-hosue",  # typo — no builder owns it
        seat_discriminator="5",
    )
    with pytest.raises(OperatorEventError, match="not a known seat kind"):
        await validate_and_record(db_session, bad, raw=raw)


async def test_supersede_may_reclassify_one_ending_as_another(db_session, raw):
    """usa-wa#363. `departed` and `vacated` are two readings of one boundary — the
    member left the legislature, or moved seats within it. A projection that
    changes its mind has no other way to say so: provenance is append-only (#54),
    so the correction IS the supersede. The seat travels with the new kind.
    """
    await _person(db_session, "100")
    prior = await validate_and_record(db_session, _departed(d=date(2025, 4, 19)), raw=raw)
    corrected = await validate_and_record(
        db_session,
        EventSpec(
            member_id="100",
            kind="vacated",
            reason="moved",
            effective_date=date(2025, 4, 19),
            evidence_url="https://x",
            seat_kind="chamber-house",
            seat_discriminator="ld-5-position-1",
            supersede_id=str(prior.id),
        ),
        raw=raw,
    )
    assert corrected.kind == "vacated"
    assert corrected.seat_discriminator == "ld-5-position-1"
    assert prior.superseded_by_id == corrected.id


async def test_supersede_cannot_turn_an_ending_into_a_beginning(db_session, raw):
    """The latitude stops at the boundary's direction. A seating is a different
    fact, not a better reading of a departure."""
    await _person(db_session, "100")
    prior = await validate_and_record(db_session, _departed(d=date(2025, 4, 19)), raw=raw)
    # OperatorEventError, not a bare ValueError (CR 139): this is the path that prints
    # `error:`, rolls back and exits EXIT_CONFIG. The library check stays the arbiter.
    with pytest.raises(OperatorEventError, match="ending"):
        await validate_and_record(
            db_session,
            EventSpec(
                member_id="100",
                kind="seated",
                reason="appointed",
                effective_date=date(2025, 4, 20),
                evidence_url="https://x",
                seat_kind="chamber-senate",
                seat_discriminator="5",
                supersede_id=str(prior.id),
            ),
            raw=raw,
        )


async def test_supersede_with_mismatched_seat_rejected(db_session, raw):
    await _person(db_session, "100")
    prior = await validate_and_record(
        db_session,
        EventSpec(
            member_id="100",
            kind="seated",
            reason="appointed",
            effective_date=date(2025, 6, 3),
            evidence_url="https://x",
            seat_kind="chamber-senate",
            seat_discriminator="5",
        ),
        raw=raw,
    )
    mismatched = EventSpec(
        member_id="100",
        kind="seated",
        reason="appointed",
        effective_date=date(2025, 6, 4),
        evidence_url="https://x",
        seat_kind="chamber-senate",
        seat_discriminator="6",  # differs from prior's LD 5
        supersede_id=str(prior.id),
    )
    with pytest.raises(OperatorEventError, match="seat differs"):
        await validate_and_record(db_session, mismatched, raw=raw)


async def test_supersede_records_correction(db_session, raw):
    await _person(db_session, "100")
    prior = await validate_and_record(db_session, _departed(d=date(2025, 4, 19)), raw=raw)
    corrected = await validate_and_record(
        db_session,
        EventSpec(
            member_id="100",
            kind="departed",
            reason="died",
            effective_date=date(2025, 4, 20),
            evidence_url="https://x",
            supersede_id=str(prior.id),
        ),
        raw=raw,
    )
    assert corrected.effective_date == date(2025, 4, 20)
    refreshed = (
        await db_session.execute(select(OperatorEvent).where(OperatorEvent.id == prior.id))
    ).scalar_one()
    assert refreshed.superseded_by_id == corrected.id


# --- retraction (#468) ---------------------------------------------------------


async def test_retract_takes_an_event_out_of_the_current_set(db_session, raw):
    await _person(db_session, "656")
    event = await validate_and_record(db_session, _departed(member="656"), raw=raw)

    retracted = await retract_by_id(
        db_session, str(event.id), evidence_url="https://example.gov/roster", raw=raw
    )

    assert retracted.id == event.id and retracted.retracted_at is not None


async def test_retract_takes_the_id_as_psql_prints_it(db_session, raw):
    """``--list`` prints a ULID; psql prints the same column as a UUID. Either names the row."""
    await _person(db_session, "656")
    event = await validate_and_record(db_session, _departed(member="656"), raw=raw)

    retracted = await retract_by_id(
        db_session, str(event.id.to_uuid()), evidence_url="https://x", raw=raw
    )

    assert retracted.id == event.id


async def test_retract_takes_a_lowercased_ulid(db_session, raw):
    """CR 9: Crockford base32 is case-insensitive, and an id lowercased in transit is
    still that id."""
    await _person(db_session, "656")
    event = await validate_and_record(db_session, _departed(member="656"), raw=raw)

    retracted = await retract_by_id(
        db_session, str(event.id).lower(), evidence_url="https://x", raw=raw
    )

    assert retracted.id == event.id


async def test_retract_of_a_malformed_id_is_a_validation_error(db_session, raw):
    with pytest.raises(OperatorEventError, match="neither a ULID nor a UUID"):
        await retract_by_id(db_session, "656", evidence_url="https://x", raw=raw)


async def test_retract_of_an_unknown_id_is_a_validation_error(db_session, raw):
    with pytest.raises(OperatorEventError, match="not found"):
        await retract_by_id(
            db_session, "01KXNRSMC0K1K01H2213BYQDDN", evidence_url="https://x", raw=raw
        )


async def test_retract_of_a_superseded_event_is_a_validation_error(db_session, raw):
    """The store's refusal takes the CLI's error path (exit 2, rollback), not a traceback."""
    await _person(db_session, "100")
    prior = await validate_and_record(db_session, _departed(d=date(2025, 4, 19)), raw=raw)
    await validate_and_record(
        db_session,
        EventSpec(
            member_id="100",
            kind="departed",
            reason="died",
            effective_date=date(2025, 4, 20),
            evidence_url="https://x",
            supersede_id=str(prior.id),
        ),
        raw=raw,
    )
    with pytest.raises(OperatorEventError, match="superseded"):
        await retract_by_id(db_session, str(prior.id), evidence_url="https://x", raw=raw)


async def test_supersede_of_a_retracted_event_is_a_validation_error(db_session, raw):
    await _person(db_session, "656")
    event = await validate_and_record(db_session, _departed(member="656"), raw=raw)
    await retract_by_id(db_session, str(event.id), evidence_url="https://x", raw=raw)
    with pytest.raises(OperatorEventError, match="retracted"):
        await validate_and_record(
            db_session,
            EventSpec(
                member_id="656",
                kind="departed",
                reason="died",
                effective_date=date(2025, 4, 20),
                evidence_url="https://x",
                supersede_id=str(event.id),
            ),
            raw=raw,
        )


async def test_superseding_onto_a_retracted_key_is_a_validation_error(db_session, raw):
    """CR 3: a correction whose date lands on a retracted event's natural key meets the
    store's refusal inside ``supersede_event``; it takes the CLI's error path, not a
    traceback."""
    await _person(db_session, "656")
    retracted = await validate_and_record(
        db_session, _departed(member="656", d=date(1996, 5, 13)), raw=raw
    )
    await retract_by_id(db_session, str(retracted.id), evidence_url="https://x", raw=raw)
    live = await validate_and_record(
        db_session, _departed(member="656", d=date(1996, 6, 1)), raw=raw
    )
    with pytest.raises(OperatorEventError, match="retracted"):
        await validate_and_record(
            db_session,
            EventSpec(
                member_id="656",
                kind="departed",
                reason="died",
                effective_date=date(1996, 5, 13),
                evidence_url="https://x",
                supersede_id=str(live.id),
            ),
            raw=raw,
        )


async def test_rerecording_a_retracted_event_is_a_validation_error(db_session, raw):
    await _person(db_session, "656")
    event = await validate_and_record(db_session, _departed(member="656"), raw=raw)
    await retract_by_id(db_session, str(event.id), evidence_url="https://x", raw=raw)
    with pytest.raises(OperatorEventError, match="retracted"):
        await validate_and_record(db_session, _departed(member="656"), raw=raw)


@pytest.mark.parametrize(
    "argv",
    [
        ["--retract", "01KXNRSMC0K1K01H2213BYQDDN"],
        ["--retract", "01KXNRSMC0K1K01H2213BYQDDN", "--evidence-url", "u", "--member-id", "1"],
        ["--retract", "01KXNRSMC0K1K01H2213BYQDDN", "--evidence-url", "u", "--file", "x.json"],
        # CR 2: --list must not win and exit 0 having retracted nothing.
        ["--retract", "01KXNRSMC0K1K01H2213BYQDDN", "--evidence-url", "u", "--list"],
    ],
)
def test_main_retract_takes_only_an_evidence_url(monkeypatch, capsys, argv):
    """A retraction names a row and why; anything else on the line is a different command
    the operator half-typed."""
    recording = patch_job_runtime(monkeypatch)
    assert cli.main(argv) == 2
    assert recording.committed == 0
    assert "--retract" in capsys.readouterr().err


def test_load_specs_parses_batch():
    specs = load_specs(
        [
            {
                "member_id": "29091",
                "kind": "departed",
                "reason": "died",
                "effective_date": "2025-04-19",
                "evidence_url": "https://a",
            },
            {
                "member_id": "35410",
                "kind": "seated",
                "reason": "appointed",
                "effective_date": "2025-06-03",
                "evidence_url": "https://b",
                "seat_kind": "chamber-senate",
                "seat_discriminator": "5",
            },
        ]
    )
    assert [s.kind for s in specs] == ["departed", "seated"]
    assert specs[1].seat_discriminator == "5"


def test_load_specs_rejects_non_list():
    with pytest.raises(OperatorEventError, match="JSON array"):
        load_specs({"member_id": "1"})


async def test_the_file_batch_is_read_off_the_event_loop(tmp_path, monkeypatch):
    """``--file`` is read in a worker thread, not on the loop (#196).

    The read used to sit inline in the handler coroutine behind a ``# noqa: ASYNC230``.
    Practical impact is nil — one file, one job, no concurrency to starve — but the
    suppression made the gate lie, so the shape is pinned here rather than asserted in
    a comment.
    """
    path = tmp_path / "events.json"
    path.write_text(
        json.dumps(
            [
                {
                    "member_id": "29091",
                    "kind": "departed",
                    "reason": "died",
                    "effective_date": "2025-04-19",
                    "evidence_url": "https://a",
                }
            ]
        )
    )
    read_threads: list[int] = []
    real_read_text = Path.read_text

    def _recording(self, *args, **kwargs):
        read_threads.append(threading.get_ident())
        return real_read_text(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", _recording)

    specs = await load_json_batch(str(path), cli.load_specs)

    assert [s.member_id for s in specs] == ["29091"]
    assert read_threads, "the batch file was never read"
    assert threading.get_ident() not in read_threads


async def test_a_malformed_file_batch_still_raises_its_operator_error(tmp_path):
    """Moving the read off the loop must not move where its errors surface (#196)."""
    path = tmp_path / "events.json"
    path.write_text(json.dumps({"member_id": "1"}))
    with pytest.raises(OperatorEventError, match="JSON array"):
        await load_json_batch(str(path), cli.load_specs)


# --- CLI (#179b: the shared job harness) --------------------------------------


def test_main_validation_failure_is_still_exit_two(monkeypatch, capsys):
    """Documented contract (COMMANDS-SUCCESSION.md): exit 2 on a validation failure."""
    recording = patch_job_runtime(monkeypatch)

    async def _reject(_session, _args, _raw):
        raise OperatorEventError("--member-id, --kind and --evidence-url are required")

    with patch.object(cli, "_run", _reject):
        assert cli.main(["--member-id", "100"]) == 2

    assert (recording.committed, recording.rolled_back) == (0, 1)
    assert "--member-id" in capsys.readouterr().err


def test_main_list_commits_even_under_dry_run(monkeypatch):
    """Preserves the pre-#179b ``dry_run and not list`` branch exactly."""
    recording = patch_job_runtime(monkeypatch)

    async def _fake_run(_session, _args, _raw):
        return 0

    with patch.object(cli, "_run", _fake_run):
        assert cli.main(["--dry-run", "--list"]) == 0

    assert (recording.committed, recording.rolled_back) == (1, 0)


# --- raw store (#412 PR A) ----------------------------------------------------


def _attesting_run(error=None):
    """A ``_run`` stand-in that buffers one attestation, then optionally fails."""

    async def _run(_session, _args, raw):
        raw.add("29091:departed:2025-04-19", b"{}", datetime(2026, 9, 25, tzinfo=UTC))
        if error is not None:
            raise error
        return 0

    return _run


def _manifests(root):
    return RawStore(root, OPERATOR_SOURCE_SLUG).manifest_paths()


def test_main_flushes_attestations_to_the_raw_store_after_commit(monkeypatch, tmp_path):
    """The raw manifest lands only once the transaction it describes has committed."""
    monkeypatch.setenv(RAW_ROOT_ENV, str(tmp_path))
    recording = patch_job_runtime(monkeypatch)
    commits_at_flush: list[int] = []
    real_flush = PendingAttestations.flush

    def _flush(self):
        commits_at_flush.append(recording.committed)
        return real_flush(self)

    monkeypatch.setattr(PendingAttestations, "flush", _flush)

    with patch.object(cli, "_run", _attesting_run()):
        assert cli.main(["--member-id", "29091"]) == 0

    assert commits_at_flush == [1]
    assert len(_manifests(tmp_path)) == 1


def test_main_dry_run_writes_nothing_to_the_raw_store(monkeypatch, tmp_path):
    monkeypatch.setenv(RAW_ROOT_ENV, str(tmp_path))
    recording = patch_job_runtime(monkeypatch)

    with patch.object(cli, "_run", _attesting_run()):
        assert cli.main(["--dry-run", *["--member-id", "29091"]]) == 0

    assert recording.rolled_back == 1
    assert not (tmp_path / OPERATOR_SOURCE_SLUG).exists()


def test_main_validation_failure_writes_nothing_to_the_raw_store(monkeypatch, tmp_path):
    monkeypatch.setenv(RAW_ROOT_ENV, str(tmp_path))
    patch_job_runtime(monkeypatch)

    with patch.object(cli, "_run", _attesting_run(OperatorEventError("rejected"))):
        assert cli.main(["--member-id", "29091"]) == 2

    assert not (tmp_path / OPERATOR_SOURCE_SLUG).exists()


def test_main_a_failed_archive_is_degraded_not_failed(monkeypatch, tmp_path, capsys):
    """The commit landed; only the raw copy did not. Exit 4, with the re-run advice."""
    monkeypatch.setenv(RAW_ROOT_ENV, str(tmp_path))
    recording = patch_job_runtime(monkeypatch)

    def _broken(self):
        raise PermissionError("raw/ is read-only")

    monkeypatch.setattr(PendingAttestations, "flush", _broken)
    with patch.object(cli, "_run", _attesting_run()):
        assert cli.main(["--member-id", "29091"]) == 4

    assert recording.committed == 1
    assert "record the event again as it now stands" in capsys.readouterr().err


# ---- #598 spec § 1.5: never_seated ----


def _never_seated(d=date(2007, 1, 8), **over):
    fields = dict(
        member_id="3476",
        kind="never_seated",
        reason="resigned",
        effective_date=d,
        evidence_url="https://leg.wa.gov/roster.pdf",
    )
    fields.update(over)
    return EventSpec(**fields)


def test_never_seated_dates_the_term_it_never_served():
    """Its date is the first day of that term: 2007-08 opened 2007-01-08 (RCW 44.04.021)."""
    cli._validate(_never_seated())


def test_never_seated_refuses_a_date_that_is_not_a_term_start():
    """Lovick resigned 2007-01-05, but the attestation is about the TERM, not the
    resignation, which a ``departed`` records."""
    with pytest.raises(OperatorEventError, match="first day of the term"):
        cli._validate(_never_seated(d=date(2007, 1, 5)))


def test_never_seated_carries_no_seat():
    with pytest.raises(OperatorEventError, match="must not carry a seat"):
        cli._validate(
            _never_seated(seat_kind="chamber-house", seat_discriminator="ld-44-position-2")
        )


def test_never_seated_takes_a_biennium_instead_of_a_date():
    [spec] = load_specs(
        [
            {
                "member_id": "3476",
                "kind": "never_seated",
                "reason": "resigned",
                "biennium": "2007-08",
                "evidence_url": "https://a",
            }
        ]
    )
    assert spec.effective_date == date(2007, 1, 8)
    [early] = load_specs(
        [
            {
                "member_id": "x:1943",
                "kind": "never_seated",
                "reason": "declined",
                "biennium": "1943-44",
                "evidence_url": "https://a",
            }
        ]
    )
    assert early.effective_date == date(1943, 1, 1)  # before the 1981 floor


def _row(**over):
    return {
        "member_id": "3476",
        "kind": "never_seated",
        "reason": "resigned",
        "evidence_url": "https://a",
        **over,
    }


def test_biennium_dates_only_a_never_seated():
    """``--biennium`` would silently date a death to a term's first day (CR 1)."""
    with pytest.raises(OperatorEventError, match="never_seated only"):
        load_specs([_row(kind="departed", reason="died", biennium="2025-26")])


@pytest.mark.parametrize(
    "over",
    [{"biennium": "2007"}, {"kind": "departed", "reason": "died", "effective_date": "2025-4-19x"}],
)
def test_a_malformed_date_is_a_validation_error_not_a_traceback(over):
    """The job maps only ``OperatorEventError`` onto exit 2 (CR 2)."""
    with pytest.raises(OperatorEventError):
        load_specs([_row(**over)])


def test_the_reason_help_names_every_reason_each_kind_allows():
    """The operator reads ``--help`` to pick a reason (#451 CR 1): a hand-kept list hid
    ``departed``'s ``defeated`` and ``retired`` the day they were added."""
    parser = argparse.ArgumentParser()
    cli._add_args(parser)
    reason = next(a for a in parser._actions if "--reason" in a.option_strings)
    for kind, reasons in cli._REASONS_BY_KIND.items():
        listed = reason.help.split(f"{kind}: ", 1)[1].split(";", 1)[0]
        assert set(listed.split("|")) == reasons, kind
