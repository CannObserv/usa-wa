-- (biennium, bill_id, observation, sponsor_wsl_id, sponsor_type) (#28 D1).
select biennium, bill_id, observation, sponsor_wsl_id, sponsor_type, count(*) as n
from {{ ref('bill_sponsorships') }}
group by 1, 2, 3, 4, 5
having count(*) > 1
