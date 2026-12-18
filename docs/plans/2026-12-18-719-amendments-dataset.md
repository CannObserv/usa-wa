# Plan: the WSL `amendments` dataset (#719)

The audit is [`docs/research/2026-12-18-wsl-amendments-audit.md`](../research/2026-12-18-wsl-amendments-audit.md).
The owner's checkpoint, 2026-12-18:

- D1: a structural key `(year, name, floor_number, ordinal)`.
- D2: the contract.
- D3: the nightly reads the current year only.
- D4: publish before 2027-01-08.
- E1: join the `LegislativeDocumentService` list for `chamber`.
- Text is preserved under #748, not here.

## Problem

`AmendmentService.GetAmendments(year)` is held for 2003 → 2026 as #641's recordings, and nothing
publishes it. Amendments join #28's `bill_versions` and the person and org crosswalks. A
committee sponsor's chamber is missing from the wire, but the amendment document list
(`GetAllDocumentsByClass(biennium, "Amendments")`) gives it.

## Approach

One PR, by layer, each red first.

1. **WSDLs.** Vendor `AmendmentService` and `LegislativeDocumentService` from #643's recordings.
   Their bindings join the nightly drift check (#563).
2. **Transport.** `WSLClient` fetches and parses `GetAmendments(year)` and
   `GetAllDocumentsByClass(biennium, "Amendments")`, refused on any other service, with offline
   parses in `parsing`.
3. **Resources.** `amendments:<year>` and `amendment-documents:<biennium>`. Neither prefix begins
   another, which `test_no_prefix_is_a_prefix_of_another` checks.
4. **Adoption.** The 24 `research:641:amd_get_amendments_<year>` recordings, and #719's three
   `research:719:ldoc_all_<biennium>_amendments` lists (1991-92, 2001-02, 2025-26), are adopted
   under the harvest's ids. No request is made.
5. **The nightly job** (`usa_wa_adapter_legislature.amendments.raw_harvest`, slug
   `wsl-amendments`) is its own stage after the legislation harvest. It runs in this order:
   - adopt;
   - `amendments:<year>`, where the year is the harvest biennium's: today's year when that
     falls in the biennium, else the biennium's first year. So December 2026 asks for 2027, and
     the recorded and closed 2026 is never asked again;
   - `amendment-documents:<harvest biennium>`;
   - the drift check.

   A 0-row answer is a valid night. `--documents-history` is a one-shot for operators: it asks
   each missing biennium's list, from 2003-04 up to the harvest biennium (11 calls), and never
   runs in the nightly.
6. **Staging.**
   - `stg_wsl_amendments`: one row per wire row, exact duplicates collapsed.
     - `ordinal` orders `(year, name, floor_number)` by `(floor_action_date, floor_action)`,
       nulls last, then by the row's content.
     - `floor_action` is trimmed. `floor_action_date` is null for the `0001-01-01` sentinel.
   - `stg_wsl_amendment_documents`: one row per `(biennium, name)`.
7. **Conformed.** `amendments` is built from:
   - `bill_versions` on `(biennium, bill_id)`;
   - the sponsor: a person when the wire's `agency` is set, matched on `last_name` or
     `<last_name>, <first initial>.` among `stg_wsl_sponsors (biennium, agency)`; else a
     committee among `stg_wsl_committees (biennium, chamber, name)`. One candidate resolves,
     several are `ambiguous`, none is `unmatched`, no name is `none`. The ids go through the
     crosswalks (`entity_index`, which follows merges);
   - `chamber` from the document list's `Type`.
8. **Gates.**
   - Key tests on all three models.
   - Warns:
     - `Type` and `FloorAction` values the audit never saw;
     - a `chamber` outside House/Senate;
     - an `unmatched` sponsor (0 measured);
     - a resolved sponsor with no entity.
   - Ambiguous refusals and the 6 bill misses are counted, not warned: they are expected.
9. **Coverage.** `amendments` (2003 open verified; 2001–2002 absent) and `amendment_documents`
   (1991-92 open verified).
10. **Publish.** `amendments` 1.0.0, conformed, `partition_by="biennium"`, with a `FieldDoc` per
    column. The floor is about 95% of the first build.

## Tradeoffs

- **The nightly reads the current year only (D3).** An odd year's January `NOT CONSIDERED` in
  the even year is not published (audit Known limits).
- **The `FloorAction` warn emails once per new value** until the value joins the vocabulary. It
  is news, as D2 agreed, but in session it may be frequent.
- **The document list costs about 9 s a night** in session (E1).

## Steps to ship

1. `scripts/pre-ship.sh` (baseline 4876 passed, 2 skipped, 13 deselected), then CI `gate` and
   `test`.
2. Rehearse on a scratch copy: the harvest's added time and the build's added time, against the
   pipeline unit's 1,800 s.
3. After the owner's OK: the 11-call `--documents-history`, through the paced transport.
4. A power-map notice drafted for consent. The PR says "Refs". Merge and the prod `git pull`
   each need the owner's OK. Publish before 01-08.
