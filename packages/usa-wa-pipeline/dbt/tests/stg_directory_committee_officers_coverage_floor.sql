-- The directories are staged from the 1991-92 biennium (#678; #681 reads the editions
-- before it). A populated store whose earliest staged biennium is later than the floor
-- lost the 1992 edition. Vacuous on an empty store.
select min(biennium) as earliest
from {{ ref('stg_directory_committee_officers') }}
having min(biennium) > '1991-92'
