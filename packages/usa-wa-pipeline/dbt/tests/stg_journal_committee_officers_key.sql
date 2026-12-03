-- (journal, committee_name, printed_name, title): one row per adopted officer (#675). A
-- recognized title keys on its kind + folded qualifier; a refused one on its own text, and
-- a refused block (no name, no title) on its refusal.
select
    journal,
    committee_name,
    coalesce(printed_name, '') as printed_name,
    coalesce(officer_kind, position, refusal) as title,
    coalesce(qualifier_slug, '') as qualifier_slug,
    count(*) as n
from {{ ref('stg_journal_committee_officers') }}
group by 1, 2, 3, 4, 5
having count(*) > 1
