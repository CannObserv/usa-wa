-- A title whose digest is held and can't say which chapters are in the code (#761): cut short,
-- another title's, a row unread or a note, or no chapter of the title's listed and not all
-- accounted for.
-- Its listing decides alone, so a repealed chapter is asked for, and one the server lost keeps no
-- older page. The harvest doesn't ask again before the next publication. Loud, never blocking.
{{ config(severity='warn') }}
select title_key, source_url
from {{ ref('stg_statute_titles') }}
where digest_status = 'current' and not digest_decides
union all
select title_key, source_url
from {{ ref('stg_code_titles') }}
where digest_status = 'current' and not digest_decides
