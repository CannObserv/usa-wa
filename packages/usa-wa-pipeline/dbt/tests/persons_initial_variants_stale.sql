-- Every DISTINCT_INITIAL_VARIANTS entry no live pair answers (#383 CR 6).
--
-- The pair table rots unless an entry that stops matching says so: the #360
-- `accepted_seat_overlaps` / #333 `ACCEPTED_OUTAGES` rule. An entry goes stale
-- when either key stops being live (a later `adjudicate merge` or `move`, a
-- roster key re-minted) or when the two entities stop meeting the #383 rule (a
-- corrected name). Remove it; if its pair re-keyed and is still a pair,
-- `persons_initial_variants_adjudicated` errors under the new keys: re-adjudicate
-- it there.
--
-- WARN, not error, as `assignments_seat_occupancy_stale`: a stale entry is
-- housekeeping, not a defect in what publishes, so it must not abort the
-- nightly before publish; `build_warnings` fails the stage on any warn, so the
-- nightly goes red and alerts every night until the entry is removed.
--
-- Not judged in the hermetic build, which materializes conformed models empty:
-- every entry would read as stale on every pre-commit run.
{{ config(severity='warn') }}
select keyed_key, roster_key, evidence
from {{ ref('person_initial_variant_stale_entries') }}
{% if env_var('USA_WA_PIPELINE_HERMETIC', '0') == '1' %}
where false
{% endif %}
