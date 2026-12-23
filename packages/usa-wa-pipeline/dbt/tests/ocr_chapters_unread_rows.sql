-- A chapter whose digest holds rows that fit no shape (#761, CR 57): each may be a section the
-- parser lost, as all 656 of Title 62A's were. Loud, never blocking.
{{ config(severity='warn') }}
select chapter_key, unread_rows
from {{ ref('stg_statute_chapters') }}
where unread_rows > 0
union all
select chapter_key, unread_rows
from {{ ref('stg_code_chapters') }}
where unread_rows > 0
