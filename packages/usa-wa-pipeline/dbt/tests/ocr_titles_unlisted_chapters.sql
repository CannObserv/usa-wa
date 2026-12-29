-- Chapters a title's digest lists as current and its directory listing doesn't name (#761 PR D):
-- no file to read. One whose page is held falls back to it (ocr_chapters_fell_back); the sections
-- of any other are missing, and nothing else would say so. Loud, never blocking.
{{ config(severity='warn') }}
select title_key, unlisted_chapters
from {{ ref('stg_statute_titles') }}
where unlisted_chapters is not null
union all
select title_key, unlisted_chapters
from {{ ref('stg_code_titles') }}
where unlisted_chapters is not null
