-- title_key: one per title the snapshot's root listing names (#761).
select title_key, count(*) as n
from {{ ref('stg_code_titles') }}
group by 1
having count(*) > 1
