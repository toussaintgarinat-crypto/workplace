"""Montants en `Decimal`, arrondis au centime (demi supérieur). Jamais de `float` dans un calcul."""
from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

CENTIME = Decimal("0.01")


def dec(x) -> Decimal:
    """`None` ou illisible → 0. Un `float` passe par `str` (0.07 reste 0.07)."""
    try:
        d = Decimal(str(x).strip()) if x is not None else Decimal(0)
    except InvalidOperation:
        return Decimal(0)
    return d if d.is_finite() else Decimal(0)


def au_centime(d: Decimal) -> Decimal:
    return d.quantize(CENTIME, rounding=ROUND_HALF_UP)


def bases_par_taux(lignes: list[dict], taux_defaut) -> dict[Decimal, Decimal]:
    bases: dict[Decimal, Decimal] = {}
    for l in lignes:
        taux = dec(l.get("tva", taux_defaut))
        bases[taux] = bases.get(taux, Decimal(0)) + dec(l.get("quantite", 1)) * dec(l.get("prixUnitaire", 0))
    return bases


def totaux(lignes: list[dict], taux_defaut) -> tuple[Decimal, Decimal, Decimal]:
    """(HT, TVA, TTC), la TVA arrondie une fois par taux."""
    bases = bases_par_taux(lignes, taux_defaut)
    ht = au_centime(sum(bases.values(), Decimal(0)))
    tva = sum((au_centime(base * taux / 100) for taux, base in bases.items()), Decimal("0.00"))
    return ht, tva, ht + tva
