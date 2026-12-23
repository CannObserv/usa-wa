"""The text of bills and amendments, preserved as served (#748, epic #642).

Every ``Bills`` and ``Amendments`` file WSL's ``LegislativeDocumentService`` lists, fetched from
``lawfilesext.leg.wa.gov`` into the text store
(:class:`~clearinghouse_core.textstore.TextStore`). The server rewrites a file in place and
keeps no earlier copy, so every distinct file seen is kept. Design:
``docs/specs/2026-12-22-preserved-text-design.md``.
"""
