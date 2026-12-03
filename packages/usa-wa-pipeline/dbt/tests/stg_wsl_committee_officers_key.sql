-- (biennium, committee_id, member_id, title): one row per officer-biennium (#650). A
-- recognized title keys on its kind + folded qualifier; a refused one on its own text.
select
    biennium,
    committee_id,
    member_id,
    coalesce(officer_kind, position) as title,
    coalesce(qualifier_slug, '') as qualifier_slug,
    count(*) as n
from {{ ref('stg_wsl_committee_officers') }}
group by 1, 2, 3, 4, 5
having count(*) > 1
