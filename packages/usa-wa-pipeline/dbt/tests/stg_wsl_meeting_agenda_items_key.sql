-- (agenda_id, position) (#67).
select agenda_id, position, count(*) as n
from {{ ref('stg_wsl_meeting_agenda_items') }}
group by 1, 2
having count(*) > 1
