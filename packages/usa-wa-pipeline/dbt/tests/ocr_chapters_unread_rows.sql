-- A chapter whose current list holds rows that fit no shape (#761, CR 57): each may be a section
-- the parser lost, as all 656 of Title 62A's were. Rows past that list (the WAC's dispositions)
-- are not current law, and unread_after_list counts them. Rows whose shape shows they are no
-- section (an editorial line in a heading's table, a blank row) are counted in note_rows. Neither
-- count warns. Loud, never blocking.
{{ config(severity='warn') }}
select chapter_key, unread_rows
from {{ ref('stg_statute_chapters') }}
where unread_rows > 0
union all
select chapter_key, unread_rows
from {{ ref('stg_code_chapters') }}
where unread_rows > 0
