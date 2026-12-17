-- A version whose type the namespace vocabulary lacks (#28): staged with
-- refusal type_unknown and no bill_key, so none of its datasets carry it.
-- News, not a defect: build_warnings fails the nightly on it, and the fix is a
-- code in usa_wa_common.legislation.LEGISLATION_NAMESPACES.
{{ config(severity='warn') }}
select biennium, bill_id, legislation_type
from {{ ref('stg_wsl_legislation') }}
where refusal = 'type_unknown'
