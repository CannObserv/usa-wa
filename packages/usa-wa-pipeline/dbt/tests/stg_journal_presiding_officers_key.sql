-- journal: one row per Senate Journal (#695), its standing issue's or its latest's refusal.
select journal, count(*) as n
from {{ ref('stg_journal_presiding_officers') }}
group by 1
having count(*) > 1
