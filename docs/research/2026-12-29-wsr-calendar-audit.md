# When the online WAC changes: the Register's calendar (#792)

What sets the days on which the Code Reviser updates the online Washington Administrative Code, and
how well a rule predicts them. Made before the refresh was tied to it
([ARCHITECTURE.md § Audit before you build](../ARCHITECTURE.md#audit-before-you-build)). It extends
[#754's audit](2026-12-21-ocr-files-audit.md) and
[#762's](2026-12-29-section-text-audit.md) of the same server.

**One GET to `lawfilesext.leg.wa.gov`**, 2026-12-29, 16:50Z, under the generic User-Agent, recorded
with vcrpy under [`cassettes/792/`](cassettes/792/) ([`LEDGER.tsv`](cassettes/792/LEDGER.tsv)): the
closing-date calendar in issue 26-21 of the Washington State Register (WSR). Everything else was
read offline, from the listings, publish-info files and section pages already held.

## Verdict

- **The WAC changes seven days after each Register issue's Wednesday**, so on the second and fourth
  Wednesdays. It is a rule to compute, not a table to fetch each year
  (`usa_wa_common/register_calendar.py`).
- **The day is a forecast, not a promise.** An update can come a week early, so a harvest must keep
  looking every night. None came more than two days late, so a week's silence is worth an alarm.
- **The RCW has no calendar that we found.**

## Findings

1. **The calendar's columns.** For each issue: three closing dates at noon (34 pages or more; 15 to
   33 pages; prepared by the rule drafting service, or up to 14 pages), then the publication date,
   the first day a hearing may be held, and the first expedited adoption date. This one covers
   issues 26-13 to 27-24. Each issue reprints it.
2. **The rule outranks the calendar.** WAC 1-21-030 and 1-21-040 (held; amended by WSR 25-17-044):
   the Register comes out on the first and third Wednesdays, or on Thursday when that Wednesday is a
   state holiday; the closing dates are the 42nd, 28th and 14th days before; and where the schedule
   and the rules differ, "the rules have priority". The rule gives all 36 printed issues.
3. **Neither says when the online WAC changes**, and no official statement of it was found. The
   seven days are measured (finding 4).
4. **The fit**: 92 expected days, 2023-03-08 to 2026-12-23, against every file date held for the
   WAC (the titles' listings, the chapters' listings held so far, and each digest's
   `Last-Modified`), by the day in Olympia. Where an update left files on several days, the day with
   the most files counts.

   | The WAC moved | Expected days |
   |---|---|
   | on the day | 70 |
   | 1 day early / 2 days early | 10 / 3 |
   | 1 day late / 2 days late | 5 / 1 |
   | 5, 6 and 7 days early (2024-01, 2023-10, 2025-01) | 3 |
   | later, or not at all | 0 |

   A file shows only its last change, so small updates that were later overwritten may be missing.
5. **Holidays.** An update due on one came the next day: 2024-12-26, and 2026-11-12, with three
   files more on 11-13. An issue that the holiday itself moved to Thursday (2024-06-19, 2025-01-01)
   didn't move its update: 2024-06-26 and 2025-01-08. No update of 2027 falls on a holiday.
6. **Updates can be close together.** Corrections a few days later aside, the shortest gap is seven
   days (2025-01-08 to 01-15, 2026-01-22 to 01-29). January is the irregular month: in 2024 files
   moved on 01-08, 01-12, 01-17 and 01-19.
7. **The currency date is the issue's last closing date**, 21 days before the update is due. Only
   two are held, and both fit: 2026-11-18, written 12-09, and 2026-12-02, written 12-23. Each came
   labelled with the *next* issue (26-24, 27-01).
8. **Publish-info was the last file written** both times, 16:18Z on 12-09 and 17:54Z on 12-23, so a
   harvest that waits for it to move finds the rest in place. Later corrections (finding 5) don't
   necessarily move it.
9. **The RCW** last changed on 12 different days since 2024-07, most files at once after a session.

## What it means for the refresh

A full sweep, until directory dates are proven, is 3,320 requests for the WAC (1 root, 228 title
listings, 228 title digests, 2,863 chapter digests) and 2,988 for the RCW (1, 101, 101, 2,785): six
nights and five at 600 a night. Swept first, the WAC is done inside the shortest gap; after the RCW,
it would take until the eleventh night.
