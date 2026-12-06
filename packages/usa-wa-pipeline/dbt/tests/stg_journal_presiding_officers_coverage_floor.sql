-- The day-one Journals are archived from 2025 (#675's CoverageClaim), and the 2025 Senate
-- day one names its President (#695). A populated store whose earliest biennium reading a
-- President is later than the floor, or that reads none, lost the reading: a reader the
-- Journal's layout broke. Vacuous on an empty store.
select count(*) as journals, min(case when refusal is null then biennium end) as earliest
from {{ ref('stg_journal_presiding_officers') }}
having count(*) > 0
    and coalesce(min(case when refusal is null then biennium end), '9999') > '2025-26'
