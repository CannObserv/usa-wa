-- (biennium, bill_id, action_date, ordinal): D2. A day's rows come from one
-- authoritative wire, so a duplicate means two wires fed one day.
select biennium, bill_id, action_date, ordinal, count(*) as n
from {{ ref('stg_wsl_bill_actions') }}
group by 1, 2, 3, 4
having count(*) > 1
