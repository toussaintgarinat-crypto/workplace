"""Reprises de données S286, rejouées à chaque démarrage par `scripts/init_db.py`."""
from __future__ import annotations

import datetime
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


MIGRATIONS_S286: tuple[str, ...] = tuple(
    f"ALTER TABLE factures_docs ADD COLUMN IF NOT EXISTS {c}" for c in (
        "date_prestation TEXT", "nature_operation TEXT", "regime_tva TEXT", "mention_tva TEXT", "emetteur_fige JSONB"))

# SIREN de la structure d'une facture `f` : les 9 premiers chiffres du SIRET de son émetteur.
_SIREN_FACTURE = """
    SELECT left(regexp_replace(v.profil_entreprise->'emetteur'->>'siret', '\\D', '', 'g'), 9)
    FROM poles p JOIN ventures v ON v.id::text = p.venture_id::text WHERE p.id = f.pole_id"""


async def figer_identites(conn) -> None:
    """Les factures déjà émises gardent l'identité d'aujourd'hui, même si la fiche change demain."""
    await conn.execute(text(
        "UPDATE factures_docs f SET emetteur_fige = jsonb_build_object('raison_sociale', v.nom, "
        "'venture_id', v.id::text, 'venture_nom', v.nom) || coalesce(v.profil_entreprise->'emetteur', '{}'::jsonb) "
        "FROM poles p JOIN ventures v ON v.id::text = p.venture_id::text "
        "WHERE p.id = f.pole_id AND f.type = 'facture' AND f.emetteur_fige IS NULL "
        "AND f.statut NOT IN ('brouillon', 'annulée')"))


async def rattacher_siren(conn) -> None:
    """Donne leur SIREN aux encaissements repris avant que la structure ait un SIRET."""
    await conn.execute(text(
        "UPDATE encaissements e SET siren = s.siren FROM ("
        f"SELECT f.id, coalesce(({_SIREN_FACTURE}), '') AS siren FROM factures_docs f) s "
        "WHERE e.facture_id = s.id AND e.siren = '' AND length(s.siren) = 9"))


async def reprendre_encaissements(conn) -> list[str]:
    """Une facture `payée` sans encaissement en reçoit un, à sa date de paiement. Renvoie les
    numéros sans date, qui ne sont pas comptés."""
    sans = "type = 'facture' AND statut = 'payée' AND NOT EXISTS (SELECT 1 FROM encaissements e WHERE e.facture_id = f.id)"
    candidates = (await conn.execute(text(
        "SELECT f.id, f.user_id, f.total_ttc, f.total_ht, f.date_paiement, "
        "coalesce(f.nature_operation, 'services') AS nature "
        f"FROM factures_docs f WHERE {sans} AND f.total_ttc > 0"))).mappings().all()
    for f in candidates:
        try:  # `date_paiement` est un texte libre : un 30 février ne doit pas arrêter le démarrage
            jour = datetime.date.fromisoformat((f["date_paiement"] or "")[:10])
        except ValueError:
            continue
        await conn.execute(text(
            "INSERT INTO encaissements (user_id, facture_id, jour, montant_ttc, montant_ht, nature) "
            "VALUES (:u, :f, :j, :ttc, :ht, :n)"),
            {"u": f["user_id"], "f": f["id"], "j": jour, "ttc": f["total_ttc"], "ht": f["total_ht"] or 0,
             "n": f["nature"]})
    await rattacher_siren(conn)
    return list((await conn.execute(text(
        f"SELECT numero FROM factures_docs f WHERE {sans} AND f.total_ttc > 0 ORDER BY numero"))).scalars().all())
