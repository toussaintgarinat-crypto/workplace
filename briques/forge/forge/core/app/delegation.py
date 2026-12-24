"""Partage d'un compte avec un autre : `FORGE_DELEGATIONS="<id>:<id partagé>,…"`.

Sert à ce que le propriétaire voie et gère depuis son compte web les structures et factures
que l'assistant crée sous son compte de service. Les ids sont des `users.id` Forge (pas des
e-mails, qu'une inscription pourrait reprendre). Sens unique ; vide = aucun partage.
"""
from __future__ import annotations

import os


def _paires() -> list[list[str]]:
    paires = (p.strip().split(":") for p in os.getenv("FORGE_DELEGATIONS", "").split(","))
    return [p for p in paires if len(p) == 2 and p[0] and p[1]]


def ids_visibles(user) -> list[str]:
    return [user.sub] + [cible for source, cible in _paires() if source == user.sub]


def groupe(uid: str) -> set[str]:
    """Comptes d'une même entreprise : `uid`, ceux qu'il voit et ceux qui le voient. Sert au CUMUL
    TVA (les seuils sont ceux de l'entreprise), jamais à ouvrir un accès (voir `ids_visibles`)."""
    return {uid} | {b for a, b in _paires() if a == uid} | {a for a, b in _paires() if b == uid}
