-- An agenda whose newest answer can't be read (#67): it stands as last read, or, with a null
-- item_count, is in neither agenda dataset. Look at the wire; the next answer may clear it.
{{ config(severity='warn') }}
select agenda_id, item_count, resource_id
from {{ ref('stg_wsl_meeting_agendas') }}
where unreadable
