-- One fetch withdrew more meetings than WSL plausibly takes down in a day (#67). A withdrawn
-- meeting stays published, so a truncated answer no longer shrinks the dataset and the
-- shrink gate cannot see it: this stops the publish instead. The next whole answer lists the
-- meetings again and clears it. Six months of nightlies saw one withdrawal; a committee's
-- whole interim calendar is about a dozen. A real mass withdrawal is a reviewed edit here.
select withdrawn_seen_at, count(*) as n
from {{ ref('committee_meetings') }}
where withdrawn_seen_at is not null
group by 1
having count(*) > 25
