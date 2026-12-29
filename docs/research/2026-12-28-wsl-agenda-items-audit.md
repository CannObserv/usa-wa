# WSL `GetCommitteeMeetingItems`: call count, shape and budget (#67, increment 2)

This is a read-only audit of the operation that says what each committee meeting had on its
agenda, done before anything is built on it
([ARCHITECTURE.md § Audit before you build](../ARCHITECTURE.md#audit-before-you-build)).

**Status, 2026-12-28: audited; nothing is built.** The counts come from the vendored WSDL, the raw
store and the datasets published as `v20261228T080653Z-e7bbcb`. The owner then approved one fetch:
**41 calls**, one for each 2027-28 meeting held, made 21:29Z, all HTTP 200. Each is recorded under
[`cassettes/67/`](cassettes/67/) ([`LEDGER.tsv`](cassettes/67/LEDGER.tsv), whose `elapsed_s` includes the courtesy
wait).

**Superseded, 2026-12-29:** the owner widened the capture and moved the dates below. Hourly now
covers every meeting within 12 days, all year, because a special session needs it too; further out
is every 8 hours; `RevisedDate` is used to ask sooner, never to skip. The backfill runs from the
day the job is installed, and its bienniums are published as they arrive, not after 01-14. The
cadence as built: [COMMANDS-AGENDAS.md](../COMMANDS-AGENDAS.md).

## Verdict

- **One call per meeting, with no bulk form.** The operation takes one `agendaId` and nothing
  else, so a biennium costs as many calls as it has meetings.
- **All closed bienniums cost 26,137 calls, about 3 h 39 min** at the measured pace of 0.503 s a
  call. 2027-28 costs 41 calls today, about 21 s.
- **In session, agendas are asked hourly** (owner, 2026-12-28), and changes are kept, to the
  hour: two edits inside one hour show as one. That is about 1,350 to 1,570 calls a day on average
  and up to 3,150 on the busiest, or 26 minutes of requests spread over 24 hours.
- **An item has no key of its own.** `Order` repeats within an agenda, so an item is identified by
  its place in the answer.
- **The bill join is still untested on this operation.** None of the 121 items names a bill. The
  same keys joined cleanly in the committee actions we hold.

## Calls per biennium

`committee_meetings` holds 26,178 rows, each with its own `agenda_id`.

| Biennium | Calls | House or Senate | Joint, other or no agency | Cancelled | Wire time |
|---|---|---|---|---|---|
| 1999-00 | 1,717 | 1,564 | 153 | 26 | 14.4 min |
| 2001-02 | 1,815 | 1,749 | 66 | 113 | 15.2 min |
| 2003-04 | 1,947 | 1,853 | 94 | 110 | 16.3 min |
| 2005-06 | 2,196 | 2,026 | 170 | 122 | 18.4 min |
| 2007-08 | 2,423 | 2,157 | 266 | 168 | 20.3 min |
| 2009-10 | 2,061 | 1,907 | 154 | 131 | 17.3 min |
| 2011-12 | 2,044 | 1,883 | 161 | 222 | 17.1 min |
| 2013-14 | 1,894 | 1,724 | 170 | 172 | 15.9 min |
| 2015-16 | 1,887 | 1,700 | 187 | 182 | 15.8 min |
| 2017-18 | 1,737 | 1,582 | 155 | 129 | 14.6 min |
| 2019-20 | 1,760 | 1,620 | 140 | 101 | 14.8 min |
| 2021-22 | 1,571 | 1,383 | 188 | 76 | 13.2 min |
| 2023-24 | 1,553 | 1,440 | 113 | 68 | 13.0 min |
| 2025-26 | 1,532 | 1,407 | 125 | 81 | 12.8 min |
| **Closed bienniums** | **26,137** | **23,995** | **2,142** | **1,701** | **3 h 39 min** |
| 2027-28, so far | 41 | 33 | 8 | 4 | 0.3 min |

- **Pace:** the 2026-12-28 legislation backfill made 6,621 calls in 3,333.1 s, which is the 0.5 s
  courtesy interval and almost nothing else. A slower operation would cost more.
- **2025-26 is a closed biennium here,** although one of its meetings has been withdrawn by WSL.
  That one may answer differently.
- **Joint meetings and cancelled ones are counted, not skipped.** No Joint agenda appears in the
  committee actions we hold, but its agenda can still list items that aren't bills.

## In session: asked hourly

**The owner's rule (2026-12-28):** an agenda can change until one day after its meeting. In session
every upcoming meeting is checked hourly, and changes are preserved. So a meeting is asked from the
hour it is listed until one day after it is held, then never again. The wire has no end time, so the
model stops 24 hours after the start. The build should stop at 28, which covers a four-hour meeting
and adds 4 calls a meeting, about 2%.

Modelled on past long sessions, by how far ahead a meeting is asked:

| Session | Meetings | 3 days ahead | 7 days ahead | 14 days ahead | Busiest hour, 7 days | Busiest day, 7 days |
|---|---|---|---|---|---|---|
| 2019 | 896 | 85,808 | 164,772 | 292,014 | 139 calls, 70 s | 3,147 calls, 26 min |
| 2021 | 762 | 73,428 | 141,302 | 249,389 | 124 calls, 62 s | 2,758 calls, 23 min |
| 2023 | 864 | 82,675 | 158,568 | 280,889 | 124 calls, 62 s | 2,812 calls, 24 min |
| 2025 | 814 | 77,915 | 149,650 | 264,791 | 118 calls, 59 s | 2,664 calls, 22 min |

- **For scale,** the legislation backfill makes about 6,600 calls a night today.
- **The meeting list has to be asked hourly too:** one more call an hour, about 2,520 a session. It
  is what shows a new, moved or cancelled meeting.
- **How far ahead WSL lists a meeting in session is unknown.** The nightly lists we hold begin in
  June 2026, and their 66 new meetings were listed a median of 46 days ahead. Asking every
  listed meeting hourly has no fixed ceiling, so the proposal is hourly for the next 7 days and
  nightly beyond that. The table leaves out those nightly asks.
- **Outside session** the proposal is nightly, about 1,500 to 1,900 calls a year.
- **`RevisedDate` is not used to skip a call.** Whether it moves when an item changes is untested.
  The hourly answers will show it.

**A cancelled meeting is why the changes matter.** All 4 cancelled meetings answered with an empty
agenda, and only those 4 did. We can't tell from one answer whether they ever listed items, but if
cancelling clears an agenda, only a copy taken earlier keeps it.

## Shape, from the WSDL

`GetCommitteeMeetingItems(agendaId: int)` returns a list of `CommitteeMeetingItem`:

| Field | Type | Required | Note |
|---|---|---|---|
| `AgendaId` | int | yes | joins `committee_meetings.agenda_id` |
| `Order` | int | yes | **not unique** in an agenda, see below |
| `HearingType`, `HearingTypeDescription` | string | no | seen: `Work` / Work Session (115), `Public` / Public Hearing (4), `Executive` / Executive Session (2) |
| `BillId` | string | no | a **version**, such as `SHB 1234`; an empty element on all 121 items seen |
| `Biennium` | string | no | the other half of the bill key; **not the meeting's biennium**, see below |
| `ItemDescription` | string | no | never empty in 121 items, longest 239 characters |
| `SortOrderString` | string | no | a number, or a letter on a sub-item |

- **No item id, and no field or pair of fields that makes one.** `Order` repeats in 4 of the 37
  agendas with items. Even hearing type, `Order` and `SortOrderString` together repeat. The key has
  to be `(agenda_id, position in the answer)`.
- **The answer's sequence carries the outline, so it must be kept.** A lettered item follows its
  numbered parent and restarts `Order` at 1: agenda 34300 runs 1, a, b, c, d, 2, a, b, c, 3, a, b,
  c, d. Numbering also restarts for each hearing type (34327, 34348). Sorting on `Order` would
  scramble both 34300 and 34348.
- **Compare whole answers, not items.** An inserted item moves every position after it, so a change
  is a new version of the agenda.
- **`Biennium` on an item can differ from the meeting's.** (Superseded, 2026-12-29: the owner chose
  WSL's label, so a meeting now takes the biennium in session on its day.) We filed these 41
  meetings under 2027-28.
  Of their 121 items, 118 say 2025-26, including all 4 on a meeting on 2027-01-07. Only the 3 on
  2027-01-11, the first day of session, say 2027-28. A bill must be looked up with the **item's**
  biennium.
- **No committee and no time.** Both come from the meeting.
- **No revision date on an item,** so a changed agenda shows only by comparing two answers.

## Joins, checked offline

The committee actions we hold from #649 (44,413 rows, 2003-04 to 2025-26) carry both keys an
agenda item will carry, so they test the joins without a request:

- **Meetings:** every agenda id in them is a meeting we hold, 0 missing in 12 bienniums.
- **Bills:** every version `BillId` in them is in `bill_versions` for the same biennium,
  0 unmatched. The join is a lookup on `(biennium, bill_id)`, never a parse of the prefix.

**Not yet seen live** (seen since: the 2025-26 backfill, 2026-12-29, has 7,550, all matched)**:** an
agenda item with a `BillId`. The 41 agendas are pre-session work sessions
and a few hearings on other business. One item names a bill only in its text (`E2SSB 6109 (2024)`),
which is left as text and not parsed.

`bill_versions` already covers 1991-92 to 2027-28, so no agenda biennium lacks its bills.

## Proposed budget

Each step waits for its own approval.

| Step | When | Calls |
|---|---|---|
| 1. Every 2027-28 meeting held, once | **done 2026-12-28** | 41 |
| 2. Hourly capture in session, nightly outside it | from the first day of session, 2027-01-11 | about 1,350 to 1,570 a day, at most 200 an hour |
| 3. Closed bienniums, each agenda once | one biennium a night, newest first | 26,137 over 14 nights, at most 2,423 a night (20 min) |

- **Capture can ship before the dataset.** It only writes to the raw store, so it publishes nothing
  and can go live before the 01-08 to 01-14 freeze. The dataset follows after 01-14. A change
  nobody captured can't be recovered later, which is the reason not to wait.
- **The backfill works backwards** (owner, 2026-12-28), 2025-26 first and 1999-00 last. The start
  date is still open: the standing rule was after 04-25.
- **One WSL job at a time.** The courtesy interval holds within one process, so two jobs at once
  would double the rate. The backfill takes the lock the legislation backfill uses. The hourly job
  must not lose an hour to that lock, so how the two share WSL is a design question for the build.
- **An unchanged answer still costs a line.** The store keeps one copy of identical bytes, but each
  ask adds about 400 bytes to its run's manifest. A session of hourly asks is about 60 MB, against
  48 MB of manifests today. The build should decide whether to record unchanged asks as a count.
- **Every request** is made one at a time at the 0.5 s interval, with the transport's generic
  User-Agent. The vendored WSDL means no `?wsdl` request.
- **No final agenda is asked again.** 39 of the 41 recorded meetings were over by more than a day, so their
  answers are final. The harvest adopts the recordings into the raw store under its own resource
  id once it has one; until then they are kept in git.

## Open questions

1. Does an item with a `BillId` resolve in `bill_versions`? The first bill hearings answer it.
2. Does cancelling a meeting clear its agenda, or were those four always empty? Hourly capture
   answers it.
3. Does `RevisedDate` move when an item is added, dropped or reordered? Hourly capture answers it.
   If it does, the hourly load can fall sharply.
4. How far back do agendas answer? A meeting listed in 1999 may have no items. The backfill reaches
   that last, so it needs a stop rule for a biennium that answers empty throughout.
5. Is a nightly publication enough in session? Capturing hourly keeps the changes, but the datasets
   are published once a night, so a reader sees them the next morning.
