-- A digest its listing names that answered 404 in two runs (#761): built from nothing for
-- its publication. A chapter its title's digest doesn't name, or heads as formerly codified, is a
-- leftover, not here. Loud, never blocking.
{{ config(severity='warn') }}
select chapter_key as key, status
from {{ ref('stg_statute_chapters') }}
where status = 'absent'
union all
select chapter_key as key, status
from {{ ref('stg_code_chapters') }}
where status = 'absent'
union all
select title_key as key, digest_status as status
from {{ ref('stg_statute_titles') }}
where digest_status = 'absent'
union all
select title_key as key, digest_status as status
from {{ ref('stg_code_titles') }}
where digest_status = 'absent'
