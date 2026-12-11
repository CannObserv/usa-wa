# Modules — WA Secretary of State adapter

Layer 3, `packages/usa-wa-adapter-sos/`: the multi-source target package for
WA Secretary of State — one source subpackage per SOS feed, each a self-contained
archive. The pattern it follows is in [ARCHITECTURE.md](ARCHITECTURE.md). **Two
feeds are harvested:** the results, nightly, and the 1910–2006 results archive, on demand
(#638). The WhoFiled filings source retired in #333, and only its `Source`
row and coverage claims remain
([research/2026-12-05-sos-filings-retirement.md](research/2026-12-05-sos-filings-retirement.md)). The
House Position seat the results feed decides is composed by
`usa_wa_facts_seats.house` ([MODULES-FACTS-SEATS.md](MODULES-FACTS-SEATS.md)) and
the pipeline's conformed House. The Postgres half — adapters, cohort providers,
harvests, archive refresh, the `house/` builder and the two corroboration units —
was deleted in #412 PR F.

**The results archive (#638, #140):** SOS's *Elections Results Archive* xlsx, legislative
results 1910–2006 by Position — the pre-2008 ballot evidence. Phase A is the raw harvest and
its monthly conditional re-check ([COMMANDS-SOS-ARCHIVE.md](COMMANDS-SOS-ARCHIVE.md)). Phase B
(#140) parses the House generals: `stg_sos_archive_house` stages 1990–2006 (internal, never in
`stg_sos_results`), and the conformed House reads it as a third ballot producer, by election
year. Coverage, defects and the go recommendation:
[research/2026-11-20-sos-results-archive-audit.md](research/2026-11-20-sos-results-archive-audit.md).

```
  usa-wa-adapter-sos/                 — Layer 3: **everything WA Secretary of State**
    src/usa_wa_adapter_sos/
      ratelimit.py    — package util: `AsyncRateLimiter` (the #77 async min-interval gate) + `env_float`. A source owns its limiter *instance* + env knob (one per upstream host): `results` and, since #638, `archive` (`www.sos.wa.gov`)
      coverage.py     — `SOS_FILINGS_SOURCE_SLUG` (`usa_wa_sos`) and `SOS_RESULTS_SOURCE_SLUG` (`usa_wa_sos_results`), and `SOS_RESULTS_ARCHIVE_SOURCE_SLUG` (`usa_wa_sos_results_archive`, #638), each slug's one definition (#482; guarded by `scripts/tests/test_source_slug_literals.py`); **the two SOS feeds' declared coverage claims** (#180), and where `absent` earns the schema: filings `election_year` **verified** 2008–2018 *plus* **absent** 2020→open (the Power BI retirement — `electionDate=202011` → HTTP 500, probed live 2026-08-06 — which lived only as prose in ARCHITECTURE.md, so "does any source cover 2020?" was rediscovered by running a harvest into a 500); results `election_year` **verified** 2008→open, no gap. That asymmetry is why the seat reads results (#101), and it is now queryable rather than inferred from two docstrings. The filings claims outlive their harvest (#333), worded to say nothing here fetches the feed. The archive's #585 claims (#638) are per chamber and election type, one served claim per dimension: `house_general` verified 1966–2006 + absent 1910–1912, `house_general_at_large` verified 1914–1964 (the pool placeholder), `senate_general` verified 1914–2006 + absent 1910–1912 (1910 is partial, named in the notes, since there is no partial status), `primary` verified 1946–2006 + absent 1948
      provisioning.py — get-or-create the **three** SOS `Source` rows (+ seed each feed's coverage claims, #180): `get_or_create_source` (`usa_wa_sos`, the retired filings source, kept for its claims; base URL `VOTEWA_BASE_URL`) + `get_or_create_results_source` (`usa_wa_sos_results`, results) + `get_or_create_results_archive_source` (`usa_wa_sos_results_archive`, `kind="document"`, base URL the landing page, #638); all archival retention. Called nightly by `usa_wa_pipeline.coverage_seed`; the two slugs come from `coverage`, as they do for `raw_harvest` and the staging models
      parsing.py      — offline parse seam (#307): re-exports `parse_legislative_results` so `usa_wa_pipeline` staging depends on parsing without importing a `transport`
      raw_harvest.py  — **Phase A** (#304, `python -m usa_wa_adapter_sos.raw_harvest`, slug `sos-raw-harvest`, run by `pipeline-nightly.sh`): the legislative results per decisive year that has been held (`held_election_years`, #715: the odd-year general is asked for from the day after it, never as a nightly 404 before), written as pristine wires to `raw/usa_wa_sos_results/` under the archive's resource ids; per-cohort failures contained, an uncontained one raised as `JobFailure` with the counters reached (#331). It fetched WhoFiled filings too until #333 (below). **Early capture (#135):** from the day after the next biennium's seating general it also fetches that year (`lookahead_election_year`; `today=` pins the date in tests), so election-night returns and then the certified export land as successive sha256s of one resource — raw only, since the House Position join seats a ballot solely through the sponsor roster of the biennium it seats. `ACCEPTED_OUTAGES`: below
      archive/        — **SOURCE 3 (#638)**: the 1910–2006 *Elections Results Archive* workbook (`usa_wa_sos_results_archive`): Phase A (#638) and Phase B (#140). `transport.py` — `ArchiveClient`: `resolve_workbook_url` (the landing page's one anchor whose path ends in `.xlsx`, never a filename; none or several is `WorkbookUnlocatable`), `fetch_workbook` (**the repo's first conditional fetch**: `If-None-Match`/`If-Modified-Since` when given, a 304 is `not_modified` with no body), generic `User-Agent`, its own limiter + env `USA_WA_SOS_SITE_MIN_REQUEST_INTERVAL`; on both transport bans. `resources.py` — `sos-results-archive:workbook`. `raw_harvest.py` — `python -m usa_wa_adapter_sos.archive.raw_harvest` (slug `sos-results-archive-harvest`): records the workbook with its validators and sheet list in the manifest entry; `--dry-run` is the monthly re-check (`usa-wa-sos-results-archive-recheck.timer`), conditional on the stored validators, exit 4 on `never_archived`/`moved`/`new_edition`/`validators_changed` or `unlocatable`/`unreadable`. Integrity: `results/workbook.sheet_names`. **Phase B (#140):** `house.py` — `house_general_rows(wire)`, every even-year general House candidacy behind the #585 guards (year from `Description` + type from `ElectionTypeID`, never `ElectionDate`; no odd year; `BallotName`, never `LastName`; a race whose sorted counts repeat the same office's in an earlier election of its type is dropped, which is the 1983 block's 19 races and nothing else; a House race filed as Senate stages nothing and is never re-filed; columns by header keyword, chamber/LD/Position by shape), and `archive_house_winners(rows)`, winners only through `normalize.house_winners`. `aliases.py` — `BALLOT_ALIASES`, curated `(year, LD, variant fold) → canonical fold`, three House entries (`thibadeau` 1994 LD 43, `penninton` 1998 LD 18, `shindler` 1998 LD 4), each firing on its own race only
      filings/        — **SOURCE 1, retired (#333)**: votewa `ExportToExcel` candidate filings (`usa_wa_sos`), served 2008–2018 only, since SOS moved filings to Power BI for 2020+. The raw harvest asked only for 2020-on years, so it never landed a wire, and `stg_sos_filings` never held a row. Transport, resources, staging model and dataset deleted; the 2020-on candidacy route, if ever wanted, is PDC `3h9x-7bvm` (the research doc above)
      results/        — **SOURCE 2**: WA SOS legislative election results (`usa_wa_sos_results`, 2008→present incl. the current cycle; **the seat's Position source since #101**) — `results.vote.wa.gov` through 2025, the `results.votewa.gov` vendor platform from 2026 (#575; nothing earlier migrated). Unique value = ballot Position **+** vote counts, current-cycle coverage the retired filings export couldn't serve
        transport.py  — `SOSResultsClient`: `general_election_date(year)` (YYYYMMDD = first Tue after first Mon of Nov), **traverses `export.html`** to discover the Legislative CSV href (filenames vary — 2012 carries a certification timestamp), redirect-follows to the lowercase path → `WireFetch` (#54) + `parse_legislative_results`. **An index the old host disowns — a 404, or a redirect off the host; never a 5xx — falls back to the platform (#575):** its election JSON lists the reports, `workbook_report` picks the all-results `.xlsx` (blob names carry a per-publish GUID, so discovered), fetched from `/cdn/results/<jurisdictionId>/<blob>` and archived as the wire; that fetch reports its election-JSON URL as `WireFetch.url`, which `record_fetch` records in place of the old index, and keeps the election JSON's own body as `WireFetch.election` (#600), which the harvest archives as `sos-election:<YYYYMMDD>` (its `isOfficialResults` flag dates certification; `stg_sos_election`). `LegislativeExportNotFound` (a no-legislative-race year, 2021/2023, or a platform election with no workbook) vs `httpx` errors are distinct failures; one limiter, env `USA_WA_SOS_RESULTS_MIN_REQUEST_INTERVAL`, spans both hosts
        workbook.py   — the platform workbook's pure stdlib reader (#575): the summary sheet (an office column, no precinct column) → the results-CSV keys (`Race`/`Candidate`/`Party`/`Votes`, plus `PercentageOfTotalVotes` derived as the CSV computed it and `JurisdictionName` `Legislative`), dropping the no-`Choice ID` aggregates and every contest outside a legislative district, so staging and `normalize` read either wire unchanged. `parse_legislative_results` dispatches on the wire's zip magic. Members size-capped before parsing (`MAX_MEMBER_BYTES`). `sheet_names` (#638) reads only the sheet list, the archive harvest's integrity check; `sheet_tables` (#140) every sheet's cells, header first, for a reader that finds its own columns
        resources.py  — `sos-legresults:<YYYYMMDD>` prefix, builder and year parser (#412), shared the same way; `sos-election:<YYYYMMDD>` for the platform election JSON (#600)
        normalize.py  — **robust race-label parser** (the #101 audit): office+LD+position live in one `Race` string, labelled **three** ways (`State Representative Pos. N` ~99% / `Representative, Position N` at 2020 LD15 / bare `State Representative N` at 2014 LD30 — sometimes differing between one district's two seats). Rule: a `Race` naming a *Representative* (not *Senator*) → LD after `DISTRICT` + the **trailing** `1/2`; `WRITE-IN` dropped. `build_house_positions` → `{LD: [HousePosition]}`. An exact-string parser silently drops real seats — never do that (see ARCHITECTURE.md). Also **`parse_senate_race`/`build_senate_winners`** (#106 A′; Senate labels **audited clean 2008→2025** at #123 — one `Legislative District N - State Senator` shape, case-insensitive, zero variants) — the Senate half of the same wire the House parser drops: `{LD: SenateWinner}` (the top-`Votes` non-write-in candidacy per LD; a vote tie / unparseable multi-candidacy LD is omitted, never guessed). The Senate seat is unqualified, so this is **attestation** (an elected senator's ballot line) not structure. **`build_house_winners`** (#123) is the House sibling — the winning candidacy **per (LD, position) race** (the odd-year merge filter); it + `build_senate_winners` share the never-guess `_top_vote_winner`. Its reduction is `house_winners` over parsed `HouseCandidacy`s (#140), which the archive's parser calls too, so both producers reduce a race by one rule. Consumers: the pipeline's `conformed.house` (positions + odd-year winners) and `conformed.winners` (the `seat_winners` model behind the odd-year-winners-seated gate that replaced the two corroboration units)
```

## Accepted outages (#333)

`raw_harvest.ACCEPTED_OUTAGES` names sources whose **total** failure is known,
tracked and not worth an alert. **It is empty**, the normal state. A named source
landing nothing exits 0 and logs `sos_raw_harvest_accepted_outage` with the issue
and the date first observed; the counters still carry `errors` and
`accepted_outages`, so the outage stays legible in the journal — it is
unalarmed, not unreported.

The reason it is safe to add one at all is the other half: an accepted source
that **recovers** exits 4 and names itself in `stale_acceptances`. Without that
the exemption outlives the outage and the source can go dark with nothing left to
notice. Acceptances expire by the source recovering, never by the calendar. That
signal fires **once**, so it carries the whole cleanup: `AcceptedOutage.follow_up`
is required, not defaulted, and lists every chore the recovery unblocks.

**Its one entry so far is the lesson.** From 2026-09-03 it waived the WhoFiled
filings source's HTTP 500s as an upstream outage. They were not an outage: the
raw harvest asked only for 2020-on years, inside the `absent` claim `coverage.py`
had declared since August, so recovery could never come and the self-clearing
half could never fire. #333 retired the source instead. **Before naming an
outage here, check the source's coverage claims:** a request into an `absent`
span is a harvest bug, not an outage.

The granularity is the source, not the HTTP status: the counters record that a
source landed nothing and do not carry the reason. So while an acceptance
stands, a *different* cause of total failure in that same source is also
accepted — stated here rather than hidden, and bounded by the staleness rule.
