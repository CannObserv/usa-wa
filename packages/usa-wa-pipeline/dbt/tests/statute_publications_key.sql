-- currency_date (#761, spec § Dataset contracts).
select currency_date, count(*) as n
from {{ ref('statute_publications') }}
group by 1
having count(*) > 1
