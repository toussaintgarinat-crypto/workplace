"""Brique « courrier-recommande » (port 6280) — lettres recommandées avec AR.

Cycle : draft -> pending_approval -> sending -> sent | failed (+ suivi postal). JAMAIS d'envoi
sans `confirme=true` ET statut `pending_approval` (le Cœur exige en amont l'approbation
Telegram : capacité `sensibilite: destructif`). Mode `dry_run` par défaut : le simulé dit
honnêtement qu'il n'envoie rien. Voir fournisseurs.py."""
from __future__ import annotations

import hashlib
import logging
import os
import time
from typing import Optional

import httpx
from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import Response
from pydantic import BaseModel

import archive
import domaine
import fournisseurs
import masque
import pdf as pdf_mod
import stockage

logger = logging.getLogger("courrier")
app = FastAPI(title="Courrier recommandé", version="0.1.0")

_cors = [o.strip() for o in os.getenv("CORS_ORIGINS", "*").split(",") if o.strip()] or ["*"]
app.add_middleware(CORSMiddleware, allow_origins=_cors, allow_methods=["*"], allow_headers=["*"])


def _cles() -> set[str]:
    return {k.strip() for k in os.getenv("COURRIER_API_KEYS", "").split(",") if k.strip()}


def _plafond_cents() -> int:
    try:
        return int(os.getenv("COURRIER_PLAFOND_CENTS", "1500"))
    except ValueError:
        return 1500


def tenant_actuel(x_api_key: Optional[str] = Header(None),
                  authorization: Optional[str] = Header(None)) -> str:
    presentee = x_api_key or (authorization or "").removeprefix("Bearer ").strip() or None
    cles = _cles()
    if cles:
        if presentee not in cles:
            raise HTTPException(401, "Clé API manquante ou invalide (X-API-Key).")
    elif not presentee:
        return "public"
    return hashlib.sha256((presentee or "public").encode()).hexdigest()[:16]


class Adresse(BaseModel):
    nom: str
    ligne1: str
    ligne2: str = ""
    code_postal: str
    ville: str
    pays: str = "FR"


class PreparationEntree(BaseModel):
    expediteur: Adresse
    destinataire: Adresse
    objet: str
    corps: str
    reference_dossier: str = ""


class EnvoiEntree(BaseModel):
    confirme: bool = False


def _vue(c: dict) -> dict:
    """Vue publique : jamais les clés d'archive internes."""
    return {k: c[k] for k in (
        "id", "statut", "statut_postal", "expediteur", "destinataire", "objet",
        "reference_dossier", "cout_estime_cents", "cout_reel_cents", "fournisseur",
        "id_prestataire", "reel", "erreur", "cree_le", "envoye_le", "empreinte_pdf")}


def _memoire(c: dict, texte: str) -> None:
    """Souvenir minimal, best-effort STRICT : un échec ici ne touche jamais l'envoi."""
    base = os.getenv("MEMOIRE_URL", "http://host.docker.internal:5600").rstrip("/")
    entetes = {"X-API-Key": os.getenv("MEMOIRE_KEY", "")} if os.getenv("MEMOIRE_KEY") else {}
    try:
        httpx.post(f"{base}/retenir", headers=entetes, timeout=10, json={
            "contenu": masque.masquer(texte), "titre": "Courrier recommandé",
            "espace": "solution", "wing": "courrier-recommande"}).raise_for_status()
    except Exception as e:  # noqa: BLE001
        logger.warning("mémoire indisponible (courrier %s) : %s", c.get("id"), masque.masquer(str(e)))


def _resume(c: dict, statut: str) -> str:
    return (f"Recommandé « {c['objet']} » à {c['destinataire'].get('ville', '?')} "
            f"(dossier {c.get('reference_dossier') or '—'}) : {statut}. Courrier {c['id']}.")


@app.get("/sante")
def sante():
    return {"ok": True, "mode": fournisseurs.mode(), "fournisseur": fournisseurs.fournisseur().nom}


@app.get("/config")
def config(tenant: str = Depends(tenant_actuel)):
    f = fournisseurs.fournisseur()
    return {"mode": fournisseurs.mode(), "fournisseur": f.nom, "envoi_reel": f.reel,
            "plafond_cents": _plafond_cents(),
            "avertissement": None if f.reel else "dry_run : aucun courrier réel n'est envoyé."}


@app.post("/courriers/preparer")
def preparer(e: PreparationEntree, tenant: str = Depends(tenant_actuel)):
    exp, dest = e.expediteur.model_dump(), e.destinataire.model_dump()
    erreurs = [f"expéditeur : {x}" for x in domaine.valider_adresse(exp)] + \
              [f"destinataire : {x}" for x in domaine.valider_adresse(dest)]
    if not e.objet.strip() or not e.corps.strip():
        erreurs.append("objet et corps requis")
    if erreurs:
        raise HTTPException(422, {"erreurs": erreurs})
    cle = domaine.cle_idempotence(tenant, exp, dest, e.objet, e.corps, e.reference_dossier)
    c, cree = stockage.creer(tenant, cle, exp, dest, e.objet, e.corps, e.reference_dossier)
    avertissements: list[str] = []
    if c["statut"] == "draft":
        try:
            pdf_bytes, nb = pdf_mod.generer(c)
        except Exception as ex:  # noqa: BLE001
            raise HTTPException(503, f"Génération PDF impossible : {masque.masquer(str(ex))}")
        f = fournisseurs.fournisseur()
        apercu = f.prepare_preview(c, nb)
        avertissements = apercu.get("avertissements", [])
        cle_arch = archive.deposer(c["id"], "courrier", pdf_bytes)
        stockage.transitionner(c["id"], "draft", "pending_approval", "aperçu prêt",
                               pdf_cle=cle_arch, empreinte_pdf=domaine.empreinte_contenu(pdf_bytes),
                               cout_estime_cents=apercu["cout_estime_cents"], fournisseur=f.nom)
        c = stockage.lire(tenant, c["id"])
    return {**_vue(c), "deja_prepare": not cree,
            "apercu_pdf": f"/courriers/{c['id']}/apercu.pdf",
            "avertissements": avertissements, "mode": fournisseurs.mode(),
            "suite": "Soumettre à approbation humaine, puis courrier_envoyer(confirme=true)."}


@app.post("/courriers/{cid}/envoyer")
def envoyer(cid: str, e: EnvoiEntree, tenant: str = Depends(tenant_actuel)):
    c = stockage.lire(tenant, cid)
    if not c:
        raise HTTPException(404, "Courrier introuvable.")
    if c["statut"] in ("sending", "sent"):     # idempotence : jamais de second envoi
        return {**_vue(c), "deja_envoye": True}
    if not e.confirme:
        raise HTTPException(403, "Envoi refusé : confirme=true requis après validation humaine.")
    if c["statut"] != "pending_approval":
        raise HTTPException(409, f"Envoi impossible depuis l'état « {c['statut']} ».")
    if (c["cout_estime_cents"] or 0) > _plafond_cents():
        raise HTTPException(422, f"Coût estimé au-dessus du plafond ({_plafond_cents()} c).")
    try:
        contenu = archive.lire(c["pdf_cle"])
    except Exception as ex:  # noqa: BLE001
        raise HTTPException(500, f"PDF archivé illisible : {masque.masquer(str(ex))}")
    if domaine.empreinte_contenu(contenu) != c["empreinte_pdf"]:
        raise HTTPException(409, "Le contenu a changé depuis l'aperçu approuvé.")
    if not stockage.transitionner(cid, "pending_approval", "sending", "confirmé"):
        return {**_vue(stockage.lire(tenant, cid)), "deja_envoye": True}   # course perdue
    try:
        r = fournisseurs.fournisseur().send_letter(c, contenu, c["cle_idem"])
        stockage.transitionner(cid, "sending", "sent", r.get("message", ""),
                               id_prestataire=r["id_prestataire"], cout_reel_cents=r["cout_reel_cents"],
                               reel=int(bool(r["reel"])), envoye_le=time.time())
    except Exception as ex:  # noqa: BLE001
        stockage.transitionner(cid, "sending", "failed", "échec", erreur=masque.masquer(str(ex)))
        c = stockage.lire(tenant, cid)
        _memoire(c, _resume(c, "ÉCHEC d'envoi"))
        raise HTTPException(502, f"Envoi échoué : {masque.masquer(str(ex))}")
    c = stockage.lire(tenant, cid)
    _memoire(c, _resume(c, "envoyé" + ("" if c["reel"] else " (SIMULÉ)")))
    return {**_vue(c), "message": r.get("message")}


@app.get("/courriers")
def lister(tenant: str = Depends(tenant_actuel)):
    return {"courriers": [_vue(c) for c in stockage.lister(tenant)]}


@app.get("/courriers/{cid}")
def lire(cid: str, tenant: str = Depends(tenant_actuel)):
    c = stockage.lire(tenant, cid)
    if not c:
        raise HTTPException(404, "Courrier introuvable.")
    return {**_vue(c), "journal": stockage.journal(cid)}


@app.get("/courriers/{cid}/apercu.pdf")
def apercu(cid: str, tenant: str = Depends(tenant_actuel)):
    c = stockage.lire(tenant, cid)
    if not c or not c["pdf_cle"]:
        raise HTTPException(404, "Aperçu introuvable.")
    return Response(archive.lire(c["pdf_cle"]), media_type="application/pdf")


@app.post("/courriers/{cid}/preuves/{nature}")
async def deposer_preuve(cid: str, nature: str, request: Request, tenant: str = Depends(tenant_actuel)):
    """Rattache un PDF de preuve (preuve_depot | scan_ar) au courrier."""
    c = stockage.lire(tenant, cid)
    if not c:
        raise HTTPException(404, "Courrier introuvable.")
    if nature not in ("preuve_depot", "scan_ar"):
        raise HTTPException(422, "nature : preuve_depot ou scan_ar.")
    data = await request.body()
    if not data.startswith(b"%PDF"):
        raise HTTPException(422, "PDF attendu.")
    stockage.maj_champs(cid, **{f"{nature}_cle": archive.deposer(cid, nature, data)})
    return {"ok": True, "nature": nature}


@app.post("/webhook/laposte")
async def webhook(request: Request, x_signature: Optional[str] = Header(None)):
    corps = await request.body()
    try:
        ev = fournisseurs.fournisseur().handle_webhook(corps, x_signature)
    except PermissionError:
        raise HTTPException(503, "Secret webhook non configuré.")
    except (ValueError, KeyError):
        raise HTTPException(400, "Signature ou charge invalide.")
    if stockage.evenement_deja_vu(ev["event_id"]):
        return {"ok": True, "doublon": True}
    c = stockage.lire_par_prestataire(ev["id_prestataire"])
    if c and ev.get("statut_postal") in domaine.STATUTS_POSTAUX:
        if stockage.maj_postal(c["id"], ev["statut_postal"]):
            _memoire(c, _resume(c, f"suivi postal : {ev['statut_postal']}"))
    return {"ok": True}
