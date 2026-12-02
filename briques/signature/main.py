"""Brique « signature » (port 6290) — signature électronique de documents (Documenso, non modifié).

Cycle : draft -> pending_approval -> sending -> sent -> viewed -> signed (| declined | expired |
cancelled | failed). JAMAIS d'envoi sans `confirme=true` ET statut `pending_approval` (le Cœur
exige en amont l'approbation : capacité `sensibilite`). Mode `dry_run` par défaut : le simulé dit
honnêtement qu'il n'envoie rien. Niveau eIDAS : SIMPLE (voir domaine.AVERTISSEMENT_EIDAS)."""
from __future__ import annotations

import base64
import binascii
import hashlib
import io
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
import stockage

logger = logging.getLogger("signature")
app = FastAPI(title="Signature électronique", version="0.1.0")

_cors = [o.strip() for o in os.getenv("CORS_ORIGINS", "*").split(",") if o.strip()] or ["*"]
app.add_middleware(CORSMiddleware, allow_origins=_cors, allow_methods=["*"], allow_headers=["*"])


def _cles() -> set[str]:
    return {k.strip() for k in os.getenv("SIGNATURE_API_KEYS", "").split(",") if k.strip()}


def _int_env(nom: str, defaut: int) -> int:
    try:
        return int(os.getenv(nom, str(defaut)))
    except ValueError:
        return defaut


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


class Signataire(BaseModel):
    nom: str
    email: str


class PreparationEntree(BaseModel):
    titre: str
    signataires: list[Signataire]
    pdf_base64: str = ""          # soit un PDF en base64 (appels programmatiques)…
    contenu_markdown: str = ""    # …soit le texte du document (l'assistant) : rendu en PDF par la brique export
    theme: str = "rapport"
    reference_dossier: str = ""


class EnvoiEntree(BaseModel):
    confirme: bool = False


def _vue(s: dict) -> dict:
    """Vue publique : jamais les clés d'archive internes."""
    v = {k: s[k] for k in ("id", "statut", "titre", "signataires", "reference_dossier", "nb_pages",
                           "fournisseur", "id_externe", "reel", "erreur", "cree_le", "envoye_le",
                           "termine_le", "empreinte_pdf", "empreinte_signe")}
    v["niveau_eidas"] = domaine.NIVEAU_EIDAS
    v["pdf_signe_archive"] = bool(s.get("signe_cle"))
    return v


def _memoire(s: dict, texte: str) -> None:
    """Souvenir minimal, best-effort STRICT : un échec ici ne touche jamais le flux."""
    base = os.getenv("MEMOIRE_URL", "http://host.docker.internal:5600").rstrip("/")
    entetes = {"X-API-Key": os.getenv("MEMOIRE_KEY", "")} if os.getenv("MEMOIRE_KEY") else {}
    try:
        httpx.post(f"{base}/retenir", headers=entetes, timeout=10, json={
            "contenu": masque.masquer(texte), "titre": "Signature électronique",
            "espace": "solution", "wing": "signature"}).raise_for_status()
    except Exception as e:  # noqa: BLE001
        logger.warning("mémoire indisponible (signature %s) : %s", s.get("id"), masque.masquer(str(e)))


def _resume(s: dict, statut: str) -> str:
    return (f"Signature « {s['titre']} » ({len(s['signataires'])} signataire(s), dossier "
            f"{s.get('reference_dossier') or '—'}) : {statut}. Id {s['id']}.")


def _pdf_depuis_base64(brut: str) -> tuple[bytes, int]:
    from pypdf import PdfReader
    try:
        pdf = base64.b64decode(brut, validate=True)
    except (binascii.Error, ValueError):
        raise HTTPException(422, "pdf_base64 invalide (base64 attendu).")
    if len(pdf) > _int_env("SIGNATURE_PDF_MAX_OCTETS", 10_000_000):
        raise HTTPException(413, "PDF trop volumineux.")
    if not pdf.startswith(b"%PDF"):
        raise HTTPException(422, "PDF attendu.")
    try:
        return pdf, len(PdfReader(io.BytesIO(pdf)).pages)
    except Exception:  # noqa: BLE001
        raise HTTPException(422, "PDF illisible ou corrompu.")


def _pdf_depuis_markdown(titre: str, markdown: str, theme: str) -> bytes:
    """Rend le texte en PDF via la brique `export` (WeasyPrint, déterministe, sans IA)."""
    base = os.getenv("EXPORT_URL", "http://host.docker.internal:6150").rstrip("/")
    entetes = {"X-API-Key": os.getenv("EXPORT_KEY", "")} if os.getenv("EXPORT_KEY") else {}
    try:
        r = httpx.post(f"{base}/pdf", headers=entetes, timeout=60,
                       json={"titre": titre, "markdown": markdown, "theme": theme})
        r.raise_for_status()
        f = httpx.get(f"{base}{r.json()['url']}", headers=entetes, timeout=60)
        f.raise_for_status()
        return f.content
    except Exception as e:  # noqa: BLE001
        raise HTTPException(502, f"Rendu du PDF impossible (brique export) : {masque.masquer(str(e))}")


def _pdf_de_la_demande(e: "PreparationEntree") -> tuple[bytes, int]:
    if bool(e.pdf_base64.strip()) == bool(e.contenu_markdown.strip()):
        raise HTTPException(422, "Fournir exactement un des deux : pdf_base64 ou contenu_markdown.")
    if e.contenu_markdown.strip():
        pdf = _pdf_depuis_markdown(e.titre.strip(), e.contenu_markdown, e.theme)
        return _pdf_depuis_base64(base64.b64encode(pdf).decode())
    return _pdf_depuis_base64(e.pdf_base64)


@app.get("/sante")
def sante():
    return {"ok": True, "mode": fournisseurs.mode(), "fournisseur": fournisseurs.fournisseur().nom}


@app.get("/config")
def config(tenant: str = Depends(tenant_actuel)):
    f = fournisseurs.fournisseur()
    return {"mode": fournisseurs.mode(), "fournisseur": f.nom, "envoi_reel": f.reel,
            "niveau_eidas": domaine.NIVEAU_EIDAS, "avertissement_eidas": domaine.AVERTISSEMENT_EIDAS,
            "max_signataires": _int_env("SIGNATURE_MAX_SIGNATAIRES", 10),
            "avertissement": None if f.reel else "dry_run : aucun e-mail n'est envoyé."}


@app.post("/signatures/preparer")
def preparer(e: PreparationEntree, tenant: str = Depends(tenant_actuel)):
    sig = [s.model_dump() for s in e.signataires]
    erreurs = domaine.valider_signataires(sig, _int_env("SIGNATURE_MAX_SIGNATAIRES", 10))
    if not e.titre.strip():
        erreurs.append("titre requis")
    if erreurs:
        raise HTTPException(422, {"erreurs": erreurs})
    pdf, nb_pages = _pdf_de_la_demande(e)
    emp = domaine.empreinte(pdf)
    # Un rendu PDF n'est pas octet-identique d'un appel à l'autre (dates) : pour un texte, l'idempotence
    # porte sur le TEXTE, sinon deux « préparer » du même contrat feraient deux demandes.
    base_idem = domaine.empreinte(e.contenu_markdown.encode()) if e.contenu_markdown.strip() else emp
    cle = domaine.cle_idempotence(tenant, e.titre, base_idem, sig)
    s, cree = stockage.creer(tenant, cle, e.titre.strip(), sig, e.reference_dossier, nb_pages, emp)
    if s["statut"] == "draft":
        cle_arch = archive.deposer(s["id"], "document", pdf)
        stockage.transitionner(s["id"], "draft", "pending_approval", "prêt pour approbation",
                               pdf_cle=cle_arch, fournisseur=fournisseurs.fournisseur().nom)
        s = stockage.lire(tenant, s["id"])
    return {**_vue(s), "deja_prepare": not cree, "mode": fournisseurs.mode(),
            "apercu_pdf": f"/signatures/{s['id']}/document.pdf",
            "avertissement_eidas": domaine.AVERTISSEMENT_EIDAS,
            "suite": "Soumettre à approbation humaine, puis signature_envoyer(confirme=true)."}


@app.post("/signatures/{sid}/envoyer")
def envoyer(sid: str, e: EnvoiEntree, tenant: str = Depends(tenant_actuel)):
    s = stockage.lire(tenant, sid)
    if not s:
        raise HTTPException(404, "Signature introuvable.")
    if s["statut"] in ("sending", "sent", "viewed", "signed"):   # idempotence : jamais de 2e envoi
        return {**_vue(s), "deja_envoye": True}
    if not e.confirme:
        raise HTTPException(403, "Envoi refusé : confirme=true requis après validation humaine.")
    if s["statut"] != "pending_approval":
        raise HTTPException(409, f"Envoi impossible depuis l'état « {s['statut']} ».")
    try:
        contenu = archive.lire(s["pdf_cle"])
    except Exception as ex:  # noqa: BLE001
        raise HTTPException(500, f"PDF archivé illisible : {masque.masquer(str(ex))}")
    if domaine.empreinte(contenu) != s["empreinte_pdf"]:
        raise HTTPException(409, "Le document a changé depuis l'aperçu approuvé.")
    if not stockage.transitionner(sid, "pending_approval", "sending", "confirmé"):
        return {**_vue(stockage.lire(tenant, sid)), "deja_envoye": True}   # course perdue
    try:
        r = fournisseurs.fournisseur().envoyer(s, contenu)
        stockage.transitionner(sid, "sending", "sent", r.get("message", ""),
                               id_externe=r["id_externe"], reel=int(bool(r["reel"])),
                               envoye_le=time.time())
    except Exception as ex:  # noqa: BLE001
        stockage.transitionner(sid, "sending", "failed", "échec", erreur=masque.masquer(str(ex)))
        s = stockage.lire(tenant, sid)
        _memoire(s, _resume(s, "ÉCHEC d'envoi"))
        raise HTTPException(502, f"Envoi échoué : {masque.masquer(str(ex))}")
    s = stockage.lire(tenant, sid)
    _memoire(s, _resume(s, "envoyée aux signataires" + ("" if s["reel"] else " (SIMULÉ)")))
    return {**_vue(s), "message": r.get("message"), "avertissement_eidas": domaine.AVERTISSEMENT_EIDAS}


@app.post("/signatures/{sid}/annuler")
def annuler(sid: str, tenant: str = Depends(tenant_actuel)):
    s = stockage.lire(tenant, sid)
    if not s:
        raise HTTPException(404, "Signature introuvable.")
    if s["statut"] in domaine.TERMINAUX:
        return {**_vue(s), "deja_termine": True}
    if s["statut"] == "sending":
        raise HTTPException(409, "Envoi en cours : réessayer dans un instant.")
    if s["statut"] in ("sent", "viewed"):
        try:
            fournisseurs.fournisseur().annuler(s["id_externe"])
        except Exception as ex:  # noqa: BLE001
            raise HTTPException(502, f"Annulation chez le prestataire échouée : {masque.masquer(str(ex))}")
    if not stockage.transitionner(sid, s["statut"], "cancelled", "annulée"):
        raise HTTPException(409, "L'état a changé entre-temps : réessayer.")
    s = stockage.lire(tenant, sid)
    _memoire(s, _resume(s, "annulée"))
    return _vue(s)


@app.get("/signatures")
def lister(tenant: str = Depends(tenant_actuel)):
    return {"signatures": [_vue(s) for s in stockage.lister(tenant)]}


@app.get("/signatures/{sid}")
def lire(sid: str, tenant: str = Depends(tenant_actuel)):
    s = stockage.lire(tenant, sid)
    if not s:
        raise HTTPException(404, "Signature introuvable.")
    return {**_vue(s), "journal": stockage.journal(sid)}


@app.get("/signatures/{sid}/document.pdf")
def document(sid: str, tenant: str = Depends(tenant_actuel)):
    s = stockage.lire(tenant, sid)
    if not s or not s["pdf_cle"]:
        raise HTTPException(404, "Document introuvable.")
    return Response(archive.lire(s["pdf_cle"]), media_type="application/pdf")


def _archiver_signe(s: dict) -> dict:
    """Récupère le PDF signé chez le prestataire et l'archive (sha256). Lève ProviderErreur."""
    pdf = fournisseurs.fournisseur().telecharger_signe(s["id_externe"])
    cle = archive.deposer(s["id"], "signe", pdf)
    stockage.maj_champs(s["id"], signe_cle=cle, empreinte_signe=domaine.empreinte(pdf))
    return stockage.lire(s["tenant"], s["id"])


@app.get("/signatures/{sid}/signe")
def signe(sid: str, tenant: str = Depends(tenant_actuel)):
    """Métadonnées du PDF signé (archive à la demande si besoin) ; le binaire est sur /signe.pdf."""
    s = stockage.lire(tenant, sid)
    if not s:
        raise HTTPException(404, "Signature introuvable.")
    if s["statut"] != "signed":
        return {**_vue(s), "disponible": False, "raison": f"état « {s['statut']} » : pas encore signé"}
    if not s["signe_cle"]:
        try:
            s = _archiver_signe(s)
        except Exception as ex:  # noqa: BLE001
            return {**_vue(s), "disponible": False, "raison": masque.masquer(str(ex))}
    return {**_vue(s), "disponible": True, "telechargement": f"/signatures/{sid}/signe.pdf"}


@app.get("/signatures/{sid}/signe.pdf")
def signe_pdf(sid: str, tenant: str = Depends(tenant_actuel)):
    s = stockage.lire(tenant, sid)
    if not s or not s["signe_cle"]:
        raise HTTPException(404, "PDF signé non archivé.")
    return Response(archive.lire(s["signe_cle"]), media_type="application/pdf")


@app.post("/webhook/documenso")
async def webhook(request: Request, x_documenso_secret: Optional[str] = Header(None)):
    corps = await request.body()
    try:
        ev = fournisseurs.fournisseur().verifier_webhook(corps, x_documenso_secret)
    except PermissionError:
        raise HTTPException(503, "Secret webhook non configuré.")
    except (ValueError, KeyError, TypeError):
        raise HTTPException(401, "Secret ou charge invalide.")
    if stockage.evenement_deja_vu(ev["event_id"]):
        return {"ok": True, "doublon": True}
    s = stockage.lire_par_externe(ev["id_externe"])
    if not s:
        return {"ok": True, "inconnu": True}
    cible = domaine.EVENEMENTS_VERS_STATUT.get(ev["event"])
    if cible is None:
        stockage.ajouter_journal(s["id"], f"événement {ev['event']}")
        return {"ok": True}
    if not domaine.transition_permise(s["statut"], cible):
        stockage.ajouter_journal(s["id"], f"événement {ev['event']} ignoré (état {s['statut']})")
        return {"ok": True, "ignore": True}
    if stockage.transitionner(s["id"], s["statut"], cible, f"webhook {ev['event']}"):
        s = stockage.lire(s["tenant"], s["id"])
        if cible == "signed":
            try:
                s = _archiver_signe(s)
            except Exception as ex:  # noqa: BLE001 — rattrapable via GET /signe
                logger.warning("archivage du PDF signé différé (%s) : %s", s["id"], masque.masquer(str(ex)))
        _memoire(s, _resume(s, {"viewed": "ouverte", "signed": "SIGNÉE par tous", "declined": "REFUSÉE",
                                "cancelled": "annulée", "expired": "expirée"}.get(cible, cible)))
    return {"ok": True}
