-- A cite a digest lists twice as current (#761), when more than one of its versions lacks an
-- "(as amended by <year> [<session>] c <n>)" ending. A section a session amended twice prints
-- once per act, so a marked version is law, not a parser fault; the same caption twice is one
-- version read twice. The conformed tier keeps the first place. Loud, never blocking.
{{ config(severity='warn') }}
with sections as (
    select section_key, coalesce(caption, '') as caption
    from {{ ref('stg_statute_sections') }}
    where retired is null
    union all
    select section_key, coalesce(caption, '') as caption
    from {{ ref('stg_code_sections') }}
    where retired is null
),

versions as (
    select
        section_key,
        caption,
        regexp_matches(
            caption, '\(as amended by [0-9]{4} (.* )?c [0-9]+.*\)\.?$', 'i'
        ) as marked
    from sections
)

select section_key, count(*) as versions
from versions
group by section_key
having count(*) filter (where not marked) > 1 or count(*) > count(distinct caption)
