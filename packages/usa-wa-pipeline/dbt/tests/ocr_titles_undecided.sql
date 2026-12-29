-- A title whose digest can't say which chapters are in the code (#761): held but cut short,
-- another title's, a row unread or a note, or no chapter of the title's listed and not all
-- accounted for; or not named by a listing that names chapters (a title with nothing in it has
-- none to doubt).
-- Its listing decides alone, so a repealed chapter is asked for, and one the server lost keeps no
-- older page. The harvest doesn't ask again before the next publication. Loud, never blocking.
{{ config(severity='warn') }}
select title_key, source_url
from {{ ref('stg_statute_titles') }}
where not digest_decides
  and (
    digest_status = 'current'
    or (
      digest_status is null
      and title_key in (select title_key from {{ ref('stg_statute_chapters') }})
    )
  )
union all
select title_key, source_url
from {{ ref('stg_code_titles') }}
where not digest_decides
  and (
    digest_status = 'current'
    or (
      digest_status is null
      and title_key in (select title_key from {{ ref('stg_code_chapters') }})
    )
  )
