"""Badgeuse — QUI est là. Un profil (prénom ou surnom, e-mail vérifié), un badge (le téléphone
reconnu) et des passages. Ne connaît ni les commandes ni les points : les applications clientes
l'appellent de serveur à serveur avec leur clé, et ne voient que leurs propres passages."""
from __future__ import annotations

import hmac
import os
import re
import time
from collections import deque
from typing import Optional

import httpx
from fastapi import Depends, FastAPI, Header, HTTPException
from pydantic import BaseModel, Field

import stockage

VERSION = "0.1.0"
app = FastAPI(title="Badgeuse", version=VERSION)
stockage.initialiser()

# Une seule adresse : « , ; < > » feraient partir le message vers d'autres destinataires.
_EMAIL = re.compile(r'^[^@\s,;<>"]{1,64}@[^@\s,;<>"]{1,120}\.[^@\s,;<>"]{2,20}$')
PLAFOND_ENVOIS = 60   # codes par 10 min, toutes adresses confondues
_DEMANDES: dict[str, deque] = {}


def application(x_api_key: Optional[str] = Header(None)) -> str:
    """Nom de l'application appelante. BADGEUSE_KEYS="restaurant:<clé>,…" ; vide = fermé."""
    cles = [p.split(":", 1) for p in os.getenv("BADGEUSE_KEYS", "").split(",") if ":" in p]
    if not cles:
        raise HTTPException(503, "Badgeuse non configurée (BADGEUSE_KEYS).")
    for nom, cle in cles:
        if x_api_key and cle.strip() and hmac.compare_digest(x_api_key.encode(), cle.strip().encode()):
            return nom.strip()
    raise HTTPException(401, "Clé d'application invalide.")


def envoyer_mail(vers: str, sujet: str, corps: str) -> bool:
    """Vrai seulement si la brique mail a réellement envoyé (un envoi simulé ne compte pas)."""
    url = os.getenv("MAIL_URL", "").strip().rstrip("/")
    if not url:
        return False
    cle = os.getenv("MAIL_API_KEY") or os.getenv("MAIL_KEY") or ""
    try:
        r = httpx.post(f"{url}/mail/envoyer", headers={"X-API-Key": cle},
                       json={"a": vers, "sujet": sujet, "corps": corps}, timeout=10)
        r.raise_for_status()
        j = r.json()
        return bool(j.get("envoye")) and j.get("mode") == "reel"
    except (httpx.HTTPError, ValueError):
        return False


class DemandeCode(BaseModel):
    email: str = Field(max_length=200)
    nom: str = Field(max_length=40)
    accepte: bool = False


class Verification(BaseModel):
    email: str = Field(max_length=200)
    code: str = Field(max_length=12)


class Passage(BaseModel):
    lieu: str = Field(min_length=1, max_length=80)
    repere: str = Field("", max_length=80)


def profil(x_badge: Optional[str] = Header(None), _app: str = Depends(application)) -> dict:
    p = stockage.profil_du_badge(x_badge) if x_badge else None
    if not p:
        raise HTTPException(401, "Badge inconnu.")
    return p


@app.get("/sante")
def sante():
    return {"ok": True, "brique": "badgeuse", "version": VERSION}


@app.post("/api/codes", status_code=202)
def demander_code(corps: DemandeCode, _app: str = Depends(application)):
    email, nom = corps.email.strip().lower(), " ".join(corps.nom.split())
    if not corps.accepte:
        raise HTTPException(409, "Vous devez accepter que votre profil soit conservé.")
    if not _EMAIL.match(email) or not nom:
        raise HTTPException(422, "Prénom ou e-mail invalide.")
    maintenant = time.time()
    files = [(_DEMANDES.setdefault(email, deque()), 3), (_DEMANDES.setdefault("", deque()), PLAFOND_ENVOIS)]
    for d, maxi in files:
        while d and d[0] < maintenant - 600:
            d.popleft()
        if len(d) >= maxi:
            raise HTTPException(429, "Trop de demandes. Réessayez dans quelques minutes.")
    for d, _ in files:
        d.append(maintenant)
    code = stockage.preparer_code(email, nom)
    if not envoyer_mail(email, "Votre code de badge",
                        f"Votre code de badge est {code} (valable {stockage.CODE_VALIDITE_MIN} min)."):
        stockage.annuler_code(email)
        raise HTTPException(503, "Impossible d'envoyer le code par e-mail pour le moment.")
    return {"envoye": True}


@app.post("/api/codes/verifier")
def verifier(corps: Verification, _app: str = Depends(application)):
    res = stockage.verifier_code(corps.email.strip().lower(), corps.code)
    if not res:
        raise HTTPException(403, "Code incorrect ou expiré.")
    return {"badge": res[0], "profil": res[1]}


@app.get("/api/moi")
def moi(p: dict = Depends(profil)):
    return {"profil": p}


@app.post("/api/passages")
def passer(corps: Passage, p: dict = Depends(profil), app_: str = Depends(application)):
    stockage.noter_passage(p["id"], app_, corps.lieu, corps.repere)
    return {"profil": p}


@app.get("/api/moi/passages")
def mes_passages(p: dict = Depends(profil), app_: str = Depends(application)):
    return {"passages": stockage.passages(p["id"], app_)}


@app.delete("/api/badge")
def revoquer(x_badge: Optional[str] = Header(None), _p: dict = Depends(profil)):
    stockage.revoquer_badge(x_badge)
    return {"revoque": True}


@app.delete("/api/moi")
def effacer(p: dict = Depends(profil)):
    stockage.effacer_profil(p["id"])
    return {"efface": True}
