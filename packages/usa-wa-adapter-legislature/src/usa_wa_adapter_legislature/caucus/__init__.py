"""Caucus Committee-on-Committees proposals (#647, epic #640): Phase A forward capture.

Each caucus publishes its proposed committee chairs, vice chairs and ranking members between
the November election and the session's first day, and revises them up to the week before.
The proposals survive for only a few bienniums per caucus (#643), so this package archives
each one, and each revision, into ``raw/`` as it is published. No parse and no staging: the
proposed (``-elect``) roles are a later child's build.

Sources: ``docs/research/2026-12-01-committee-leadership-sources.md``.
"""
