-- The archive's WSL-era House generals (#140): every even year 1990-2006, and no other. A
-- parse that lost a general, kept an odd-year special (#585: their Positions are wrong) or
-- strayed outside the window stops the build before the House seats publish short. Each
-- general has 96 to 98 races (#585 § 1: 1990 lost LD 39 Position 1, 1996 both LD 43 races to
-- the Senate office), so a general under 90 is a lost sheet. Vacuous on an empty store.
select election_year, count(distinct (ld, position)) as races
from {{ ref('stg_sos_archive_house') }}
group by election_year
having election_year % 2 = 1
    or election_year not between 1990 and 2006
    or count(distinct (ld, position)) < 90
union all
select null, count(distinct election_year)
from {{ ref('stg_sos_archive_house') }}
having count(*) > 0 and count(distinct election_year) <> 9
