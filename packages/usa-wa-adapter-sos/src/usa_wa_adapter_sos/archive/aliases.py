"""Curated ballot spellings for the results archive (#140), never a fuzzy match.

The archive spells some candidates one or two letters off the WSL roster (#585 § 5). Within an
LD a fuzzy match would be a guess, and the roster identity fold keeps a curated table for the
same reason (``roster_pdf.identity.IDENTITY_ALIASES``). This one is narrower: an entry names the
one race it corrects, so the canonical key cannot attach to anyone else.

Each entry is ``(election year, LD, variant fold) → canonical fold``, measured against
``stg_wsl_sponsors`` for the House races of the 1990–2006 generals. The canonical fold joins
the candidacy's name keys; the ballot's own spelling keeps matching too.

The variant matters beyond coverage: without ``thibadeau``, Thibaudeau (who won LD 43 Position 2
in 1992, Position 1 in 1994, and moved to the Senate in 1995) is carried as a mover from her
1993-94 seat into 1995-96, at Position 2, beside Chopp, who won it in 1994: a wrong seat
(#585 § 6).

The Senate variants of the same generals (``Jeserning`` 1990, ``Wojan`` 1996, ``Hochstater``
1998) belong to the deferred Senate half and are not here.
"""

from __future__ import annotations

#: ``(election year, LD, variant fold) → canonical fold``.
BALLOT_ALIASES: dict[tuple[int, int, str], str] = {
    # LD 43 Position 1, "Patricia (Pat) Thibadeau": WSL's Thibaudeau
    (1994, 43, "thibadeau"): "thibaudeau",
    # LD 18 Position 2, "John Penninton": WSL's Pennington
    (1998, 18, "penninton"): "pennington",
    # LD 4 Position 2, "Lynn Shindler": WSL's Schindler
    (1998, 4, "shindler"): "schindler",
}
