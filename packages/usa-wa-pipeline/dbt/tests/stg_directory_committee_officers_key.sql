-- (edition, chamber, committee_name, printed_name, title): one row per printed officer
-- (#678). A recognized title keys on its kind + folded qualifier; a refused one on its own
-- text, a refused block (no name, no title) on its refusal, and an unplaced line on its text.
select
    edition,
    coalesce(chamber, '') as chamber,
    coalesce(committee_name, '') as committee_name,
    coalesce(printed_name, '') as printed_name,
    coalesce(officer_kind, position, refusal) as title,
    coalesce(qualifier_slug, '') as qualifier_slug,
    coalesce(unplaced_line, '') as unplaced_line,
    count(*) as n
from {{ ref('stg_directory_committee_officers') }}
group by 1, 2, 3, 4, 5, 6, 7
having count(*) > 1
