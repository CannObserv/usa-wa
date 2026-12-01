"""The Legislature's frozen documents for committee officers (#648, epic #640): Phase A.

Two feeds on ``leg.wa.gov``, each its own source:

- **The telephone directories** (1929-2025-26), one PDF per edition: the historical record of
  each standing committee's chair, and from 1935 its vice chair, from 1977 its ranking member.
- **The day-one daily journals** (``sj_YY_001``, ``hj_YY_001``): the Senate's vote adopting
  the committee assignments and the House's announcement of them.

Each edition and each issue is archived into ``raw/`` as it is served. No parse and no staging:
the committee-officer roles are #650's build. Sources:
``docs/research/2026-12-01-committee-leadership-sources.md``.
"""
