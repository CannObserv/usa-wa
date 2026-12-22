-- currency_date: one per publication observed (#761).
select currency_date, count(*) as n
from {{ ref('stg_statute_publications') }}
group by 1
having count(*) > 1
