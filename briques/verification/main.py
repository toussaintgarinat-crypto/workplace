"""Brique « verification » (port 6300) — vérification par code à usage unique (double vérification).

Service AUTONOME : toute solution (le Cœur pour ses approbations, un CRM, un restaurant…) demande un
code pour un destinataire et un canal (e-mail, SMS via `telephonie`), puis vérifie le code saisi.
Le code n'est jamais renvoyé, jamais stocké en clair (HMAC), jamais journalisé. Essais limités,
usage unique, durée de vie courte, cadence limitée par destinataire. `dry_run` par défaut : rien
ne part (honnête). Volontairement SANS capacité d'assistant : le LLM ne doit pas pouvoir faire
envoyer des codes à des tiers."""
from __future__ import annotations

import hashlib
import logging
import os
import re
import secrets
import time
from typing import Optional

from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field

import canaux
import stockage

logger = logging.getLogger("verification")
app = FastAPI(title="Vérification par code", version="0.1.0")
_cors = [o.strip() for o in os.getenv("CORS_ORIGINS", "*").split(",") if o.strip()] or ["*"]
app.add_middleware(CORSMiddleware, allow_origins=_cors, allow_methods=["*"], allow_headers=["*"])

_EMAIL = re.compile(r"^[^@\s]{1,64}@[^@\s]{1,255}\.[^@\s]{2,}$")
_E164 = re.compile(r"^\+[1-9]\d{7,14}$")


def _int(nom: str, defaut: int) -> int:
    try:
        return int(os.getenv(nom, str(defaut)))
    except ValueError:
        return defaut


def _mode() -> str:
    return "reel" if os.getenv("VERIFICATION_MODE", "dry_run").strip().lower() == "reel" else "dry_run"


def tenant_actuel(x_api_key: Optional[str] = Header(None), authorization: Optional[str] = Header(None)) -> str:
    cles = {k.strip() for k in os.getenv("VERIFICATION_API_KEYS", "").split(",") if k.strip()}
    presentee = x_api_key or (authorization or "").removeprefix("Bearer ").strip() or None
    if cles:
        if presentee not in cles:
            raise HTTPException(401, "Clé API manquante ou invalide (X-API-Key).")
    elif not presentee:
        return "public"
    return hashlib.sha256((presentee or "public").encode()).hexdigest()[:16]


class DemandeEntree(BaseModel):
    canal: str
    destinataire: str
    objet: str = Field(min_length=1, max_length=200)
    reference: str = Field(default="", max_length=120)
    duree_s: int = Field(default=600, ge=60, le=3600)
    essais_max: int = Field(default=3, ge=1, le=10)


class VerifEntree(BaseModel):
    code: str = Field(max_length=16)


def _masque(canal: str, dest: str) -> str:
    if canal == "email":
        u, _, d = dest.partition("@")
        return f"{u[:1]}***@{d}"
    return f"{dest[:3]}*****{dest[-2:]}"


def _autorise(dest: str) -> bool:
    liste = {x.strip().lower() for x in os.getenv("VERIFICATION_DESTINATAIRES_AUTORISES", "").split(",") if x.strip()}
    return not liste or dest.lower() in liste


def _vue(v: dict) -> dict:
    return {"id": v["id"], "canal": v["canal"], "destinataire": _masque(v["canal"], v["destinataire"]),
            "statut": v["statut"], "essais": v["essais"], "essais_max": v["essais_max"],
            "expire_a": v["expire_a"], "envoye": bool(v["envoye"]), "mode": v["mode"],
            "reference": v["reference"]}


stockage.init_db()


@app.get("/sante")
@app.get("/health")
def sante():
    return {"status": "ok", "brique": "verification", "mode": _mode(),
            "canaux": {"email": canaux.email_configure(), "sms": canaux.sms_configure()}}


@app.post("/verifications/demander")
def demander(e: DemandeEntree, tenant: str = Depends(tenant_actuel)):
    canal = e.canal.strip().lower()
    dest = e.destinataire.strip()
    if canal not in ("email", "sms"):
        raise HTTPException(422, "Canal inconnu (email ou sms).")
    if (canal == "email" and not _EMAIL.match(dest)) or (canal == "sms" and not _E164.match(dest)):
        raise HTTPException(422, "Destinataire invalide (e-mail, ou numéro E.164 comme +33612345678).")
    if not _autorise(dest):
        raise HTTPException(403, "Destinataire non autorisé.")
    now = time.time()
    recent = stockage.recentes(tenant, dest, now - 3600)
    if recent and now - recent[0] < _int("VERIFICATION_DELAI_MIN_S", 30):
        raise HTTPException(429, "Trop rapproché : attends quelques secondes avant un nouveau code.")
    if len(recent) >= _int("VERIFICATION_MAX_PAR_HEURE", 5):
        raise HTTPException(429, "Trop de codes demandés pour ce destinataire (limite horaire).")
    mode = _mode()
    if mode == "reel" and not canaux.configure(canal):
        raise HTTPException(503, f"Canal « {canal} » non configuré sur ce serveur.")
    code = f"{secrets.randbelow(10 ** 6):06d}"
    v = stockage.creer(tenant, canal, dest, canaux.une_ligne(e.objet, 120), e.reference, code,
                       e.duree_s, e.essais_max, mode)
    envoye = canaux.envoyer(canal, dest, code, e.objet, e.duree_s) if mode == "reel" else False
    if mode == "reel":
        stockage.marquer_envoye(v["id"], envoye)
        if not envoye:
            raise HTTPException(502, "L'envoi du code a échoué.")
    v = stockage.lire(tenant, v["id"])
    return {**_vue(v), "message": ("Code envoyé." if envoye else "Mode dry_run : rien n'a été envoyé.")}


@app.post("/verifications/{vid}/verifier")
def verifier(vid: str, e: VerifEntree, tenant: str = Depends(tenant_actuel)):
    return stockage.verifier(tenant, vid, e.code)


@app.get("/verifications/{vid}")
def statut(vid: str, tenant: str = Depends(tenant_actuel)):
    v = stockage.lire(tenant, vid)
    if not v:
        raise HTTPException(404, "Vérification introuvable.")
    return _vue(v)
