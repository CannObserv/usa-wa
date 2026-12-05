-- (year, "order"): one row per holder per session of the Presidents of the Senate table
-- (#479); a successor printed under the first holder is order 2.
select year, "order", count(*) as n
from {{ ref('stg_roster_officers') }}
group by 1, 2
having count(*) > 1
