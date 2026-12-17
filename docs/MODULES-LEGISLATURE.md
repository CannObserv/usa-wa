# Modules — WA Legislature adapter

Layer 3, `packages/usa-wa-adapter-legislature/`: the WSL SOAP source mapping —
transport, the raw harvest, resource ids, the pure parsers and projectors the
pipeline stages through, and the write-free probes. The tenure-span and
operator-succession half of the same package is in
[MODULES-LEGISLATURE-SPANS.md](MODULES-LEGISLATURE-SPANS.md); the package's
**second source**, the roster PDF, is in
[MODULES-LEGISLATURE-ROSTER.md](MODULES-LEGISLATURE-ROSTER.md).

The Postgres write path — adapter, normalizers, daily refresh, cohort providers,
Phase-A harvests, span builders and one-shot migrations — was deleted in #412 PR F.

## Package layout (#183)

The Washington State Legislature is **one target publishing one `Source`**
(`usa_wa_legislature`), so `docs/ARCHITECTURE.md`'s `<source_a>/ <source_b>/`
split has nothing to divide here — the package top level *is* the source. What
it does have is four distinct **archives** under that one Source, each with its
own SOAP service and resource-id scheme. Those are the subpackages, plus the
operator surface:

| Directory | Archive key | SOAP service |
|---|---|---|
| `sponsors/` | `sponsors:<biennium>` | `SponsorService.GetSponsors` |
| `committees/` | `committees-roster:<biennium>` | `CommitteeService.GetCommittees` |
| `membership/` | `committee-members-hist:<biennium>:<id>:…` | `CommitteeService.GetCommitteeMembers` |
| `meetings/` | `committee-meetings:<begin>:<end>` | `CommitteeMeetingService` |
| `operators/` | *(no wire)* — the `usa_wa_operator` attestation Source | — |

Phase A is `raw_harvest.py` (archive the wire into the #304 raw store); Phase B
is the #302 pipeline, whose staging models re-parse those wires through
`parsing.py` and whose conformed models call this package's pure projectors.
What stays at package top level is what serves every archive: `transport.py`
(one wire), `ratelimit.py`, `resources.py`, `parsing.py`, `raw_harvest.py`,
`provisioning.py` + `coverage.py` (one `Source`, its claims), `role_keys.py` and
`member_rows.py`.

**Two sources, one target (#225).** Since the roster-PDF source landed, this package holds
*two* self-contained archives, per the multi-source pattern in
[ARCHITECTURE.md](ARCHITECTURE.md): the WSL SOAP wire at package top level, and
`roster_pdf/` — the Legislature's own published *Members of the Legislature 1889-2025*
roster, with its own `Source`, slug, archive key, transport, parser and raw harvest. The SOS
filings+results pair is the precedent (filings retired in #333). They differ in kind, not just in endpoint: SOAP is a
daily API, the roster is a **frozen document revised about twice a decade**, so it is
harvested by hand, re-checked monthly by a dry-run timer (#237), never joins the nightly
harvests, and is never authoritative for the current biennium (it lags it by design).

```
  usa-wa-adapter-legislature/         — Layer 3: WA Legislature SOAP source mapping
    src/usa_wa_adapter_legislature/
      transport.py    — WSLClient: per-service zeep wrapper with lazy WSDL load; SOAP calls via asyncio.to_thread. `WSLClient.offline(service)` binds to the vendored `wsdl/` copy instead of `?wsdl`, and `binding_drift` compares a loaded live binding with it (#563, § Vendored WSDLs). `fetch_active_committees` + `fetch_committee_meetings` + `fetch_committees` + `fetch_sponsors` + `fetch_committee_executive_actions` + `fetch_legislation_reported_out_of_committee` (`CommitteeActionService`, #649) + the `LegislationService` set (#28: `fetch_legislation_types`, `fetch_legislation_by_year`, `fetch_legislation`, `fetch_legislation_introduced_since`, `fetch_prefiled_legislation`, `fetch_legislative_status_changes` — the `ByDateRange` overload, which zeep keeps of the three and a runtime guard pins — and `fetch_bill_sponsors`, `GetSponsors(biennium, billId)` on `LegislationService`, never `SponsorService`) + `fetch_historical_committee_members` (`GetCommitteeMembers(biennium, agency, Name)`, #82 — the **only** archived roster op; a committee absent that biennium, or a sub-1999-00 biennium, raises a benign Fault swallowed to an *empty* WireFetch, matched on the two specific messages so unrelated faults still propagate) return WireFetch (parsed records + pristine SOAP wire for archival, #54) — the raw harvest's pulls. Non-archival parsed-dict siblings `get_committees` / `get_sponsors` / `get_active_committee_members` serve the write-free probes (the last only for the identity probe, which needs a second *endpoint* to cross-check `Id` stability). `parse_committee_meetings` / `parse_committees` / `parse_sponsors` / `parse_historical_committee_members` re-deserialize an *archived* wire offline through the same operation binding (no data re-pull; on a live-URL client the binding is still built from one `?wsdl` GET — the raw harvest's roster parse); each guarded by a transport cassette round-trip test. **Central WSL rate limiter (#77)**: a global min-interval gate every SOAP operation POST passes through (`_CapturingTransport.post` → `_WSL_LIMITER`), so no caller can burst the single WSL host. An instance of the shared `ratelimit.RateLimiter`; env-tunable `USA_WA_WSL_MIN_REQUEST_INTERVAL` (default 0.5s, set 0 to disable); `configure_wsl_rate_limit()` sets it in-process — the test suite zeroes it via an autouse fixture; the harvests whose `--pause-seconds` it served were deleted in #412 PR F. **Timeout:** § WSL timeout (#669)
      ratelimit.py    — **the package's courtesy limiter** (#77, hoisted from `transport.py` by #236): `RateLimiter`, a thread-safe min-interval gate (reserves the next slot under a lock, sleeps outside it, so concurrent `to_thread` callers are spaced without one holding the lock while sleeping) + `env_float(name, default)` (unset/malformed → default, never an import-time crash). One implementation, one instance per host: `_WSL_LIMITER` (`wslwebservices.leg.wa.gov`) and the roster PDF's `_LEG_LIMITER` (`leg.wa.gov`). `acquire()` blocks — an async caller dispatches it via `asyncio.to_thread`. The SOS package keeps an async sibling (`usa_wa_adapter_sos.ratelimit`); a shared Layer-1 home for both is deferred, not rejected (#236)
      resources.py    — the WSL archive's resource ids (#412): the `committees:` / `committees-roster:` / `sponsors:` / `committee-members-hist:` prefixes, #649's `committee-exec-actions:<biennium>:<bill>` / `committee-reported:<biennium>:<begin>:<end>:<id>:<agency>:<name>`, and #28's eight legislation prefixes (listed under `legislation/` below), with builders + parsers; no prefix is a prefix of another (staging selects by `startswith`). Pure; shared by `raw_harvest` and the pipeline's WSL staging
      parsing.py      — offline archived-wire parse seam (#306): module-level sync wrappers (`parse_committees`/`parse_sponsors`/`parse_committee_members`/`parse_committee_meetings`, #649's `parse_committee_executive_actions`/`parse_legislation_reported_out_of_committee` for #650, and #28's `parse_legislation_types`/`parse_legislation_by_year`/`parse_legislation`/`parse_legislation_introduced_since`/`parse_prefiled_legislation`/`parse_legislative_status_changes`/`parse_bill_sponsors`) over the per-service clients' offline binding replay, so `usa_wa_pipeline` staging depends on *parsing* without importing `transport` (the layer contract); empty wire (archived benign fault) → `[]`; the module singletons are `WSLClient.offline` clients, so a parse makes **no network call** (#563)
      raw_harvest.py  — **Phase A** (#304, `python -m usa_wa_adapter_legislature.raw_harvest`, slug `wsl-raw-harvest`, run by `pipeline-nightly.sh`): the biennium committee roster + active committees + full-biennium meeting window + sponsors, plus the per-committee `GetCommitteeMembers` fan-out, written as pristine wires to `raw/usa_wa_legislature/` under the archive's resource ids. Fan-out enumerates committees from the roster wire fetched in the SAME run, parsed offline through the SOAP binding — no DB anywhere; every call passes the central WSL rate limiter (#77); per-resource failures contained (`err` entries; a dead roster kills only the fan-out); an uncontained one (a `wire=None` transport-contract break) raises `JobFailure` with the counters reached (#331). **Rollover acceptance (#452):** `ACCEPTED_ROSTER_FAULTS` names a biennium whose `GetCommittees` server fault (flagged `roster_faulted`, distinct from a transport error) is accepted while `sponsors:<biennium>` answers empty (`sponsor_rows=0`) and it is the run's only error; sponsors landing makes the entry stale (exit 4) until removed — the #333 pattern, paired with `build_warnings.ACCEPTED_WARNINGS`. **Next biennium (#599):** `_harvest_next` also lands `next_biennium(<biennium>)`'s sponsors, committee roster and member fan-out from the night `GetSponsors` has rows (2027-28: 2026-11-24). It never fetches `GetActiveCommittees` or meetings for it. Empty sponsors land nothing, and a `GetCommittees` fault is `roster_unpublished`, not an error. A transport error or a lost fan-out degrades the run. Its counters are nested under `next_biennium`. **Outgoing biennium (#597):** the target is the filing biennium (`harvest_biennium`). Between the filing flip (first Monday in December) and the term flip, the same roster pass also refreshes the previous biennium (`outgoing_biennium`), whose legislators still serve. `USA_WA_BIENNIUM` overrides the biennium, and a pinned run does neither extra pass. **Committee actions (#649):** after the pulls the job runs `committee_actions.passes.harvest_window` (counters under `committee_actions`; any loss degrades). **WSDL drift (#563):** after the pulls the job runs `binding_drift` on the four live clients; drift → `wsl_raw_harvest_wsdl_drift` (ERROR) and exit 4, whatever else the run did (no acceptance covers it)
      provisioning.py — get-or-create the `usa_wa_legislature` SOAP `Source` + seed its claims on both paths. Called nightly by `usa_wa_pipeline.coverage_seed`, the only caller left
      coverage.py     — **the WSL source's declared coverage claims** (#180): `sponsor_roster` 1991-92→open **verified** (probed 2026-07-08, 1989-90 faults) + `committee_membership` 1999-00→open **assumed** (the `~1999-00` in #82 was never probed, and the transport swallows the sub-floor Fault to an empty roster, so a wrong bound fails *silently* — worth a probe to promote). `committee_officers` 2003-04→open **verified** (#650: titled `CommitteeActionService` signers from #649's backfill; 2001-02's 36 actions are untitled). The #641 audit's LegislationService claims (#28, audited 2026-12-13): `legislation_list`, `legislation_record` 1991-92, `legislation_bulk_since` 2023-24, `legislation_status_history` 2001-02 (absent 1991-92→1999-00), `bill_sponsors`, `bill_committee_sponsors` (verified 2025-26, assumed before); `legislation.passes.LEGISLATION_FLOOR` and `STATUS_FLOOR` derive from them. One source, nine dimensions, different floors. `WSL_SOURCE_SLUG` is the slug's one definition — every reader imports it, and `scripts/tests/test_source_slug_literals.py` fails on a retyped copy and pins the two dbt SQL/YAML sites that cannot import it (#245); `sponsors.probe_identity.DEFAULT_HISTORY_FLOOR` derives from `SPONSOR_ROSTER_COVERAGE`
      role_keys.py    — the party and committee `Member` Role `source_id`s (#412), and the committee officer Roles' (#650): `committee-<title>-role:<committee id>[:<qualifier slug>]`, the officer span discriminator `<id>[-<slug>]` and its parse, and `qualifier_slug` (case, spacing and punctuation folded, never a word: `Capital` and `Capital Budget` are two titles). Pure; the pipeline's conformed `roles` model mints them. The Senate seat key lives in `usa_wa_common.seats`
      member_rows.py  — `is_person` (#412): the name-blanked-stub screen every reader of the Member wire applies — the sponsor and committee projectors, roster hygiene and the identity probe
      probe_availability.py — write-free availability probe (#135 item 4, `python -m usa_wa_adapter_legislature.probe_availability --biennium B`, slug `wsl-availability-probe`, unit `usa-wa-wsl-availability-probe.timer` daily through 2027-02-28): `GetSponsors` by chamber, `GetCommittees` (`committees=null` while it **faults** — what WSL does for an unpublished biennium, unlike the past-floor "valid biennium" fault), and each committee's `GetCommitteeMembers`, appended to a JSONL log. **Exit 4 when a count changed state** — faulting, empty, has rows (the news, #237's convention; growth between published counts is logged, not mailed, CR 3); a first all-empty look is a baseline. `--until` closes the window (asks nothing after), `--dry-run` measures without logging. `needs_db=False`: no ledger row
      wsdl/           — the five WSDLs `parsing.py` binds to, vendored verbatim (#563): `CommitteeService`, `CommitteeMeetingService`, `SponsorService`, `CommitteeActionService` (#649), `LegislationService` (#28; byte-identical to #643's recording). § Vendored WSDLs
      committee_actions/ — **`CommitteeActionService` Phase A** (#649, epic #640): executive-action signatures (`MemberId, Name, Position`, dated by `HearingDate`) into `raw/usa_wa_legislature/`. `passes.py`: the bill list is each rostered committee's `GetLegislationReportedOutOfCommittee` (roster = the stored `committees-roster:<biennium>` wire, parsed offline), then `GetCommitteeExecutiveActionsByBill` per listed bill; `backfill_biennium` (whole window, term start → Dec 31, skips landed resources, `RunRoller` closes a manifest every 250 records and asks a guard at each edge and each minute between) and `harvest_window` (the nightly: `WINDOW_DAYS`=3 trailing days of the filing biennium, every listed bill re-asked; none between the filing flip and the term start). Floor `CAS_FLOOR`=2003-04. `raw_backfill.py`: the one-shot (`wsl-cas-backfill`, COMMANDS.md). `officers.py` (#650): `classify_position` reads a signer's `Position` by its words into one of the four officer span kinds plus the qualifier after the first comma (`Ranking Member` and `Ranking Minority Member` are one title, and a Journal's `Asst.` is `Assistant`); a qualifier may also lead the title (`1st`/`2nd Vice Chair`, `Co-Chair`, a curated `PREFIX_QUALIFIERS` such as `Capital Budget Chair`), a leading `Acting` holds it `acting`, a budget `Cabinet` is `excluded` (no officer), and anything else raises `UnrecognizedTitle`, never a guess; `signatures` flattens every report's signers. The staging parse is the pipeline's (`stg_wsl_committee_officers`)
      legislation/    — **`LegislationService` Phase A** (#28, epic #642; brief: #641's audit, `docs/research/2026-12-13-wsl-legislation-audit.md`): bills, their versions, status history and sponsors into `raw/usa_wa_legislature/`. Resource ids in `resources.py` (`legislation-types:`, `legislation-list:<year>`, `legislation:<biennium>:<number>`, `legislation-since:<date>`, `legislation-prefiled:<biennium>`, `legislation-status:<biennium>:<begin>:<end>`, `bill-sponsors:` on first sight and `bill-sponsors-settled:` once the cosponsor window closed — `usa_wa_common.legislation.sponsors_settled_on`). `versions.py`: which versions are asked for sponsors — `sponsor_list_versions` names the version each takes its list from (an engrossed version its sibling with `EngrossedVersion = 0`, else the lowest engrossed one, which is asked: WSL lists no `SSB 5167` in 2025-26), and `asks_sponsors` skips a sponsorless type (`GA` appointments, `I` initiatives); the conformed `bill_versions.sponsor_list_bill_id` reads the same rule and the sentinel `IntroducedDate` (`0001-01-01`, every prefiled bill's) read as none. `passes.py`: `backfill_biennium` (two `ByYear` lists, monthly status windows from `STATUS_FLOOR` 2001-02 — #641 Q5 — that no held window covers, `GetLegislation` for every number no held wire answers, settled sponsors; skips what the store holds; #649's `RunRoller`) and `harvest_nightly` (the filing biennium: types, prefiled, `ByYear`, `IntroducedSince` from the filing window's first Monday, the trailing `NIGHTLY_STATUS_DAYS`=7 of status — Sundays every month since — then records for numbers new or moved and sponsors, `SPONSOR_ASKS_PER_NIGHT`=1500). `adoption.py`: the 52 #641 recordings (`research:641:…`) that stand in for a request, adopted under the harvest's id by `clearinghouse_core.rawstore.adopt_recording` (same bytes, original `fetched_at`, `adopted_from`), never re-fetched. `raw_harvest.py`: the nightly stage (`wsl-legislation`, COMMANDS.md). `raw_backfill.py`: the daily budgeted backfill (`wsl-legislation-backfill`, unit `usa-wa-legislation-backfill`, newest first to `LEGISLATION_FLOOR` 1991-92; gated on tonight's harvest, #649's guard and lock)
      data/           — `initial_jurisdictions.json` (read by the 2026-06-03 jurisdictional-IA migration) (the frozen #39 Joint/`Other` committee seed lost its loader in #412 PR F and was deleted in #471)
      meetings/windows.py — biennium → (begin, end) window, the biennium's **filing window** since #597 (2027-28 = 2026-12-07 → 2028-12-03; earlier archives are calendar years under their own ids), + `committee-meetings:<begin>:<end>` resource-id keying (#39); once-per-window cache key for docket frugality. Shared by `raw_harvest`, `committees.probe_extent` and the pipeline's WSL staging
      membership/projector.py — committee-roster → `Observation` projection (#82), pure; the pipeline's conformed spans build the committee family from it. See [MODULES-LEGISLATURE-SPANS.md](MODULES-LEGISLATURE-SPANS.md)
      sponsors/projector.py — sponsor-roster → party + Senate-seat `Observation`s (#78), pure; the pipeline's conformed sponsor family. Hygiene beside it (`roster_hygiene.py`, `artifacts.py`): [MODULES-LEGISLATURE-SPANS.md](MODULES-LEGISLATURE-SPANS.md)
      sponsors/probe_identity.py — write-free discovery CLI (P1b sub-project, #27 step 0, slug `wsl-member-identity-probe`): answers "is the WSL member `Id` a stable person key?" Talks to `WSLClient` **directly** (nothing archived); matches members **by name** (`LastName`,`FirstName` — deliberately not `Id`) across two axes and tallies `Id` agreement: cross-endpoint (`SponsorService.GetSponsors` vs `CommitteeService.GetActiveCommitteeMembers`) and cross-biennium (`GetSponsors(current)` vs `GetSponsors(prior)`). **Finding (2026-07-06): `Id` is stable across endpoint, biennium, AND chamber change (94/94 + 125/125, 0 divergences) → the person key is `GetSponsors.Id` (`usa_wa_legislature:<Id>` in the registry), no name-match fallback.** `GetSponsors` returns **one row per (member, chamber-tenure)**: a member appears once per tenure under a stable `Id`, so a mid-biennium House→Senate mover has two *named* rows (Alvarado `34024`, V. Hunt `35410`) and a boundary mover / departed member carries a **name-blanked stub** (`"Representative "`/`"Senator "`, null name/district/party — Orwall/Slatter House stubs, departed Hawkins/Hunt/Rivers), which `is_person` filters
      committees/probe_extent.py — write-free discovery CLI (#64, slug `wsl-committee-extent-probe`): walks bienniums backward from current calling `GetCommittees` + `GetCommitteeMeetings`, tallying committee/meeting counts + meeting wire bytes, stopping after N consecutive empty bienniums (`--max-empty`, default 2; bounded by `--max-bienniums`). Talks to `WSLClient` **directly** — nothing archived; answers "how much history exists". Also `probe_floor` — a **committee-only** backward walk (GetCommittees only, no slow meeting pulls) to the earliest biennium with data
      committees/succession_cli.py / committees/succession_store.py — the committee-lineage attestation CLI + store (usa-wa#124): [MODULES-LEGISLATURE-SPANS.md](MODULES-LEGISLATURE-SPANS.md)
      operators/      — the operator-succession CLI, store and raw-store archive (#107): [MODULES-LEGISLATURE-SPANS.md](MODULES-LEGISLATURE-SPANS.md)
      caucus/         — **the four caucus sources** (#647, epic #640): Phase A capture of each caucus's Committee-on-Committees proposal, every revision its own `coc:<biennium>:<first-seen>:<sha12>:<document path>` resource. `coverage.py` (four slugs `usa_wa_caucus_{sdc,src,hdc,hrc}`, the `Caucus` table, `proposed_committee_officers` claims from 2027-28), `resources.py` (ids + the dated `CaptureCycle`), `discovery.py` (pure by-shape readers: WP media, RSS, CDX), `transport.py` (generic `User-Agent`, per-host limiters, #708 Archive courtesy; both transport bans), `raw_harvest.py` (daily re-check to day one; `--from-file`/`--from-email`), `signed_email.py` (#704, a slate email's ARC check; pure), `provisioning.py`. `proposals.py` (#676): the proposal readers. Runbook: [COMMANDS-CAUCUS.md](COMMANDS-CAUCUS.md)
      leg_documents/  — **the directories and day-one journals** (#648, epic #640): Phase A archive of the telephone directories (1929–2025-26) and each biennium's day-one journals, every edition and issue its own `legdir:`/`legjournal:<stem>:<sha12>` resource. `coverage.py` (two slugs `usa_wa_legislature_{directory,journal}`, the `Feed` table, #643's officer claims as edition presence), `resources.py`, `discovery.py` (pure by-shape readers of the index pages), `transport.py` (generic `User-Agent`, the roster's `leg.wa.gov` limiter; on both transport bans), `raw_harvest.py` (href-conditional monthly re-check, journals nightly (#695), `--url` for earlier issues), `provisioning.py`. `journal_officers.py` (#675): the pure reader of a day-one Journal's adopted committee list, by shape from word geometry — two columns split at the page midline, running heads dropped by recurrence, each `<Name> (<n>) -- entry; …` block read to its printed size (a miss refuses the block, never a partial read), stars resolved by the legend under the list, a House party tag dropped, the chamber and the day read from the document; `document_modified_at` is the PDF's own `ModDate`, which orders a Journal's issues. The 2025 claim is `verified` with its counts. `journal_presiding.py` (#695): the presiding President. `directory_officers.py` (#678): the pure reader of a telephone directory edition's committee lists, 1992 on — only the pages pdfium finds a block head on, and the page after, are laid out (a two-up spread read by column); each `<Name> (<n>) - entry, …` block read to its printed size both ways a comma after a title may mean (a miss, or two different fits, refuses the block); stars resolved by the legend curated per edition and chamber (`LEGENDS`), with the OCR's readings of the stars (`OCR_STARS`) and of title words (`OCR_TITLE_WORDS`) curated too; a fake-bold page de-duplicated only where its glyphs are doubled. #681 reuses it for 1929 → 1990. Runbook: [COMMANDS-LEG-DOCUMENTS.md](COMMANDS-LEG-DOCUMENTS.md)
      roster_pdf/     — **SOURCE 2** (#225, epic #219): the Legislature's own *Members of the Legislature 1889-2025* roster PDF. Its own transport/parser/raw harvest plus the pure pre-1991 identity and projection chain — see [MODULES-LEGISLATURE-ROSTER.md](MODULES-LEGISLATURE-ROSTER.md)
```

## Vendored WSDLs (#563)

Phase B parses the archived wires through zeep bindings, and a binding is built from a WSDL.
Until #563 that WSDL was a live `?wsdl` GET the first time each parser ran. A WSL outage or
503 at 08:00 then failed the WSL staging models inside `dbt build`, which aborts the build and
loses the night's publish, even though every envelope was already in the raw store.

- **What:** `src/usa_wa_adapter_legislature/wsdl/<Service>.wsdl`, the live bodies fetched
  2026-10-31, byte-identical to the cassettes' recorded `?wsdl` responses (since 2026-06-30/07-06).
  `CommitteeActionService` (#649) was fetched 2026-12-03, byte-identical to #643's 2026-12-01
  recording (sha256 `bc5a5226…`).
  Each is self-contained: the schema is inline, with no `import` and no `schemaLocation`.
- **Parse:** `parsing.py`'s clients are `WSLClient.offline(service)`. It is the same zeep
  binding from the same document, so the records are identical. `test_parsing.py` parses every
  cassette envelope with sockets blocked and compares the result with the live-URL binding.
- **A wire the vendored binding rejects** (`XMLParseError`, an element WSL added after the copy
  was vendored) is re-parsed through a lazily built live-URL binding, which is the pre-#563
  behaviour for that wire alone. It logs `wsl_parse_live_wsdl_fallback` (WARNING) once per
  operation per client. It never falls back to a lenient parse: zeep's non-strict mode nulls
  every field after an unknown mid-sequence element, and a field added to the
  `LegislativeEntity` base type lands mid-sequence in every `Member`/`Committee`. A malformed
  wire is a `TransportError`, not a rejection, and raises either way; so does a vendored copy
  zeep cannot *load*, which never goes live.
- **Harvest stays live:** Phase A's clients still load `?wsdl`. Only the parse seam is offline.
- **Drift:** `binding_drift` hashes zeep's *parsed* binding (namespace prefixes, global element
  and type signatures, every port's operation signatures) and never the text, per ARCHITECTURE
  rule 2. A CRLF or whitespace change is not drift. A field added, dropped, renamed or retyped
  is. Signatures don't carry facets such as `minOccurs` or the SOAPAction, which the reply
  parse doesn't read. The check reuses the bindings the nightly harvest's live clients loaded,
  so it costs WSL no request. A service whose client never loaded (an outage before the first
  call) is `wsdl_unchecked`, not drift. A check that itself crashes is `wsdl_check_failed`
  (`wsl_raw_harvest_wsdl_check_failed`), which degrades the run with its counters intact.
- **One fact, not two:** `test_transport_wsdl.py` holds every cassette's recorded `?wsdl` to the
  vendored binding.

**On a `wsl_raw_harvest_wsdl_drift` email.** The chain still built and published. A dropped
field parses on the vendored binding. An added one makes the new wires take the live fallback,
so until the copy is replaced the build again needs WSL reachable for those wires. A *retyped*
one is the accepted gap: zeep logs a value its old type can't convert and parses it as null,
with no rejection to fall back on. A null key fails the `stg_wsl_*` key tests; a null
attribute publishes until the copy is replaced. Then:

1. Fetch the named service's `?wsdl` into a scratch dir.
2. Diff `python -m zeep <scratch file>` against `python -m zeep` over the vendored one.
3. Replace the vendored file with the scratch copy.
4. Re-record or edit that service's cassette `?wsdl` bodies, so the one-fact test passes.
5. Run the package tests and a scratch `dbt build` over the raw store, then diff the
   `stg_wsl_*` output against the published versions. A changed type can change the parsed rows.

## WSL timeout (#669)

Every `WSLClient` bounds each read of its `?wsdl` load and of each SOAP operation at
`USA_WA_WSL_OPERATION_TIMEOUT` (**30 s**; `timeout=`), raising `requests.exceptions.Timeout`.
zeep bounded only the load (300 s, retried on each later call) and no operation.

- **Measured**, raw manifests 2026-11-01 → 12-05, no request: 28,725 fetch gaps (an upper bound
  on a round trip), median 0.5 s; slowest 6.1 s (`committee-reported`, #649's backfill).
- **30 s, not 60:** a fully hung night pays it per call. 4 main pulls + the next-sponsors gate
  + in session 34 CAS lists = 39 calls, 1,170 s, inside `TimeoutStartSec=1800` beside the
  chain's ~5.5 min. Filing flip → term start: 6 (pinned by the stall test). More calls eat the margin.
- **Exits:** a full hang → harvest 4 → nightly 1 (mailed). One main-pass timeout → `err`, exit
  0, except the roster (fan-out lost → 4); window and next/outgoing errors → 4.
  `probe_availability` and the on-demand probes → 1, nothing logged (never "unavailable": a
  false state change would mail). `raw_backfill` contains it → 4, resumes from the store.
- **Limits:** per read, not a total deadline: a trickle is never cut off, a stage of timeouts
  has no circuit breaker, each of N resolved addresses gets 30 s, DNS is unbounded.
