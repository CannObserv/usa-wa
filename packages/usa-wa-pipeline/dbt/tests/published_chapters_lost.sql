-- A published chapter the raw store no longer holds a readable page of (#761, spec § How the
-- gates apply; CR 57): publishing would delete law the source never withdrew. Fails the build,
-- so nothing publishes. Repair: docs/PIPELINE-CONFORMED.md § Conformed: the RCW and WAC index. For a page nobody
-- can get back, except the chapter here, in a reviewed commit that says why.
{{ config(severity='error') }}
select dataset, chapter_key, reason, published_version
from {{ ref('published_chapters_gone') }}
where reason = 'lost'
