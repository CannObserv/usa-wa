-- section_key (#761, spec § Dataset contracts): a repeated cite keeps its first place.
select section_key, count(*) as n
from {{ ref('statute_sections') }}
group by 1
having count(*) > 1
