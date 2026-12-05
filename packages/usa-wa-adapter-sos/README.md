# usa-wa-adapter-sos

WA Secretary of State Layer-3 adapter: one live source, one target.

- **filings** (`usa_wa_sos`, `eledataweb.votewa.gov`), **retired in #333** — the general-election
  candidate-filing export (CSV), served 2008–2018 only, since SOS moved filings to Power BI for
  2020+. Its harvest asked only for 2020-on years and never landed a wire. Only the `Source` row
  and its coverage claims remain (`coverage.py`, `provisioning.py`).
- **results** (`usa_wa_sos_results`, `results.vote.wa.gov`; from 2026 the `results.votewa.gov`
  workbook, #575) — the legislative results export, 2008→present: the House `Position 1/2` qualifier (#101) plus vote counts, and the odd-year
  special winners.

`raw_harvest` archives the results into the #304 raw store nightly; the #302 pipeline stages them and
seats the House Position from the results feed through `results.normalize`. The Postgres
adapters, harvests and archive refresh were deleted in #412 PR F. Module reference:
[`docs/MODULES-SOS.md`](../../docs/MODULES-SOS.md).
