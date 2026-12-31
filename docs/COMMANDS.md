# Commands

Authoritative command reference for `usa-wa` — full options, exit codes, and design
rationale. The everyday subset is in [`AGENTS.md`](../AGENTS.md#common-commands).

Grouped references split out so each stays loadable on its own:

- [COMMANDS-SUCCESSION.md](COMMANDS-SUCCESSION.md) — operator succession events, committee-succession links
- [COMMANDS-BACKFILL.md](COMMANDS-BACKFILL.md) — the write-free discovery probes
- [COMMANDS-ROSTER.md](COMMANDS-ROSTER.md) — the roster PDF: raw harvest + monthly edition re-check (#421/#237)
- [COMMANDS-CAUCUS.md](COMMANDS-CAUCUS.md) — the caucus Committee-on-Committees proposals: capture, daily re-check to day one, operator-supplied files (#647) and emails (#704)
- [COMMANDS-AGENDAS.md](COMMANDS-AGENDAS.md) — committee-meeting agendas: the hourly capture and the backfill (#67)
- [COMMANDS-LEG-DOCUMENTS.md](COMMANDS-LEG-DOCUMENTS.md) — the telephone directories and day-one journals: capture, monthly re-check, earlier issues by URL (#648)
- [COMMANDS-SOS-ARCHIVE.md](COMMANDS-SOS-ARCHIVE.md) — the SOS 1910–2006 results archive workbook: raw harvest + monthly conditional re-check (#638)
- [DEPLOYMENT-HOST.md](DEPLOYMENT-HOST.md) § Host maintenance — the canonical disk GC (#394, #508); plain bash, not job-harness CLIs

## Command index

Every operational CLI, grouped by the reference that documents it. Prod runs the
daily/weekly/monthly ones on systemd timers ([`AGENTS.md`](../AGENTS.md#server-lifecycle) § Server
Lifecycle); the rest are ad-hoc. `USA_WA_BIENNIUM` pins the raw harvests and the pipeline's open
biennium to a non-current one. The canonical tier's refreshes, builders, backfills and one-shot
migrations were deleted in #412 PR F.
Pinned both ways against the `run_job` entry points by
[`scripts/tests/test_command_index_drift.py`](../scripts/tests/test_command_index_drift.py):
a new CLI with no row, or a row naming a removed one, fails the suite.

**All of them run on the shared job harness (#179b)**: each takes `--json`, prints a `key=value`
summary, and writes a `job_runs` row (`GET /api/v1/health/jobs`). **Exit codes unchanged**
unless a doc below says otherwise (`0` ok / `1` failed / `2` config / `4` degraded, `3`
reserved for "aborted, took no action") — see
[MODULES-FRAMEWORK.md](MODULES-FRAMEWORK.md). Two CR #196 qualifications on that "all"
still hold: `--dry-run` is not on every one of them, and an exit-`2` config error writes
no ledger row.

### Documented in this file

| Command | Purpose |
|---|---|
| `python -m usa_wa_adapter_legislature.raw_harvest` | Daily WSL SOAP set + member fan-out into the #302 raw file store (#304; no DB reads), plus the next biennium's rosters once WSL publishes them (#599); `--root`, `--ttl-days`. Exit 4 = degraded, **unless** it is the rollover signature for a biennium named in `ACCEPTED_ROSTER_FAULTS` (#452): `GetCommittees` faulted, its only error, while `GetSponsors` answered empty — exits 0, logging `wsl_raw_harvest_accepted_fault`. Once that biennium's sponsors land the entry is stale: exit 4, `stale_acceptances`. Then the `CommitteeActionService` window (#649, `committee_actions`): the filing biennium's last 3 days of reported-out lists and each listed bill's executive actions; any loss is exit 4, bar a roster that night's accepted fault never landed |
| `python -m usa_wa_adapter_legislature.legislation.raw_harvest` | Nightly `LegislationService` harvest (#28), its own stage after the WSL roster harvest: the filing biennium's types, prefiled list, by-year lists, the introduced-since list (from the filing window's first Monday), the trailing 7 days of status changes (Sundays: every month since), `GetLegislation` for a number new or moved, and each bill's sponsors (`bill-sponsors:` on first sight, `bill-sponsors-settled:` once its cosponsor window closed; at most 1,500 asks a night, the rest `sponsors_deferred`). The site's (Pacific) day; `--root`. Exit 4 = a failed fetch, a night that landed nothing, or a drifted binding (#563) |
| `python -m usa_wa_adapter_legislature.amendments.raw_harvest` | Nightly amendment harvest (#719), its own stage after the legislation harvest. First it adopts #641's 24 amendment years and #719's three amendment and two bill document lists (no request); an adopted year or list is closed and never asked again. Then `GetAmendments` for the filing biennium's current year (December asks the next year, never the recorded closing one) and the biennium's two `GetAllDocumentsByClass` lists, `"Amendments"` and (#748, for the text harvest) `"Bills"`. A 0-row year is a valid night. `--documents-history`: the operator's one-shot instead, each missing document list from 2003-04 to the biennium before the filing one (exit 1 while the nightly runs or is due within 20 minutes). The site's (Pacific) day; `--root`. Exit 4 = a failed fetch or a drifted binding (#563); a list WSL hasn't opened for the next biennium yet is a WARNING and exit 0 (#760) |
| `python -m usa_wa_adapter_legislature.legislation.raw_backfill` | Resumable `LegislationService` backfill (#28), the daily `usa-wa-legislation-backfill` unit (11:00 UTC, `--budget-minutes 55`): `--last` (default the biennium before the filing one) down to `--first` (default 1991-92), newest first; each biennium's `ByYear` lists, monthly status windows (from 2001-02), `GetLegislation` per number and settled sponsors. First adopts #641's held recordings (no request). A landed resource is never re-asked: rerun until `complete=true`, then disable the timer. Asks nothing until tonight's legislation harvest has landed (`--no-harvest-guard` off-host only); #649's nightly guard (`--margin-minutes`, `--no-nightly-guard`) and lock (a second WSL backfill exits 1). A pause exits 0 with `paused`; exit 4 = a failed fetch: rerun. Reports `adopted`, `calls`, `seconds` |
| `python -m usa_wa_adapter_legislature.committee_actions.raw_backfill` | One-shot, resumable `CommitteeActionService` backfill (#649): `--first` (default 2003-04, the floor) → `--last` (default the biennium before the filing one), each committee's whole-biennium reported-out list then every listed bill's executive actions; a landed resource is never re-asked, so rerun until `complete=true`. **Never beside the nightly** (the WSL limiter is per process): before the first call, every 250 records and each minute it stops, exit 0 with `paused`, if `usa-wa-pipeline.service` runs or its timer is due within `--margin-minutes` (20); an unreadable schedule stops it too (`--no-nightly-guard` off-host only). A second concurrent run exits 1. Exit 4 = a missing roster or failed fetch: rerun. Reports `calls`, `seconds` |
| `python -m usa_wa_adapter_legislature.meetings.raw_backfill` | One-shot committee-meetings backfill (#797), 1999-00 → 2021-22, one `GetCommitteeMeetings` request per calendar biennium. `--fetch-to DIR` asks WSL into a **scratch** raw store (the live root is refused: the next nightly would publish it unreviewed); `--land-from DIR` then copies every window into the live store, or none, with no request. `--budget` (12, the owner's) counts every request over every run, failures included; the first failure stops the run (an answer that did not parse is kept, its sha256 in `rejected`); a window either store holds is never re-asked. #649's nightly guard and the shared backfill lock, taken in the live store. Exit 1 = refused; exit 4 = a failed, empty or over-budget window; a pause exits 0 with `paused` |
| `python -m usa_wa_adapter_pdc.raw_harvest` | Winner-cohort wires into the raw file store (#304); exit 4 = whole-source outage |
| `python -m usa_wa_adapter_sos.raw_harvest` | Legislative results wires into the raw file store (#304); the filings source retired in #333. Exit 4 = a source landed nothing, **unless it is named in `ACCEPTED_OUTAGES`** — a known upstream outage exits 0 while still logging `sos_raw_harvest_accepted_outage` with its issue. An accepted source that RECOVERS exits 4 as `stale_acceptances`, which is what forces the entry's removal (#333) |
| `python -m clearinghouse_core.raw_integrity` | Raw-store integrity sweep — re-hash file objects vs manifests, rolling byte-slice + cursor (#304; weekly since #412); exit 1 = corruption, and with `--expect-objects` (the unit's) exit 4 = a missing or empty store. Without `--root` or `--source` it then sweeps the text store (#748) the same way, on its own cursor (`--text-byte-budget`, default 1 GiB uncompressed), and answers with the worse outcome |
| `python -m clearinghouse_core.research_import` | Import a source audit's oversize research recordings into the raw store (#728): each `OVERSIZE.tsv` row's cassette body checked against its status (200 only), bytes and SHA-256, then written in one run under `research:<issue>:<name>` with the recording's own URL and fetch time (`provenance: research-recording`); never makes a request, writes nothing on any refusal, skips what is already held; `--dry-run` checks only; exit 1 = refused |
| `python -m usa_wa_common.seed_jurisdictions` | Assert the locally-owned WA jurisdiction vocabulary into the table (#310); idempotent; strangers reported, never deleted |
| `python -m usa_wa_pipeline.registrar` | Cluster `proposed_links` (union-find) and apply the registry decision table (#308); also registers every staged WSL sponsor (#403), orgs (staged committees + meeting refs + structural orgs) roles (every slot a span names, rebuilt from staging like `registry_coverage`, #313 #655) and legislation versions (one `bill_version` per staged `(biennium, bill_id)`, #28) as singleton clusters; `--dry-run` previews; exit 4 = conflicts or malformed sponsor ids to triage |
| `python -m usa_wa_pipeline.adjudicate` | Merge/unmerge entities / move a key / register a new roster-only person (#514), `--note` mandatory, recorded in `registry.adjudications` (#308) |
| `python -m usa_wa_pipeline.build_warnings` | The nightly's dbt-warning gate (#412 PR E): reads one build's `run_results.json` (`--run-results`, default `data/target/run_results.json`; the nightly gates each of its two builds, `--tier registrar_inputs|conformed`, under slugs `dbt-build-warnings-registrar-inputs` and `-conformed`; untiered by-hand runs keep `dbt-build-warnings`, #661) and exits 1 naming every node whose status is not `pass`/`success` in `not_clean`. `dbt build` exits 0 on a `warn`, so this is how a chamber vacancy or a stale accepted seat overlap reaches the operator. 4 = no file, no nodes, a run that was not a `build`, or one built under another selector than `--tier` names. A `warn` named in `ACCEPTED_WARNINGS` for the current biennium (#452: the rollover's `assignments_chamber_vacancy`) passes while the built duckdb (`--db`, default `USA_WA_PIPELINE_DB`, else `data/pipeline.duckdb`) stages no sponsors for it — counted in `accepted_warnings`, logged `dbt_build_accepted_warning`; once sponsors stage it is stale, exit 4. Counted by the nightly, never an abort |
| `python -m usa_wa_pipeline.text_receipt` | Keep the last good receipt of the text bucket for the build (#748): copies `<USA_WA_RECEIPTS_DIR>/text.json` to `text-receipt.json` beside the duckdb (`--db`, default `USA_WA_PIPELINE_DB`), which `stg_bill_text_versions` reads. Exit 4 = the receipt is missing, unreadable or no longer confirms something the copy does (the copy stays in use; delete it to accept the loss), or a run manifest of the text store can't be read (`unread_runs`; the versions it gave are carried until it is repaired). The nightly runs it before the first build and counts a 4, never an abort |
| `python -m usa_wa_pipeline.coverage_seed` | Reconcile every source's declared coverage claims (#180) into `source_coverage`, which `/sources/{slug}/coverage` serves: get-or-create each declaring source through its adapter's `provisioning`. Idempotent (writes nothing when the claims match); `--dry-run` rolls back. The nightly runs it since #412 PR E disabled the refreshes that used to |
| `python -m usa_wa_pipeline.registry_coverage` | Write-free, post-registrar: rebuilds both span families from the built duckdb's staging tables (`--db`) and gates `unregistered_spans`/`_orgs`/`_roles` and `unregistered_bill_versions` (staged legislation versions with no `bill_version` key, #28) at zero against the registry as the registrar left it; reports `seat_overlaps_unclipped`. Exit 1 names them in `integrity_failures`; 4 = the build holds no sponsors, roster or ballot rows. Split out of `parity_spans` (#412 PR B), deleted with its canonical oracle in PR F |
| `python -m usa_wa_pipeline.parity_citations` | Write-free coverage probe over the published citations chain, asked of the BUILT duckdb rather than a recomputation. Gated at zero: `orphan_citations` (a citation naming a resource `stg_raw_fetches` does not carry), `uncited_assignments`, `uncited_roles` (**registered** roles only), `uncited_organizations` and `unregistered_roles` (null `entity_id`: since #661 the registrar runs before the conformed build, so a seat it did not bind). Ratcheted: `uncited_persons` (baseline 0 since #525). Counted only: `structural_organizations` (definitional rows no wire attests) (#313) |
| `python -m usa_wa_pipeline.multi_person_folds` | Write-free nightly probe (#548): a roster identity, keyed as the resolver mints it (aliases and splits applied), holding two people — a row whose term began after a parsed `deceased` clause in the same identity, or leading-`Mrs.` rows beside rows without one. Fix a hit with a split plus `adjudicate register --distinct-person`. Exit 1 names each unaccepted hit, or a stale entry in its `ACCEPTED` allowlist (empty); 4 = no roster rows, or fewer identities with a parsed death than `DEATH_IDENTITIES_FLOOR` (103; the roster is cumulative, so fewer is a rewording the parser misses) |
| `python -m usa_wa_pipeline.datasets_size` | Write-free nightly stage after publish (#670): the published tree's real size, each hard-linked file once, with its largest datasets. `--root` measures another tree. Exit 4 = past 2 GiB (what published stands: [PIPELINE-PUBLICATION.md](PIPELINE-PUBLICATION.md) § Retention); 1 = no tree there |
| `python -m usa_wa_pipeline.chamber_move_departures` | Write-free nightly probe (#518): a current `departed` whose member has roster-term or sponsor-biennium rows in **both** chambers covering its date (each window through the January 31 after its last year) — a chamber move recorded member-wide, which closes the new tenure; record `vacated` + `seated` instead. Exit 1 names each unaccepted hit, or a stale entry in its `ACCEPTED` allowlist; 4 = no roster rows, sponsors or current departures |
| `python -m usa_wa_pipeline.publish` | Publish versioned dataset snapshots + catalog from the built duckdb (#311); exit 1 = refused, nothing minted. Four refusals: a missing table; a row count below its `min_rows` floor (no flag lifts it — lower it in `publish.PUBLISHED_DATASETS`); a row shrink past `--max-shrink` against the max of the last 7 versions (#472; a degraded build — override only for a verified contraction); and a contract gate (#385) — a dataset's published shape changed while its `schema_version` stood still, or the declared version sits below the published one. The contract refusal is fixed in `publish.PUBLISHED_DATASETS`, not by a flag: append a `ContractRelease` |
| `python -m usa_wa_api.serving.load` | Published datasets → the disposable Postgres `serving` schema the API reads (#313). Catalog-driven; refuses on a datapackage/table contract break, loading nothing. Nightly, after publish |

### Committee-meeting agendas

Options, cadence, alert runbook and first install: [COMMANDS-AGENDAS.md](COMMANDS-AGENDAS.md).

| Command | Purpose |
|---|---|
| `python -m usa_wa_adapter_legislature.meetings.agenda_capture` | Hourly (`usa-wa-agenda-capture`, #67): the agenda of every upcoming meeting that is due, each changed answer kept: hourly within 12 days, every 8 hours beyond, at once when its listing moves. Exit 4 = no answer for three hours, then once a day |
| `python -m usa_wa_adapter_legislature.meetings.agenda_backfill` | Daily (`usa-wa-agenda-backfill`, #67): one closed biennium's agendas a run, newest first, each asked once. Exit 4 = an ask failed, retried next run. Disable its timer at `complete=true` |

### SOS results archive

Full options, exit codes and the runbook: [COMMANDS-SOS-ARCHIVE.md](COMMANDS-SOS-ARCHIVE.md).

| Command | Purpose |
|---|---|
| `python -m usa_wa_adapter_sos.archive.raw_harvest` | Archive the 1910–2006 workbook into the raw store, href resolved from the landing page (#638). `--dry-run` is the monthly re-check (the 3rd): conditional on the stored `ETag`/`Last-Modified`, so a quiet month is a 304. Exit 4 = a change (`never_archived`, `moved`, `new_edition`, `validators_changed`) on a dry run, or `unlocatable`/`unreadable` |

### Roster PDF

Full options, exit codes and rationale: [COMMANDS-ROSTER.md](COMMANDS-ROSTER.md).

| Command | Purpose |
|---|---|
| `python -m usa_wa_adapter_legislature.roster_pdf.raw_harvest` | Archive the WA Legislature roster PDF (1889–2025, `usa_wa_legislature_roster`) into the raw store the #302 pipeline stages from — Phase A (#421); on demand, one edition, not a sweep; exit 4 = document unlocatable or a newer edition published. Run `--dry-run --force` monthly by `usa-wa-roster-pdf-recheck.timer` as the edition check (#237) |

### Caucus proposals

Full options, exit codes and the runbook: [COMMANDS-CAUCUS.md](COMMANDS-CAUCUS.md).

| Command | Purpose |
|---|---|
| `python -m usa_wa_adapter_legislature.caucus.raw_harvest` | Archive each caucus's 2027-28 Committee-on-Committees proposal, and every revision, into `raw/usa_wa_caucus_*` (#647, Phase A); writes only on a new digest; exit 4 = a caucus unreadable, stale (5 days without an Archive answer) or vanished, or the cycle closed. Run bare daily by `usa-wa-caucus-coc-recheck.timer` through day one; `--from-file` archives an operator-supplied file, `--from-email` a slate email checked by its ARC chain (#704) |

### Directories and day-one journals

Full options, exit codes and the runbook: [COMMANDS-LEG-DOCUMENTS.md](COMMANDS-LEG-DOCUMENTS.md).

| Command | Purpose |
|---|---|
| `python -m usa_wa_adapter_legislature.leg_documents.raw_harvest` | Archive every telephone-directory edition (1929–2025-26) and day-one journal issue (2025 on) into `raw/usa_wa_legislature_{directory,journal}` (#648, Phase A); GETs only hrefs not yet recorded, writes only new bytes; exit 4 = a feed unreadable or vanished. Run bare monthly by `usa-wa-leg-documents-recheck.timer`; `--url` fetches an earlier issue the index dropped |
| `python -m usa_wa_adapter_legislature.ocrfiles.raw_harvest` | The RCW and WAC index wires (#761, Phase A) into `raw/usa_wa_ocr_{statute,code}` from `lawfilesext.leg.wa.gov`: each code's publish-info (conditional; a quiet day is two 304s), then the root listing, title listings, title digests and chapter digests the current publication lacks. `--mode refresh` (default; the nightly stage, `--max-requests 600`, 12-minute budget) only probes while the backfill unit has asked anything in the last 10 days (each entry's `mode`: running or paused), and a code whose backfill is outstanding (no root that reads, or more than `--backfill-limit` 100 resources never fetched); outstanding after the backfill retired is `stranded` and exits 4 (re-enable the timer); `--mode backfill` (the `usa-wa-ocrfiles-backfill` unit, 12:15 UTC, `--max-requests 1600 --budget-minutes 50`) is the bulk. Until a code's directory dates are proven, a currency change sweeps every digest by conditional GET; `sweep` counts what the listing dates caught. `--code rcw\|wac`, `--pause-seconds` (never below 1 s). Every run takes at most what the UTC day has left of 1,600 requests, both codes and both modes, read from the manifests (`daily_used`; each entry records the requests it took, retries included, and a retry past the cap is never sent). A 200 that is no digest, or a chapter's cut short (no closing `</html>`), is unreadable, asked again and degrading every run (it never settles: a maintenance page served twice is no fact about the file), is listed `unparsed` and degrades every run, and, by the spec (parse failures never hold the rest), a chapter answered so on two UTC days holds no snapshot incomplete: staging uses its newest wire that parses (a title digest never falls back). A digest the server 404s is `absent`: each such run is degraded, and a second 404 in a later run settles it until the next publication (`absent_held`; staging keeps the older page of a chapter its title's digest still lists as current); a listed chapter its title's digest doesn't name, or heads as formerly codified, is never asked (`leftover`, not in the code); a title listing naming nothing is accepted on the same bytes twice (`empty_titles`). One lock for both modes. The WAC's work goes before the RCW's (#792). In a hold (`HOLDS`: 2027-01-08 to 01-14, the freeze) the refresh lists a moved code's titles, which the section-text harvest reads, and asks for no digest, so no new snapshot completes. `overdue` = the WAC's update is a week late by the Register's calendar (`usa_wa_common.register_calendar`): every refresh is degraded until it comes; if the Code Reviser changed its schedule, change the rule there. Exit 4 = a probe, listing or fetch failed, a digest was found absent, or the WAC's update is overdue; a pause exits 0 |
| `python -m usa_wa_adapter_legislature.bill_text.harvest` | The text of bills and amendments (#748, Phase A) into the text store (`text/usa_wa_bill_text/`) from `lawfilesext.leg.wa.gov`, HTM only. Reads a biennium's two WSL document lists (`bill-documents:`, `amendment-documents:`) from the raw store and asks only for documents that are new or whose list date moved past what is held, by `If-Modified-Since` (never the `ETag`: this server changes it at random). `--mode nightly` (default; `usa-wa-bill-text`, 08:45 UTC): the biennium being filed for, 1,000 requests, 25 minutes, after waiting up to 35 minutes for a running pipeline's lists, or 6 for one that hasn't started (a reboot); a list older than that pipeline run is `stale`, exit 4. `--mode history` (`usa-wa-bill-text-history`, 13:30 UTC): closed bienniums newest first, or each `--biennium` in the order given; 105 minutes; a list never held is asked of WSL once, or adopted from a recording; an empty one exits 4 and is asked again until it is empty on a second day. Reports `complete=true` once nothing is left: then disable its timer. History refuses 2027-01-11 → 2027-04-25 (exit 0) and beside the pipeline or the nightly (exit 4 at the start, a pause later). Both take what is left of 5,000 requests a UTC day, retries included (history leaves the nightly what it still needs), and share `ocrfiles`' one-a-second limiter and lock (waited for 10 minutes, then exit 4). `--max-requests` and `--budget-minutes` override a run's own limits, never the day's; `--root`, `--text-root`. A file that is older than its list row says is `lagging`: kept, asked again up to three times about a week apart. A 404 is `absent`: the first exits 4, a second settles it, but only while the server still answers for a file held from the same folder; if none is served, the run stops and nothing is settled, and if none is held there, it takes 404s on seven days, at most 20 a run from one such folder. A document that keeps failing (`failing`) drops to once a week after four tries on days the server answered for others, and a list row naming a file elsewhere is reported once. Five new failures in a row stop the run. Ledger slugs: `bill-text-harvest`, `bill-text-history`. Resumable: the text store is the plan. A pause exits 0; exit 4 = anything the operator should hear about; exit 1 = bad arguments or a crash |
| `python -m usa_wa_adapter_legislature.section_text.harvest` | The text of every WAC and RCW section (#762, Phase A), as served, into the text store (`text/usa_wa_ocr_code/`, `wac-section:<cite>`; `text/usa_wa_ocr_statute/`, `rcw-section:<cite>`) from `lawfilesext.leg.wa.gov`. Daily, 02:00 UTC (`usa-wa-section-text`). Reads the title listings the nightly refresh holds, asks for a chapter's own listing (kept in `raw/`, `wac-chapter:<chapter>` or `rcw-chapter:<chapter>`) when it is new, when its directory's date moved, or once a publication, then for each section page that is new or listed with another date. Order: moved chapters, pages left over, chapters never listed (the first full copy, about 54,700 requests a code), the rest. The first two are done for the WAC, then the RCW; then the last two for the WAC, then the RCW, so the RCW's first copy follows all the WAC needs. Five new failures in a row in one code leave it for the next run (`stopped`) and the other goes on. At most 8,000 requests a UTC day for both codes, listings and retries counted, apart from the index's and the bill text's; 150 minutes a run; `ocrfiles`' one-a-second limiter and lock (waited for 10 minutes, then exit 4). Refuses beside the pipeline or the nightly bill text (exit 4 at the start, a pause later). `--max-requests`, `--budget-minutes`, `--root`, `--text-root`. A 404, a lagging or a failing page is treated as `bill_text.harvest` treats a document's; a page that doesn't close its `html` is a failure. A chapter listing answered 404, or empty, exits 4 once and is asked every night, `complete` withheld, while its title still names it (`listings_absent`). In the summary, for each of `codes`: `complete`, `captured` of `sections`, `unread_new` (a file whose name doesn't read, exit 4 once), `no_file` (sections in force with no file), `changed_unmoved` (chapters that changed while their directory's date stood still: the evidence for or against trusting the dates). Ledger slug: `section-text-harvest`. Resumable: the stores are the plan. A pause exits 0; exit 1 = bad arguments or a crash |

### Succession and committee lineage

Full options, exit codes and rationale: [COMMANDS-SUCCESSION.md](COMMANDS-SUCCESSION.md).

| Command | Purpose |
|---|---|
| `python -m usa_wa_adapter_legislature.operators.cli` | Record operator succession events — the live interjection surface (#107) |
| `python -m usa_wa_adapter_legislature.committees.succession_cli` | Record operator committee-succession links — the judgment layer (#124 C2) |

### Backup and recovery — [RECOVERY.md](RECOVERY.md)

Both hold no database credential and write no `job_runs` row (`needs_db=False`).

| Command | Purpose |
|---|---|
| `python -m usa_wa_api.backup.run` | Nightly backup (#434): the database dump to `gs://<bucket>/db/<host>/<stamp>.dump`, verified, with the registry's row counts as metadata, and the raw store's new objects and manifests mirrored under `raw/` — create-only; then the text store to `gs://<text bucket>/text/`, up to 30 minutes a night, with a local receipt of what is confirmed there (#748); then every published dataset version to `gs://<bucket>/datasets/`, up to 10 minutes, with a receipt too (#670; skipped unless `USA_WA_DATASETS_ROOT` is set, which the unit does). `--dry-run` dumps, verifies and hashes but uploads nothing. Exit 1 = a part did not ship; 2 = no `USA_WA_BACKUP_BUCKET`, or a misplaced key. Daily on `usa-wa-backup.timer`, sandboxed |
| `python -m usa_wa_api.backup.restore` | By hand, as root: `--list` the dumps; `--latest --prefix HOST` or `--object KEY` with `--download-only DIR` (fetch + prove) or `--into DB --run-as postgres` (load into an **empty** database, then check schema version, registry row counts and the published crosswalks' ULIDs); `--raw-into DIR` the raw store, or `--text-into DIR` the text store (needs `USA_WA_TEXT_BUCKET`), `latest.json` rebuilt; `--list-datasets [NAME]`, or `--dataset NAME/VERSION --download-only DIR` for one published version, proven file by file (#670). Exit 1 = any refusal or failed check |

### Probes

Full options, exit codes and rationale: [COMMANDS-BACKFILL.md](COMMANDS-BACKFILL.md).

| Command | Purpose |
|---|---|
| `python -m usa_wa_adapter_legislature.committees.probe_extent` | Write-free: how much committee history exists (#64) |
| `python -m usa_wa_adapter_legislature.sponsors.probe_identity [--history]` | Write-free: is the WSL member Id stable (#27/#81) |
| `python -m usa_wa_adapter_legislature.probe_availability --biennium B [--log PATH] [--until YYYY-MM-DD]` | Write-free (#135): how much of biennium B's rosters WSL serves — `GetSponsors` by chamber, `GetCommittees` (`null` while it faults), committee members — appended to a JSONL log; exit 4 when a count changed **state** — faulting, empty, has rows (the news) — 0 otherwise (growth between published counts is logged only) or past `--until`. `--dry-run` measures without logging. Daily on `usa-wa-wsl-availability-probe.timer` for 2027-28 through 2027-02-28; runbook `docs/RUNBOOK-ROLLOVER.md` |

## Setup

```bash
# Dependencies (creates .venv, locks deps in uv.lock)
uv sync

# Pre-commit hook (runs ruff on commit)
uv run pre-commit install
```

**In a fresh worktree, `uv sync --locked` before the first commit.** Feature work
happens in a worktree (`docs/DEPLOYMENT-HOST.md` § Main-only checkout), and a new one
has no `.venv`. The `import-linter` hook is `always_run: true` and invokes
`uv run --frozen --no-sync`, which — correctly, per the never-sync-in-a-unit rule
(issue #30) — creates an empty venv and installs nothing, so the first commit
fails with `error: Failed to spawn: lint-imports`. That message names neither the
cause nor the fix; this is it.

## Environment

Production secrets in `/etc/usa-wa/.env`, dev/agent secrets in `./.env` — both git-ignored. The systemd units load only the first (#561); shell sessions load both manually:

```bash
export $(cat /etc/usa-wa/.env .env 2>/dev/null | xargs)
# In a worktree that is one file short — `.env` is git-ignored and never
# inherited. See AGENTS.md § Environment Variables (#296).
```

## Dev server

```bash
# Port 8001 — port 8000 belongs to systemd, never start uvicorn there manually
uv run uvicorn usa_wa_api.api.main:app --host 0.0.0.0 --port 8001 --reload --log-config packages/usa-wa-api/src/usa_wa_api/log_config.json
```

Reachable at `https://usa-wa.exe.xyz:8001/` via the exe.dev proxy.

## Tests

```bash
# Unit tier (#185) — no database, own coverage gate (#198)
uv run pytest -m 'not db and not integration'

# Full suite — requires TEST_DATABASE_URL set to a non-prod database
uv run pytest

# Concurrent db-marked sessions (e.g. another worktree) serialize on a session-wide
# Postgres advisory lock (#208); a queued session waits TEST_DATABASE_LOCK_TIMEOUT
# seconds (default 600), then fails naming the situation ("another pytest session
# holds the test database") instead of silently corrupting the holder

# Single file — --no-cov: neither gate measures a slice
uv run pytest --no-cov packages/usa-wa-api/tests/test_health.py

# Integration-marked only (excluded by default) — coverage floor waived (#216):
# green exits 0, red exits non-zero, no flags needed. 10 tests: the test database plus
# the production registry, published tree and pipeline store, read-only. No outside
# lookup (measured 2026-12-05); the only tier the #684 network guard exempts
uv run pytest -m integration
```

`db` is applied automatically to anything resolving `test_engine`/`db_session`, by hand
where a test opens its own engine (root `conftest*.py`).

**VCR cassettes: the retention policy (#396).** They live under
`packages/usa-wa-adapter-{legislature,pdc,sos}/tests/cassettes/`, replayed with
`record_mode='none'`. They are git-tracked, so every recording stays in `.git`
for good, whatever the working tree holds.

- **The default-tier network guard (#684):** every test outside `-m integration`
  runs under root `conftest_network.py`. It refuses and records any name lookup
  except loopback and the `TEST_DATABASE_URL` host, so even a swallowed one
  fails its test at teardown, naming the host. A test that needs upstream bytes
  replays a cassette. An `integration`-marked test is exempt.

- **What earns a cassette:** one upstream operation that an adapter's
  *transport* calls, with one operation per file. Parser and builder edge cases
  use small fixtures under `tests/fixtures/` or inline wires.
- **Replace, never append:** delete the file and record it again. A cassette is
  one recording, not a log. Recipes: `PDC_RECORD=1` with
  `-p no:conftest_network` (the PDC `conftest.py`) and the legislature
  README's one-shot script. The SOS archive's two real ones are copies of its
  research recordings (#638); its 200 is synthetic, as its `conftest.py` says.
- **When:** when the upstream changes shape. For WSL, also its #24 cadence:
  whenever `CommitteeService` is touched, plus each new biennium.
- **Ceiling: 256 K per file.** The largest on 2026-12-31 was 223 K
  (`legislation_service_get_legislation_types.yaml`, nearly all of it
  `LegislationService`'s `?wsdl`, #827). A recording over the ceiling narrows
  its request (a SoQL `$limit`, one committee) or becomes a trimmed fixture.
  History is the real cost, and the ceiling bounds it.
  `scripts/tests/test_cassette_policy.py` enforces it, and the two research
  rules below (#643).
- **If an old one is gone:** only tests fail, and production never reads
  cassettes. The tests that fail are the one that replays it and, for WSL, two
  more that read the stored envelopes: `test_parsing.py` (the offline parse
  seam) and `test_transport_wsdl.py` (each recorded `?wsdl` against the vendored
  copy). A re-recorded WSL cassette therefore follows MODULES-LEGISLATURE.md
  § Vendored WSDLs.
- **Research recordings (#643):** a source audit records every request it makes
  to a WSL service, the WSL website, a caucus site or the Internet Archive, so
  the audit can be replayed. They live in `docs/research/cassettes/<issue>/`,
  beside the report they evidence, for three reasons:
  - outside every package's `tests/`, so no conftest, glob or collection reaches
    them. `test_transport_wsdl.py` globs the legislature directory's `*.yaml`;
  - nothing in the suite replays them, unless the audit adds a test that does;
  - `docs/research/.socraticodeignore` keeps them out of the directory artifact's
    index.

  The rules above still bind, and the guard test checks them: one request per
  file, the 256 K ceiling, and no credential header. A
  response over the ceiling is not committed: its URL, byte count and SHA-256
  go in that directory's `OVERSIZE.tsv`, and a re-fetch is compared by digest.
  Its body is **imported, not dropped** (#728): `python -m
  clearinghouse_core.research_import --source <audited slug> --issue <N>
  --oversize docs/research/cassettes/<N>/OVERSIZE.tsv --cassettes <host dir>`
  writes every row's body to the raw store under `research:<N>:<name>`, keeping
  the recording's URL and `fetched_utc`, and the nightly #434 backup mirrors it.
  The row's seventh column, `resource_id`, names that id (empty for #333, #643
  and #644, whose bodies were lost first; `test_cassette_policy.py` checks it).
  Import into the slug the audited harvest writes, so a harvest adopts a
  recording by adding its own resource id for the same object, with no copy and
  no request. Delete the host copy only after the import is verified and a
  backup run has mirrored it. The import's entries publish in `stg_raw_fetches`,
  which discovers every resource; no other model selects `research:`.
  Recorder settings: `record_mode='once'`, `decode_compressed_response=True`,
  and the legislature conftest's match keys for SOAP (`method, scheme, host,
  port, path`, so two operations on one path never share a file; `query` added
  for GETs). Strip `Cookie`, `Authorization` and every `*set-cookie*` response
  header (the Internet Archive replays the origin's as
  `x-archive-orig-set-cookie`). Never keep a 5xx: delete it and re-fetch. Send
  a generic `User-Agent` that names neither the project nor a person. A
  committed recording is evidence, not the raw store: a source the audit
  recommends is archived into `raw/` by its own Phase A, which adopts an
  imported oversize body rather than asking again.

## Database migrations

Migrations require the **owner role** (DDL rights) — the DML-only `usa_wa_app`
that serves traffic cannot run them. In production, apply via the oneshot unit,
which runs `alembic upgrade head` + `scripts/grants.sql` under `DATABASE_URL_OWNER`:

```bash
sudo systemctl start usa-wa-migrate
```

Ad-hoc `alembic` commands work too, but only when `DATABASE_URL_OWNER` is in the
environment (the standard `export $(cat /etc/usa-wa/.env .env | xargs)` loads it;
`alembic/env.py` prefers it over `DATABASE_URL`):

> **`DATABASE_URL=… uv run alembic …` does not retarget the database.** `env.py`'s
> precedence is `DATABASE_URL_OWNER` → `DATABASE_URL` → `alembic.ini`, and the standard
> env load always sets the first — so a per-command `DATABASE_URL` override is silently
> ignored and the migration runs against **production**. This is how #247's revision
> reached the live schema from a feature branch: the intended scratch database had failed
> to be created (`permission denied to create database` — the owner role has no `CREATEDB`),
> and the ignored override sent the `upgrade` to prod instead. To target another database,
> override `DATABASE_URL_OWNER` itself, and check the `CREATE DATABASE` actually succeeded
> before chaining the `upgrade` onto it.

```bash
# Apply pending migrations
uv run alembic upgrade head

# Autogenerate a new revision from model diffs
uv run alembic revision --autogenerate -m "description"

# Show current head
uv run alembic current

# Show migration history
uv run alembic history
```

## Lint & format

```bash
uv run ruff check .
uv run ruff format .
```

## Systemd lifecycle

```bash
# After committing to main: restart to pick up changes
sudo systemctl restart usa-wa

# After editing deploy/usa-wa.service: copy, reload, restart (the installed unit is a copy)
sudo cp deploy/usa-wa.service /etc/systemd/system/ && sudo systemctl daemon-reload && sudo systemctl restart usa-wa

# Tail live logs
sudo journalctl -u usa-wa -f
```

See [DEPLOYMENT.md](DEPLOYMENT.md) § Lifecycle reference for the full unit-by-unit
restart matrix, and [`AGENTS.md`](../AGENTS.md#server-lifecycle) § Server Lifecycle
for the `--no-sync` / `uv sync --locked` deploy convention.

## Submodules

The `skills-vendor/` directory holds upstream skill repos as submodules. They are updated automatically by the `UserPromptSubmit` hook in [`.claude/settings.json`](../.claude/settings.json), but the manual commands are:

```bash
# Initialize submodules on a fresh clone
git submodule update --init --recursive

# Update vendored skills to the latest upstream main
git submodule update --remote --merge skills-vendor/gregoryfoster-skills skills-vendor/obra-superpowers
```
