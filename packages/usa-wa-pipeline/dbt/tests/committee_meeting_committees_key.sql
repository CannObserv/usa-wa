-- (agenda_id, committee_wsl_id) (#67).
select agenda_id, committee_wsl_id, count(*) as n
from {{ ref('committee_meeting_committees') }}
group by 1, 2
having count(*) > 1
