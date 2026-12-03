-- The day-one Journals are archived from 2025 (the adapter's day_one_committee_officers
-- CoverageClaim, #675). A populated store whose earliest adopted biennium is later than
-- the floor lost the 2025 issues. Vacuous on an empty store.
select min(biennium) as earliest
from {{ ref('stg_journal_committee_officers') }}
having min(biennium) > '2025-26'
