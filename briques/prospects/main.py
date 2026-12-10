"""Brique « prospects » (port 6310) — du formulaire du site au dossier de cadrage.

Une demande de prospect (texte libre) est analysée par un LLM (route Gateway `prospects/analyse`,
sans données personnelles) et devient un DOSSIER : réponses du questionnaire d'App Builder, chacune
marquée déclarée / déduite / inconnue, plus les questions de cadrage et un brouillon d'e-mail.
Rien n'est construit ni envoyé ici : un dossier passe à `valide` (acompte reçu OU décision humaine)
avant toute prise en charge. Volontairement SANS capacité d'assistant : le LLM de l'assistant ne doit
pas pouvoir déclencher l'analyse ni la validation à la place de l'humain."""
from __future__ import annotations

import hashlib
import logging
import os
from typing import Optional

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Response
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field

import analyse
import cadrage
import stockage
import yop

logger = logging.getLogger("prospects")
app = FastAPI(title="Dossiers prospects", version="0.1.0")
# App Builder (brique app-builder, 6320) appelle cette brique depuis le navigateur ; un autre hôte (mesh) → CORS_ORIGINS.
CORS_PAR_DEFAUT = ["http://localhost", "http://localhost:6320", "http://127.0.0.1:6320"]
_cors = [o.strip() for o in os.getenv("CORS_ORIGINS", "").split(",") if o.strip()]
app.add_middleware(CORSMiddleware, allow_origins=_cors or CORS_PAR_DEFAUT, allow_methods=["*"], allow_headers=["*"])


def tenant_actuel(x_api_key: Optional[str] = Header(None), authorization: Optional[str] = Header(None)) -> str:
    cles = {k.strip() for k in os.getenv("PROSPECTS_API_KEYS", "").split(",") if k.strip()}
    presentee = x_api_key or (authorization or "").removeprefix("Bearer ").strip() or None
    if cles:
        if presentee not in cles:
            raise HTTPException(401, "Clé API manquante ou invalide (X-API-Key).")
    elif not presentee:
        return "public"
    return hashlib.sha256((presentee or "public").encode()).hexdigest()[:16]


class AnalyseEntree(BaseModel):
    source: str = Field(default="manuel", max_length=40)
    source_id: str = Field(min_length=1, max_length=80)
    texte: str = Field(min_length=1, max_length=8000)
    nom: str = Field(default="", max_length=120)        # sert UNIQUEMENT à l'anonymisation, jamais stocké
    societe: str = Field(default="", max_length=160)    # idem
    service: str = Field(default="", max_length=80)
    taille: str = Field(default="", max_length=80)
    budget: str = Field(default="", max_length=80)
    delai: str = Field(default="", max_length=80)
    sensibilite: str = Field(default="", max_length=60)
    forcer: bool = False


class ValidationEntree(BaseModel):
    motif: str = Field(pattern="^(manuel|acompte)$")
    note: str = Field(default="", max_length=300)


stockage.init_db()


def _analyser_et_stocker(tenant: str, e: AnalyseEntree) -> dict:
    existant = stockage.trouver_source(tenant, e.source, e.source_id)
    if existant and not e.forcer:
        return existant
    if existant and existant["statut"] == "valide":
        raise HTTPException(409, "Dossier déjà validé : on ne le ré-analyse pas.")
    indications = {"service": e.service, "taille de la structure": e.taille,
                   "budget indicatif": e.budget, "délai souhaité": e.delai}
    d = analyse.analyser(e.texte, nom=e.nom, societe=e.societe, indications=indications,
                         sensibilite=e.sensibilite)
    return stockage.enregistrer(tenant, e.source, e.source_id, d)


@app.get("/sante")
@app.get("/health")
def sante():
    return {"status": "ok", "brique": "prospects", "modele": os.getenv("PROSPECTS_LLM_MODEL", "prospects/analyse"),
            "site_configure": yop.configure(), "questions": len(analyse.charger_schema())}


@app.post("/analyser")
def analyser(e: AnalyseEntree, tenant: str = Depends(tenant_actuel)):
    return _analyser_et_stocker(tenant, e)


@app.post("/synchroniser")
def synchroniser(tenant: str = Depends(tenant_actuel)):
    """Va chercher les nouvelles demandes du site (au plus un lot), les analyse, mémorise le curseur."""
    if not yop.configure():
        raise HTTPException(503, "Site non configuré (YOP_URL et YOP_TOKEN).")
    curseur = int(stockage.meta_lire(tenant, "yop_dernier_id", "0") or 0)
    try:
        lot = yop.recuperer(curseur)
    except yop.SiteIndisponible as err:
        raise HTTPException(502, str(err))
    traites, derniers = [], curseur
    for p in sorted(lot, key=lambda x: x["id"]):
        dossier = _analyser_et_stocker(tenant, AnalyseEntree(
            source="yop", source_id=str(p["id"]), texte=str(p.get("context") or "")[:8000] or "(vide)",
            nom=str(p.get("name") or "")[:120], societe=str(p.get("company") or "")[:160],
            service=str(p.get("service") or "")[:80], taille=str(p.get("size") or "")[:80],
            budget=str(p.get("budget") or "")[:80], delai=str(p.get("delay") or "")[:80],
            sensibilite=str(p.get("sensitivity") or "")[:60]))
        derniers = max(derniers, p["id"])
        traites.append({"id": dossier["id"], "source_id": dossier["source_id"], "statut": dossier["statut"]})
    stockage.meta_ecrire(tenant, "yop_dernier_id", str(derniers))
    return {"traites": traites, "curseur": derniers, "reste_peut_etre": len(lot) >= yop.LOT_MAX}


@app.post("/purger")
def purger(a_blanc: bool = False, forcer: bool = False, tenant: str = Depends(tenant_actuel)):
    """Droit à l'effacement : supprime ICI les dossiers dont la demande a été supprimée du site.
    Garde-fous : refus si le site est injoignable ou sa liste incomplète ; refus (409) si la purge viderait la liste
    du site ou supprimerait plus de la moitié des dossiers — sauf `forcer=true` ; `a_blanc=true` montre sans supprimer."""
    if not yop.configure():
        raise HTTPException(503, "Site non configuré (YOP_URL et YOP_TOKEN).")
    try:
        presents = yop.identifiants_presents()
    except yop.SiteIndisponible as err:
        raise HTTPException(502, str(err))
    locaux = stockage.lister_source(tenant, "yop")
    a_supprimer = [(did, sid) for did, sid in locaux if sid.isdigit() and int(sid) not in presents]
    if not forcer and a_supprimer and (not presents or (len(locaux) > 2 and len(a_supprimer) * 2 > len(locaux))):
        raise HTTPException(409, f"{len(a_supprimer)} dossier(s) sur {len(locaux)} seraient supprimés : "
                                 "volume anormal, rien n'est effacé (refaire avec forcer=true si c'est voulu).")
    if not a_blanc:
        for did, _ in a_supprimer:
            stockage.supprimer(tenant, did)
    return {"a_blanc": a_blanc, "supprimes": len(a_supprimer), "source_ids": sorted(sid for _, sid in a_supprimer),
            "restants": len(locaux) - (0 if a_blanc else len(a_supprimer))}


@app.get("/dossiers")
def dossiers(statut: Optional[str] = None, limite: int = Query(50, ge=1, le=200), tenant: str = Depends(tenant_actuel)):
    return {"dossiers": stockage.lister(tenant, statut, limite)}


@app.get("/dossiers/{did}")
def dossier(did: str, tenant: str = Depends(tenant_actuel)):
    d = stockage.lire(tenant, did)
    if not d:
        raise HTTPException(404, "Dossier introuvable.")
    return d


def _dossier_valide(tenant: str, did: str) -> dict:
    d = stockage.lire(tenant, did)
    if not d:
        raise HTTPException(404, "Dossier introuvable.")
    if d["statut"] != "valide":
        raise HTTPException(409, "Le paquet de cadrage n'existe que pour un dossier validé (acompte ou décision humaine).")
    return d


@app.get("/dossiers/{did}/cadrage.md")
def cadrage_md(did: str, tenant: str = Depends(tenant_actuel)):
    """Paquet de cadrage d'un dossier VALIDÉ, en Markdown. Déterministe : aucun LLM, aucune donnée de contact."""
    titre, md = cadrage.construire_markdown(_dossier_valide(tenant, did), analyse.charger_schema())
    return Response(md, media_type="text/markdown; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="cadrage-{did[:8]}.md"'})


@app.get("/dossiers/{did}/cadrage.pdf")
def cadrage_pdf(did: str, tenant: str = Depends(tenant_actuel)):
    """Même paquet en PDF, rendu par la brique `export`. 502 si elle est indisponible (le .md reste disponible)."""
    titre, md = cadrage.construire_markdown(_dossier_valide(tenant, did), analyse.charger_schema())
    try:
        pdf = cadrage.rendre_pdf(titre, md)
    except cadrage.ExportIndisponible as err:
        raise HTTPException(502, f"{err} Le Markdown reste disponible.")
    return Response(pdf, media_type="application/pdf",
                    headers={"Content-Disposition": f'attachment; filename="cadrage-{did[:8]}.pdf"'})


@app.post("/dossiers/{did}/valider")
def valider(did: str, e: ValidationEntree, tenant: str = Depends(tenant_actuel)):
    """Porte de prise en charge : acompte reçu ou décision humaine. Sans elle, rien n'est construit."""
    if not stockage.lire(tenant, did):
        raise HTTPException(404, "Dossier introuvable.")
    d = stockage.valider(tenant, did, e.motif, e.note)
    if d is None:
        raise HTTPException(409, "Dossier déjà validé ou dans un état non validable.")
    return d
