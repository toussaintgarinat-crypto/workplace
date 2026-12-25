"""Appels à l'adaptateur Forge : devis, factures et encaissements vivent là-bas."""
from __future__ import annotations

import os

import httpx
from fastapi import HTTPException


def _base() -> str:
    return os.environ.get("FORGE_ADAPTATEUR_URL", "http://host.docker.internal:5700").rstrip("/")


async def _appel(methode: str, chemin: str, **kw) -> httpx.Response:
    try:
        async with httpx.AsyncClient(timeout=60) as c:
            r = await c.request(methode, _base() + chemin, **kw)
    except httpx.HTTPError:
        raise HTTPException(502, "Forge est injoignable : réessaie dans un instant.")
    if r.status_code >= 400:
        try:
            detail = r.json()["detail"]
        except (ValueError, KeyError, TypeError):
            detail = f"Forge en erreur (HTTP {r.status_code})."
        raise HTTPException(r.status_code if r.status_code in (404, 409, 422) else 502, detail)
    return r


async def devis(did: str) -> dict:
    return (await _appel("GET", f"/facturation/{did}")).json()
