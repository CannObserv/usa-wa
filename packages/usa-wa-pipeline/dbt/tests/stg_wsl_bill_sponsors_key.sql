-- (biennium, bill_id, observation, sponsor_wsl_id, sponsor_type): one sponsor
-- in one observation of a version's list, after the (Id, Type, Order) dedupe.
select biennium, bill_id, observation, sponsor_wsl_id, sponsor_type, count(*) as n
from {{ ref('stg_wsl_bill_sponsors') }}
group by 1, 2, 3, 4, 5
having count(*) > 1
