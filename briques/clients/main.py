"""Brique « clients » (S288) — côté gestion (port 6330, fermé par CLIENTS_KEY).

La page des clients est une AUTRE application (`public.py`, port 6340), seule exposée sur internet.
"""
from __future__ import annotations

import json
import os
import re
import secrets
import sqlite3
from datetime import date, datetime, timezone
from contextlib import asynccontextmanager
from decimal import Decimal
from typing import Optional
from urllib.parse import urlparse

from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.responses import HTMLResponse
from pydantic import BaseModel

import carte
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
    for e in p["etapes"]:
        if e["alerte"]:
            return f"étape {e['rang']} : {e['alerte']}"
    if p["statut"] == "refuse":
        return "devis refusé"
    if p["statut"] == "propose":
        expire = stockage.expiration(p["id"])
        if not expire:
            return "envoyer le lien au client"
        if datetime.fromisoformat(expire) <= datetime.now(timezone.utc):
            return "lien expiré : génère-en un nouveau"
        return "attend le client"
    for e in p["etapes"]:
        n = e["rang"]
        if e["etat"] == "payee":
            continue
        if cycle.en_cours(e):
            return f"prélèvement en cours à l'étape {n}"
        if e["etat"] == "facturee" and p["mandat"] and carte.sepa() and not e["prelevement"]:
            return f"lancer le prélèvement de l'étape {n}"
        if e["etat"] == "facturee":
            return f"attend le paiement de l'étape {n}"
        if e["condition"] == "validation" and e["etat"] == "a_venir":
            return f"déposer le livrable de l'étape {n}"
        if e["etat"] == "livree":
            return f"attend la validation du client (étape {n})"
        if e["condition"] == "date" and e["date_due"] > date.today().isoformat():
            return f"prochain paiement le {date.fromisoformat(e['date_due']):%d/%m/%Y} (étape {n})"
        return f"demander le paiement de l'étape {n}"
    return "terminé" if p["livraison_finale"] else "remettre la livraison finale"


def _regime(t: dict) -> str | None:
    """Régime du jour d'une structure suivie ; None si Forge ne suit pas sa TVA."""
    if not t.get("actif"):
        return None
    r, jour = t.get("reglage") or {}, date.today().isoformat()
    if r.get("statut") == "assujetti" and r.get("dateEffet") and jour >= r["dateEffet"]:
        return "tva" if r.get("numeroTva") else "sans_numero"
    return "bloque" if t.get("date_tva_due") and jour >= t["date_tva_due"] else "franchise"


def _facturable(regime: str | None, taxe: bool) -> None:
    """Refuser MAINTENANT ce que Forge refusera à l'émission, avant que le client n'accepte."""
    refus = {
        ("franchise", True): "L'entreprise est en franchise de TVA : le devis doit être à 0 %.",
        ("tva", False): "L'entreprise est assujettie à la TVA : le devis doit en porter.",
        ("sans_numero", True): "Numéro de TVA intracommunautaire absent : complète le suivi TVA dans Forge.",
        ("sans_numero", False): "L'entreprise est assujettie à la TVA : le devis doit en porter.",
        ("bloque", True): "Le seuil de TVA est dépassé : confirme le passage à la TVA dans Forge.",
        ("bloque", False): "Le seuil de TVA est dépassé : confirme le passage à la TVA dans Forge.",
    }.get((regime, taxe))
    if refus:
        raise HTTPException(422, refus)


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
    return [d for d in await forge.devis_de(vid) if d.get("statut") not in ("transformé", "annulée")]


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
    if d.get("statut") in ("transformé", "annulée"):
        raise HTTPException(422, f"Ce devis est {d['statut']} : fais-en un nouveau.")
    if d.get("emetteur_manquant"):
        raise HTTPException(422, "Identité d'émetteur incomplète dans Forge, il manque : "
                                 + ", ".join(d["emetteur_manquant"]) + ".")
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
    _facturable(_regime(await forge.tva(vid)), any(v and Decimal(t) > 0 for t, v in bases.items()))
    fige = {k: d.get(k) for k in ("id", "numero", "client", "email", "client_adresse", "tva_taux",
                                  "montant_ht", "montant_ttc", "emetteur",
                                  "conditions", "notes")}
    fige["lignes"] = lignes
    try:
        return _vue(stockage.creer_projet(vid, titre, fige, etapes))
    except sqlite3.IntegrityError:
        raise HTTPException(409, "Ce devis a déjà un projet (supprime-le s'il n'est pas accepté).")


@app.get("/projets", dependencies=[Depends(cle)])
async def lister(vid: Optional[str] = Depends(structure)):
    return [_vue(await cycle.actualiser(p)) for p in stockage.lister(vid)]


@app.get("/projets/{projet_id}", dependencies=[Depends(cle)])
async def lire(p: dict = Depends(projet_visible)):
    return _vue(await cycle.actualiser(p))


@app.delete("/projets/{projet_id}", dependencies=[Depends(cle)])
def supprimer(p: dict = Depends(projet_visible)):
    if not stockage.supprimer(p["id"]):
        raise HTTPException(409, "Le client a accepté ce devis : le projet se garde.")
    return {"ok": True}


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
    e = await cycle.rafraichir(p, cycle.trouver(p, rang))
    attendu = cycle.attendu(e)
    refus = "Le paiement de cette étape ne peut pas être demandé maintenant."
    if e["etat"] != attendu:
        raise HTTPException(409, refus)
    identite = await forge.emetteur(p["venture_id"])
    if identite.get("manquants"):
        raise HTTPException(409, "Identité d'émetteur incomplète dans Forge, il manque : "
                                 + ", ".join(identite["manquants"]) + ".")
    iban = (identite.get("emetteur") or {}).get("iban") or ""
    if not iban and not carte.configuree():
        raise HTTPException(409, "Aucun moyen de payer : renseigne l'IBAN de l'entreprise dans Forge.")
    if not stockage.maj_etape(p["id"], rang, (attendu,), etat="emission"):
        raise HTTPException(409, refus)
    try:
        p = stockage.lire_projet(p["id"], None)
        e = cycle.trouver(p, rang)
        fid, numero = e["facture_id"], e["facture_numero"]
        if fid:  # reprise d'une émission interrompue : la facture a pu changer dans Forge
            d = await cycle.facture(fid)
            if d is None or d.get("statut") == "annulée":
                fid = None
            elif round(Decimal(str(d.get("montant_ttc") or 0)) * 100) != e["montant_cents"]:
                raise HTTPException(409, f"La facture {numero} ne correspond plus à l'étape : "
                                         "supprime ce brouillon dans Forge, puis redemande.")
        if not fid:
            d = p["devis"]
            libelle = f"{e['libelle']} — devis {d.get('numero')}"
            avant = [x["facture_numero"] for x in p["etapes"] if x["facture_numero"] and x["rang"] != rang]
            if rang == len(p["etapes"]) and avant:
                libelle += f", après les factures {', '.join(avant)}"
            trouve = await forge.brouillon(p["venture_id"], d.get("client"), e["montant_cents"], libelle)
            f = trouve or await forge.creer_facture(p["venture_id"], d.get("client"), d.get("email"),
                                                    d.get("client_adresse"), libelle, e["parts"])
            fid, numero = f["id"], f["numero"]
            stockage.maj_etape(p["id"], rang, ("emission",), facture_id=fid, facture_numero=numero)
            if f["ttc_cents"] != e["montant_cents"]:
                raise HTTPException(409, f"La facture {numero} ne tombe pas sur le montant de l'étape : "
                                         "elle reste en brouillon dans Forge.")
        await forge.emettre(fid)
        stockage.maj_etape(p["id"], rang, ("emission",), etat="facturee", iban=iban)
    finally:
        stockage.maj_etape(p["id"], rang, ("emission",), etat=attendu)  # sans effet si facturée
    try:
        envoye, message = True, f"Facture {numero} émise et envoyée à {await forge.envoyer(fid)}."
    except HTTPException as ex:
        envoye, message = False, (f"Facture {numero} émise, mais l'e-mail n'est pas parti : {ex.detail} "
                                  "Renvoie-la depuis Forge.")
    return {"ok": True, "facture_numero": numero, "envoye": envoye, "message": message}


@app.post("/projets/{projet_id}/etapes/{rang}/paye", dependencies=[Depends(cle)])
async def marquer_paye(rang: int, p: dict = Depends(projet_visible)):
    avant = cycle.trouver(p, rang)
    if cycle.en_cours(avant):
        raise HTTPException(409, "Un prélèvement est en cours sur cette étape : attends sa réponse.")
    e = await cycle.rafraichir(p, avant)
    if not (avant["etat"] == "facturee" and e["etat"] == "payee"):  # sinon : déjà soldée dans Forge
        await cycle.encaisser(stockage.lire_projet(p["id"], None), rang)
    cycle.fermer_session(avant)
    return {"ok": True}


@app.post("/projets/{projet_id}/etapes/{rang}/renvoyer", dependencies=[Depends(cle)])
async def renvoyer(rang: int, p: dict = Depends(projet_visible)):
    e = await cycle.rafraichir(p, cycle.trouver(p, rang))
    if e["etat"] != "facturee":
        raise HTTPException(409, "Cette étape n'a pas de facture en attente.")
    return {"ok": True, "message": f"Facture {e['facture_numero']} renvoyée à "
                                   f"{await forge.envoyer(e['facture_id'])}."}


@app.post("/projets/{projet_id}/etapes/{rang}/prelever", dependencies=[Depends(cle)])
async def prelever(rang: int, p: dict = Depends(projet_visible)):
    """Débite le compte du client (mandat SEPA). La banque confirme en quelques jours."""
    if not carte.sepa():
        raise HTTPException(409, "Le prélèvement SEPA n'est pas activé.")
    if not p["mandat"]:
        raise HTTPException(409, "Le client n'a pas signé de mandat de prélèvement.")
    e = await cycle.rafraichir(p, cycle.trouver(p, rang))
    ancien = e["prelevement"]
    if cycle.en_cours(e) or not stockage.reserver_prelevement(p["id"], rang, ancien):
        raise HTTPException(409, "Rien à prélever sur cette étape pour le moment.")
    import stripe

    try:
        pi = carte.prelever(p, e)
        stockage.maj_etape(p["id"], rang, ("facturee",), prelevement=pi.id, alerte=None)
    except stripe.StripeError as ex:
        raise HTTPException(502, f"Stripe refuse le prélèvement : {ex.user_message or ex}")
    finally:
        e = cycle.trouver(stockage.lire_projet(p["id"], None), rang)
        if e["prelevement"] == "envoi":
            stockage.noter(p["id"], rang, prelevement=ancien)
    return {"ok": True, "message": "Prélèvement demandé : la banque confirme sous quelques jours."}


@app.delete("/projets/{projet_id}/etapes/{rang}/alerte", dependencies=[Depends(cle)])
def classer_alerte(rang: int, p: dict = Depends(projet_visible)):
    cycle.trouver(p, rang)
    stockage.noter(p["id"], rang, alerte=None)
    return {"ok": True}


class Livraison(BaseModel):
    url: str


@app.post("/projets/{projet_id}/livraison", dependencies=[Depends(cle)])
def livraison(corps: Livraison, p: dict = Depends(projet_visible)):
    _accepte(p)
    stockage.livrer(p["id"], _lien_web(corps.url))
    return {"ok": True}


# S289 — relevés par le Cœur, qui les envoie sur le bot de l'entreprise (pas des capacités).
@app.get("/evenements", dependencies=[Depends(cle)])
def evenements(vid: Optional[str] = Depends(structure)):
    return stockage.evenements_a_envoyer(vid)


@app.post("/evenements/{ident}/envoye", dependencies=[Depends(cle)])
def evenement_envoye(ident: int, vid: Optional[str] = Depends(structure)):
    stockage.evenement_envoye(ident, vid)
    return {"ok": True}
