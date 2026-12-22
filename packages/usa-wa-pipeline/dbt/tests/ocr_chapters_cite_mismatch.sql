-- A digest whose own cite is not the chapter its listing filed it under (#761, CR 57): its
-- sections would key under the listing's chapter. Loud, never blocking.
{{ config(severity='warn') }}
select chapter_key, digest_cite
from {{ ref('stg_statute_chapters') }}
where digest_cite is not null and digest_cite <> chapter
union all
select chapter_key, digest_cite
from {{ ref('stg_code_chapters') }}
where digest_cite is not null and digest_cite <> chapter
