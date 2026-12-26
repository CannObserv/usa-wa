-- Every meeting names a registered committee (#67): one naming none, or one whose
-- committee the org crosswalk does not hold. Published either way, named here. The
-- registrar registers every committee the same wires name (stg_wsl_meetings) before
-- this tier builds, so a row is a registrar gap or a wire WSL never served before.
{{ config(severity='warn') }}
select m.agenda_id, c.committee_wsl_id, c.committee_name
from {{ ref('committee_meetings') }} m
left join {{ ref('committee_meeting_committees') }} c using (agenda_id)
where c.committee_entity_id is null
