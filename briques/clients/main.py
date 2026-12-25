"""Brique « clients » (S288) — côté gestion (port 6330, fermé par CLIENTS_KEY).

La page des clients est une AUTRE application (`public.py`, port 6340), seule exposée sur internet.
"""
from __future__ import annotations

import json
import os
import re
import secrets
from contextlib import asynccontextmanager
from decimal import Decimal
from typing import Optional
from urllib.parse import urlparse

from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.responses import HTMLResponse
from pydantic import BaseModel

import domaine
import etapes as cycle
import forge
import stockage
from page_gestion import PAGE



@asynccontextmanager
async def _demarrage(_app):
    stockage.liberer_emissions()
    yield


app = FastAPI(title="Clients — devis, échéancier et suivi", version="0.1.0", lifespan=_demarrage)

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


@app.get("/", response_class=HTMLResponse)
def page():
    return PAGE  # aucune donnée dedans ; la clé est posée par le proxy du Cœur sur les appels


@app.get("/devis", dependencies=[Depends(cle)])
async def devis(vid: Optional[str] = Depends(structure)):
    if not vid or not _ID.match(vid):
        raise HTTPException(422, "Entreprise requise.")
    return await forge.devis_de(vid)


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


def _accepte(p: dict) -> None:
    if p["statut"] != "accepte":
        raise HTTPException(409, "Le client n'a pas accepté ce devis.")


def _lien_web(url: str) -> str:
    url = url.strip()
    u = urlparse(url)
    if u.scheme not in ("http", "https") or not u.netloc or len(url) > 2000:
        raise HTTPException(422, "Donne une adresse web complète (https://…).")
    return url


class Livrable(BaseModel):
    url: str
    note: str = ""


@app.post("/projets/{projet_id}/etapes/{rang}/livrable", dependencies=[Depends(cle)])
def ajouter_livrable(rang: int, corps: Livrable, p: dict = Depends(projet_visible)):
    _accepte(p)
    e = cycle.trouver(p, rang)
    livrables = e["livrables"] + [{"type": "lien", "url": _lien_web(corps.url), "note": corps.note.strip()[:500]}]
    champs = {"livrables": livrables}
    if e["condition"] == "validation" and e["etat"] == "a_venir":
        champs["etat"] = "livree"
    if not stockage.maj_etape(p["id"], rang, (e["etat"],), **champs):
        raise HTTPException(409, "L'étape vient de changer : recharge la page.")
    return {"ok": True}


@app.post("/projets/{projet_id}/etapes/{rang}/paiement", dependencies=[Depends(cle)])
async def demander_paiement(rang: int, p: dict = Depends(projet_visible)):
    """Crée la facture de l'étape, l'émet et l'envoie au client. Rejouable sans doublon."""
    _accepte(p)
    e = cycle.trouver(p, rang)
    attendu = "validee" if e["condition"] == "validation" else "a_venir"
    if e["etat"] != attendu or not stockage.maj_etape(p["id"], rang, (attendu,), etat="emission"):
        raise HTTPException(409, "Le paiement de cette étape ne peut pas être demandé maintenant.")
    fid, numero = e["facture_id"], e["facture_numero"]
    try:
        if not fid:
            d = p["devis"]
            libelle = f"{e['libelle']} — devis {d.get('numero')}"
            avant = [x["facture_numero"] for x in p["etapes"] if x["facture_numero"] and x["rang"] != rang]
            if rang == len(p["etapes"]) and avant:
                libelle += f", après les factures {', '.join(avant)}"
            f = await forge.creer_facture(p["venture_id"], d.get("client"), d.get("email"),
                                          d.get("client_adresse"), libelle, e["parts"])
            fid, numero = f["id"], f["numero"]
            stockage.maj_etape(p["id"], rang, ("emission",), facture_id=fid, facture_numero=numero)
        await forge.emettre(fid)
        stockage.maj_etape(p["id"], rang, ("emission",), etat="facturee")
    finally:
        stockage.maj_etape(p["id"], rang, ("emission",), etat=attendu)  # sans effet si facturée
    try:
        envoye, message = True, f"Facture {numero} émise et envoyée à {await forge.envoyer(fid)}."
    except HTTPException as ex:
        envoye, message = False, f"Facture {numero} émise, mais l'e-mail n'est pas parti : {ex.detail}"
    return {"ok": True, "facture_numero": numero, "envoye": envoye, "message": message}


@app.post("/projets/{projet_id}/etapes/{rang}/paye", dependencies=[Depends(cle)])
async def marquer_paye(rang: int, p: dict = Depends(projet_visible)):
    await cycle.encaisser(p, rang)
    return {"ok": True}


class Livraison(BaseModel):
    url: str


@app.post("/projets/{projet_id}/livraison", dependencies=[Depends(cle)])
def livraison(corps: Livraison, p: dict = Depends(projet_visible)):
    _accepte(p)
    stockage.livrer(p["id"], _lien_web(corps.url))
    return {"ok": True}
