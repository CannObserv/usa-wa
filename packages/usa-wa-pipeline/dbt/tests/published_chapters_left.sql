-- A published chapter this build drops for a reason worth a look (#761 PR D): its title's digest
-- stopped naming it, its whole title left the root listing, or it left its title's listing with
-- no title digest to ask, or in an older snapshot than was published. Also that snapshot itself
-- (older), and a published version whose file is gone, so nothing was compared (unread). Clears
-- with the next version published. Loud, never blocking.
{{ config(severity='warn') }}
select dataset, chapter_key, reason, published_version
from {{ ref('published_chapters_gone') }}
where reason in ('leftover', 'title-unlisted', 'unconfirmed', 'unread', 'older')
