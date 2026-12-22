"""The Office of the Code Reviser's file server (#754, #761): the RCW and the WAC.

**OCR here is the Office of the Code Reviser**, housed in the Legislature, never optical
character recognition. Its file server, ``lawfilesext.leg.wa.gov/Law/``, publishes both
codified corpora: the Revised Code of Washington (the statutes, ``statute`` in identifiers)
and the Washington Administrative Code (agency rules, ``code``). Spec:
``docs/specs/2026-12-21-rcw-wac-design.md``; audit: ``docs/research/2026-12-21-ocr-files-audit.md``.

Phase A (#761 PR A): the transport and its host limiter (which #748 imports), the pure parsers
(:mod:`.listing`, :mod:`.digest`, :mod:`.publish_info`), the two sources and their coverage,
and :mod:`.raw_harvest`, the paced backfill and the nightly refresh.
"""
