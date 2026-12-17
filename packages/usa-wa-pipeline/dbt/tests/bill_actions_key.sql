-- (biennium, bill_id, action_date, ordinal): D2.
select biennium, bill_id, action_date, ordinal, count(*) as n
from {{ ref('bill_actions') }}
group by 1, 2, 3, 4
having count(*) > 1
