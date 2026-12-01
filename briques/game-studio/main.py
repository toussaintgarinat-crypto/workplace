"""Brique game-studio (S257 3b) — PONT EN LECTURE SEULE vers Game Studio (projet indépendant, ~/Desktop/Game-Studio).

Game Studio tourne de son côté (« Lancer Game Studio.command », port 6240) ; cette brique ne le modifie pas,
ne le démarre pas et n'écrit rien chez lui : elle le rend visible à l'assistant (statut, mondes, validation).
Étendre (créer des mondes, lancer le serveur en ligne) = décision à part, avec garde d'approbation.
"""
from __future__ import annotations

import hashlib
import logging
import os
import re
from typing import Optional

import httpx
from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.middleware.cors import CORSMiddleware

logger = logging.getLogger("game-studio")
VERSION = "0.1.0"
STUDIO_URL = os.getenv("GAME_STUDIO_URL", "http://host.docker.internal:6240").rstrip("/")
DELAI_S = float(os.getenv("GAME_STUDIO_DELAI_S", "8"))
# Game Studio n'accepte que les noms d'hôte locaux (garde « Invalid host header ») : on se présente comme local.
ENTETES = {"Host": os.getenv("GAME_STUDIO_HOST", "127.0.0.1:6240")}
_ID = re.compile(r"^[A-Za-z0-9_-]{1,80}$")

app = FastAPI(title="Game Studio — pont lecture seule", version=VERSION)
_cors = [o.strip() for o in os.getenv("CORS_ORIGINS", "*").split(",") if o.strip()] or ["*"]
app.add_middleware(CORSMiddleware, allow_origins=_cors, allow_methods=["*"], allow_headers=["*"])
API_KEYS = {k.strip() for k in os.getenv("API_KEYS", "").split(",") if k.strip()}


def acces(x_api_key: Optional[str] = Header(None), authorization: Optional[str] = Header(None)) -> str:
    presentee = x_api_key or (authorization or "").removeprefix("Bearer ").strip() or None
    if API_KEYS and presentee not in API_KEYS:
        raise HTTPException(401, "Clé API manquante ou invalide (header X-API-Key).")
    return hashlib.sha256((presentee or "public").encode()).hexdigest()[:16]


def _studio(chemin: str):
    try:
        r = httpx.get(f"{STUDIO_URL}{chemin}", timeout=DELAI_S, headers=ENTETES)
    except httpx.HTTPError:
        raise HTTPException(503, "Game Studio injoignable : lance « Lancer Game Studio.command » (port 6240) "
                                 "et vérifie GAME_STUDIO_URL.")
    if r.status_code == 404:
        raise HTTPException(404, "Introuvable chez Game Studio.")
    if r.status_code >= 400:
        raise HTTPException(502, f"Game Studio a répondu {r.status_code}.")
    return r.json()


@app.get("/sante")
def sante():
    """La brique est saine même si Game Studio est éteint (il tourne à part) ; `studio` dit s'il répond."""
    try:
        h = httpx.get(f"{STUDIO_URL}/api/health", timeout=3, headers=ENTETES).json()
        return {"status": "ok", "version": VERSION, "studio": {"joint": True, "version": h.get("version")}}
    except Exception:
        return {"status": "ok", "version": VERSION, "studio": {"joint": False}}


@app.get("/studio/statut")
def statut(_: str = Depends(acces)):
    h = _studio("/api/health")
    return {"joint": True, "version_studio": h.get("version"), "url": STUDIO_URL}


@app.get("/studio/mondes")
def mondes(_: str = Depends(acces)):
    """Liste les univers (mondes) de Game Studio — noms et identifiants, sans le contenu complet."""
    brut = _studio("/api/universes")
    liste = brut if isinstance(brut, list) else brut.get("universes", [])
    return {"mondes": [{k: m[k] for k in ("id", "name", "updated_at", "created_at") if isinstance(m, dict) and k in m}
                       for m in liste]}


@app.get("/studio/mondes/{monde_id}/validation")
def validation(monde_id: str, _: str = Depends(acces)):
    if not _ID.match(monde_id):
        raise HTTPException(422, "Identifiant de monde invalide.")
    return _studio(f"/api/universes/{monde_id}/validation")
