-- (revision, committee_name, printed_name, title): one row per proposed officer (#676). A
-- recognized title keys on its kind + folded qualifier; a refused one on its own text.
select
    resource_id,
    committee_name,
    printed_name,
    coalesce(officer_kind, position, refusal) as title,
    coalesce(qualifier_slug, '') as qualifier_slug,
    count(*) as n
from {{ ref('stg_caucus_committee_officers') }}
where refusal is distinct from 'listed_twice'
group by 1, 2, 3, 4, 5
having count(*) > 1
