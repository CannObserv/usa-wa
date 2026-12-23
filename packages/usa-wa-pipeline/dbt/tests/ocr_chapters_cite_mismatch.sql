-- A digest whose own cite is not the chapter its listing filed it under (#761, CR 57): its
-- sections would key under the listing's chapter. A heading may name no chapter (Title 62A's
-- say "Article 1"), and the parser then takes any chapter's rows, so there the current
-- rows' cites are checked: a disposition may name another chapter of the title. One row per
-- chapter. Loud, never blocking.
{{ config(severity='warn') }}
with chapters as (
    select chapter_key, chapter, digest_cite from {{ ref('stg_statute_chapters') }}
    union all
    select chapter_key, chapter, digest_cite from {{ ref('stg_code_chapters') }}
),

sections as (
    select chapter_key, section_key, cite, retired from {{ ref('stg_statute_sections') }}
    union all
    select chapter_key, section_key, cite, retired from {{ ref('stg_code_sections') }}
)

select chapter_key, digest_cite as found
from chapters
where digest_cite is not null and digest_cite <> chapter
union all
select c.chapter_key, min(s.cite) as found
from chapters as c
inner join sections as s on c.chapter_key = s.chapter_key
where
    c.digest_cite is null
    and s.retired is null
    and not starts_with(s.section_key, c.chapter_key || '.')
    and not starts_with(s.section_key, c.chapter_key || '-')
group by c.chapter_key
