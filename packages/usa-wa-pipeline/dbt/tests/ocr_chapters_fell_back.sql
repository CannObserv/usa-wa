-- A chapter whose newest answers don't read as a digest, on two UTC days, or are 404s in two
-- runs, or that its title's listing left out, though its title's digest lists it as current (#761, spec § How the gates apply): built from its newest wire that parses, an older publication's
-- (wire_currency_date). Loud, never blocking: build_warnings fails the nightly after publish.
{{ config(severity='warn') }}
select chapter_key, status, wire_currency_date
from {{ ref('stg_statute_chapters') }}
where status = 'fell-back'
union all
select chapter_key, status, wire_currency_date
from {{ ref('stg_code_chapters') }}
where status = 'fell-back'
