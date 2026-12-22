-- (chapter_key, ordinal): a digest row's place in its chapter (#761); a cite may repeat.
select chapter_key, ordinal, count(*) as n
from {{ ref('stg_statute_sections') }}
group by 1, 2
having count(*) > 1
