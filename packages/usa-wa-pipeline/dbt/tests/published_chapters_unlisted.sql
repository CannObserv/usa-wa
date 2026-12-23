-- A published chapter its title's listing and digest both stopped naming (#761 PR D): how a
-- chapter leaves the code. Counted, never failing (build_warnings.INFORMATIONAL_NODES).
{{ config(severity='warn') }}
select dataset, chapter_key, reason, published_version
from {{ ref('published_chapters_gone') }}
where reason = 'unlisted'
