# Commands: committee-meeting agendas

The index lives in [COMMANDS.md](COMMANDS.md). This page covers Phase A of #67's second increment:
what each committee meeting has on its agenda, from WSL's `GetCommitteeMeetingItems`. The source
audit is [research/2026-12-28-wsl-agenda-items-audit.md](research/2026-12-28-wsl-agenda-items-audit.md).
Both jobs write only to the raw store. The nightly publishes what it holds as
`committee_meeting_agendas` and `committee_meeting_items` ([PIPELINE-CONFORMED.md](PIPELINE-CONFORMED.md#conformed-committee-meetings-67)).

WSL answers one meeting at a time, says nothing of what an agenda held before, and answered empty
for every cancelled meeting seen. A change nobody asked about in time can't be recovered.

## The capture

```bash
python -m usa_wa_adapter_legislature.meetings.agenda_capture [--root PATH] \
    [--wait-minutes 50] [--no-nightly-guard]
```

`usa-wa-agenda-capture.timer`, hourly at :35 UTC, all year. The owner's rule (2026-12-28, 12-29):
an agenda can change until one day after its meeting; every future meeting is checked, near-term
ones hourly, and changes are kept.

| Meeting | Its agenda is asked |
|---|---|
| Starts within 12 days, or in the last 28 hours | every hour |
| Further out | every 8 hours |
| Any open one whose listing moved, or that left the list | at once |

- **The list first.** One call an hour lists every meeting up to a year ahead, which shows a new,
  moved, revised or cancelled one within the hour for one request.
- **Twelve days.** WSL posts on Wednesday afternoon or evening, Pacific, through the Sunday of the
  next week: eleven and a half days from Wednesday noon.
- **No session test.** A special session is called on short notice and nothing we hold would say
  so, so the pace is the same all year. Outside session that is about 200 to 300 calls a day.
- **Closing.** 28 hours after its start (a day, plus four hours for the meeting: WSL gives no end),
  a meeting is asked once more and never again.
- **A meeting WSL stops listing** is asked once more when it leaves the list, then until the next
  nightly drops it too. Its newest answer stays.
- **The load.** One list call and at most 300 agendas a run, 0.5 s apart. On the 2019 to 2025
  sessions, posted on Wednesdays, it averages 55 to 65 an hour and peaks at 172.
- **`changed_unflagged`** counts agendas that changed while their listing didn't. If it stays at
  zero over a few busy weeks, `RevisedDate` can be trusted and most hourly asks can go. An edit made
  between the list call and the ask counts too, and its listing moves an hour later: look at the
  `wsl_agenda_changed` log lines before deciding.
- **What is kept.** `committee-meeting-items:<agenda id>` gets a manifest entry for each changed
  answer. An unchanged one is only an id in `unchanged_agendas`, on the run's
  `committee-meetings-upcoming:<biennium>` entry.
- **Disk.** A session adds up to about 200 MB of hourly lists (935 bytes a meeting, if every
  hour's differs) and a few MB of agendas and manifests to `raw/`.
- **Beside other jobs.** It waits up to 50 minutes for the nightly or a WSL backfill, sharing the
  backfill lock.

**Alert runbook.** Exit 4 means the resources in `alert` have gone unanswered for three hours, or
for another day after that; the hours between exit 0. `paused` instead of `alert` means the run kept
waiting for another job. Each hour retries by itself. Check:

- `stopped=true`: three asks failed in a row, so WSL is likely down.
- one `committee-meeting-items:` id again and again: ask for that agenda by hand, once.
- `over_cap` above 0: more than 300 agendas were due. The nearest meetings were asked.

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
- `complete=true`: `sudo systemctl disable --now usa-wa-agenda-backfill.timer`, then raise both
  agenda datasets' `min_rows` to about 95% of what is published: until then they guard 2025-26 alone.

## If the nightly refuses `committee_meeting_items`

`partitions data-2027-28.csv are published and missing` means the only 2027-28 agendas with items
lost them. WSL lists nothing for a cancelled meeting, and on 2026-12-29 one meeting (34348, on
2027-01-11) held all three items of that file. **No dataset publishes, that night or any after,**
until you run the commands below or another 2027-28 agenda lists items; the last good catalog stands
meanwhile. So act the same day. Check that the meeting is cancelled on leg.wa.gov and that the refusal names nothing
else: the flag lifts the shrink gate for **every** dataset. Then, from the prod checkout:

```bash
export $(cat /etc/usa-wa/.env | xargs)
uv run --frozen --no-sync python -m usa_wa_pipeline.publish --db data/pipeline.duckdb \
    --max-shrink 1.0
uv run --frozen --no-sync python -m usa_wa_api.serving.load
```

The risk ends once a second 2027-28 agenda lists items, and returns with each new biennium's first.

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
