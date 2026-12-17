-- (biennium, bill_id): a version (#641 Q2). Repeats inside one wire fold by the
-- Q1 preference, so a duplicate here is a builder bug, not WSL's.
select biennium, bill_id, count(*) as n
from {{ ref('stg_wsl_legislation') }}
group by 1, 2
having count(*) > 1
