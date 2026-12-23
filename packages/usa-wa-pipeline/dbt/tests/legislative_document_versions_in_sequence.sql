-- A document's versions follow one another (#748 D5): each ends after it starts and no later
-- than the next one starts, so at most one, the newest, is open. A gap is allowed: the
-- version in it is held, and its bytes are not confirmed in the bucket yet.
select biennium, document_class, document_name, captured_at, superseded_at, next_captured_at
from (
    select
        *,
        lead(captured_at) over (
            partition by biennium, document_class, document_name order by captured_at
        ) as next_captured_at
    from {{ ref('legislative_document_versions') }}
)
where superseded_at <= captured_at
    or (next_captured_at is not null and (superseded_at is null or superseded_at > next_captured_at))
