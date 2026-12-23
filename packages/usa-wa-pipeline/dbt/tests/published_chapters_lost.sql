-- A published chapter the raw store no longer holds a readable page of (#761, spec § How the
-- gates apply; CR 57): publishing would delete law the source never withdrew. Fails the build,
-- so nothing publishes. Repair: restore raw/ (docs/RECOVERY.md).
{{ config(severity='error') }}
select dataset, chapter_key, reason, published_version
from {{ ref('published_chapters_gone') }}
where reason = 'lost'
