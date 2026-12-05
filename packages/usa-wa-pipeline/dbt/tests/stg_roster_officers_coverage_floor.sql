-- The table runs from 1889 (statehood) to the edition's own session, one entry per session
-- (#479): a parse that lost a column or a page stops the build here, before an office
-- publishes shorter than its table.
select min(year) as earliest, count(distinct year) as sessions
from {{ ref('stg_roster_officers') }}
having min(year) > 1889 or count(distinct year) <> (max(year) - 1889) / 2 + 1
