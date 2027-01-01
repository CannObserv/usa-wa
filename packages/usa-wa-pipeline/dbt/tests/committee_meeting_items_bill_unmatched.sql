-- An item naming a bill version bill_versions does not carry in the item's own biennium (#67),
-- under that name or a later engrossed one (#828): published with its bill_id and no bill_key,
-- named here.
{{ config(severity='warn') }}
select biennium, agenda_id, position, item_biennium, bill_id
from {{ ref('committee_meeting_items') }}
where bill_id is not null and bill_key is null
