-- agenda_id: WSL's AgendaId, one row whatever number of windows list it (#67).
select agenda_id, count(*) as n
from {{ ref('stg_wsl_committee_meetings') }}
group by 1
having count(*) > 1
