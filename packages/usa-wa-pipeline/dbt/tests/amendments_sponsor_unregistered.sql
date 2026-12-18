-- A sponsor matched to one member or committee whose WSL id the person or org
-- crosswalk does not hold (#719): published with no entity, named here. The
-- audit found every resolved id registered.
{{ config(severity='warn') }}
select year, name, floor_number, ordinal, sponsor_kind, sponsor_wsl_id
from {{ ref('amendments') }}
where sponsor_resolution = 'resolved' and sponsor_entity_id is null
