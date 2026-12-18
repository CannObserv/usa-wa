-- (biennium, name): one document per amendment name (#719 Q7).
select biennium, name, count(*) as n
from {{ ref('stg_wsl_amendment_documents') }}
group by 1, 2
having count(*) > 1
