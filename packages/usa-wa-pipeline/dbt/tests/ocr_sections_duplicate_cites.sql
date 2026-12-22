-- A cite a digest lists twice as current (#761): the conformed tier keeps its first place.
-- Loud, never blocking.
{{ config(severity='warn') }}
select section_key, count(*) as n
from {{ ref('stg_statute_sections') }}
where retired is null
group by 1
having count(*) > 1
union all
select section_key, count(*) as n
from {{ ref('stg_code_sections') }}
where retired is null
group by 1
having count(*) > 1
