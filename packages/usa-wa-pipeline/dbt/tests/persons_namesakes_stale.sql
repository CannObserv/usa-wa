-- Every DISTINCT_NAMESAKES entry whose fold two live entities no longer share (#637).
--
-- The fold-keyed allowlist rots unless an entry that stops applying says so: the
-- #360 `accepted_seat_overlaps` / #383 `persons_initial_variants_stale` rule. An
-- entry goes stale when a later `adjudicate merge` or a corrected name leaves its
-- fold with one live entity or none (`live_entities` says which). Kept, it would
-- excuse a future genuine twin of the name from `persons_distinct_identities`
-- without anyone checking. Remove it. A THIRD entity on the fold is not this
-- test's: the entry stops excusing the fold and `persons_distinct_identities`
-- errors on it (#637 CR 1).
--
-- WARN, not error, as `assignments_seat_occupancy_stale`: a stale entry is
-- housekeeping, not a defect in what publishes, so it must not abort the
-- nightly before publish; `build_warnings` fails the stage on any warn, so the
-- nightly goes red and alerts every night until the entry is removed.
--
-- Not judged in the hermetic build, which materializes conformed models empty:
-- every entry would read as stale on every pre-commit run.
{{ config(severity='warn') }}
select name_fold, live_entities, evidence
from {{ ref('person_namesake_stale_entries') }}
{% if env_var('USA_WA_PIPELINE_HERMETIC', '0') == '1' %}
where false
{% endif %}
