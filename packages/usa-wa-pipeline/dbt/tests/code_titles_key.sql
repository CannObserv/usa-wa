-- title_key (#761, spec § Dataset contracts).
select title_key, count(*) as n
from {{ ref('code_titles') }}
group by 1
having count(*) > 1
