-- (biennium, bill_id): one version (#28 D1).
select biennium, bill_id, count(*) as n
from {{ ref('bill_versions') }}
group by 1, 2
having count(*) > 1
