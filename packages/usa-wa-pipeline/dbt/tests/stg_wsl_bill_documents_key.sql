-- (biennium, name): one document per name (#748; audit, finding 4).
select biennium, name, count(*) as n
from {{ ref('stg_wsl_bill_documents') }}
group by 1, 2
having count(*) > 1
