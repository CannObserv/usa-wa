-- A cite a digest lists twice as current (#761), when more than one of its versions lacks an
-- "(as amended by <year> [<session>] c <n>)" ending. A section a session amended twice prints
-- once per act, so a marked version is law, not a parser fault. The conformed tier keeps the
-- first place. Loud, never blocking.
{{ config(severity='warn') }}
with sections as (
    select section_key, caption from {{ ref('stg_statute_sections') }} where retired is null
    union all
    select section_key, caption from {{ ref('stg_code_sections') }} where retired is null
)

select section_key, count(*) as unmarked
from sections
where
    not regexp_matches(
        coalesce(caption, ''), '\(as amended by [0-9]{4} (.* )?c [0-9]+.*\)\.?$', 'i'
    )
group by section_key
having count(*) > 1
