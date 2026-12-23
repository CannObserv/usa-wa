-- (biennium, document_class, document_name, captured_at): #748, spec § The dataset.
select biennium, document_class, document_name, captured_at, count(*) as n
from {{ ref('legislative_document_versions') }}
group by 1, 2, 3, 4
having count(*) > 1
