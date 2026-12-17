-- A sponsor id neither the person nor the org crosswalk resolves (#28 D1):
-- published with no kind rather than dropped, and named here. The #641 audit
-- measured none; build_warnings fails the nightly on one, which is news.
{{ config(severity='warn') }}
select biennium, bill_id, observation, sponsor_wsl_id
from {{ ref('bill_sponsorships') }}
where sponsor_kind is null
