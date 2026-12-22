-- chapter_key (#761, spec § Dataset contracts).
select chapter_key, count(*) as n
from {{ ref('statute_chapters') }}
group by 1
having count(*) > 1
