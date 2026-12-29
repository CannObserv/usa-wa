-- (agenda_id) (#67).
select agenda_id, count(*) as n
from {{ ref('committee_meeting_agendas') }}
group by 1
having count(*) > 1
