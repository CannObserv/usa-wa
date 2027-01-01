-- An item whose version was inferred (#828) in a biennium that lists other engrossed versions
-- beside their earlier stage. A closed biennium lists none, so there inferring is the rule; here
-- the stage heard is missing. Check WSL's own answer before the harvest: it left out 2 of 329 in
-- 2025-26 (HR 4607, SSB 5167).
{{ config(severity='warn') }}
with staged_bienniums as (
    select distinct plain.biennium
    from {{ ref('bill_versions') }} as plain
    join {{ ref('bill_versions') }} as engrossed using (biennium, bill_key, substitute_version)
    where plain.engrossed_version = 0 and engrossed.engrossed_version > 0
)
select biennium, agenda_id, position, item_biennium, bill_id
from {{ ref('committee_meeting_items') }}
where bill_version_inferred
    and item_biennium in (select biennium from staged_bienniums)
