"""Brique « clients » (S288) — côté gestion (port 6330, fermé par CLIENTS_KEY).

La page des clients est une AUTRE application (`public.py`, port 6340), seule exposée sur internet.
"""
from __future__ import annotations

import json
import os
import re
import secrets
from decimal import Decimal
from typing import Optional

from fastapi import Depends, FastAPI, Header, HTTPException
from pydantic import BaseModel

import domaine
import forge
import stockage

app = FastAPI(title="Clients — devis, échéancier et suivi", version="0.1.0")

_ID = re.compile(r"^[\w-]{1,64}$")


def cle(x_api_key: Optional[str] = Header(None)) -> None:
    attendue = os.environ.get("CLIENTS_KEY")
    if not attendue:
        raise HTTPException(503, "CLIENTS_KEY absente : la gestion reste fermée.")
    if not x_api_key or not secrets.compare_digest(x_api_key.encode(), attendue.encode()):
        raise HTTPException(401, "Clé API manquante ou invalide (header X-API-Key).")


def structure(x_entreprise: Optional[str] = Header(None),
              venture_id: Optional[str] = None) -> Optional[str]:
    """La structure à laquelle la requête est bornée (None = toutes)."""
    if x_entreprise and venture_id and x_entreprise != venture_id:
        raise HTTPException(403, "Hors de l'entreprise active : change d'entreprise.")
    return x_entreprise or venture_id


def projet_visible(projet_id: str, vid: Optional[str] = Depends(structure)) -> dict:
    p = stockage.lire_projet(projet_id, vid)
    if p is None:
        raise HTTPException(404, "Projet introuvable.")
    return p


def a_faire(p: dict) -> str:
    if p["statut"] == "refuse":
        return "devis refusé"
    if p["statut"] == "propose":
        return "attend le client" if stockage.expiration(p["id"]) else "envoyer le lien au client"
    for e in p["etapes"]:
        n = e["rang"]
        if e["etat"] == "payee":
            continue
        if e["etat"] == "facturee":
            return f"attend le paiement de l'étape {n}"
        if e["condition"] == "validation" and e["etat"] == "a_venir":
            return f"déposer le livrable de l'étape {n}"
        if e["etat"] == "livree":
            return f"attend la validation du client (étape {n})"
        return f"demander le paiement de l'étape {n}"
    return "terminé" if p["livraison_finale"] else "remettre la livraison finale"


def _vue(p: dict) -> dict:
    return {**p, "a_faire": a_faire(p)}


class Creation(BaseModel):
    venture_id: str
    devis_id: str
    titre: str
    modele: str = "site"
    etapes: Optional[list[dict]] = None


@app.get("/sante")
def sante():
    return {"ok": True}


@app.post("/projets", status_code=201, dependencies=[Depends(cle)])
async def creer(corps: Creation, x_entreprise: Optional[str] = Header(None)):
    vid = structure(x_entreprise, corps.venture_id)
    if not _ID.match(vid) or not _ID.match(corps.devis_id):
        raise HTTPException(422, "Identifiant invalide.")
    titre = corps.titre.strip()
    if not titre or len(titre) > 200:
        raise HTTPException(422, "Le titre est requis (200 caractères au plus).")
    d = await forge.devis(corps.devis_id)
    if d.get("venture_id") != vid:
        raise HTTPException(404, "Devis introuvable dans cette entreprise.")
    if d.get("type") != "devis":
        raise HTTPException(422, "Ce document n'est pas un devis.")
    for champ, nom in (("email", "l'e-mail"), ("client_adresse", "l'adresse")):
        if not str(d.get(champ) or "").strip():
            raise HTTPException(422, f"Le devis n'a pas {nom} du client : complète-le dans Forge.")
    try:
        lignes = d.get("lignes") or []
        lignes = json.loads(lignes) if isinstance(lignes, str) else lignes
        bases = domaine.bases_devis(lignes, d.get("tva_taux"))
        if sum(bases.values()) != round(Decimal(str(d.get("montant_ht") or 0)) * 100):
            raise ValueError("Les lignes du devis ne retombent pas sur son total HT.")
        etapes = domaine.echeancier(corps.modele, bases, corps.etapes)
    except (ValueError, TypeError, KeyError, ArithmeticError, AttributeError) as e:
        raise HTTPException(422, str(e) if isinstance(e, ValueError) else "Devis ou échéancier illisible.")
    fige = {k: d.get(k) for k in ("id", "numero", "client", "email", "client_adresse", "tva_taux",
                                  "montant_ht", "montant_ttc", "emetteur")}
    fige["lignes"] = lignes
    return _vue(stockage.creer_projet(vid, titre, fige, etapes))


@app.get("/projets", dependencies=[Depends(cle)])
def lister(vid: Optional[str] = Depends(structure)):
    return [_vue(p) for p in stockage.lister(vid)]


@app.get("/projets/{projet_id}", dependencies=[Depends(cle)])
def lire(p: dict = Depends(projet_visible)):
    return _vue(p)


@app.post("/projets/{projet_id}/lien", dependencies=[Depends(cle)])
def lien(p: dict = Depends(projet_visible)):
    base = os.environ.get("CLIENTS_PUBLIC_URL", "http://localhost:6340").rstrip("/")
    jeton = stockage.creer_lien(p["id"])
    return {"lien": f"{base}/c/{jeton}", "expire_le": stockage.expiration(p["id"])}


@app.delete("/projets/{projet_id}/lien", dependencies=[Depends(cle)])
def revoquer(p: dict = Depends(projet_visible)):
    stockage.revoquer(p["id"])
    return {"ok": True}
