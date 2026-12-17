-- legislation_type: one code.
select legislation_type, count(*) as n
from {{ ref('stg_wsl_legislation_types') }}
group by 1
having count(*) > 1
