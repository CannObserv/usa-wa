-- The table runs from 1889 (statehood) to the edition's own session, one entry per session,
-- every odd year (#479): a parse that lost a column or a page, or misread a year, stops the
-- build here, before an office publishes shorter than its table (an even year standing in
-- for an odd one keeps the count, CR 8). Vacuous on an empty store (the hermetic gate).
select min(year) as earliest, count(distinct year) as sessions
from {{ ref('stg_roster_officers') }}
having min(year) > 1889
    or count(distinct year) <> (max(year) - 1889) / 2 + 1
    or bool_or(year % 2 = 0)
