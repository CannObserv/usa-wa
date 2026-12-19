-- (year, name, floor_number, ordinal): #719 D1.
select year, name, floor_number, ordinal, count(*) as n
from {{ ref('stg_wsl_amendments') }}
group by 1, 2, 3, 4
having count(*) > 1
