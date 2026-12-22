-- A listed chapter with no wire that ever parsed (#761, spec § How the gates apply): left
-- out of the snapshot, never holding it incomplete. Loud, never blocking.
{{ config(severity='warn') }}
select chapter_key, status, source_url
from {{ ref('stg_statute_chapters') }}
where status = 'never-parsed'
union all
select chapter_key, status, source_url
from {{ ref('stg_code_chapters') }}
where status = 'never-parsed'
