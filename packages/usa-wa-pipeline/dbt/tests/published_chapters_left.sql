-- A published chapter this build drops, or empties, for a reason worth a look (#761 PR D); each
-- reason is in conformed/published_chapters.py. older and unread are one row for the whole
-- dataset. Clears with the next version published. Loud, never blocking.
{{ config(severity='warn') }}
select dataset, chapter_key, reason, published_version
from {{ ref('published_chapters_gone') }}
where reason in ('leftover', 'title-unlisted', 'unconfirmed', 'emptied', 'older', 'unread')
