-- An agenda whose meeting committee_meetings does not hold (#67): it has no biennium, so it is
-- in neither agenda dataset. The hourly list can see a meeting posted and withdrawn between
-- two nightlies, which the nightly's own list never held.
{{ config(severity='warn') }}
select a.agenda_id, a.item_count
from {{ ref('stg_wsl_meeting_agendas') }} a
left join {{ ref('stg_wsl_committee_meetings') }} m using (agenda_id)
where m.agenda_id is null
