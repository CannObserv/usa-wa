-- Each boundary's basis and interval agree (#501 D6; #369 + #360 increment 2).
-- One row per broken invariant, named. `F(b)`/`C(b)` are a biennium's TERM first and
-- last days; the basis says WHERE a date came from, the interval HOW PRECISELY:
--
--   open_end       1. `end_basis = open` ⇔ `valid_to` null ⇔ `valid_to_earliest`
--                     null ⇔ `is_active`
--   open_start     2. a start is never `open` (the enum is `accepted_values`')
--   unordered      3. valid_from ≤ valid_from_latest; valid_to_earliest ≤ valid_to;
--                     valid_from ≤ valid_to_earliest; valid_from_latest ≤ valid_to
--   off_edge       4. `observed` sits on its own biennium edge — the one residual
--                     blind spot is a writer that moves an edge exactly onto one
--   inexact_dated  5. `dated` is exact, or one of the annotation windows (D6a):
--                     a calendar month or year its outer bound opens (a start) or
--                     closes (an end), clamped by the other edge — or an election
--                     opening a start, whose inner bound is the biennium's last day.
--                     A member-elect (#600) opens on election day, dated, and its window
--                     closes on its first evidence, which no column carries: `unordered`
--                     (3) is what bounds it, by its own end.
--                     A projected officer (#676, `committee-*-elect`) is dated by two such
--                     windows: it opens between election day (or the day after the last
--                     caucus revision printing its committee without it) and the first that
--                     names it, and a role a later revision drops closes between the last
--                     revision naming it and the eve of the one dropping it. (3) bounds both.
--                     Where a curated caucus decision dates it (#727, `CAUCUS_DECISIONS`:
--                     HDC 2027-28), it opens exactly on the vote: valid_from_latest = valid_from.
--                     The window's width IS the precision; there is no column for it.
--   interval       6. otherwise the interval is the D6 table's: a start no later
--                     than its biennium's last day, an end no earlier than its
--                     first, each clamped by the other edge — so an inference
--                     (`derived`) never poses as exact
--   sighted        7. a committee officer (#650) replaces 6: the reports its holder signed
--                     narrow the interval (`TenureSpan.first_sighted`/`last_sighted`), so
--                     each bound may sit INSIDE the D6 table's, never outside it. 6 still
--                     holds every other kind to the exact rule
--
-- The reverse of 4 is not asserted: a dated edge may land on a biennium edge
-- (Woodall's 1957-01-01 seating), which is why the basis is carried, not read.
--
-- `F`/`C` are TERM days (#598, `usa_wa_common.legislative_calendar`): a term opens on the
-- second Monday in January from 1981 (RCW 44.04.021; Jan 1 before the floor, #604) and
-- closes the day before the next one opens. `ts(y)` below is that start, for a biennium
-- starting in year y; keep its floor in step with `STATUTORY_TERM_FLOOR`.
{{ config(severity='error') }}
with y as (
    select
        *,
        cast(split_part(span_start_biennium, '-', 1) as integer) as sy,
        cast(split_part(span_end_biennium, '-', 1) as integer) as ey
    from {{ ref('assignments') }}
),
a as (
    select
        *,
        -- ts(y): Jan 1 before 1981; else Jan 1 + days to the first Monday + 7
        case when sy < 1981 then make_date(sy, 1, 1)
             else make_date(sy, 1, 1) + cast((8 - isodow(make_date(sy, 1, 1))) % 7 + 7 as integer)
        end as start_floor,
        case when sy + 2 < 1981 then make_date(sy + 2, 1, 1)
             else make_date(sy + 2, 1, 1)
                 + cast((8 - isodow(make_date(sy + 2, 1, 1))) % 7 + 7 as integer)
        end - 1 as start_ceiling,
        case when ey < 1981 then make_date(ey, 1, 1)
             else make_date(ey, 1, 1) + cast((8 - isodow(make_date(ey, 1, 1))) % 7 + 7 as integer)
        end as end_floor,
        case when ey + 2 < 1981 then make_date(ey + 2, 1, 1)
             else make_date(ey + 2, 1, 1)
                 + cast((8 - isodow(make_date(ey + 2, 1, 1))) % 7 + 7 as integer)
        end - 1 as end_ceiling
    from y
)
select span_key, 'open_end' as defect
from a
where (end_basis = 'open') <> (valid_to is null)
   or (valid_to is null) <> (valid_to_earliest is null)
   or (valid_to is null) <> is_active
union all
select span_key, 'open_start' from a where start_basis = 'open'
union all
select span_key, 'unordered'
from a
where valid_from > valid_from_latest
   or valid_to_earliest > valid_to
   or valid_from > valid_to_earliest
   or (valid_to is not null and valid_from_latest > valid_to)
union all
select span_key, 'off_edge'
from a
where (start_basis = 'observed' and valid_from <> start_floor)
   or (end_basis = 'observed' and valid_to <> end_ceiling)
union all
select span_key, 'inexact_dated'
from a
where (
        start_basis = 'dated'
        and valid_from_latest <> valid_from
        and not (
            day(valid_from) = 1
            and valid_from_latest = least(last_day(valid_from), coalesce(valid_to, last_day(valid_from)))
        )
        and not (
            month(valid_from) = 1 and day(valid_from) = 1
            and valid_from_latest = least(
                make_date(year(valid_from), 12, 31),
                coalesce(valid_to, make_date(year(valid_from), 12, 31))
            )
        )
        and valid_from_latest <> least(start_ceiling, coalesce(valid_to, start_ceiling))
        and span_kind not in (
            'chamber-senate-elect', 'chamber-house-elect',
            'committee-chair-elect', 'committee-vice-chair-elect',
            'committee-ranking-member-elect', 'committee-assistant-ranking-member-elect'
        )
    )
   or (
        end_basis = 'dated'
        and valid_to_earliest <> valid_to
        and not (
            valid_to = last_day(valid_to)
            and valid_to_earliest = greatest(date_trunc('month', valid_to)::date, valid_from)
        )
        and not (
            month(valid_to) = 12 and day(valid_to) = 31
            and valid_to_earliest = greatest(make_date(year(valid_to), 1, 1), valid_from)
        )
        and span_kind not in (
            'committee-chair-elect', 'committee-vice-chair-elect',
            'committee-ranking-member-elect', 'committee-assistant-ranking-member-elect'
        )
    )
union all
select span_key, 'interval'
from a
where span_kind not in (
        'committee-chair', 'committee-vice-chair', 'committee-ranking-member',
        'committee-assistant-ranking-member'
    )
  and (
    (
        start_basis <> 'dated'
        and valid_from_latest
            <> greatest(valid_from, least(start_ceiling, coalesce(valid_to, start_ceiling)))
    )
   or (
        end_basis not in ('dated', 'open')
        and valid_to_earliest <> least(valid_to, greatest(end_floor, valid_from))
    )
  )
union all
select span_key, 'sighted'
from a
where span_kind in (
        'committee-chair', 'committee-vice-chair', 'committee-ranking-member',
        'committee-assistant-ranking-member'
    )
  and (
    (
        start_basis <> 'dated'
        and valid_from_latest
            > greatest(valid_from, least(start_ceiling, coalesce(valid_to, start_ceiling)))
    )
   or (
        end_basis not in ('dated', 'open')
        and valid_to_earliest < least(valid_to, greatest(end_floor, valid_from))
    )
  )
