-- (biennium, document_class, document_name, captured_at): one version starts at one moment (#748).
select biennium, document_class, document_name, captured_at, count(*) as n
from {{ ref('stg_bill_text_versions') }}
group by 1, 2, 3, 4
having count(*) > 1
