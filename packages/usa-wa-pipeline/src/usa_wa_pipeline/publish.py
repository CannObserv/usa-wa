"""The dataset publisher (#311): built pipeline duckdb → the published contract.

    python -m usa_wa_pipeline.publish [--db PATH] [--out DIR] [--max-shrink R]

Materializes each published dataset as an immutable versioned directory —
``<out>/<name>/<version>/data.csv + datapackage.json`` — and flips a thin
``catalog.json`` last (spec § Publication contract). A dataset declared with
``partition_by`` (#28 D1b, S2) writes one ``data-<value>.csv`` resource per value
instead, hard-linking each partition whose bytes did not move from the listed
version, and refuses a run that would drop a published partition. A month grain
(``partition_grain="month"``, #28 D1) names each file by the ``YYYY-MM`` of a time
that only advances, so an emptied month moved rather than vanished:

- **Atomic**: a version dir is staged under a dot-tmp name and renamed into
  place; the catalog is written via tmp+rename only after every dataset
  landed. A crash leaves unlisted orphans, never a listed partial.
- **Skip-if-unchanged**: a dataset mints nothing when its content hash AND
  the contract it ships under (``schema_version`` + ``contract_hash``) both
  equal the latest version's — no version churn on a quiet day, and a
  metadata-only contract change still reaches every dataset (#385).
- **Publish gates** (producer-side; PM's applier gates again), each refusing
  the whole run with nothing minted: a missing table; a row count below the
  dataset's committed floor (``min_rows``, #472), which no flag lifts; a
  row-count shrink beyond ``max_shrink`` (default 10%) against the max of the
  last :data:`SHRINK_WINDOW` versions (#472) — retraction=absence makes a
  degraded harvest look like mass retraction, so a shrunken dataset never ships
  silently, and ``--max-shrink 1.0`` is the deliberate operator override for
  a real contraction; a dataset whose published contract changed while its
  ``schema_version`` stood still; and a ``schema_version`` declared below the
  one already published (#385).
- **Lineage** from the dbt manifest (``derived_from`` = the dataset's direct
  model parents), never hand-maintained, and read fresh every run: an
  unchanged dataset's carried-forward catalog entry gets today's parents
  (#388), while its version dir's datapackage keeps the ones it shipped
  with. Lineage never mints (CR 6). The dataset *list* is deliberate
  config (:data:`PUBLISHED_DATASETS` — publishing is a decision). A table with
  no dbt model behind it publishes with empty lineage rather than being
  special-cased, which is what let ``pm_anchors`` (#354) ride this path until
  #314 retired it. No live dataset needs the fallback today; it stays because
  special-casing is the thing being avoided.
- **Heartbeat** (#386): the catalog's top-level ``checked_at`` advances on
  every run that is not refused, mint or no mint, beside ``stale_after`` —
  the deadline for the next one (:func:`stale_after`). Per-entry
  ``generated_at`` is the version's mint time and does not move on a quiet day.
- Versions are timestamps plus a collision token
  (``v20260903T120000Z-a1b2c3``); the catalog lists only the latest.
- **Retention** (#396): nothing prunes today; every version dir is kept. What
  makes pruning tractable is that ``catalog.json`` publishes only
  ``latest_version``: no other version is addressable by promise, and no
  ``derived_from`` edge names one. Skip-if-unchanged hashes a DETERMINISTIC
  export (``order by all``), so a quiet dataset mints nothing on a quiet day.
  Not every dataset is quiet, though: ``stg_raw_fetches`` is the ledger of the
  daily fetches, so it mints daily by construction. The pruner to come (#670)
  removes only a version the backup's receipt proves is in the bucket. It keeps the
  latest version; the newest :data:`SHRINK_WINDOW` (the floor: the #472
  baseline is read from these dirs, and because the override replay reads
  further back, a prune that would move :func:`_shrink_baseline` is refused);
  and, of the two crosswalks, every version that was latest within the backup's
  ``db/`` lifecycle (90 days today; the restore's check reads a non-latest one).
  It lives here and runs in this step, after the catalog flip: it is a second
  writer of this tree under #357. ``datasets_size`` watches the tree's size. The
  full contract: ``docs/PIPELINE-PUBLICATION.md`` § Retention.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import secrets
import shutil
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, time, timedelta
from pathlib import Path
from typing import Any, Literal, get_args

import duckdb

from clearinghouse_core.job import JobContext, JobResult, run_job
from clearinghouse_core.logging import get_logger

logger = get_logger(__name__)

#: Stable ledger identity (#178).
JOB_SLUG = "dataset-publish"


#: The CSV serialisation every published dataset uses, declared rather than
#: left for a consumer to sniff (#357). These are duckdb ``COPY``'s defaults,
#: verified against its output rather than assumed — the point is that the
#: contract now says so out loud, in the datapackage a client already reads.
#:
#: It exists because the bytes are the product: two producers of the same rows
#: diverged on line endings alone (#354), which cost 12,462 bytes and a second,
#: conflicting sha256 for identical content. A digest is only meaningful once
#: the serialisation behind it is pinned.
#:
#: ``nullSequence`` is worth stating: duckdb writes NULL as a bare empty field
#: and an empty string as ``""``, so the two remain distinguishable on the wire.
CSV_DIALECT: dict[str, object] = {
    "delimiter": ",",
    "lineTerminator": "\n",
    "quoteChar": '"',
    "doubleQuote": True,
    "nullSequence": "",
    "header": True,
}


@dataclass(frozen=True)
class ContractRelease:
    """One version of one dataset's published contract (#385).

    ``columns`` is the ordered field list that version describes, and it is the
    whole mechanism: change a published model's columns and
    ``test_every_declared_contract_matches_the_build`` goes red, and the only way
    to green it is appending a new release. The bump falls out of the mechanism
    rather than depending on a reviewer noticing one was owed.

    It records NAMES, not types. Types are declared once, on the model: every
    dbt Python model casts to its ``*_SCHEMA`` (#361), and ``test_model_schemas``
    pins them in the hermetic build. A type change under an unbumped version is
    caught by the publisher's own gate below, which compares the full
    fingerprint — types included — against what was LAST PUBLISHED.

    Names over a digest for the same reason a diff beats a checksum in review: a
    contract change reads here as ``+ "party"``, which a reviewer can check
    against the model. An opaque hash is unreviewable, and a stale one is
    unverifiable in a tier that cannot recompute it.

    ``note`` is why the version exists, kept beside the number rather than in a
    module-level changelog that drifts from the entries it describes.
    """

    version: str
    columns: tuple[str, ...]
    note: str


@dataclass(frozen=True)
class FieldDoc:
    """What one published column means (#501 D8): a Frictionless ``description``,
    and — for a closed vocabulary — its ``constraints.enum``.

    The description is prose and stays out of the contract fingerprint, so
    documenting a dataset never moves its ``contract_hash``. The enum is contract:
    a consumer branches on it, so it enters the fingerprint, but only where one is
    declared — no undocumented dataset's hash moves, and a later change to a
    declared enum does move it, as a contract change should.
    """

    description: str
    enum: tuple[str, ...] | None = None


#: The grains a dataset may declare beside ``None`` (the value itself). Typed, so a misspelt
#: grain is a type error before it is the runtime refusal in ``__post_init__`` (CR 9).
PartitionGrain = Literal["month"]
PARTITION_GRAINS: tuple[str, ...] = get_args(PartitionGrain)


@dataclass(frozen=True)
class PublishedDataset:
    """A dataset the publisher asserts, and the history of its contract (#385).

    The version is PER-DATASET. It was one module constant stamped onto whatever
    minted next, which made a dataset's major encode *when it last minted* rather
    than what its shape is: carry-forward plus skip-if-unchanged spread seven
    values across sixteen datasets at once, two of them two majors apart with
    identical contracts. power-map's puller pins a major and refused ``persons``
    and ``person_crosswalk`` over #314's 2.0.0 bump, whose entire content was
    ``pm_anchors`` leaving the catalog — neither dataset's shape had moved by a
    single field. A consumer correctly implementing semver was refusing a dataset
    over a bump that asserted nothing about it.

    ``min_rows`` is the dataset's absolute floor (#472): a build with fewer rows
    refuses the run whatever its history says, and ``--max-shrink`` does not lift
    it — a flag lasts one run, and the floor is there again the next night. A real
    contraction below it is a reviewed commit lowering the number. ``None`` means
    no floor was decided; ``test_every_published_dataset_declares_a_floor`` keeps
    it out of :data:`PUBLISHED_DATASETS`, where ``0`` is the way to say "none".
    """

    name: str
    tier: str
    releases: tuple[ContractRelease, ...]
    min_rows: int | None = None
    #: Column → what it means, published on the datapackage field (#501 D8).
    fields: Mapping[str, FieldDoc] = field(default_factory=dict)
    #: #28 D1b (S2): publish one ``data-<value>.csv`` resource per value of this column, and
    #: hard-link a partition whose bytes did not move from the version before, so a quiet
    #: closed biennium costs a new version no bytes. ``None`` is the one ``data.csv``.
    partition_by: str | None = None
    #: #28 D1 (owner, 12-17): how a value of ``partition_by`` names its file. ``None`` is the
    #: value itself; ``"month"`` is the ``YYYY-MM`` its ISO-8601 text starts with, for a ledger
    #: keyed on a time that only advances (``stg_raw_fetches``: a resource's newest fetch).
    partition_grain: PartitionGrain | None = None

    def __post_init__(self) -> None:
        if unknown := sorted(set(self.fields) - set(self.columns)):
            raise ValueError(f"{self.name}: documents columns its release lacks: {unknown}")
        if self.partition_by is not None and self.partition_by not in self.columns:
            raise ValueError(
                f"{self.name}: partition column {self.partition_by!r} is not in its release"
            )
        if self.partition_grain is not None and (
            self.partition_by is None or self.partition_grain not in PARTITION_GRAINS
        ):
            raise ValueError(
                f"{self.name}: partition grain {self.partition_grain!r} needs a partition "
                f"column and one of {PARTITION_GRAINS}"
            )

    @property
    def schema_version(self) -> str:
        """The version this dataset publishes today: its latest release."""
        return self.releases[-1].version

    @property
    def columns(self) -> tuple[str, ...]:
        """The ordered field list :attr:`schema_version` claims to describe."""
        return self.releases[-1].columns


def contract_fingerprint(
    *,
    name: str,
    tier: str,
    fields: Sequence[dict[str, str]],
    dialect: dict[str, object] | None = None,
    partition_by: str | None = None,
    partition_grain: PartitionGrain | None = None,
) -> str:
    """Hash the published contract of one dataset (#385).

    Covers exactly what a consumer binds to: the dataset's name, its tier (the
    subscribe signal — ``conformed`` → ``internal`` is a contract downgrade), the
    ORDERED field list with types, and the CSV dialect. Order is in because "an
    appended column is a minor" only holds for a positional reader.

    Lineage is deliberately absent, and is not a parameter (CR 6): ``derived_from``
    comes from the dbt manifest, so folding it in would churn every downstream
    dataset's version whenever an *intermediate* model was refactored, for no
    consumer-visible change. It was briefly accepted-and-ignored here, which is
    the same defect #385 filed — a field that does not mean what its name says.
    ``test_the_contract_hash_is_blind_to_a_lineage_change`` pins the exclusion
    against a real publish instead. Out for the same reason: ``rows``, ``bytes``,
    the data hash and ``generated_at``, which describe the bytes of one snapshot
    rather than the contract they were published under.

    It ships as ``contract_hash`` beside ``schema_version``, because the question
    a consumer actually asks is "is this the shape I validated?" — a hash answers
    it and cannot lie, where a major can and did.

    ``partition_by`` (#28 D1b) is the file layout, which a consumer reads by: in the payload
    only when set, so no unpartitioned dataset's hash moved when it was added.
    ``partition_grain`` likewise: a month's file names a month, not a value.
    """
    payload = {
        "name": name,
        "tier": tier,
        "format": "csv",
        "dialect": CSV_DIALECT if dialect is None else dialect,
        "fields": [
            {
                "name": f["name"],
                "type": f["type"],
                **({"constraints": f["constraints"]} if "constraints" in f else {}),
            }
            for f in fields
        ],
        **({"partition_by": partition_by} if partition_by is not None else {}),
        **({"partition_grain": partition_grain} if partition_grain is not None else {}),
    }
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return "sha256:" + hashlib.sha256(canonical.encode()).hexdigest()


#: What each column of the four #501 datasets means (D8). Prose for a reader;
#: only an ``enum`` is contract, so enums are declared on the four NEW closed
#: vocabularies alone — one on a standing column (``roles.role_type``) would move a
#: hash that no version bump accompanies, and the publisher would refuse the run.
PERSON_FIELDS: dict[str, FieldDoc] = {
    "entity_id": FieldDoc("The person's registry ULID; stable across rebuilds."),
    "name_full": FieldDoc(
        "The name as the winning source prints it — roster > WSL > PDC, newest "
        "attestation first. A married-name form is kept exactly as printed."
    ),
    "name_source": FieldDoc(
        "Which source supplied name_full: roster, wsl or pdc. roster includes the members "
        "PDF's officers table (#479), which alone names a President of the Senate who never "
        "sat."
    ),
    "name_own": FieldDoc(
        "Her own name, where the roster prints a married-name form: extracted where her "
        "given name is printed in it, the honorific dropped where it is her own name with "
        "one, null where only her husband's name is printed. Null on every other row — not "
        "a display name. Read coalesce(name_own, name_full)."
    ),
}

ASSIGNMENT_FIELDS: dict[str, FieldDoc] = {
    "entity_id": FieldDoc("The holder's registry ULID (persons.entity_id)."),
    "member_id": FieldDoc(
        "The holder's id in the source's identity space: a WSL member id, or a roster "
        "<fold>:<first year> key."
    ),
    "source": FieldDoc(
        "Which identity space member_id belongs to: usa_wa_legislature (numeric WSL ids) "
        "or usa_wa_legislature_roster (<fold>:<year> keys)."
    ),
    "role_key": FieldDoc("The slot this tenure fills; joins roles.role_key."),
    "span_kind": FieldDoc(
        "What the tenure tracks: party, chamber-senate, committee or chamber-house; or, from "
        "the 2026 general (#600), chamber-senate-elect / chamber-house-elect: a member-elect, "
        "elected and not yet seated, from general election day to the day before the term; "
        "or, from 1991-92 (#650, #678), committee-chair / committee-vice-chair / "
        "committee-ranking-member / committee-assistant-ranking-member: a committee title "
        "seen signed on a committee report (2003-04 on), adopted in a day-one Journal (2025 "
        "on) or listed in a telephone directory edition, one span per biennium, within the "
        "holder's membership of that committee (before 1999-00, which archives none, the "
        "holder's service); or (#479) president: the President of the Senate, one span per "
        "session of the members PDF's table, 1889 on, discriminated by the Senate org. The "
        "President also holds committee-chair on Senate Rules ex officio (membership_type), "
        "in each biennium from 1991-92 a directory or day-one Journal lists it. Or, from "
        "the 2027-28 caucus slates (#676), committee-chair-elect / committee-vice-chair-elect "
        "/ committee-ranking-member-elect / committee-assistant-ranking-member-elect: an "
        "officer a caucus proposes before the chamber adopts it on day one, never active; "
        "its start the caucus's vote where a source dates it (#727; HDC 2027-28), else a "
        "dated window from general election day to the first caucus revision "
        "naming it, its end the eve of day one, or, when a later revision of the same "
        "caucus drops it, a dated window before that revision."
    ),
    "span_discriminator": FieldDoc(
        "What the span is scoped to: an LD, a position, a committee. A committee is its WSL "
        "id, or for a projected officer (committee-*-elect) of a committee WSL had not listed "
        "(#722), a provisional_committee_... id, which is not numeric."
    ),
    "span_start_biennium": FieldDoc(
        "The biennium the tenure was first attested in; part of span_key."
    ),
    "span_end_biennium": FieldDoc("The biennium the tenure was last attested in."),
    "valid_from": FieldDoc(
        "The earliest the tenure can have started (see start_basis and valid_from_latest)."
    ),
    "valid_to": FieldDoc(
        "The latest the tenure can have ended — a HANDOFF date: a successor may open on the "
        "same day, so an occupancy check reads it as exclusive. Null while still serving."
    ),
    "is_active": FieldDoc(
        "Still serving: valid_to is null — the tenure reaches the current term (#598: the term "
        "flips on the second Monday in January, so a departing member reads active until then). "
        "Never true for a member-elect (#600), who isn't serving: ask who is elected on a day "
        "by valid_from/valid_to, not by is_active."
    ),
    "span_key": FieldDoc(
        "The row's name: entity_id|role_key|span_kind|span_discriminator|span_start_biennium."
    ),
    "start_basis": FieldDoc(
        "Where valid_from came from. dated: a source states it (an operator event, a day; "
        "for a committee officer, #675, the day-one Journal that adopts them; for a "
        "President of the Senate in a biennium no members PDF prints yet, #695, the day-one "
        "Journal whose opening names them presiding); "
        "derived: a rule moved it onto another tenure's boundary — an inference, not "
        "evidence; observed: the first day of the first TERM the tenure is attested in (#598: "
        "from 1981 the second Monday in January, RCW 44.04.021; Jan 1 before). "
        "Never open.",
        enum=("dated", "derived", "observed"),
    ),
    "end_basis": FieldDoc(
        "Where valid_to came from: dated, derived or observed as for start_basis (observed: "
        "the last day of the last attested term, the day before the next term opens), or "
        "open while still serving.",
        enum=("dated", "derived", "observed", "open"),
    ),
    "valid_from_latest": FieldDoc(
        "The latest the true start can be: [valid_from, valid_from_latest] holds it. Equal "
        "to valid_from when dated to the day; the attested term's last day, clamped by "
        "valid_to, when observed or derived; no later than the first sighting where one is "
        "recorded (#650: the first report a committee officer signed under the title). "
        "For a projected committee officer (committee-*-elect, #676), whose dated start, "
        "where no source dates the caucus's vote, is a window from general election day to "
        "the first caucus revision naming it, a consumer that stores one start date takes "
        "valid_from_latest where it differs from valid_from (#727): the first evidence the "
        "caucus had decided. A member-elect (chamber-house-elect, chamber-senate-elect, "
        "#600) is dated from general election day: the race's call lies between it and "
        "valid_from_latest, the first evidence of the result (a late listing only moves it "
        "later), never a decision still to come. A consumer that stores one start date keeps "
        "a member-elect's valid_from. Every other span keeps valid_from too: a dated month "
        "or year window, or an observed or derived start, ends far later than the tenure "
        "began."
    ),
    "valid_to_earliest": FieldDoc(
        "The earliest the true end can be: [valid_to_earliest, valid_to] holds it. Equal to "
        "valid_to when dated to the day; the attested term's first day, clamped by "
        "valid_from, otherwise; no earlier than the last sighting where one is recorded "
        "(#650). Null while open."
    ),
    "membership_type": FieldDoc(
        "How the tenure holds its role. principal: in its own right — the only kind that "
        "counts toward role_periods.max_holders; substitute: serving while the principal is "
        "on leave; acting: holding the title for now (#650: an Acting Chair; #479: an acting "
        "President of the Senate); ex_officio: by virtue of another office (#479: the Lt. "
        "Governor as President of the Senate, and as the chair of Senate Rules).",
        enum=("principal", "substitute", "ex_officio", "acting"),
    ),
}

ROLE_FIELDS: dict[str, FieldDoc] = {
    "entity_id": FieldDoc(
        "The role's registry ULID; null only for a seat the registrar did not bind."
    ),
    "role_key": FieldDoc(
        "The deterministic structural key a subscriber matches a slot on: a pure function "
        "of the seat."
    ),
    "role_type": FieldDoc(
        "The kind of slot: party_member, committee_member, state_senator or "
        "state_representative; or (#600) state_senator_elect / state_representative_elect, a "
        "seat-elect: role a member-elect holds before the term opens; or (#650) "
        "committee_chair, committee_vice_chair, committee_ranking_member or "
        "committee_assistant_ranking_member, a committee officer role on the committee org; "
        "or (#479) president_of_the_senate, president-role:usa_wa_senate on the Senate org; "
        "or (#676) committee_chair_elect, committee_vice_chair_elect, "
        "committee_ranking_member_elect or committee_assistant_ranking_member_elect, the "
        "projected officer role a caucus proposes on the committee org before day one."
    ),
    "name": FieldDoc(
        "A display name for the slot; a qualified committee officer role is named by the "
        "title WSL prints (Vice Chair, Operating; Co-Chair; 2nd Vice Chair); a projected "
        "one (#676) by its title -elect, as the caucus prints it (Chair-elect; Vice "
        "Chair-elect, Operating)."
    ),
    "span_kind": FieldDoc("The span_kind of the tenures that fill it."),
    "span_discriminator": FieldDoc("The span_discriminator of the tenures that fill it."),
    "org_source_id": FieldDoc(
        "The organization the slot belongs to, by its source id: text, not always a number "
        "(usa_wa_senate; #722, provisional_committee_...)."
    ),
    "org_entity_id": FieldDoc("The organization's registry ULID."),
    "district": FieldDoc("The legislative district number; null off a district seat."),
    "qualifier": FieldDoc(
        "The seat label, where the source has one: Position 1 or 2 for a House seat; null "
        "for a Senate seat, which has none; for a committee officer role (#650), the "
        "qualifier WSL prints with the title (Operating, Capital; Co, 2nd), a role of its own. "
        "Never invented."
    ),
}

ROLE_PERIOD_FIELDS: dict[str, FieldDoc] = {
    "role_key": FieldDoc("The role this period describes; joins roles.role_key."),
    "valid_from": FieldDoc(
        "The period's first day, a term's first day (#598: from 1981 the second Monday in "
        "January; Jan 1 before); for a seat-elect role (#600), the first general election day "
        "it covers."
    ),
    "valid_to": FieldDoc(
        "The period's LAST day, inclusive — unlike assignments.valid_to, a handoff date. "
        "Periods tile: the next one opens the day after. Null through the present."
    ),
    "max_holders": FieldDoc(
        "The most principals the role seats at once; null for no limit (party, committee; "
        "and a committee officer role, #650, whose observed spans overlap across a "
        "mid-session change; and the President of the Senate, #479, whose 1909 and 1919 "
        "holders follow each other inside a month the table dates). One for a seat-elect "
        "role (#600)."
    ),
    "max_holders_basis": FieldDoc(
        "Where max_holders came from. kind: the seat kind's rule (one per Senate seat, House "
        "Position or seat-elect role; no limit for a party or committee); roster: counted from the "
        "roster's bare multi-row listing (the 1889 Senate).",
        enum=("kind", "roster"),
    ),
}

#: Provenance, on every legislation dataset (#28 D1): the raw wire a row was read from.
_LEGISLATION_PROVENANCE: dict[str, FieldDoc] = {
    "source": FieldDoc("The raw-store source the row was read from: the WSL SOAP source."),
    "resource_id": FieldDoc(
        "The raw resource the row was read from; joins stg_raw_fetches for its sha256, fetch "
        "time and URL."
    ),
}

#: A version's identity, shared by every per-version dataset (#28 D1).
_VERSION_KEY: dict[str, FieldDoc] = {
    "biennium": FieldDoc("The biennium, YYYY-YY (2025-26). Each biennium is its own file."),
    "bill_id": FieldDoc(
        "WSL's id for the version (HB 1000, ESSB 5167): opaque, never parsed. With biennium, "
        "the version's key. Engrossing renames a version (SB 5175 becomes ESB 5175), and once a "
        "biennium has closed WSL lists only the last name: an older source can name one that "
        "bill_versions does not list."
    ),
}

BILL_FIELDS: dict[str, FieldDoc] = {
    "bill_key": FieldDoc(
        "The bill: <namespace>:<biennium>:<number> (bill:2025-26:1000). Structural, not a "
        "registry entity; every version of the bill shares it."
    ),
    "namespace": FieldDoc(
        "bill for a bill, resolution, memorial or appointment (their numbers never collide "
        "within a biennium); initiative for an initiative.",
        enum=("bill", "initiative"),
    ),
    "biennium": FieldDoc("The biennium, YYYY-YY. Each biennium is its own file."),
    "bill_number": FieldDoc("The bill's number within its biennium."),
    "legislation_type": FieldDoc(
        "WSL's legislation type code (B, CR, GA, I, JM, JR, R), from GetLegislationTypes."
    ),
    "original_agency": FieldDoc(
        "The chamber of origin, House or Senate; null for an initiative filed in both."
    ),
    "active": FieldDoc("Whether any version of the bill is active."),
    "current_bill_id": FieldDoc(
        "The current version: the latest active one (older listings flag every version "
        "active). Null when no version is active."
    ),
    "short_description": FieldDoc("The current version's short description (else the latest's)."),
    "long_description": FieldDoc("The current version's long description (else the latest's)."),
    "legal_title": FieldDoc("The current version's legal title (else the latest's)."),
    "first_introduced_date": FieldDoc(
        "The earliest introduced date among the bill's versions; null when none has one."
    ),
    **_LEGISLATION_PROVENANCE,
}

BILL_VERSION_FIELDS: dict[str, FieldDoc] = {
    **_VERSION_KEY,
    "entity_id": FieldDoc(
        "The version's registry ULID (kind bill_version), keyed "
        "<WSL source>:<biennium>:<bill_id>. Stable across re-reads."
    ),
    "bill_key": FieldDoc("The bill this version is a version of; joins bills."),
    "bill_number": FieldDoc("The bill's number within its biennium."),
    "substitute_version": FieldDoc("0 for the original, 1 for the first substitute (S), 2 (2S)."),
    "engrossed_version": FieldDoc("0 unless engrossed: 1 (E), 2 (2E), and so on."),
    "legislation_type": FieldDoc("WSL's legislation type code (B, CR, GA, I, JM, JR, R)."),
    "original_agency": FieldDoc("The chamber of origin, House or Senate."),
    "active": FieldDoc("WSL's Active flag for the version."),
    "introduced_date": FieldDoc(
        "The day the version was introduced; null where WSL gives none (its 0001-01-01)."
    ),
    "request": FieldDoc("The drafting request number (H-0113.1); null where WSL gives none."),
    "state_fiscal_note": FieldDoc("Whether a state fiscal note is attached."),
    "local_fiscal_note": FieldDoc("Whether a local fiscal note is attached."),
    "appropriations": FieldDoc("Whether the version carries appropriations."),
    "requested_by_governor": FieldDoc("Whether the Governor requested it."),
    "requested_by_budget_committee": FieldDoc("Whether a budget committee requested it."),
    "requested_by_department": FieldDoc("Whether a state agency requested it."),
    "requested_by_other": FieldDoc("Whether another party requested it."),
    "short_description": FieldDoc("WSL's short description."),
    "long_description": FieldDoc("WSL's long description."),
    "legal_title": FieldDoc("The legal title (AN ACT Relating to ...)."),
    "current_status": FieldDoc(
        "The status code of the newest action (bill_actions), else of the version's own dated "
        "status; opaque, trimmed."
    ),
    "current_status_date": FieldDoc("The day current_status was reached."),
    "prime_sponsor_wsl_id": FieldDoc(
        "WSL's id for the prime sponsor; null for none (an appointment). 5592 is the People, "
        "an initiative's sponsor."
    ),
    "prime_sponsor_entity_id": FieldDoc(
        "The prime sponsor's person ULID (person_crosswalk); null where none resolves (the People)."
    ),
    "sponsor_list_bill_id": FieldDoc(
        "The version whose sponsor list (bill_sponsorships) this one takes: itself, or for an "
        "engrossed version its un-engrossed sibling (engrossing never changes the list). Null "
        "for a type with no sponsors (appointments, initiatives)."
    ),
    "listed_only": FieldDoc(
        "Only WSL's by-year listing carries the version so far, so its descriptive fields are "
        "null; true for a biennium the backfill has yet to read in detail."
    ),
    **_LEGISLATION_PROVENANCE,
}

BILL_SPONSORSHIP_FIELDS: dict[str, FieldDoc] = {
    **_VERSION_KEY,
    "observation": FieldDoc(
        "first_seen: the list on the version's first night; settled: after WA's 24-hour "
        "window (a closed biennium has only this one).",
        enum=("first_seen", "settled"),
    ),
    "observed_at": FieldDoc("When the list was read: the wire's fetch time, UTC."),
    "sponsor_wsl_id": FieldDoc("WSL's id for the sponsor: a member or a committee."),
    "sponsor_kind": FieldDoc(
        "person or committee: which crosswalk resolves the id. Null where neither does (a "
        "build warning names each).",
        enum=("person", "committee"),
    ),
    "sponsor_entity_id": FieldDoc(
        "The sponsor's ULID: a person (person_crosswalk) or a committee (org_crosswalk)."
    ),
    "sponsor_type": FieldDoc(
        "primary or secondary, as WSL lists it.", enum=("primary", "secondary")
    ),
    "rank": FieldDoc(
        "The sponsor's place in the list, from 1. WSL's Order starts at 0 or 1 by era, so it "
        "is read as a rank, never an index."
    ),
    **_LEGISLATION_PROVENANCE,
}

BILL_ACTION_FIELDS: dict[str, FieldDoc] = {
    **_VERSION_KEY,
    "action_date": FieldDoc("The day of the action."),
    "ordinal": FieldDoc(
        "The action's 1-based place among the version's actions that day, in the one status "
        "read authoritative for the day. With biennium, bill_id and action_date, the key: "
        "repeats of one line are kept, told apart."
    ),
    "bill_key": FieldDoc("The bill; null for a version bill_versions does not carry."),
    "history_line": FieldDoc("WSL's history line, as printed."),
    "status_code": FieldDoc("The status code the action left the version in; opaque, trimmed."),
    "amended_by_opposite_body": FieldDoc("WSL's AmendedByOppositeBody flag."),
    "partial_veto": FieldDoc("WSL's PartialVeto flag."),
    "veto": FieldDoc("WSL's Veto flag."),
    "amendments_exist": FieldDoc("WSL's AmendmentsExist flag."),
    **_LEGISLATION_PROVENANCE,
}

BILL_COMPANION_FIELDS: dict[str, FieldDoc] = {
    **_VERSION_KEY,
    "companion_biennium": FieldDoc("The companion's biennium."),
    "companion_bill_id": FieldDoc("The companion version's WSL id: a link, never a merge."),
    "companion_status": FieldDoc("The companion's status code as WSL gives it; opaque, trimmed."),
    **_LEGISLATION_PROVENANCE,
}

_STUB = (
    "a name-blanked stub: WSL's GetSponsors row for a superseded or departed (member, chamber) "
    "tenure, with a real member_id but no first or last name, party or district"
)

#: ``stg_wsl_sponsors`` (#755: the first staging release to describe its fields).
SPONSOR_FIELDS: dict[str, FieldDoc] = {
    "biennium": FieldDoc("The biennium of the GetSponsors listing (2025-26)."),
    "member_id": FieldDoc(
        "WSL's member id, stable across endpoint, biennium and chamber: the WSL person key in "
        "person_crosswalk."
    ),
    "agency": FieldDoc(
        "The chamber of this tenure, House or Senate. A member who changed chambers has a row "
        "for each in that biennium."
    ),
    "name": FieldDoc("WSL's Name (Sharon Shewmake), as served; a single space on a stub."),
    "long_name": FieldDoc(
        "WSL's LongName (Senator Shewmake), as served; the bare title on a stub."
    ),
    "first_name": FieldDoc("WSL's FirstName, as served; null on a stub."),
    "last_name": FieldDoc("WSL's LastName, as served; null on a stub."),
    "party": FieldDoc("WSL's party code (D, R), as served; null on a stub."),
    "district": FieldDoc("The legislative district, as served; null on a stub."),
    "stub": FieldDoc(
        f"true for {_STUB}. The member left the Legislature, or moved to the other chamber, where "
        "they have a named row. Kept as evidence (#364); never a listing of a sitting member."
    ),
    "source": FieldDoc("The raw-store source the row was read from: the WSL SOAP source."),
    "resource_id": FieldDoc(
        "The sponsors:<biennium> wire the row was read from; joins stg_raw_fetches."
    ),
}

#: ``stg_wsl_first_seen`` (#600; #755 describes its fields).
FIRST_SEEN_FIELDS: dict[str, FieldDoc] = {
    "biennium": FieldDoc("The biennium of the sponsors listing."),
    "member_id": FieldDoc("WSL's member id; one row per member and biennium, either chamber."),
    "first_seen_at": FieldDoc(
        "UTC (…Z): when the archive first held a named listing of the member for the biennium, "
        "or, for a stub, its first stub sighting. An upper bound on WSL's own date, evidence "
        "only from 2027-28 (captured ahead of its term)."
    ),
    "first_sha256": FieldDoc("The digest of the sponsors wire that sighting was read from."),
    "stub": FieldDoc(
        f"true when no archived wire names the member that biennium in either chamber: every "
        f"sighting is {_STUB}. Such a row is no listing and no member-elect evidence."
    ),
    "source": FieldDoc("The raw-store source the row was read from: the WSL SOAP source."),
    "resource_id": FieldDoc("The sponsors:<biennium> resource; joins stg_raw_fetches."),
}

#: The amendments dataset (#719 D2): one row per amendment offering, keyed structurally (D1).
AMENDMENT_FIELDS: dict[str, FieldDoc] = {
    "biennium": FieldDoc("The biennium, YYYY-YY, of year. Each biennium is its own file."),
    "year": FieldDoc(
        "The GetAmendments year the row was read under: an odd year covers the biennium's "
        "first year's sessions, an even year its second's."
    ),
    "name": FieldDoc(
        "WSL's amendment document name (5195-S AMH THAR H2391.1), trimmed: opaque, never parsed."
    ),
    "floor_number": FieldDoc("The floor amendment number; 0 where none was assigned."),
    "ordinal": FieldDoc(
        "1 unless rows share year, name and floor_number (a conference amendment acted on in "
        "each chamber): then the place by floor_action_date (nulls last), then floor_action. "
        "With year, name and floor_number, the key."
    ),
    "bill_id": FieldDoc("WSL's id for the version amended (SSB 5195), as the wire gives it."),
    "bill_number": FieldDoc("The bill's number within its biennium."),
    "bill_key": FieldDoc(
        "The bill, through bill_versions on (biennium, bill_id); null where no version matches."
    ),
    "bill_version_entity_id": FieldDoc(
        "The amended version's ULID (bill_versions.entity_id); null where no version matches."
    ),
    "legislative_session": FieldDoc("The session, as WSL names it (2025 Regular Session)."),
    "amendment_type": FieldDoc("WSL's Type: Floor or Committee as audited; opaque, trimmed."),
    "agency": FieldDoc(
        "The chamber of the floor the amendment was offered on, House or Senate; null on a "
        "committee amendment and on some floor rows."
    ),
    "chamber": FieldDoc(
        "The amendment's chamber, House or Senate: from WSL's amendment document list, else "
        "(no document) the floor's agency; null for a committee amendment with no document."
    ),
    "sponsor_name": FieldDoc(
        "The sponsor as WSL writes it: a member's last name (Wilson, C. for a same-chamber "
        "namesake) or a committee's name; null where WSL names none."
    ),
    "sponsor_kind": FieldDoc(
        "person or committee: the candidates the name matched among. Null where there is no "
        "sponsor or the match was refused.",
        enum=("person", "committee"),
    ),
    "sponsor_wsl_id": FieldDoc("WSL's id for the matched member or committee."),
    "sponsor_entity_id": FieldDoc(
        "The sponsor's ULID: a person (person_crosswalk) or a committee (org_crosswalk)."
    ),
    "sponsor_resolution": FieldDoc(
        "resolved: one member of the floor's chamber, or one committee of the biennium (in the "
        "amendment's chamber where known), answers to the name; for a bare last name several "
        "members share, one left once those the biennium writes with an initial are set aside; "
        "ambiguous: several do; unmatched: none does; none: WSL names no sponsor.",
        enum=("resolved", "ambiguous", "unmatched", "none"),
    ),
    "description": FieldDoc("WSL's description (Striker), as given."),
    "drafter": FieldDoc("The drafting code (H2391.1), as given."),
    "floor_action": FieldDoc(
        "The current action (ADOPTED, NOT ADOPTED, WITHDRAWN, ...): opaque, trimmed, an open "
        "vocabulary; null where none."
    ),
    "floor_action_date": FieldDoc(
        "When floor_action was taken, UTC: WSL's Pacific wall-clock, converted. A time of day "
        "is given 2007-2015; otherwise only the day, published as midnight Pacific (07:00Z or "
        "08:00Z). Null where WSL gives none (its 0001-01-01)."
    ),
    "document_exists": FieldDoc("WSL's DocumentExists flag."),
    "htm_url": FieldDoc("The amendment's text as HTML on lawfilesext: a citation."),
    "pdf_url": FieldDoc("The amendment's text as PDF on lawfilesext: a citation."),
    **_LEGISLATION_PROVENANCE,
}

#: The committee-meeting datasets (#67): the meetings, and the committees each names.
_MEETING_KEY: dict[str, FieldDoc] = {
    "biennium": FieldDoc(
        "The biennium, YYYY-YY, in session on meeting_date: from the second Monday in January "
        "of its odd year, when WSL's own agenda items change label. December's meetings before "
        "a new Legislature are therefore the outgoing biennium's, though the bills pre-filed "
        "that month are the next one's. Each biennium is its own file. Meetings are held from "
        "1999-01-01, so 1997-98 has only that January's first days."
    ),
    "agenda_id": FieldDoc(
        "WSL's AgendaId for the meeting: opaque, stable when it is rescheduled or revised."
    ),
}

COMMITTEE_MEETING_FIELDS: dict[str, FieldDoc] = {
    **_MEETING_KEY,
    "agency": FieldDoc(
        "The body WSL files the meeting under: House, Senate, Joint or Other. A meeting of a "
        "House and a Senate committee together is filed under one of them. Null where WSL gives "
        "none (141 meetings, most of them 1999-00)."
    ),
    "committee_type": FieldDoc(
        "Who meets, as WSL gives it: Full Committee, Executive Committee or Sub Committee from "
        "2017-18. Before that, free text (Conference Committee, Task Force), and null for most "
        "of 1999."
    ),
    "meeting_date": FieldDoc("The day of the meeting, on the Pacific calendar."),
    "starts_at": FieldDoc(
        "The scheduled start, UTC: WSL's Pacific wall-clock, converted. Null where WSL states "
        "only the day (its notes may say when, such as on adjournment of the floor session)."
    ),
    "cancelled": FieldDoc(
        "WSL's Cancelled flag, as last given. A meeting not held may instead be withdrawn: to "
        "count meetings held, leave out both."
    ),
    "revised_at": FieldDoc(
        "When WSL last revised the notice, UTC; null where it was never revised."
    ),
    "room": FieldDoc("The room, as WSL gives it (Senate Hearing Rm 4 and Virtual)."),
    "building": FieldDoc("The building or street address, as given; null where none."),
    "city": FieldDoc("The city; null for a meeting with no place, such as a virtual one."),
    "state": FieldDoc("The state (WA); null where there is no city."),
    "contact_information": FieldDoc("A contact for the meeting, as given; mostly null."),
    "notes": FieldDoc("WSL's notes on the meeting, as given: free text, with line breaks."),
    "withdrawn": FieldDoc(
        "True when WSL no longer lists the meeting; the row is then its last listing. WSL gives "
        "no reason: it may have been called off, or posted in error. Known from 2026-06-30, "
        "when the archive's fetches start; false again if WSL lists it again. Meetings before "
        "2023-01-01 were fetched once, in December 2026: one WSL had already taken down is "
        "absent, not withdrawn."
    ),
    "last_listed_at": FieldDoc(
        "When a fetch last found a withdrawn meeting listed, UTC; null while it is listed."
    ),
    "withdrawn_seen_at": FieldDoc(
        "When a fetch covering its day first found a withdrawn meeting missing, UTC: WSL took "
        "it down between last_listed_at and this. Null while it is listed."
    ),
    "wire_sha256": FieldDoc(
        "The sha256 of the archived wire a withdrawn meeting was last listed in, which its "
        "resource's newest wire no longer shows. Null while it is listed: join stg_raw_fetches "
        "on source and resource_id."
    ),
    **_LEGISLATION_PROVENANCE,
}

MEETING_COMMITTEE_FIELDS: dict[str, FieldDoc] = {
    **_MEETING_KEY,
    "committee_wsl_id": FieldDoc(
        "WSL's id for a committee the meeting names. With agenda_id, the key: most meetings "
        "name one, a joint meeting several."
    ),
    "committee_entity_id": FieldDoc(
        "The committee's organization ULID (organizations.entity_id); null where the registry "
        "does not hold it."
    ),
    "committee_agency": FieldDoc("The committee's own body: House, Senate, Joint or Other."),
    "committee_name": FieldDoc(
        "The committee's name as the meeting's wire prints it; organizations.name is current."
    ),
    **_LEGISLATION_PROVENANCE,
}

#: Their agendas (#67), joined on agenda_id. The biennium is the meeting's, so its text is too,
#: but for the years held: the agenda history arrives a biennium a night.
_AGENDA_KEY: dict[str, FieldDoc] = {
    "biennium": FieldDoc(
        "The meeting's biennium, YYYY-YY, as committee_meetings has it: the one in session on "
        "the meeting's day, from the second Monday in January of its odd year. Each biennium is "
        "its own file. The history is added a biennium at a time from December 2026, newest "
        "first, back to 1999."
    ),
    "agenda_id": FieldDoc(
        "WSL's AgendaId, the meeting's; joins committee_meetings. A meeting with no row in "
        "committee_meeting_agendas has not been asked for yet, or its answer could not be read; "
        "neither is an empty agenda."
    ),
}

MEETING_AGENDA_FIELDS: dict[str, FieldDoc] = {
    **_AGENDA_KEY,
    "item_count": FieldDoc(
        "How many items the agenda lists, as WSL last answered: an upcoming meeting's can still "
        "change. 0 is an agenda that listed nothing. WSL lists nothing for a cancelled meeting, so "
        "its 0 does not mean nothing was ever planned."
    ),
    **_LEGISLATION_PROVENANCE,
}

MEETING_ITEM_FIELDS: dict[str, FieldDoc] = {
    **_AGENDA_KEY,
    "position": FieldDoc(
        "The item's 1-based place in WSL's answer. With agenda_id, the key, but not an identity: "
        "an item has no id of its own, and one inserted above it moves it down."
    ),
    "hearing_type": FieldDoc(
        "WSL's code for what is done with the item, as given: Public, Executive, Work or Agenda "
        "in 2025-26."
    ),
    "hearing_type_description": FieldDoc(
        "The same in words: Public Hearing, Executive Session, Work Session or Agenda."
    ),
    "item_order": FieldDoc(
        "WSL's Order for the item. It repeats within an agenda (a sub-item has its own count): "
        "sort by position."
    ),
    "sort_order": FieldDoc(
        "The item's printed marker, as given: a number, or for a sub-item a letter or a "
        "roman numeral (1, a, b, 2)."
    ),
    "item_biennium": FieldDoc(
        "WSL's Biennium on the item. With bill_id, the version's key in bill_versions, unless "
        "bill_version_inferred."
    ),
    "bill_id": FieldDoc(
        "WSL's BillId, the version as the agenda names it (SHB 1234), opaque; null for an item "
        "about no bill, such as a work session's topic."
    ),
    "item_description": FieldDoc(
        "The item's text, as given: for a bill mostly its title, often with a note such as "
        "(Remote Testimony Available)."
    ),
    "bill_key": FieldDoc(
        "The bill, through the version bill_version_entity_id names; null where no version "
        "matches or bill_id is null."
    ),
    "bill_version_entity_id": FieldDoc(
        "The version's ULID (bill_versions.entity_id); null where bill_key is. Where "
        "bill_version_inferred is true it is the engrossed version, not the text heard."
    ),
    "bill_version_inferred": FieldDoc(
        "False where bill_versions lists the version the agenda names. True where it lists it only "
        "under a later name: engrossing renames a version (SB 5175 becomes ESB 5175), and WSL "
        "lists just the last name once a biennium has closed. Null where bill_key is."
    ),
    **_LEGISLATION_PROVENANCE,
}

#: The preserved bill and amendment text (#748, spec § The dataset): one row per version held.
DOCUMENT_VERSION_FIELDS: dict[str, FieldDoc] = {
    "biennium": FieldDoc(
        "The biennium whose WSL document list names the document, YYYY-YY. Each biennium is its "
        "own file."
    ),
    "document_class": FieldDoc(
        "WSL's Class: Bills (bills in every version, resolutions, memorials, texts as passed, "
        "session laws) or Amendments.",
        enum=("Bills", "Amendments"),
    ),
    "document_name": FieldDoc(
        "WSL's Name for the document (1217-S.E, 1217-S AMH THAR H2391.1): opaque, never parsed. "
        "With biennium and document_class, the document; with captured_at too, the key. For "
        "Amendments it is amendments.name."
    ),
    "captured_at": FieldDoc(
        "When this service first fetched this version, UTC: an upper bound on when the text "
        "appeared, never its date. A document that returns to earlier bytes gets a new row."
    ),
    "superseded_at": FieldDoc(
        "When this service first fetched the document's next version, UTC; null on the newest "
        "held. The next version's row waits until its bytes are confirmed in the bucket, so a "
        "document can briefly have no open row: its newest text is held, not yet published."
    ),
    "document_type": FieldDoc(
        "WSL's Type, trimmed: a kind of document for Bills (House Bills, Session Laws), the "
        "chamber for Amendments (House, Senate). From WSL's newest list, so it is the same on "
        "all of a document's rows and can change on a published one."
    ),
    "document_kind": FieldDoc(
        "WSL's ShortFriendlyName: the version for Bills (Substitute Bill, Session Law), a short "
        "description for Amendments. From WSL's newest list, as document_type is."
    ),
    "bill_id": FieldDoc(
        "WSL's BillId (SHB 1217), from its newest list; null where it gives none. It doesn't "
        "tell an original bill from its engrossed text: document_name does."
    ),
    "bill_key": FieldDoc(
        "The bill, through bill_versions on (biennium, bill_id): a link, not an identity, since "
        "many documents share one. Null where no version matches (a few resolutions WSL's bill "
        "feed doesn't list) or bill_id is null."
    ),
    "raw_sha256": FieldDoc(
        "The sha256 of the text's bytes as served. The bytes a row names never change."
    ),
    "raw_uri": FieldDoc(
        "Where the bytes are kept: a gs:// object, uncompressed, whose bytes hash to raw_sha256. "
        "The bucket is private. Every row's object was confirmed there before it was published."
    ),
    "raw_bytes": FieldDoc("The text's size in bytes, uncompressed."),
    "htm_url": FieldDoc(
        "Where the text was fetched from on lawfilesext: a citation. The server rewrites files "
        "in place, so it may serve a later version now."
    ),
    "pdf_url": FieldDoc(
        "The same document as PDF, from the list at capture: a citation; the PDF is not kept. "
        "Null where WSL lists none."
    ),
    "document_created_at": FieldDoc(
        "WSL's creation date for the HTM file, from the list at capture, UTC; null where it "
        "gives none."
    ),
    "listed_modified_at": FieldDoc(
        "WSL's change date for the HTM file, from the list at capture, UTC; null where it gives "
        "none. A file rewritten after the list was read has a later served_modified_at."
    ),
    "served_modified_at": FieldDoc(
        "The response's HTTP Last-Modified at capture, UTC; null where none was sent. When the "
        "server last wrote the file, not when the text changed: a file from 2005 was served as "
        "written in 2012."
    ),
    "source": FieldDoc("The raw-store source of the list the row cites: the WSL SOAP source."),
    "resource_id": FieldDoc(
        "The WSL document list for the row's biennium and class, which names the document, or "
        "did: one that leaves the list keeps its rows. Joins stg_raw_fetches, whose sha256 is "
        "the list's; the text's is raw_sha256."
    ),
}

#: The RCW and WAC index (#761, epic #754): the same columns for both codes, but the
#: publications' WSR issue.
_OCR_PROVENANCE: dict[str, FieldDoc] = {
    "source": FieldDoc(
        "The raw-store source the row was read from: the Code Reviser's file server, one source "
        "per code."
    ),
    "resource_id": FieldDoc(
        "The raw resource the row was read from; joins stg_raw_fetches, whose sha256 is that "
        "resource's newest page (wire_sha256 names the one read)."
    ),
}
_OCR_CURRENCY = FieldDoc(
    "The currency date of the publication this row belongs to. Every row of a code's titles, "
    "chapters and sections carries one date: a version is one complete snapshot, and the last "
    "one stands until the next is complete."
)
_OCR_WIRE_CURRENCY = FieldDoc(
    "The currency date of the publication whose page this row was read from. It equals "
    "currency_date unless the chapter's file couldn't be read or was missing at the newer "
    "publication while the title still listed it: then the last good page stands in, and this "
    "is that page's date."
)
_OCR_WIRE_SHA256 = FieldDoc("The sha256 of the page the row was read from.")

OCR_TITLE_FIELDS: dict[str, FieldDoc] = {
    "title_key": FieldDoc("The key: rcw:9A, wac:314."),
    "title": FieldDoc("The title as cited: 9A, 314. Text, never a number."),
    "caption": FieldDoc(
        "The title's name as printed (AGRICULTURE AND MARKETING); null where the server lists or "
        "serves no title page."
    ),
    "chapter_count": FieldDoc("How many of its chapters the chapters dataset holds."),
    "currency_date": _OCR_CURRENCY,
    "source_url": FieldDoc("The title page on lawfilesext, a citation; null where there is none."),
    "wire_sha256": FieldDoc("The sha256 of the title page read; null where there is none."),
    **_OCR_PROVENANCE,
}

OCR_CHAPTER_FIELDS: dict[str, FieldDoc] = {
    "chapter_key": FieldDoc("The key: rcw:15.140, wac:314-55."),
    "title_key": FieldDoc("The chapter's title, in the titles dataset."),
    "chapter": FieldDoc("The chapter as cited: 15.140, 314-55. Text: 15.14 and 15.140 differ."),
    "caption": FieldDoc("The chapter's name as printed (HEMP PRODUCTION)."),
    "section_count": FieldDoc(
        "How many of its sections the sections dataset holds. 0 is real: a chapter still in the "
        "code with no current section."
    ),
    "digest_modified": FieldDoc(
        "The chapter page's HTTP Last-Modified, UTC; null where the server sent none. When the "
        "file was written, not when the law changed."
    ),
    "currency_date": _OCR_CURRENCY,
    "wire_currency_date": _OCR_WIRE_CURRENCY,
    "source_url": FieldDoc("The chapter page on lawfilesext: a citation."),
    "wire_sha256": _OCR_WIRE_SHA256,
    **_OCR_PROVENANCE,
}

OCR_SECTION_FIELDS: dict[str, FieldDoc] = {
    "section_key": FieldDoc("The key: rcw:69.50.4011, rcw:62A.1-101, wac:314-55-083."),
    "chapter_key": FieldDoc(
        "The section's chapter, in the chapters dataset, whose wire_sha256 names the page read."
    ),
    "title_key": FieldDoc("The section's title, in the titles dataset."),
    "cite": FieldDoc(
        "The section as cited, as printed: 69.50.4011, 62A.1-101 (the Uniform Commercial Code), "
        "314-55-083. Current sections only: one repealed, expired, decodified or recodified has "
        "no row."
    ),
    "caption": FieldDoc(
        "The section's caption as printed. A section amended more than once without reference to "
        "the other acts is printed once per version; the first is kept, so its caption may end "
        "(as amended by <year> c <chapter>) and name one act of several."
    ),
    "ordinal": FieldDoc(
        "Its place in the chapter's list, from 1: legal order, which no sort of the cites gives. "
        "Gaps are rows no longer current."
    ),
    "currency_date": _OCR_CURRENCY,
    "wire_currency_date": _OCR_WIRE_CURRENCY,
    "source_url": FieldDoc("The chapter page that lists it, on lawfilesext: a citation."),
    **_OCR_PROVENANCE,
}

_PUBLICATION_SEEN: dict[str, FieldDoc] = {
    "first_seen": FieldDoc("When this harvest first fetched a page that showed the date, UTC."),
    "last_modified": FieldDoc(
        "The publish-info file's HTTP Last-Modified at that fetch, UTC; null where none was sent."
    ),
    **_OCR_PROVENANCE,
}

STATUTE_PUBLICATION_FIELDS: dict[str, FieldDoc] = {
    "currency_date": FieldDoc(
        "The key: a date the Code Reviser gave the RCW's files as current through. Every one "
        "observed, including any whose snapshot was never completed."
    ),
    **_PUBLICATION_SEEN,
}

CODE_PUBLICATION_FIELDS: dict[str, FieldDoc] = {
    "currency_date": FieldDoc(
        "The key: a date the Code Reviser gave the WAC's files as current through. Every one "
        "observed, including any whose snapshot was never completed."
    ),
    "wsr_issue": FieldDoc("The Washington State Register issue it is current through (26-24)."),
    **_PUBLICATION_SEEN,
}

#: Why the RCW and WAC datasets' first release exists.
_OCR_NOTE = "#761: first release — the Code Reviser's file server, one complete snapshot"

#: Why the legislation datasets' first release exists.
_LEGISLATION_NOTE = "#28: first release — WSL LegislationService, 1991-92 on, one file per biennium"

#: Why the committee-meeting datasets' first release exists.
_MEETING_NOTE = "#67: first release — WSL CommitteeMeetingService, 2023 on, one file per biennium"

#: Why their second does.
_MEETING_HISTORY_NOTE = (
    "#797: the meetings of 1999 to 2022, one more file per biennium — no field moved; agency can "
    "be null, and committee_type is free text or null, in the older rows"
)

#: Why their third does: no shape moves, but 408 rows change file, which a consumer must hear.
_MEETING_BIENNIUM_NOTE = (
    "#67: biennium follows WSL's label, which changes on the first day of session: a meeting from "
    "December to the second Monday in January moves to the outgoing biennium's file"
)

#: Why the agenda datasets exist.
_AGENDA_NOTE = (
    "#67: first release — WSL GetCommitteeMeetingItems, each agenda as it now stands, one file per "
    "biennium"
)

#: Why the items' second release does.
_AGENDA_INFERRED_NOTE = (
    "#828: + bill_version_inferred — an item heard before its bill was engrossed links to the "
    "engrossed version, the only one WSL lists once a biennium closes; it had no bill_key"
)

#: What gets published, and the contract each dataset publishes under (#385).
#:
#: The dataset LIST is deliberate config — publishing is a decision. Staging
#: datasets are the triage/lineage surface (spec § Catalog); conformed products
#: are what PM subscribes to. Lineage is not config: it comes from the dbt
#: manifest.
#:
#: The VERSIONS start where they do because #385's transition freezes each
#: dataset in place rather than renumbering. Until #385 a single module constant,
#: ``SCHEMA_VERSION``, was stamped onto whatever dataset minted next; carry-
#: forward plus skip-if-unchanged spread seven values across sixteen datasets, so
#: a major encoded when a dataset last minted rather than what its shape was.
#: The catalog-wide log that produced these numbers, kept because the archive
#: still carries them: 1.1.0/1.2.0 (#309) stg_wsl_committee_members identity
#: fields, then `assignments`, `roles` and `role_key`; 1.3.0 (#313) `roles` gained
#: `entity_id`; 1.4.0 (#313) every staging dataset gained `source` +
#: `resource_id`, and `stg_raw_fetches` + `citations` joined; 1.5.0 (#354)
#: `pm_anchors` joined; 1.6.0 (#357) each resource declares its `dialect`; 1.7.0
#: (#370) `assignments` gained `span_key`; 2.0.0 (#314) `pm_anchors` left.
#:
#: Two alternatives were rejected. Resetting every dataset to 1.0.0 DOWNGRADES
#: four of them on the wire, refusing for the consumer who had just re-pinned to
#: major 2. Renumbering everything up to a uniform 2.0.0 asserts a major change
#: for twelve datasets that had none — the exact sin #385 files — and re-mints
#: them to say it. So the starting values are arbitrary, and harmless: a major is
#: only ever compared WITHIN a dataset, and comparing two datasets' numbers was
#: never meaningful enough to buy with a wire break.
#:
#: The FLOORS (``min_rows``, #472) were set at about 95% of each dataset's
#: published count on 2026-10-06, rounded down: the absolute backstop for drift
#: too slow for :data:`SHRINK_WINDOW` to see. They are deliberately not raised as
#: a dataset grows; the window covers the recent past.
#:
#: Delisted, the #314 way, and pinned absent by the publisher tests: `pm_anchors`
#: (#314) and `stg_sos_filings` (#333), whose WhoFiled source serves 2008–2018
#: only, and which never held a row. Their version dirs stay on disk.
PUBLISHED_DATASETS: list[PublishedDataset] = [
    PublishedDataset(
        "stg_wsl_committees",
        "staging",
        (
            ContractRelease(
                "1.4.0",
                (
                    "biennium",
                    "committee_id",
                    "agency",
                    "name",
                    "long_name",
                    "acronym",
                    "phone",
                    "source",
                    "resource_id",
                ),
                "frozen in place at the #385 cutover: the version it was already publishing",
            ),
        ),
        min_rows=630,
    ),
    PublishedDataset(
        "stg_wsl_sponsors",
        "staging",
        (
            ContractRelease(
                "1.4.0",
                (
                    "biennium",
                    "member_id",
                    "agency",
                    "name",
                    "long_name",
                    "first_name",
                    "last_name",
                    "party",
                    "district",
                    "source",
                    "resource_id",
                ),
                "frozen in place at the #385 cutover: the version it was already publishing",
            ),
            ContractRelease(
                "1.5.0",
                tuple(SPONSOR_FIELDS),
                "#755: + stub, flagging WSL's name-blanked rows for a superseded or departed "
                "(member, chamber) tenure; the fields are described",
            ),
        ),
        min_rows=2650,
        fields=SPONSOR_FIELDS,
    ),
    PublishedDataset(
        "stg_wsl_first_seen",
        "staging",
        (
            ContractRelease(
                "1.0.0",
                ("biennium", "member_id", "first_seen_at", "first_sha256", "source", "resource_id"),
                "#600: first release — each member's earliest ARCHIVED listing per biennium "
                "across every sponsors wire; a member-elect's first evidence. An upper bound on "
                "WSL's own date, meaningful only from 2027-28 (captured ahead of its term)",
            ),
            ContractRelease(
                "1.1.0",
                tuple(FIRST_SEEN_FIELDS),
                "#755: + stub, true where no archived wire names the member that biennium; a "
                "named sighting dates the row (no archived value moved); the fields are described",
            ),
        ),
        min_rows=2650,
        fields=FIRST_SEEN_FIELDS,
    ),
    PublishedDataset(
        "stg_wsl_committee_members",
        "staging",
        (
            ContractRelease(
                "1.4.0",
                (
                    "biennium",
                    "committee_id",
                    "committee_agency",
                    "committee_name",
                    "member_id",
                    "name",
                    "long_name",
                    "first_name",
                    "last_name",
                    "agency",
                    "party",
                    "district",
                    "source",
                    "resource_id",
                ),
                "frozen in place at the #385 cutover: the version it was already publishing",
            ),
        ),
        min_rows=6500,
    ),
    PublishedDataset(
        "stg_wsl_committee_officers",
        "staging",
        (
            ContractRelease(
                "1.0.0",
                (
                    "biennium",
                    "committee_id",
                    "committee_agency",
                    "committee_name",
                    "member_id",
                    "name",
                    "position",
                    "officer_kind",
                    "qualifier",
                    "qualifier_slug",
                    "refusal",
                    "membership_type",
                    "first_sighted",
                    "last_sighted",
                    "signatures",
                    "last_resource_id",
                    "source",
                    "resource_id",
                ),
                "#650: first release — one row per officer-biennium from CommitteeActionService "
                "signatures (2003-04 on): first and last sighting, the wire of each, how the "
                "title is held; a title nothing recognizes stages with refusal set",
            ),
        ),
        min_rows=1740,  # ~95% of the first full build's 1,835 (2026-12-03), the #472 rule
    ),
    PublishedDataset(
        "stg_journal_committee_officers",
        "staging",
        (
            ContractRelease(
                "1.0.0",
                (
                    "journal",
                    "chamber",
                    "biennium",
                    "adopted_on",
                    "committee_name",
                    "committee_size",
                    "printed_name",
                    "surname",
                    "initials",
                    "position",
                    "officer_kind",
                    "qualifier",
                    "qualifier_slug",
                    "refusal",
                    "membership_type",
                    "revisions",
                    "latest_issue",
                    "source",
                    "resource_id",
                ),
                "#675: first release — one row per committee officer a day-one Journal adopts "
                "(2025 on), from each Journal's standing issue: names as printed, the day, how "
                "many issues are archived and whether the one read is the latest; a row that "
                "dates nothing stages with refusal set",
            ),
        ),
        min_rows=131,  # ~95% of the first build's 138 (2026-12-03), the #472 rule
    ),
    PublishedDataset(
        "stg_directory_committee_officers",
        "staging",
        (
            ContractRelease(
                "1.0.0",
                (
                    "edition",
                    "chamber",
                    "printed_year",
                    "biennium",
                    "committee_name",
                    "committee_size",
                    "printed_name",
                    "surname",
                    "initials",
                    "position",
                    "officer_kind",
                    "qualifier",
                    "qualifier_slug",
                    "refusal",
                    "membership_type",
                    "unplaced_line",
                    "source",
                    "resource_id",
                ),
                "#678: first release — one row per committee officer a telephone directory "
                "edition prints (the editions labelled 1991 on): names as printed, the printed "
                "year and its biennium, never a day; a row that names no officer stages with "
                "refusal set",
            ),
        ),
        min_rows=4027,  # ~95% of the first build's 4,239 (2026-12-04), the #472 rule
    ),
    PublishedDataset(
        "stg_caucus_committee_officers",
        "staging",
        (
            ContractRelease(
                "1.0.0",
                (
                    "caucus",
                    "chamber",
                    "biennium",
                    "seen_on",
                    "document",
                    "committee_name",
                    "printed_name",
                    "honorific",
                    "member_elect",
                    "first_name",
                    "surname",
                    "initials",
                    "party",
                    "city",
                    "position",
                    "officer_kind",
                    "qualifier",
                    "qualifier_slug",
                    "membership_type",
                    "refusal",
                    "source",
                    "resource_id",
                ),
                "#676: first release — one row per committee officer each held caucus "
                "revision proposes (2027-28 on; SDC's proposal PDF, HDC's slate, each copy a "
                "revision of its own): names and titles as printed, the day the revision was "
                "first seen; a row the readers cannot place stages with refusal set. Names "
                "only: the projected spans join them to members and committees",
            ),
        ),
        min_rows=128,  # ~95% of the first build's 135 (2026-12-12 scratch build), the #472 rule
    ),
    PublishedDataset(
        "stg_wsl_meetings",
        "staging",
        (
            ContractRelease(
                "1.6.0",
                (
                    "meeting_window",
                    "meeting_agency",
                    "committee_id",
                    "committee_agency",
                    "committee_name",
                    "source",
                    "resource_id",
                ),
                "frozen in place at the #385 cutover: the version it was already publishing",
            ),
        ),
        min_rows=2900,
    ),
    PublishedDataset(
        "stg_roster_members",
        "staging",
        (
            ContractRelease(
                "1.4.0",
                (
                    "revision",
                    "district",
                    "chamber",
                    "year",
                    "order",
                    "name",
                    "party_token",
                    "annotation",
                    "source",
                    "resource_id",
                ),
                "frozen in place at the #385 cutover: the version it was already publishing",
            ),
        ),
        min_rows=8150,
    ),
    PublishedDataset(
        "stg_pdc_winners",
        "staging",
        (
            ContractRelease(
                "1.4.0",
                (
                    "chamber",
                    "election_year",
                    "person_id",
                    "filer_id",
                    "filer_name",
                    "party",
                    "legislative_district",
                    "office",
                    "general_election_status",
                    "candidacy_id",
                    "source",
                    "resource_id",
                ),
                "frozen in place at the #385 cutover: the version it was already publishing",
            ),
        ),
        min_rows=850,
    ),
    PublishedDataset(
        "stg_sos_results",
        "staging",
        (
            ContractRelease(
                "1.4.0",
                (
                    "election_date",
                    "race",
                    "candidate",
                    "party",
                    "votes",
                    "percentage_of_total_votes",
                    "jurisdiction_name",
                    "source",
                    "resource_id",
                ),
                "frozen in place at the #385 cutover: the version it was already publishing",
            ),
        ),
        min_rows=2300,
    ),
    PublishedDataset(
        "stg_sos_election",
        "staging",
        (
            ContractRelease(
                "1.0.0",
                (
                    "election_date",
                    "fetched_at",
                    "sha256",
                    "is_official_results",
                    "last_updated",
                    "source",
                    "resource_id",
                ),
                "#600: first release — every distinct platform election JSON at its first "
                "fetch; the first with is_official_results true dates certification",
            ),
        ),
        # #611: the 2026-11-27 nightly archived sos-election:20261103, and the raw
        # store keeps every fetch, so the row count only grows from here.
        min_rows=1,
    ),
    PublishedDataset(
        "stg_raw_fetches",
        "staging",
        (
            ContractRelease(
                "2.0.0",
                (
                    "source",
                    "resource_id",
                    "sha256",
                    "fetched_at",
                    "run_id",
                    "url",
                    "bytes",
                    "content_type",
                ),
                "frozen in place at the #385 cutover: the version it was already publishing",
            ),
            ContractRelease(
                "3.0.0",
                (
                    "source",
                    "resource_id",
                    "sha256",
                    "fetched_at",
                    "run_id",
                    "url",
                    "bytes",
                    "content_type",
                ),
                "#28 D1: one data-<YYYY-MM>.csv per fetch month in place of data.csv; the "
                "columns are unmoved, the layout a consumer reads by is not",
            ),
        ),
        min_rows=1300,
        # #28 D1 (owner, 12-17): the legislation backfill grows this ledger to ~170k rows,
        # ~66 M a daily version re-minted whole. A row's month is its newest fetch, so it only
        # moves forward, and a month nothing re-fetched is hard-linked into the next version.
        partition_by="fetched_at",
        partition_grain="month",
    ),
    PublishedDataset(
        "person_crosswalk",
        "conformed",
        (
            ContractRelease(
                "2.0.0",
                (
                    "entity_id",
                    "natural_key",
                    "key_namespace",
                    "key_value",
                    "registered_by",
                    "merged_into",
                ),
                "frozen in place at the #385 cutover: the version it was already publishing",
            ),
        ),
        min_rows=4350,
    ),
    PublishedDataset(
        "org_crosswalk",
        "conformed",
        (
            ContractRelease(
                "1.2.0",
                (
                    "entity_id",
                    "natural_key",
                    "key_namespace",
                    "key_value",
                    "registered_by",
                    "merged_into",
                ),
                "frozen in place at the #385 cutover: the version it was already publishing",
            ),
        ),
        min_rows=205,
    ),
    PublishedDataset(
        "persons",
        "conformed",
        (
            ContractRelease(
                "2.0.0",
                ("entity_id", "name_full", "name_source"),
                "frozen in place at the #385 cutover: the version it was already publishing",
            ),
            ContractRelease(
                "2.1.0",
                ("entity_id", "name_full", "name_source", "name_own"),
                "#384/#501: `name_own` appended — her own name where the roster prints a "
                "married-name form, null elsewhere. Additive, so a minor",
            ),
            ContractRelease(
                "2.2.0",
                ("entity_id", "name_full", "name_source", "name_own"),
                "#479: the nine Presidents of the Senate who never sat in the Legislature "
                "(1889-1987), named from the members PDF's officers table (name_source "
                "roster). No field moved, so contract_hash holds",
            ),
        ),
        min_rows=2950,
        fields=PERSON_FIELDS,
    ),
    PublishedDataset(
        "organizations",
        "conformed",
        (
            ContractRelease(
                "1.0.0",
                (
                    "entity_id",
                    "name",
                    "long_name",
                    "acronym",
                    "agency",
                    "org_type",
                    "first_biennium",
                    "last_biennium",
                ),
                "frozen in place at the #385 cutover: the version it was already publishing",
            ),
            ContractRelease(
                "1.1.0",
                (
                    "entity_id",
                    "name",
                    "long_name",
                    "acronym",
                    "agency",
                    "org_type",
                    "first_biennium",
                    "last_biennium",
                    "active",
                ),
                "#428: `active` appended — attested in the current biennium (committees: "
                "the roster wire; Joint/Other: a meeting window; structural: declared). "
                "Additive, so a minor",
            ),
            ContractRelease(
                "1.2.0",
                (
                    "entity_id",
                    "name",
                    "long_name",
                    "acronym",
                    "agency",
                    "org_type",
                    "first_biennium",
                    "last_biennium",
                    "active",
                ),
                "#447: `active` is also false for a succeeded or merged predecessor "
                "(INV2, derived from `org_lineage`). No field moved, so `contract_hash` "
                "holds; the minor says the column's meaning narrowed",
            ),
            ContractRelease(
                "1.3.0",
                (
                    "entity_id",
                    "name",
                    "long_name",
                    "acronym",
                    "agency",
                    "org_type",
                    "first_biennium",
                    "last_biennium",
                    "active",
                ),
                "#722: provisional committees — a committee a caucus names before the "
                "chamber adopts it and WSL lists it: org_type committee, `name` ending "
                "(proposed), never `active`, both bienniums null, source id "
                "provisional_committee_<biennium>_<chamber>_<name>, not a number. The "
                "adopted committee is its own row, joined by `org_lineage`'s succeeded_by. "
                "No field moved, so `contract_hash` holds",
            ),
        ),
        min_rows=205,
    ),
    # Committee succession links (#447): the operator-attested edges usa-wa
    # holds in `registry.committee_succession_events` (#124), which reached
    # nobody once the C3 push retired with the sync (#314). A dataset of its own
    # rather than columns on `organizations`: links are many-to-many and carry
    # their own evidence. Key: (subject_entity_id, slug, linked_entity_id).
    PublishedDataset(
        "org_lineage",
        "conformed",
        (
            ContractRelease(
                "1.0.0",
                (
                    "subject_entity_id",
                    "slug",
                    "linked_entity_id",
                    "subject_source_id",
                    "linked_source_id",
                    "effective_year",
                    "evidence_url",
                    "notes",
                ),
                "#447: first release — one row per current succession link, ends "
                "resolved through `org_crosswalk`, the raw WSL ids beside them",
            ),
        ),
        min_rows=150,
    ),
    PublishedDataset(
        "assignments",
        "conformed",
        (
            ContractRelease(
                "1.7.0",
                (
                    "entity_id",
                    "member_id",
                    "source",
                    "role_key",
                    "span_kind",
                    "span_discriminator",
                    "span_start_biennium",
                    "span_end_biennium",
                    "valid_from",
                    "valid_to",
                    "is_active",
                    "span_key",
                ),
                "frozen in place at the #385 cutover: the version it was already publishing",
            ),
            ContractRelease(
                "1.8.0",
                (
                    "entity_id",
                    "member_id",
                    "source",
                    "role_key",
                    "span_kind",
                    "span_discriminator",
                    "span_start_biennium",
                    "span_end_biennium",
                    "valid_from",
                    "valid_to",
                    "is_active",
                    "span_key",
                    "start_basis",
                    "end_basis",
                    "valid_from_latest",
                    "valid_to_earliest",
                    "membership_type",
                ),
                "#501 (#369, #360 increment 2, #362): each boundary's basis and interval, "
                "and the tenure's membership_type, appended. Additive, so a minor; the two "
                "enums enter the contract hash",
            ),
            ContractRelease(
                "1.9.0",
                (
                    "entity_id",
                    "member_id",
                    "source",
                    "role_key",
                    "span_kind",
                    "span_discriminator",
                    "span_start_biennium",
                    "span_end_biennium",
                    "valid_from",
                    "valid_to",
                    "is_active",
                    "span_key",
                    "start_basis",
                    "end_basis",
                    "valid_from_latest",
                    "valid_to_earliest",
                    "membership_type",
                ),
                "#598: an observed edge is a statutory TERM day from 1981 (RCW 44.04.021: "
                "the second Monday in January, ending the day before the next), not Jan 1 / "
                "Dec 31; is_active is open on the term clock; never_seated attestations "
                "remove terms never served (#598 § 1.5). No field moved, so contract_hash "
                "holds; the minor says the edges' meaning changed",
            ),
            ContractRelease(
                "1.10.0",
                (
                    "entity_id",
                    "member_id",
                    "source",
                    "role_key",
                    "span_kind",
                    "span_discriminator",
                    "span_start_biennium",
                    "span_end_biennium",
                    "valid_from",
                    "valid_to",
                    "is_active",
                    "span_key",
                    "start_basis",
                    "end_basis",
                    "valid_from_latest",
                    "valid_to_earliest",
                    "membership_type",
                ),
                "#600: member-elect assignments — span_kind chamber-house-elect / "
                "chamber-senate-elect on seat-elect: roles, from general election day "
                "(dated; valid_from_latest = the first evidence) to the day before the term "
                "opens (dated); never is_active. No field moved, so contract_hash holds",
            ),
            ContractRelease(
                "1.11.0",
                (
                    "entity_id",
                    "member_id",
                    "source",
                    "role_key",
                    "span_kind",
                    "span_discriminator",
                    "span_start_biennium",
                    "span_end_biennium",
                    "valid_from",
                    "valid_to",
                    "is_active",
                    "span_key",
                    "start_basis",
                    "end_basis",
                    "valid_from_latest",
                    "valid_to_earliest",
                    "membership_type",
                ),
                "#650: committee officer assignments from 2003-04 — span_kind committee-chair "
                "/ committee-vice-chair / committee-ranking-member / "
                "committee-assistant-ranking-member, one per biennium, observed on the term and "
                "derived where the membership ends sooner; the sightings narrow "
                "valid_from_latest and valid_to_earliest; an Acting Chair is the first "
                "membership_type acting. No field moved, so contract_hash holds",
            ),
            ContractRelease(
                "1.12.0",
                (
                    "entity_id",
                    "member_id",
                    "source",
                    "role_key",
                    "span_kind",
                    "span_discriminator",
                    "span_start_biennium",
                    "span_end_biennium",
                    "valid_from",
                    "valid_to",
                    "is_active",
                    "span_key",
                    "start_basis",
                    "end_basis",
                    "valid_from_latest",
                    "valid_to_earliest",
                    "membership_type",
                ),
                "#675: a committee officer a day-one Journal adopts starts dated, on the "
                "adoption day (start_basis dated, valid_from_latest = valid_from), from "
                "2025-26; still one row per role, holder and biennium, the CAS sightings "
                "narrowing its end. An officer only the Journal names (Rules, which reports "
                "no bills) appears. No field moved, so contract_hash holds",
            ),
            ContractRelease(
                "1.13.0",
                (
                    "entity_id",
                    "member_id",
                    "source",
                    "role_key",
                    "span_kind",
                    "span_discriminator",
                    "span_start_biennium",
                    "span_end_biennium",
                    "valid_from",
                    "valid_to",
                    "is_active",
                    "span_key",
                    "start_basis",
                    "end_basis",
                    "valid_from_latest",
                    "valid_to_earliest",
                    "membership_type",
                ),
                "#678: a committee officer a telephone directory edition lists, from 1991-92: "
                "where no CAS signature or Journal witnesses the tenure (every officer before "
                "2003-04; Rules before 2025), one row per role, holder and biennium, observed "
                "at the term's edges, derived where the membership (before 1999-00, the "
                "holder's service) starts or ends inside it, nothing sighted. A listing moves "
                "no row it confirms. No field moved, so contract_hash holds",
            ),
            ContractRelease(
                "1.14.0",
                (
                    "entity_id",
                    "member_id",
                    "source",
                    "role_key",
                    "span_kind",
                    "span_discriminator",
                    "span_start_biennium",
                    "span_end_biennium",
                    "valid_from",
                    "valid_to",
                    "is_active",
                    "span_key",
                    "start_basis",
                    "end_basis",
                    "valid_from_latest",
                    "valid_to_earliest",
                    "membership_type",
                ),
                "#479: span_kind president, the President of the Senate, one row per session "
                "the members PDF's table prints (1889 on) on president-role:usa_wa_senate, "
                "observed at the term's edges (four dated from the table's annotations); "
                "membership_type ex_officio for a Lt. Governor, principal or acting for the "
                "Senate's own. And the President's chair of Senate Rules (committee-chair on "
                "209), ex_officio, in each biennium from 1991-92 a directory or day-one "
                "Journal lists it. The first ex_officio rows. No field moved, so "
                "contract_hash holds",
            ),
            ContractRelease(
                "1.15.0",
                (
                    "entity_id",
                    "member_id",
                    "source",
                    "role_key",
                    "span_kind",
                    "span_discriminator",
                    "span_start_biennium",
                    "span_end_biennium",
                    "valid_from",
                    "valid_to",
                    "is_active",
                    "span_key",
                    "start_basis",
                    "end_basis",
                    "valid_from_latest",
                    "valid_to_earliest",
                    "membership_type",
                ),
                "#695: a President of the Senate span may also open from a day-one Senate "
                "Journal, for a biennium no members PDF prints yet: dated at the day its "
                "opening names the President presiding (signature-confirmed), cited to that "
                "Journal, with the Rules chair on its edges. Once an edition prints the "
                "session, the table's span stands alone (observed at the term's edges, cited "
                "to the edition). No field moved, so contract_hash holds",
            ),
            ContractRelease(
                "1.16.0",
                (
                    "entity_id",
                    "member_id",
                    "source",
                    "role_key",
                    "span_kind",
                    "span_discriminator",
                    "span_start_biennium",
                    "span_end_biennium",
                    "valid_from",
                    "valid_to",
                    "is_active",
                    "span_key",
                    "start_basis",
                    "end_basis",
                    "valid_from_latest",
                    "valid_to_earliest",
                    "membership_type",
                ),
                "#676: the committee officers a caucus proposes before day one, from each "
                "caucus revision held (2027-28 on; SDC's proposal PDF, HDC's slate): four "
                "projected kinds (committee-*-elect), never active, dated from general election "
                "day to the first revision naming the officer and ending on the eve of day one "
                "or before the revision that drops it; cited to every revision printing it. No "
                "field moved, so contract_hash holds",
            ),
            ContractRelease(
                "1.17.0",
                (
                    "entity_id",
                    "member_id",
                    "source",
                    "role_key",
                    "span_kind",
                    "span_discriminator",
                    "span_start_biennium",
                    "span_end_biennium",
                    "valid_from",
                    "valid_to",
                    "is_active",
                    "span_key",
                    "start_basis",
                    "end_basis",
                    "valid_from_latest",
                    "valid_to_earliest",
                    "membership_type",
                ),
                "#727: a projected committee officer whose caucus's vote a source dates starts "
                "on that day (dated, valid_from_latest = valid_from), cited to that source "
                "beside every revision printing it: HDC's 2027-28 officers, 2026-12-04. A "
                "caucus no source dates keeps the window from general election day, and a "
                "consumer that stores one date takes valid_from_latest. No field moved, so "
                "contract_hash holds",
            ),
        ),
        min_rows=7950,
        fields=ASSIGNMENT_FIELDS,
    ),
    # Each role's seat capacity over time (#501 D1): a role is a template with no
    # time axis, and capacity varies on one key (LD-19 seated five in 1889 and one
    # since), so the periods are a dataset of their own rather than `roles`
    # columns. Publish-only, like `org_lineage` (Q5): not served. Floor at ~95% of
    # the first build's 317 rows, the #472 rule.
    PublishedDataset(
        "role_periods",
        "conformed",
        (
            ContractRelease(
                "1.0.0",
                ("role_key", "valid_from", "valid_to", "max_holders", "max_holders_basis"),
                "#501 D1: first release — dense capacity periods for every held role; the "
                "counterpart clip and the occupancy gate read the same periods",
            ),
            ContractRelease(
                "1.1.0",
                ("role_key", "valid_from", "valid_to", "max_holders", "max_holders_basis"),
                "#598: a period floor is a statutory term's first day from 1981 (the second "
                "Monday in January), not Jan 1. No field moved, so contract_hash holds",
            ),
            ContractRelease(
                "1.2.0",
                ("role_key", "valid_from", "valid_to", "max_holders", "max_holders_basis"),
                "#600: seat-elect roles hold one member-elect, in a period opening on the "
                "first election day it covers, not a term start. No field moved",
            ),
            ContractRelease(
                "1.3.0",
                ("role_key", "valid_from", "valid_to", "max_holders", "max_holders_basis"),
                "#650: committee officer roles hold no stated limit (max_holders null, basis "
                "kind), like a committee's members: their observed spans overlap across a "
                "mid-session change. No field moved",
            ),
            ContractRelease(
                "1.4.0",
                ("role_key", "valid_from", "valid_to", "max_holders", "max_holders_basis"),
                "#678: an officer role's period opens on its earliest tenure, now as early as "
                "1991-92 where a directory lists one: an existing role's period can open "
                "earlier, re-keying it, and a role only a directory names gains one. No field "
                "moved",
            ),
            ContractRelease(
                "1.5.0",
                ("role_key", "valid_from", "valid_to", "max_holders", "max_holders_basis"),
                "#479: president-role:usa_wa_senate holds no stated limit (max_holders null, "
                "basis kind) from 1889: its 1909 and 1919 holders follow each other inside a "
                "dated month. committee-chair-role:209 gains a period from 1991-92. No field "
                "moved",
            ),
            ContractRelease(
                "1.6.0",
                ("role_key", "valid_from", "valid_to", "max_holders", "max_holders_basis"),
                "#676: each projected officer role (committee-*-elect-role) gains a period "
                "from its earliest span, open and uncapped (max_holders null, basis kind), as "
                "the officer roles' are. No field moved",
            ),
            ContractRelease(
                "1.7.0",
                ("role_key", "valid_from", "valid_to", "max_holders", "max_holders_basis"),
                "#727: a projected officer role whose caucus's vote a source dates opens on "
                "that day (HDC 2027-28: 2026-12-04), its earliest span's start; a role no "
                "source dates still opens on general election day. No field moved",
            ),
        ),
        min_rows=300,
        fields=ROLE_PERIOD_FIELDS,
    ),
    PublishedDataset(
        "roles",
        "conformed",
        (
            ContractRelease(
                "1.3.0",
                (
                    "entity_id",
                    "role_key",
                    "role_type",
                    "name",
                    "span_kind",
                    "span_discriminator",
                    "org_source_id",
                    "org_entity_id",
                    "district",
                    "qualifier",
                ),
                "frozen in place at the #385 cutover: the version it was already publishing",
            ),
            ContractRelease(
                "1.4.0",
                (
                    "entity_id",
                    "role_key",
                    "role_type",
                    "name",
                    "span_kind",
                    "span_discriminator",
                    "org_source_id",
                    "org_entity_id",
                    "district",
                    "qualifier",
                ),
                "#600: the seat-elect roles (seat-elect:senate:ld-N, "
                "seat-elect:house:ld-N:position-P) and their role types state_senator_elect "
                "and state_representative_elect. No field moved, so contract_hash holds",
            ),
            ContractRelease(
                "1.5.0",
                (
                    "entity_id",
                    "role_key",
                    "role_type",
                    "name",
                    "span_kind",
                    "span_discriminator",
                    "org_source_id",
                    "org_entity_id",
                    "district",
                    "qualifier",
                ),
                "#650: committee officer roles (committee-chair-role:<committee id>, "
                "committee-vice-chair-role:<id>[:<qualifier>], …) on the committee org, role "
                "types committee_chair / committee_vice_chair / committee_ranking_member / "
                "committee_assistant_ranking_member; qualifier carries the title's qualifier "
                "as WSL prints it. No field moved, so contract_hash holds",
            ),
            ContractRelease(
                "1.6.0",
                (
                    "entity_id",
                    "role_key",
                    "role_type",
                    "name",
                    "span_kind",
                    "span_discriminator",
                    "org_source_id",
                    "org_entity_id",
                    "district",
                    "qualifier",
                ),
                "#479: president-role:usa_wa_senate, role type president_of_the_senate, on "
                "the Senate org; and committee-chair-role:209, Senate Rules' chair, which the "
                "President holds ex officio. No field moved, so contract_hash holds",
            ),
            ContractRelease(
                "1.7.0",
                (
                    "entity_id",
                    "role_key",
                    "role_type",
                    "name",
                    "span_kind",
                    "span_discriminator",
                    "org_source_id",
                    "org_entity_id",
                    "district",
                    "qualifier",
                ),
                "#676: the projected officer roles a caucus proposes, keyed "
                "committee-<title>-elect-role:<committee id>[:<qualifier>], role types "
                "committee_chair_elect / committee_vice_chair_elect / "
                "committee_ranking_member_elect / committee_assistant_ranking_member_elect, "
                "named by the title -elect on the committee org. No field moved, so "
                "contract_hash holds",
            ),
        ),
        min_rows=295,
        fields=ROLE_FIELDS,
    ),
    # `internal` is not the subscriber contract (#313). It is published all the
    # same — same immutable version dirs, same digest, same `/datasets` tree,
    # because the deployment loads it exactly the way it loads every other
    # one — but nothing outside this repo is invited to depend on its shape, and
    # it carries no schema-stability promise. `citations` exists so
    # `/provenance/{type}/{id}` keeps answering now the Postgres provenance
    # tables are gone (#412 PR F); its columns follow the API, not consumers.
    #
    # It carries a version and a contract like every other dataset, and will bump
    # more often than any of them because of that. Deliberate: exempting the
    # internal tier from the gate would be a special case, and the tier is
    # already the signal that says not to bind here. That signal is the catalog's
    # own per-dataset `tier`, which `/health/datasets` already returns. There is
    # deliberately no second constant naming the internal tiers (CR 106): the one
    # place that would consume it is the API, which does not depend on this
    # package and should not start doing so — pulling dbt, duckdb and pandas into
    # the serving deployment to hold one frozenset would be a real cost for a
    # restatement of a field the catalog already publishes.
    PublishedDataset(
        "citations",
        "internal",
        (
            ContractRelease(
                "2.0.0",
                ("entity_type", "entity_id", "source", "resource_id"),
                "frozen in place at the #385 cutover: the version it was already publishing",
            ),
        ),
        min_rows=30800,
    ),
    # The legislation datasets (#28 D1): one `data-<biennium>.csv` resource per biennium
    # (D1b S2), an unchanged biennium hard-linked into each new version. Floors at about 95%
    # of the 2026-12-17 build, mid-backfill (#472's rule).
    PublishedDataset(
        "bills",
        "conformed",
        (ContractRelease("1.0.0", tuple(BILL_FIELDS), _LEGISLATION_NOTE),),
        min_rows=74800,
        fields=BILL_FIELDS,
        partition_by="biennium",
    ),
    PublishedDataset(
        "bill_versions",
        "conformed",
        (ContractRelease("1.0.0", tuple(BILL_VERSION_FIELDS), _LEGISLATION_NOTE),),
        min_rows=98600,
        fields=BILL_VERSION_FIELDS,
        partition_by="biennium",
    ),
    PublishedDataset(
        "bill_sponsorships",
        "conformed",
        (ContractRelease("1.0.0", tuple(BILL_SPONSORSHIP_FIELDS), _LEGISLATION_NOTE),),
        min_rows=43300,
        fields=BILL_SPONSORSHIP_FIELDS,
        partition_by="biennium",
    ),
    PublishedDataset(
        "bill_actions",
        "conformed",
        (ContractRelease("1.0.0", tuple(BILL_ACTION_FIELDS), _LEGISLATION_NOTE),),
        min_rows=99800,
        fields=BILL_ACTION_FIELDS,
        partition_by="biennium",
    ),
    PublishedDataset(
        "bill_companions",
        "conformed",
        (ContractRelease("1.0.0", tuple(BILL_COMPANION_FIELDS), _LEGISLATION_NOTE),),
        min_rows=2080,
        fields=BILL_COMPANION_FIELDS,
        partition_by="biennium",
    ),
    # #719 D2: WSL AmendmentService, 2003 on; floor at about 95% of the 2026-12-18 build.
    PublishedDataset(
        "amendments",
        "conformed",
        (
            ContractRelease(
                "1.0.0",
                tuple(AMENDMENT_FIELDS),
                "#719: first release — WSL AmendmentService, 2003 on, one file per biennium",
            ),
        ),
        min_rows=34300,
        fields=AMENDMENT_FIELDS,
        partition_by="biennium",
    ),
    # #67: WSL CommitteeMeetingService, 1999 on (#797); floors at about 95% of the 2026-12-27
    # build over the landed backfill (26,178 and 26,595). A biennium's file may open nearly empty.
    PublishedDataset(
        "committee_meetings",
        "conformed",
        (
            ContractRelease("1.0.0", tuple(COMMITTEE_MEETING_FIELDS), _MEETING_NOTE),
            ContractRelease("1.1.0", tuple(COMMITTEE_MEETING_FIELDS), _MEETING_HISTORY_NOTE),
            ContractRelease("1.2.0", tuple(COMMITTEE_MEETING_FIELDS), _MEETING_BIENNIUM_NOTE),
        ),
        min_rows=24860,
        fields=COMMITTEE_MEETING_FIELDS,
        partition_by="biennium",
    ),
    PublishedDataset(
        "committee_meeting_committees",
        "conformed",
        (
            ContractRelease("1.0.0", tuple(MEETING_COMMITTEE_FIELDS), _MEETING_NOTE),
            ContractRelease("1.1.0", tuple(MEETING_COMMITTEE_FIELDS), _MEETING_HISTORY_NOTE),
            ContractRelease("1.2.0", tuple(MEETING_COMMITTEE_FIELDS), _MEETING_BIENNIUM_NOTE),
        ),
        min_rows=25260,
        fields=MEETING_COMMITTEE_FIELDS,
        partition_by="biennium",
    ),
    # #67: what those meetings had on their agendas. Floors at about 95% of the 2026-12-29 build
    # over 2025-26 (1,573 and 9,111); the backfill adds a biennium a night until about 01-11, so
    # raise them then.
    PublishedDataset(
        "committee_meeting_agendas",
        "conformed",
        (ContractRelease("1.0.0", tuple(MEETING_AGENDA_FIELDS), _AGENDA_NOTE),),
        min_rows=1490,
        fields=MEETING_AGENDA_FIELDS,
        partition_by="biennium",
    ),
    PublishedDataset(
        "committee_meeting_items",
        "conformed",
        (
            ContractRelease(
                "1.0.0",
                tuple(c for c in MEETING_ITEM_FIELDS if c != "bill_version_inferred"),
                _AGENDA_NOTE,
            ),
            ContractRelease("1.1.0", tuple(MEETING_ITEM_FIELDS), _AGENDA_INFERRED_NOTE),
        ),
        min_rows=8650,
        fields=MEETING_ITEM_FIELDS,
        partition_by="biennium",
    ),
    # #748: the text itself, one row per version the bucket is confirmed to hold. The floor is
    # about 95% of the 2026-12-28 build (19,954 rows: 2023-24, 2025-26 and 2027-28 so far); the
    # count only grows, as the history run adds bienniums.
    PublishedDataset(
        "legislative_document_versions",
        "conformed",
        (
            ContractRelease(
                "1.0.0",
                tuple(DOCUMENT_VERSION_FIELDS),
                "#748: first release — bill and amendment text, every version held, one file "
                "per biennium",
            ),
        ),
        min_rows=18900,
        fields=DOCUMENT_VERSION_FIELDS,
        partition_by="biennium",
    ),
    # The RCW's index (#761, spec § Dataset contracts), one file each: Observo reads data.csv
    # (observo#1087). Floors at about 95% of the first complete build, 2026-12-23: 101 titles,
    # 2,785 chapters, 52,037 sections. A publications table only grows.
    PublishedDataset(
        "statute_titles",
        "conformed",
        (ContractRelease("1.0.0", tuple(OCR_TITLE_FIELDS), _OCR_NOTE),),
        min_rows=95,
        fields=OCR_TITLE_FIELDS,
    ),
    PublishedDataset(
        "statute_chapters",
        "conformed",
        (ContractRelease("1.0.0", tuple(OCR_CHAPTER_FIELDS), _OCR_NOTE),),
        min_rows=2640,
        fields=OCR_CHAPTER_FIELDS,
    ),
    PublishedDataset(
        "statute_sections",
        "conformed",
        (ContractRelease("1.0.0", tuple(OCR_SECTION_FIELDS), _OCR_NOTE),),
        min_rows=49400,
        fields=OCR_SECTION_FIELDS,
    ),
    PublishedDataset(
        "statute_publications",
        "conformed",
        (ContractRelease("1.0.0", tuple(STATUTE_PUBLICATION_FIELDS), _OCR_NOTE),),
        min_rows=1,
        fields=STATUTE_PUBLICATION_FIELDS,
    ),
    # The WAC's, the same: its first complete build, 2026-12-26, had 228 titles, 2,863 chapters
    # and 51,733 sections.
    PublishedDataset(
        "code_titles",
        "conformed",
        (ContractRelease("1.0.0", tuple(OCR_TITLE_FIELDS), _OCR_NOTE),),
        min_rows=216,
        fields=OCR_TITLE_FIELDS,
    ),
    PublishedDataset(
        "code_chapters",
        "conformed",
        (ContractRelease("1.0.0", tuple(OCR_CHAPTER_FIELDS), _OCR_NOTE),),
        min_rows=2710,
        fields=OCR_CHAPTER_FIELDS,
    ),
    PublishedDataset(
        "code_sections",
        "conformed",
        (ContractRelease("1.0.0", tuple(OCR_SECTION_FIELDS), _OCR_NOTE),),
        min_rows=49100,
        fields=OCR_SECTION_FIELDS,
    ),
    PublishedDataset(
        "code_publications",
        "conformed",
        (ContractRelease("1.0.0", tuple(CODE_PUBLICATION_FIELDS), _OCR_NOTE),),
        min_rows=1,
        fields=CODE_PUBLICATION_FIELDS,
    ),
    # The `cutover` tier is EMPTY, and `test_the_cutover_tier_is_empty` keeps it
    # that way (#314). It carried exactly one dataset for its whole life:
    # `pm_anchors` (#354, power-map#495), the PM crosswalk seed, materialized
    # from Postgres by `anchor_export` rather than by a dbt model. power-map#525
    # re-keyed its assignment crosswalk off those Postgres ULIDs and onto the
    # published `assignments.span_key` (#370), and reported on #314 that it needs
    # no further seed — so the producer stops asserting the mapping instead of
    # shipping a frozen copy of it nightly.
    #
    # Delisting is the entire retraction: `catalog.json` is rebuilt from this list
    # every run, so the entry stops appearing tomorrow. The version dirs already
    # minted stay on disk and keep answering at their URLs — what retracts is the
    # forward assertion, not the archive.
    #
    # It also closes an ordering hazard this entry used to carry: the publisher
    # refuses a run whose table is missing, so dropping the `pm_*` columns while
    # this line stood would have wedged the nightly publish for every OTHER
    # dataset. With the line gone the hazard is gone with it, and #314's column
    # drop no longer has a publish-shaped tripwire in front of it.
]

DEFAULT_MAX_SHRINK = 0.10

#: How many minted versions the shrink gate's baseline spans (#472): a build is
#: held to the MAX row count among them, not to last night's. Against the previous
#: publish alone, decay just under ``max_shrink`` compounded unseen — ~50% a week
#: at 9% a night — and nothing has watched absolute counts since the parity probes
#: retired (#412). Versions mint only on a change, so a decaying dataset mints
#: nightly and seven versions are a week of it; a quiet one's seven reach further
#: back, which only makes the gate stricter. Drift slower than the window is the
#: floors' to catch (:attr:`PublishedDataset.min_rows`).
SHRINK_WINDOW = 7

#: When the nightly chain runs — ``OnCalendar=`` of ``deploy/usa-wa-pipeline.timer``,
#: daily, UTC — restated so the catalog can say when the next check is due (#386).
SCHEDULED_RUN_UTC = time(8, 0)

#: How long after :data:`SCHEDULED_RUN_UTC` a healthy run has published: the
#: timer's 5-minute ``RandomizedDelaySec=`` + the service's 30-minute
#: ``TimeoutStartSec=``, + 10 minutes of margin.
#: ``scripts/tests/test_catalog_staleness_threshold.py`` pins both constants
#: against the unit files themselves.
PUBLISH_GRACE = timedelta(minutes=45)

_STAMP = "%Y-%m-%dT%H:%M:%S.%fZ"


def stale_after(checked: datetime) -> datetime:
    """The deadline for the next ``checked_at`` (#386): the next scheduled run after
    ``checked``, plus :data:`PUBLISH_GRACE`.

    A deadline, not a duration (#386 CR 1). The first cut published a 26h
    ``stale_after_seconds``, and it could not show a single missed run to the
    consumer it exists for: power-map pulls daily at 09:00 UTC, the chain
    publishes around 08:05, so a missed night read ~24h55m old at the next pull
    — fresh — and the following night published before the pull after that.
    Any daily consumer checking within a couple of hours of us had the same
    blind spot. A deadline tied to the schedule has passed by then.
    """
    scheduled = datetime.combine(checked.date(), SCHEDULED_RUN_UTC, tzinfo=UTC)
    if scheduled <= checked:
        scheduled += timedelta(days=1)
    return scheduled + PUBLISH_GRACE


#: Where the built duckdb lives. The resolution was shared with `anchor_export`,
#: which materialized INTO the same file this reads FROM (CR 110) — two copies of
#: the literal would have let the pair drift silently, the export writing a table
#: the publisher never read while both jobs reported `ok`. #314 retired that
#: second caller; the helper stays because the explicit → env → default order is
#: the documented contract of `USA_WA_PIPELINE_DB`, not an implementation detail
#: of having had two callers.
PIPELINE_DB_ENV = "USA_WA_PIPELINE_DB"
_DEFAULT_PIPELINE_DB = "data/pipeline.duckdb"


def pipeline_db_path(explicit: str | Path | None) -> Path:
    """Resolve the pipeline duckdb: explicit flag, then env, then the default."""
    if explicit:
        return Path(explicit)
    return Path(os.environ.get(PIPELINE_DB_ENV, _DEFAULT_PIPELINE_DB))


DATASETS_ROOT_ENV = "USA_WA_DATASETS_ROOT"
_DEFAULT_DATASETS_ROOT = "data/datasets"


def datasets_root(explicit: str | Path | None) -> Path:
    """Resolve the published tree: explicit flag, then env, then the default. Shared with
    :mod:`usa_wa_pipeline.published_read`, which must read the tree this writes (#761)."""
    if explicit:
        return Path(explicit)
    return Path(os.environ.get(DATASETS_ROOT_ENV, _DEFAULT_DATASETS_ROOT))


_TYPE_MAP = {
    "VARCHAR": "string",
    "BIGINT": "integer",
    "INTEGER": "integer",
    "DOUBLE": "number",
    "FLOAT": "number",
    "BOOLEAN": "boolean",
    "DATE": "date",
    "TIMESTAMP": "datetime",
}


def _field(name: str, type_: str, dataset: PublishedDataset) -> dict[str, Any]:
    """One datapackage field: name and type, plus its documentation when declared."""
    out: dict[str, Any] = {"name": name, "type": type_}
    doc = dataset.fields.get(name)
    if doc is not None:
        out["description"] = doc.description
        if doc.enum is not None:
            out["constraints"] = {"enum": list(doc.enum)}
    return out


def _version_sorts(version: str) -> tuple[int, ...]:
    """A semver string as a comparable tuple. ``"1.10.0" > "1.9.0"``, which the
    string comparison gets backwards — a failure that would wait until a
    dataset's eleventh minor and then fire on a correct change."""
    return tuple(int(part) for part in version.split("."))


class PublishRefused(RuntimeError):
    """A publish gate fired; nothing was minted."""


def _lineage(manifest_path: Path) -> dict[str, list[str]]:
    manifest = json.loads(Path(manifest_path).read_text())
    out = {}
    for node_id, node in manifest.get("nodes", {}).items():
        name = node_id.rsplit(".", 1)[-1]
        parents = [
            parent.rsplit(".", 1)[-1]
            for parent in node.get("depends_on", {}).get("nodes", [])
            if parent.startswith("model.")
        ]
        out[name] = parents
    return out


def _load_catalog(out_root: Path) -> dict:
    path = out_root / "catalog.json"
    if not path.is_file():
        return {"datasets": []}
    return json.loads(path.read_text())


def _shrinks(baseline: int, rows: int, max_shrink: float) -> bool:
    return baseline > 0 and (baseline - rows) / baseline > max_shrink


def _row_history(out_root: Path, prior: dict | None) -> list[int]:
    """Row counts of a dataset's published versions, oldest first (#472).

    Read from the version dirs, which keep every version the catalog ever listed.
    Ordered by ``generated_at`` (microseconds) rather than by dir name, whose
    timestamp stops at the second and then sorts on a random token. A dir minted
    after the catalog's latest — a crash between its rename and the catalog flip —
    was never published, so it is left out rather than raising the baseline.
    """
    if not prior:
        return []
    packages = [
        json.loads(path.read_text())
        for path in (out_root / prior["name"]).glob("v*/datapackage.json")
    ]
    listed = sorted(
        (package["generated_at"], sum(resource["rows"] for resource in package["resources"]))
        for package in packages
        if package["generated_at"] <= prior["generated_at"]
    )
    return [rows for _, rows in listed] or [prior["rows"]]


def _shrink_baseline(history: Sequence[int], max_shrink: float) -> int:
    """The row count a build is gated against: the max of the last
    :data:`SHRINK_WINDOW` versions of ``history`` since the latest accepted override.

    Nothing records an override, and nothing needs to: a version this gate would
    have refused can only have been minted past it with ``--max-shrink``, so the
    history is replayed under the same gate and each such version restarts the
    window. Without that, every night after an accepted contraction would refuse
    again until the pre-contraction versions aged out. It is a forward replay, not
    a scan back for the latest big step: a scan would also take a step that passed
    against a post-override baseline for a second override, and forget that
    baseline. History minted before #472 under the night-over-night gate reads the
    same way — a decay it let through restarts the window, i.e. it is accepted.
    """
    start = 0
    for i, rows in enumerate(history):
        window = history[max(start, i - SHRINK_WINDOW) : i]
        if window and _shrinks(max(window), rows, max_shrink):
            start = i
    return max(history[max(start, len(history) - SHRINK_WINDOW) :], default=0)


#: A partition value becomes a file name (#28 D1b): letters, digits, dot, dash and underscore,
#: never a leading dot — ``2025-26`` passes, a path or a blank never does.
_PARTITION_VALUE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")


#: A month grain's file name (#28 D1): exactly ``YYYY-MM``.
_PARTITION_MONTH = re.compile(r"^[0-9]{4}-[0-9]{2}$")


def _partition_file(value: str) -> str:
    return f"data-{value}.csv"


def _partition_key(dataset: PublishedDataset) -> str:
    """The SQL expression a row's partition is: its column's text, or that text's month."""
    text = f'cast("{dataset.partition_by}" as varchar)'
    return f"substr({text}, 1, 7)" if dataset.partition_grain == "month" else text


def _partition_counts(con: duckdb.DuckDBPyConnection, dataset: PublishedDataset) -> dict[str, int]:
    """Each partition value of ``dataset`` → its rows. Refuses a value that names no safe file,
    NULL among them: a row with nowhere to be written must not be dropped silently."""
    column = dataset.partition_by
    month = dataset.partition_grain == "month"
    pattern, what = (
        (_PARTITION_MONTH, "month (YYYY-MM)") if month else (_PARTITION_VALUE, "safe file")
    )
    counts = con.execute(
        f'select {_partition_key(dataset)}, count(*) from "{dataset.name}" group by 1'  # noqa: S608
    ).fetchall()
    unsafe = sorted(
        repr(value) for value, _ in counts if value is None or not pattern.match(str(value))
    )
    if unsafe:
        raise PublishRefused(
            f"dataset {dataset.name!r}: partition column {column!r} holds values that name no "
            f"{what}: {', '.join(unsafe)}"
        )
    return {str(value): rows for value, rows in sorted(counts, key=lambda c: str(c[0]))}


def _prior_resources(out_root: Path, prior: dict | None) -> tuple[Path | None, dict[str, dict]]:
    """The listed version's dir and its resources by path; nothing when it is gone."""
    if not prior:
        return None, {}
    version_dir = out_root / prior["name"] / prior["latest_version"]
    package = version_dir / "datapackage.json"
    if not package.is_file():
        return None, {}
    return version_dir, {r["path"]: r for r in json.loads(package.read_text())["resources"]}


#: How a TIMESTAMP column is written (#719): the repo's ISO 8601 UTC form, which a Frictionless
#: ``datetime`` reads, rather than duckdb's ``2025-04-27 00:00:00``. Columns are UTC by
#: convention. No dataset published a TIMESTAMP before #719, so no prior bytes move.
CSV_TIMESTAMP_FORMAT = "%Y-%m-%dT%H:%M:%S.%fZ"


def _copy_csv(con: duckdb.DuckDBPyConnection, query: str, path: Path) -> str:
    """``COPY`` ``query`` to ``path`` in the declared dialect; the file's sha256."""
    con.execute(
        f"copy ({query}) to '{path}' "
        f"(header, delimiter ',', timestampformat '{CSV_TIMESTAMP_FORMAT}')"
    )
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _export(
    con: duckdb.DuckDBPyConnection,
    dataset: PublishedDataset,
    tmp_dir: Path,
    partitions: dict[str, int] | None,
    rows: int,
    prior: tuple[Path | None, dict[str, dict]],
) -> list[dict[str, Any]]:
    """Write the dataset's files into ``tmp_dir``; one resource record each (no schema yet).

    Every file is ``order by all`` (#302 CR: the skip-if-unchanged hash must not churn on
    identical data). A partition whose bytes equal the listed version's is replaced by a hard
    link to that file (#28 D1b): the new version reads the same, and costs no bytes."""
    name = dataset.name
    if partitions is None:
        path = tmp_dir / "data.csv"
        digest = _copy_csv(con, f'select * from "{name}" order by all', path)  # noqa: S608
        return [{"name": name, "path": path.name, "hash": digest, "rows": rows, "file": path}]
    prior_dir, prior_resources = prior
    resources = []
    for value, count in partitions.items():
        path = tmp_dir / _partition_file(value)
        query = (
            f'select * from "{name}" '  # noqa: S608
            f"where {_partition_key(dataset)} = '{value}' order by all"
        )
        digest = _copy_csv(con, query, path)
        held = prior_resources.get(path.name)
        if (
            prior_dir is not None
            and held is not None
            and held["hash"] == f"sha256:{digest}"
            and (prior_dir / path.name).is_file()
        ):
            path.unlink()
            os.link(prior_dir / path.name, path)
        resources.append(
            {
                "name": f"{name}-{value}",
                "path": path.name,
                "hash": digest,
                "rows": count,
                "file": path,
            }
        )
    return resources


def _dataset_digest(resources: Sequence[dict[str, Any]]) -> str:
    """One resource: its file's sha256, as before partitions. Several: a sha256 over each
    partition's path and digest, so the dataset's ``hash`` still says whether any byte moved."""
    if len(resources) == 1 and resources[0]["path"] == "data.csv":
        return resources[0]["hash"]
    listing = "\n".join(f"{r['path']} {r['hash']}" for r in resources)
    return hashlib.sha256(listing.encode()).hexdigest()


def publish(
    db_path: Path | str,
    out_root: Path | str,
    manifest_path: Path | str,
    *,
    datasets: Sequence[PublishedDataset] | None = None,
    max_shrink: float = DEFAULT_MAX_SHRINK,
) -> dict[str, int]:
    """Publish every configured dataset. Returns counters; raises on a gate."""
    out_root = Path(out_root)
    out_root.mkdir(parents=True, exist_ok=True)
    # Sweep orphans from prior failed runs (#302 CR 15/42): a refused publish
    # is a ROUTINE outcome that repeats nightly until an operator acts, and its
    # leftovers would accumulate inside the tree /datasets serves. Both shapes:
    # dataset tmp dirs AND the catalog tmp file (rmtree no-ops on plain files,
    # so files need their own unlink). The nightly oneshot is the only
    # publisher, so anything matching here is dead.
    for stray in [*out_root.glob(".tmp-*"), *out_root.glob(".catalog-*.tmp")]:
        if stray.is_dir():
            shutil.rmtree(stray, ignore_errors=True)
        else:
            stray.unlink(missing_ok=True)
    datasets = PUBLISHED_DATASETS if datasets is None else datasets
    lineage = _lineage(Path(manifest_path))
    previous = {d["name"]: d for d in _load_catalog(out_root)["datasets"]}
    # token suffix: two publishes in one second must not collide on the dir name
    version = datetime.now(UTC).strftime("v%Y%m%dT%H%M%SZ") + "-" + secrets.token_hex(3)
    con = duckdb.connect(str(db_path), read_only=True)
    staged: list[dict] = []
    try:
        for dataset in datasets:
            name = dataset.name
            try:
                columns = con.execute(f'describe "{name}"').fetchall()
            except duckdb.CatalogException as exc:
                raise PublishRefused(f"dataset {name!r}: table missing from the build") from exc
            rows = con.execute(f'select count(*) from "{name}"').fetchone()[0]  # noqa: S608
            prior = previous.get(name)
            # Two gates on volume (#472), since the parity probes that watched
            # absolute counts retired with the canonical tier (#412). The floor
            # needs no history and no flag lifts it; the window holds the build
            # to the high-water mark of recent versions, not to last night.
            floor = dataset.min_rows or 0
            if rows < floor:
                raise PublishRefused(
                    f"dataset {name!r}: rows {rows} < {floor}, its committed floor; "
                    "a degraded build must not ship as mass retraction — a verified "
                    "real contraction lowers min_rows in PUBLISHED_DATASETS"
                )
            baseline = _shrink_baseline(_row_history(out_root, prior), max_shrink)
            if _shrinks(baseline, rows, max_shrink):
                shrink = (baseline - rows) / baseline
                raise PublishRefused(
                    f"dataset {name!r}: rows {baseline} → {rows} "
                    f"(shrink {shrink:.0%} > {max_shrink:.0%} against the max of the "
                    f"last {SHRINK_WINDOW} versions); a degraded build must not ship as "
                    "mass retraction — override with --max-shrink only for a verified "
                    "real contraction"
                )
            fields = [
                _field(col[0], _TYPE_MAP.get(col[1].split("(")[0], "string"), dataset)
                for col in columns
            ]
            fingerprint = contract_fingerprint(
                name=name,
                tier=dataset.tier,
                fields=fields,
                partition_by=dataset.partition_by,
                partition_grain=dataset.partition_grain,
            )
            # The gate (#385): this dataset's published contract changed and its
            # version did not. Enforced ONE WAY — a change implies a bump — and
            # not as the "if and only if" the issue asks for, because the reverse
            # cannot hold: the published fields are `{name, type}` with no
            # descriptions and no prose, so a semantics-only change (a column
            # re-derived, its meaning shifted, its type unmoved) has no
            # fingerprint to move, and demanding the iff would forbid the honest
            # major. A pre-#385 entry records no contract at all; absence is not
            # a change, and it adopts the baseline on this run rather than
            # refusing sixteen datasets on the first night after deploy.
            #
            # Gated BEFORE the tmp dir exists, like the shrink gate above it: a
            # refusal must have nothing to strand inside the served tree (CR 15).
            if (
                prior
                and prior.get("contract_hash")
                and prior["contract_hash"] != fingerprint
                and prior.get("schema_version") == dataset.schema_version
            ):
                raise PublishRefused(
                    f"dataset {name!r}: its published contract changed while "
                    f"schema_version stayed {dataset.schema_version} "
                    f"({prior['contract_hash']} → {fingerprint}); a consumer pins "
                    "this number and has no other way to learn the shape moved — "
                    "append a ContractRelease to its PUBLISHED_DATASETS entry"
                )
            # The other direction (CR 1): a declared version BELOW the published
            # one is a downgrade, and the publisher is the only place that can
            # see it — CI has no published state to compare against, and the
            # append-only test reads only the declared history, so a release
            # edited away leaves nothing for it to catch. A consumer pinned to
            # the major it last saw starts refusing the dataset, which is the
            # precise wire break #385 exists to prevent.
            if prior and prior.get("schema_version"):
                published = prior["schema_version"]
                if _version_sorts(dataset.schema_version) < _version_sorts(published):
                    raise PublishRefused(
                        f"dataset {name!r}: declares schema_version "
                        f"{dataset.schema_version} but {published} is already "
                        "published; a version only ever goes forward, and a "
                        "consumer pinned to the published major would start "
                        "refusing this dataset — restore the release history "
                        "rather than lowering the number"
                    )
            # #28 D1b: a partitioned dataset's values, each a file name, and the listed
            # version's files, which an unchanged partition is hard-linked from.
            partitions = _partition_counts(con, dataset) if dataset.partition_by else None
            held = _prior_resources(out_root, prior)
            if partitions is not None and dataset.partition_grain != "month":
                # Retraction is absence (#472): a partition the listed version had and this
                # build lacks is a degraded build until shown otherwise, however small its
                # share of the rows. The same deliberate override lifts it. Not a month
                # grain's (#28 D1): its key only advances, so a month every row of which was
                # fetched again has moved forward, and the dataset-wide gates hold the rest.
                gone = sorted(
                    path
                    for path in held[1]
                    if path.startswith("data-") and path not in map(_partition_file, partitions)
                )
                if gone and max_shrink < 1.0:
                    raise PublishRefused(
                        f"dataset {name!r}: partitions {', '.join(gone)} are published and "
                        "missing from this build; a degraded build must not ship as mass "
                        "retraction — override with --max-shrink 1.0 only for a verified "
                        "real contraction"
                    )
            tmp_dir = out_root / f".tmp-{name}-{secrets.token_hex(4)}"
            tmp_dir.mkdir(parents=True)
            resources = _export(con, dataset, tmp_dir, partitions, rows, held)
            for resource in resources:
                resource["bytes"] = resource.pop("file").stat().st_size
            staged.append(
                {
                    "dataset": dataset,
                    "name": name,
                    "tier": dataset.tier,
                    "tmp_dir": tmp_dir,
                    "rows": rows,
                    "hash": _dataset_digest(resources),
                    "bytes": sum(resource["bytes"] for resource in resources),
                    "resources": resources,
                    "fields": fields,
                    "contract_hash": fingerprint,
                    "prior": prior,
                }
            )
    except BaseException:
        # A refusal (or any failure) must not strand staged tmp dirs inside the
        # served tree (#302 CR): nothing minted means nothing kept.
        for item in staged:
            shutil.rmtree(item["tmp_dir"], ignore_errors=True)
        raise
    finally:
        con.close()

    counters = {"minted": 0, "unchanged": 0, "lineage_refreshed": 0}
    # One clock for the run: a version minted now is stamped with the same instant
    # the catalog records as checked. The two NAMES differ on purpose (#386).
    run_at = datetime.now(UTC)
    run_stamp = run_at.strftime(_STAMP)
    catalog_entries = []
    for item in staged:
        prior = item["prior"]
        # Mint on a change to the BYTES or to the CONTRACT they ship under (#385).
        # Hashing data.csv alone meant a metadata-only contract change never
        # reached a dataset at all: #357's `dialect` had to be declared by hand in
        # PIPELINE-PUBLICATION.md for every version dir that had not re-minted
        # since. Under per-dataset versions the bump is itself sometimes the only
        # wire difference, and an unpropagated one is a version nobody can read.
        # The cost is one version dir with a byte-identical data.csv per contract
        # change — rare by construction, and what makes a bump observable.
        unchanged = (
            prior
            and prior["hash"] == f"sha256:{item['hash']}"
            and prior.get("contract_hash") == item["contract_hash"]
            and prior.get("schema_version") == item["dataset"].schema_version
        )
        if unchanged:
            counters["unchanged"] += 1
            # Carried forward with ONE field refreshed (#388): `derived_from` is
            # today's manifest, current as of the catalog's `checked_at`. Verbatim
            # carry-forward published a quiet dataset's lineage-at-last-mint as a
            # live assertion, and lineage cannot mint (CR 6) to correct it. The
            # version dir's datapackage keeps the parents it shipped with — the
            # historical record, as-of its own `generated_at` — so the two copies
            # may disagree after a refactor, and the catalog is the current one.
            parents = lineage.get(item["name"], [])
            if prior.get("derived_from") != parents:
                counters["lineage_refreshed"] += 1
            catalog_entries.append({**prior, "derived_from": parents})
            for path in item["tmp_dir"].iterdir():
                path.unlink()
            item["tmp_dir"].rmdir()
            continue
        package = {
            "name": item["name"],
            "version": version,
            "tier": item["tier"],
            "schema_version": item["dataset"].schema_version,
            "contract_hash": item["contract_hash"],
            "derived_from": lineage.get(item["name"], []),
            "generated_at": run_stamp,
            "resources": [
                {
                    "name": resource["name"],
                    "path": resource["path"],
                    "format": "csv",
                    "hash": f"sha256:{resource['hash']}",
                    "bytes": resource["bytes"],
                    "rows": resource["rows"],
                    "dialect": CSV_DIALECT,
                    "schema": {"fields": item["fields"]},
                }
                for resource in item["resources"]
            ],
        }
        (item["tmp_dir"] / "datapackage.json").write_text(json.dumps(package, indent=2) + "\n")
        final_dir = out_root / item["name"] / version
        final_dir.parent.mkdir(parents=True, exist_ok=True)
        item["tmp_dir"].rename(final_dir)
        counters["minted"] += 1
        catalog_entries.append(
            {
                "name": item["name"],
                "tier": item["tier"],
                "latest_version": version,
                "schema_version": item["dataset"].schema_version,
                "contract_hash": item["contract_hash"],
                "derived_from": lineage.get(item["name"], []),
                "rows": item["rows"],
                "bytes": item["bytes"],
                "hash": f"sha256:{item['hash']}",
                "generated_at": run_stamp,
                **(
                    {"partition_by": item["dataset"].partition_by}
                    if item["dataset"].partition_by
                    else {}
                ),
                **(
                    {"partition_grain": item["dataset"].partition_grain}
                    if item["dataset"].partition_grain
                    else {}
                ),
            }
        )
    # The heartbeat (#386): written on every run that reaches here, mint or no
    # mint, so a quiet day and a dead pipeline differ on the wire. A refusal
    # raised above never reaches it, and the last good `checked_at` stands —
    # a run that published nothing must not claim a fresh check. Named apart
    # from the per-entry `generated_at` (mint time, carried forward verbatim
    # for an unchanged dataset): it was a top-level `generated_at` too, and the
    # one that never advances on a quiet day sat ten lines below it.
    catalog = {
        "checked_at": run_stamp,
        "stale_after": stale_after(run_at).strftime(_STAMP),
        "datasets": catalog_entries,
    }
    tmp_catalog = out_root / f".catalog-{secrets.token_hex(4)}.tmp"
    tmp_catalog.write_text(json.dumps(catalog, indent=2) + "\n")
    tmp_catalog.replace(out_root / "catalog.json")
    logger.info("dataset_publish_complete", extra={"version": version, **counters})
    return counters


def _add_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--db", default=None, help="Built duckdb (default USA_WA_PIPELINE_DB).")
    parser.add_argument(
        "--out",
        default=None,
        help="Publish root (default USA_WA_DATASETS_ROOT, else data/datasets).",
    )
    parser.add_argument(
        "--manifest",
        default=None,
        help="dbt manifest.json (default <db dir>/target/manifest.json).",
    )
    parser.add_argument(
        "--max-shrink",
        type=float,
        default=DEFAULT_MAX_SHRINK,
        help=(
            "Max per-dataset row shrink ratio against the max of the last "
            f"{SHRINK_WINDOW} versions before refusing (default 0.10)."
        ),
    )


async def _publish_job(ctx: JobContext) -> JobResult:
    db_path = pipeline_db_path(ctx.args.db)
    out_root = datasets_root(ctx.args.out)
    manifest = Path(ctx.args.manifest or db_path.parent / "target" / "manifest.json")
    try:
        counters = publish(db_path, out_root, manifest, max_shrink=ctx.args.max_shrink)
    except PublishRefused as exc:
        logger.error("dataset_publish_refused", extra={"reason": str(exc)})
        return JobResult.failed({"refused": str(exc)}, exit_code=1)
    return JobResult.ok(counters)


def main(argv: list[str] | None = None) -> int:
    """Publish the built datasets. Exit ``1`` = a gate refused (nothing minted)."""
    return run_job(
        JOB_SLUG,
        _publish_job,
        argv=argv,
        prog="python -m usa_wa_pipeline.publish",
        description="Publish versioned dataset snapshots + catalog from the built duckdb (#311).",
        extra_args=_add_args,
        dry_run=False,
    )


if __name__ == "__main__":
    raise SystemExit(main())
