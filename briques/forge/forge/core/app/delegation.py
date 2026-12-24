"""Partage d'un compte avec un autre : `FORGE_DELEGATIONS="<id>:<id partagé>,…"`.

Sert à ce que le propriétaire voie et gère depuis son compte web les structures et factures
que l'assistant crée sous son compte de service. Les ids sont des `users.id` Forge (pas des
e-mails, qu'une inscription pourrait reprendre). Sens unique ; vide = aucun partage.
"""
from __future__ import annotations

import os


def ids_visibles(user) -> list[str]:
    paires = (p.strip().split(":") for p in os.getenv("FORGE_DELEGATIONS", "").split(","))
    return [user.sub] + [p[1] for p in paires if len(p) == 2 and p[0] == user.sub and p[1]]
