-- A cite a digest lists twice as current (#761), when more than one of its versions lacks an
-- "(as amended by <year> [<session>] c <n>)" ending, or when every version repeats. A section
-- a session amended twice prints once per act, so a marked version is law, not a parser fault,
-- and the page itself may list one act's version again (82.04.050, 2026-12-23). A page read
-- twice repeats them all. The conformed tier keeps the first place. Loud, never blocking.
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
        count(*) as times,
        regexp_matches(
            caption, '\(as amended by [0-9]{4} (.* )?c [0-9]+.*\)\.?$', 'i'
        ) as marked
    from sections
    group by section_key, caption
)

select section_key, sum(times) as listed
from versions
group by section_key
having coalesce(sum(times) filter (where not marked), 0) > 1 or min(times) > 1
