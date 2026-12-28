# Commands: committee-meeting agendas

The index lives in [COMMANDS.md](COMMANDS.md). This page covers Phase A of #67's second increment:
what each committee meeting has on its agenda, from WSL's `GetCommitteeMeetingItems`. The source
audit is [research/2026-12-28-wsl-agenda-items-audit.md](research/2026-12-28-wsl-agenda-items-audit.md).
Both jobs write only to the raw store: **no dataset is published from it yet.**

WSL answers one meeting at a time, says nothing of what an agenda held before, and answered empty
for every cancelled meeting seen. A change nobody asked about in time can't be recovered.

## The capture

```bash
python -m usa_wa_adapter_legislature.meetings.agenda_capture [--root PATH] \
    [--wait-minutes 50] [--no-nightly-guard]
```

`usa-wa-agenda-capture.timer`, hourly at :35 UTC. The owner's rule (2026-12-28): an agenda can
change until one day after its meeting; in session, upcoming meetings are checked hourly and
changes are kept.

| When | Meetings starting within 7 days, or in the last 28 hours | Meetings further out |
|---|---|---|
| In a regular session | every hour | once a day |
| Otherwise | once a day | once a day |

- **Closing.** 28 hours after its start (a day, plus four hours for the meeting: WSL gives no end),
  a meeting is asked once more and never again.
- **A meeting WSL stops listing** is asked until the next nightly drops it too, and gets no last
  ask. Its newest answer stays.
- **A special session gets the daily pace.** Only regular sessions are modelled
  (`usa_wa_common.legislative_calendar.regular_session`), to their latest possible last day.
- **The load.** One list call and at most 200 agendas a run, 0.5 s apart. The 2019 to 2025 long
  sessions would have averaged 56 to 65 an hour and peaked at 139.
- **What is kept.** `committee-meeting-items:<agenda id>` gets a manifest entry for each changed
  answer. An unchanged one is only an id in `unchanged_agendas`, on the run's
  `committee-meetings-upcoming:<biennium>` entry.
- **Disk.** A session adds up to about 190 MB of hourly lists (935 bytes a meeting, if every
  hour's differs) and a few MB of agendas and manifests to `raw/`.
- **Beside other jobs.** It waits up to 50 minutes for the nightly or a WSL backfill, sharing the
  backfill lock.

**Alert runbook.** Exit 4 means the resources in `alert` have gone unanswered for three hours, or
for another day after that; the hours between exit 0. `paused` instead of `alert` means the run kept
waiting for another job. Each hour retries by itself. Check:

- `stopped=true`: three asks failed in a row, so WSL is likely down.
- one `committee-meeting-items:` id again and again: ask for that agenda by hand, once.
- `over_cap` above 0: more than 200 agendas were due. The nearest meetings were asked.

## The backfill

```bash
python -m usa_wa_adapter_legislature.meetings.agenda_backfill [--root PATH] \
    [--budget-minutes 40] [--wait-minutes 15] [--margin-minutes 20] [--no-nightly-guard]
```

`usa-wa-agenda-backfill.timer`, daily 12:45 UTC: one closed biennium a run, 2025-26 back to 1999-00,
each agenda once (26,137 calls over 14 runs, at most 2,423 in one). An agenda the store holds is
never asked again, so a rerun asks only for the rest.

- `left` above 0 with `paused` set: the budget ran out; the next run finishes that biennium first.
- Exit 4: an ask failed. The next run retries it before moving to an older biennium, so an agenda
  that fails every night holds the walk there and needs a look.
- `no_items_from` (exit 4): every agenda of that biennium answered empty, so older ones aren't
  asked. Check it on leg.wa.gov before disabling the timer: a bad night at WSL looks the same.
- `complete=true`: `sudo systemctl disable --now usa-wa-agenda-backfill.timer`.

## First install

The audit already asked for the 41 meetings of 2027-28 held on 2026-12-28. Import its recordings
**before** enabling either timer, so the capture adopts them instead of asking again:

```bash
export $(cat /etc/usa-wa/.env | xargs)
uv run --frozen --no-sync python -m clearinghouse_core.research_import \
    --source usa_wa_legislature --issue 67 \
    --oversize docs/research/cassettes/67/IMPORT.tsv --cassettes docs/research/cassettes/67
sudo cp deploy/usa-wa-agenda-{capture,backfill}.{service,timer} /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now usa-wa-agenda-capture.timer usa-wa-agenda-backfill.timer
```
