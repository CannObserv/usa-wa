# WSL `GetCommitteeMeetingItems`: call count, shape and budget (#67, increment 2)

This is a read-only audit of the operation that says what each committee meeting had on its
agenda, done before anything is built on it
([ARCHITECTURE.md § Audit before you build](../ARCHITECTURE.md#audit-before-you-build)).

**Status, 2026-12-28: the offline half only.** No request has been made. Everything below comes
from the vendored WSDL, the raw store and the datasets published as `v20261228T080653Z-e7bbcb`.
What only a live answer can settle is listed under [Open questions](#open-questions).

## Verdict

- **One call per meeting, with no bulk form.** The operation takes one `agendaId` and nothing
  else, so a biennium costs as many calls as it has meetings.
- **All closed bienniums cost 26,137 calls, about 3 h 39 min** at the measured pace of 0.503 s a
  call. 2027-28 costs 41 calls today, about 21 s.
- **In session the cost depends on how often an agenda is asked again.** For 2027, about
  2,400–2,700 calls if a revision date can be trusted to signal a changed agenda, and about
  8,300–9,200 if it can't. Which one holds is the main open question.
- **The bill join looks safe.** `BillId` names a version, and `bill_versions` resolved every
  version id we could test: 0 unmatched in 12 bienniums.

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

## In session: 2027

A long-session year has 920 to 1,024 meetings (2019, 2021, 2023, 2025), up to 27 on one day and
102 in one week. Two ways to keep their agendas current, modelled on past years with each meeting
listed seven days ahead:

| Policy | 2019 | 2023 | 2025 | Busiest night |
|---|---|---|---|---|
| Ask when first listed, on its last revision date, and the day after it meets | 2,654 | 2,533 | 2,385 | 67 |
| Ask every night from a week before to the day after | 9,216 | 8,865 | 8,334 | 152 |

The first row is a floor: a meeting row keeps only its **last** revision, so earlier ones aren't
counted. About two-thirds of meetings are revised at least once, typically three days ahead.

The cheap policy needs `RevisedDate` to move whenever an item changes. That is untested. The
held nightly copies of the meeting list, June to December 2026, show 61 changes that moved it and
2 that did not, but they cover the meeting's own fields, not its items.

## Shape, from the WSDL

`GetCommitteeMeetingItems(agendaId: int)` returns a list of `CommitteeMeetingItem`:

| Field | Type | Required | Note |
|---|---|---|---|
| `AgendaId` | int | yes | joins `committee_meetings.agenda_id` |
| `Order` | int | yes | position on the agenda |
| `HearingType`, `HearingTypeDescription` | string | no | the vocabulary isn't in the WSDL |
| `BillId` | string | no | a **version**, such as `SHB 1234`; absent on items that aren't bills, we expect |
| `Biennium` | string | no | the other half of the bill key |
| `ItemDescription` | string | no | |
| `SortOrderString` | string | no | |

- **No item id.** `(AgendaId, Order)` is the likely key, if `Order` turns out unique in an agenda.
- **No committee and no time.** Both come from the meeting.
- **No revision date on an item,** so a changed agenda shows only by comparing two answers.

## Joins, checked offline

The committee actions we hold from #649 (44,413 rows, 2003-04 to 2025-26) carry both keys an
agenda item will carry, so they test the joins without a request:

- **Meetings:** every agenda id in them is a meeting we hold, 0 missing in 12 bienniums.
- **Bills:** every version `BillId` in them is in `bill_versions` for the same biennium,
  0 unmatched. The join is a lookup on `(biennium, bill_id)`, never a parse of the prefix.

`bill_versions` already covers 1991-92 to 2027-28, so no agenda biennium lacks its bills.

## Proposed budget

Each step waits for its own approval, and a step's answers can change the next one.

| Step | When | Calls | What it settles |
|---|---|---|---|
| 1. Every 2027-28 meeting held on the day, once | on approval | **41**, cap 45 | the open questions below, except the last two |
| 2. Every upcoming meeting, five nights running | after the 01-14 freeze ends | cap 500 | whether `RevisedDate` tracks item changes |
| 3. The nightly harvest, 2027-28 only | once built and approved | cap 200 a night, about 2,700 for 2027 on the cheap policy | current agendas |
| 4. Closed bienniums, each agenda once | after 04-25 | 26,137, oldest-agenda probe first | history |

Every request is recorded with vcrpy, one at a time at the 0.5 s courtesy interval, with the
transport's generic User-Agent. The vendored WSDL means no `?wsdl` request. The recordings are
imported into the raw store, so no answer is fetched twice.

## Open questions

1. What does an agenda with no items return: an empty list, nothing, or a fault? What about a
   cancelled meeting?
2. Which `HearingType` values exist, and is `BillId` empty on items that aren't bills?
3. Is `Order` unique within an agenda?
4. Do the version ids resolve in `bill_versions` for prefiled 2027-28 bills?
5. Does `RevisedDate` move when an item is added, dropped or reordered? (Step 2.)
6. How far back do agendas answer? A meeting being listed from 1999 doesn't mean its items are.
   (Step 4.)
