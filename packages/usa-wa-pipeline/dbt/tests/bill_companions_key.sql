-- (biennium, bill_id, companion_biennium, companion_bill_id): one link.
select biennium, bill_id, companion_biennium, companion_bill_id, count(*) as n
from {{ ref('bill_companions') }}
group by 1, 2, 3, 4
having count(*) > 1
