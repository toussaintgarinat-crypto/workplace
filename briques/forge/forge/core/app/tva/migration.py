"""Reprises de données S286, rejouées à chaque démarrage par `scripts/init_db.py`."""
from __future__ import annotations

import json

from sqlalchemy import text

from app.tva import argent

_COLONNES = (("total_ht", "numeric(14,2)", 2), ("total_tva", "numeric(14,2)", 2),
             ("total_ttc", "numeric(14,2)", 2), ("tva_taux", "numeric(5,2)", 2))


async def migrer_montants(conn) -> list[dict]:
    """`REAL` → `NUMERIC`, une seule fois. Renvoie les écarts entre l'ancien total et les lignes.

    Un brouillon est recalculé ; une facture émise est signalée et jamais réécrite."""
    reels = set((await conn.execute(text(
        "SELECT column_name FROM information_schema.columns "
        "WHERE table_name = 'factures_docs' AND data_type = 'real'"))).scalars().all())
    if not reels:
        return []
    for col, type_, chiffres in _COLONNES:
        if col in reels:
            await conn.execute(text(
                f"ALTER TABLE factures_docs ALTER COLUMN {col} TYPE {type_} "
                f"USING round({col}::text::numeric, {chiffres})"))
    ecarts = []
    docs = (await conn.execute(text(
        "SELECT id, numero, statut, lignes, tva_taux, total_ttc FROM factures_docs"))).mappings().all()
    for d in docs:
        ancien = argent.au_centime(argent.dec(d["total_ttc"]))
        try:
            lignes = json.loads(d["lignes"] or "[]")
            ht, tva, ttc = argent.totaux(lignes, 20 if d["tva_taux"] is None else d["tva_taux"])
        except (ValueError, TypeError, AttributeError):
            lignes, ttc = None, None
        if ttc == ancien:
            continue
        ecarts.append({"numero": d["numero"], "ancien_ttc": ancien, "nouveau_ttc": ttc, "statut": d["statut"]})
        if d["statut"] == "brouillon" and lignes:
            await conn.execute(text(
                "UPDATE factures_docs SET total_ht = :ht, total_tva = :tva, total_ttc = :ttc WHERE id = :id"),
                {"ht": ht, "tva": tva, "ttc": ttc, "id": d["id"]})
    return ecarts
