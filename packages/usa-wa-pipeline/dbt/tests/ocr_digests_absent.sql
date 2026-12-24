-- A digest its listing names that answered 404 in two runs (#761), left out of its publication.
-- Not here: a chapter its title's digest doesn't name, or heads as formerly codified (a leftover),
-- and one that digest lists as current whose older page stands in (ocr_chapters_fell_back). Loud,
-- never blocking.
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
