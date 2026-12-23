-- Chapters a title's digest lists as current and its directory listing doesn't name (#761 PR D):
-- no file to read, so their sections are missing. A listing cut short looks like this, and
-- nothing else would say so. Loud, never blocking.
{{ config(severity='warn') }}
select title_key, unlisted_chapters
from {{ ref('stg_statute_titles') }}
where unlisted_chapters is not null
union all
select title_key, unlisted_chapters
from {{ ref('stg_code_titles') }}
where unlisted_chapters is not null
