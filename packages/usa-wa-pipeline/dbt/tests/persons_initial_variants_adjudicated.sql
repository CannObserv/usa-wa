-- Every initial-variant pair adjudicated (#383).
--
-- `persons_distinct_identities` groups live entities by `identity_fold`, which
-- keeps middle initials, so `Stanley Johnson` / `Stanley C. Johnson` were two
-- folds and invisible to it: three of #378's seventeen duplicates were caught
-- only by hand for that reason. This is the gate on that blind spot.
--
-- `person_initial_variants` pairs a roster-only entity with a WSL/PDC-keyed one
-- on surname plus a compatible first given name, across folds, minus the pairs
-- in `namesakes.DISTINCT_INITIAL_VARIANTS`. Keyed by the pair of natural keys,
-- not a fold: every pair here has two folds, so a fold allowlist could only
-- name one side, and would wave through a future true twin of that name.
--
-- GATED AT ZERO, no baseline: the 19 pairs on the live corpus (2026-11-30) are
-- all adjudicated distinct on tenure-lineage dossiers (usa-wa#383, owner sign-off
-- 2026-11-30), so any row here is new. On a red build each row is a pair to
-- adjudicate: distinct goes in the table with its evidence; one person goes
-- through `adjudicate merge`, never into the table.
--
-- A build gate, not a probe, for the collision gate's reason: the probes run
-- after `dataset-publish` and can only report that a duplicate shipped.
select
    surname,
    keyed_entity_id,
    keyed_name_full,
    keyed_keys,
    roster_entity_id,
    roster_name_full,
    roster_keys
from {{ ref('person_initial_variants') }}
