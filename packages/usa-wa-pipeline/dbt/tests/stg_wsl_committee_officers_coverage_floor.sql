-- WSL CommitteeActionService signers carry titles from 2003-04 (the adapter's
-- committee_officers CoverageClaim, #650). A populated store whose earliest officer
-- biennium is later than the floor lost history. Vacuous on an empty store.
select min(biennium) as earliest
from {{ ref('stg_wsl_committee_officers') }}
having min(biennium) > '2003-04'
