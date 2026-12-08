-- (election_year, ld, position, candidate): one candidacy per race per general (#140)
select election_year, ld, position, candidate, count(*) as n
from {{ ref('stg_sos_archive_house') }}
group by 1, 2, 3, 4
having count(*) > 1
