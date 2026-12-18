-- A SponsorName no member of the floor's chamber, nor any committee, answers to
-- (#719 Q4): published as `unmatched` rather than dropped, and named here. The
-- audit measured none; build_warnings fails the nightly on one, which is news.
-- `ambiguous` is expected (2007-08 House Sullivan; committees in both chambers
-- where no document list is held) and counted, not warned.
{{ config(severity='warn') }}
select year, name, floor_number, ordinal, agency, chamber, sponsor_name
from {{ ref('amendments') }}
where sponsor_resolution = 'unmatched'
