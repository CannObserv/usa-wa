# Plan: the committee-meeting datasets (#67, increment 1)

Agenda items (`GetCommitteeMeetingItems`) and committee actions are increments 2+, not here.

## Problem

The nightly archives every `GetCommitteeMeetings` window, and `stg_wsl_meetings` keeps only its
committee refs. Every meeting-level field is dropped, so no dataset says when a committee met.

## Audit (2026-12-26, archived wires only, no request)

| Window | Fetched | Meetings |
|---|---|---|
| `2023-01-01:2024-12-31` | 2026-06-30 | 1,593 |
| `2025-01-01:2026-12-31` | 2026-11-24, then frozen (#597) | 1,523 |
| `2024-12-02:2026-12-06` | 2026-12-06, then frozen | 1,531 |
| `2026-12-07:2028-12-03` | nightly | 41 |

- **`AgendaId` is the key.** It is unique within every wire, and 4,688 listings are 3,119
  meetings. Over all 46 distinct wires ever archived, 6 meetings were rescheduled under their
  own id, and none changed committees.
- **Windows list by day, whole.** No meeting listed by one wire is missing from a *newer* wire
  whose window covers its day.
- **Cancelled meetings mostly stay listed.** 153 are listed `Cancelled`, 4 of them seen to change
  to it since 2026-06-30.
- **One was withdrawn.** WSL stopped listing agenda 33496, a regular date of the JLARC I-900
  subcommittee (2026-08-05), between 07-02 and 07-08, and never flagged it. It was probably
  called off; WSL doesn't say.
- **The clock is Pacific.** 13:30, 08:00, 10:30 and 16:00 lead in standard and in daylight time
  alike, and `RevisedDate` keeps office hours. The wire has no offset.
- **`0001-01-01`** is on no `Date`, and on 1,080 meetings' `RevisedDate`: never revised.
- **Midnight** is on one meeting (31235, "following adjournment of today's House floor
  session"): a day with no stated time.
- **Two fields carry nothing:** `ZipCode` is always 0, and `Address` is always
  `<City>, <State>`.
- **Committees:** 57 ids, all registered. 12 meetings name two, 11 of them a Senate and a House
  committee filed under `Senate`.

## Approach (owner's checkpoint, 2026-12-26)

1. **Two datasets:** `committee_meetings` (`agenda_id`) and `committee_meeting_committees`
   (`agenda_id`, `committee_wsl_id`), conformed, 1.0.0, one file per filing biennium.
2. **Withdrawal:** the newest fetch whose window covers a day is the authority for that day. A
   meeting it doesn't list is kept as last listed and marked `withdrawn`, never called
   cancelled. The first build dropped it; the owner reversed that the same day, because the
   public record should not lose a meeting. Staging replays every archived fetch, scanning each
   wire for its ids and parsing only those that supply a row.
3. `stg_wsl_meetings` is untouched: `organizations`, `citations` and the registrar read it.
4. **Gates:** key tests; an error when one fetch withdraws more than 25 meetings (a truncated
   answer; the next whole one clears it); warns for an undated meeting, a new `agency` or `committee_type`, and a
   meeting that names no registered committee. Floors at about 95% of the first build.
5. **Citations:** each row names its own wire, as the legislation datasets' rows do, so the
   meetings are not a `citations` entity type.

## Tradeoffs

- **A small truncation publishes for a night.** Up to 25 meetings could read as withdrawn until
  the next whole answer.
- **Withdrawals before 2026-06-30 are lost,** as is a meeting posted and removed between two
  fetches. 2023-24 was fetched once.
- **History starts in January 2023.** WSL answers back to 1999-00 (#64's probe, which archived
  nothing). 2023-24 also lacks 2022-12-05 → 12-31: its window opens on January 1, its biennium
  on the first Monday in December. Both are #797's.
- **`revised_at` moves often in session,** so the current biennium's file re-mints most nights:
  under 1 M a night, closed bienniums hard-linked.

## Steps to ship

1. `scripts/pre-ship.sh`, then CI `gate` and `test`.
2. Scratch build and publish: every existing dataset unchanged, the new counts reconciled.
3. A power-map notice drafted for the owner's consent. The PR says "Refs".
4. The merge and the prod `git pull` each need the owner's OK, before the 2027-01-07 08:00Z
   nightly or after the 01-14 one. Neither dataset needs a migration or a unit change.
