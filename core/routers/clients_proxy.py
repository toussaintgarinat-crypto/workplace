"""Proxy « clients » du Cœur (S288) : l'onglet « Clients » d'une entreprise.

La page de gestion de la brique est servie sous `/clients-app/e/{venture_id}/` ; la clé de la
brique et `X-Entreprise` sont posés ICI, à partir du chemin. Les en-têtes du navigateur sont
ignorés. Même motif que `mail_proxy.py` (session obligatoire, posée dans `main.py`).
"""
from __future__ import annotations

import re

import httpx
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, Response

import auth
import orchestrateur
import outils_communs
from etat import registre

router = APIRouter()

_TIMEOUT = 90.0  # émettre une facture et l'envoyer peut prendre du temps
_ID = re.compile(r"^[\w-]{1,64}$")


@router.api_route("/clients-app/e/{venture_id}/{chemin:path}", methods=["GET", "POST", "DELETE"])
async def clients_proxy(venture_id: str, chemin: str, request: Request):
    if not _ID.match(venture_id):
        raise HTTPException(404, "Entreprise inconnue.")
    if request.method != "GET":  # émet des factures : une autre origine, même voisine, est refusée
        auth.verifier_anti_csrf(request)
    entetes = {**outils_communs._entetes_brique("clients"), "X-Entreprise": venture_id}
    if request.headers.get("content-type"):
        entetes["Content-Type"] = request.headers["content-type"]
    base = orchestrateur._brique_base(registre, "clients")
    async with httpx.AsyncClient(timeout=_TIMEOUT) as client:
        r = await client.request(request.method, f"{base}/{chemin}", params=request.query_params,
                                 headers=entetes, content=await request.body() or None)
    if not chemin and r.status_code == 200:
        prefixe = f"/clients-app/e/{venture_id}"
        script = f"<script>window.CLIENTS_API_BASE='{prefixe}';window.CLIENTS_VENTURE='{venture_id}';</script>"
        return HTMLResponse(r.text.replace("</head>", script + "</head>", 1))
    return Response(content=r.content, status_code=r.status_code,
                    media_type=r.headers.get("content-type"))
