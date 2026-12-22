-- chapter_key: one per chapter the snapshot's title listings name (#761).
select chapter_key, count(*) as n
from {{ ref('stg_statute_chapters') }}
group by 1
having count(*) > 1
