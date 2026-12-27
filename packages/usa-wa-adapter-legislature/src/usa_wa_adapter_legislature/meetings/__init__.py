"""The ``committee-meetings:<begin>:<end>`` archive — the WSL committee-meeting docket.

Fetched per date window (``windows``) so each closed window is a stable, once-only cache
key; :mod:`usa_wa_adapter_legislature.raw_harvest` archives it, and ``raw_backfill`` the
bienniums before 2023 (#797).
"""
