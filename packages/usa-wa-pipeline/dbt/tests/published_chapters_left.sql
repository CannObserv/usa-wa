-- A published chapter this build drops for a reason worth a look (#761 PR D): its title's digest
-- stopped naming it, or its whole title left the root listing. Also a published version whose
-- file is gone, so nothing was compared. Clears with the next version published. Loud, never
-- blocking.
{{ config(severity='warn') }}
select dataset, chapter_key, reason, published_version
from {{ ref('published_chapters_gone') }}
where reason in ('leftover', 'title-unlisted', 'unread')
