"""Appels à l'adaptateur Forge : devis, factures et encaissements vivent là-bas."""
from __future__ import annotations

import json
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


async def creer_facture(venture_id: str, client: str, email: str, adresse: str, libelle: str,
                        parts: dict[str, int]) -> dict:
    """Facture brouillon : une ligne par taux, au montant HT de la part."""
    utiles = {t: v for t, v in parts.items() if v} or parts
    lignes = [{"description": libelle + (f" (TVA {t} %)" if len(utiles) > 1 else ""), "quantite": 1,
               "prix_unitaire": v / 100, "tva": float(t)} for t, v in utiles.items()]
    d = (await _appel("POST", "/facturation", json={
        "type": "facture", "client": client, "email": email, "adresse_client": adresse,
        "venture_id": venture_id, "lignes": lignes})).json()
    return {"id": d["id"], "numero": d["numero"], "ttc_cents": round((d.get("montant_ttc") or 0) * 100)}


async def emettre(fid: str) -> None:
    await _appel("POST", f"/facturation/{fid}/statut", json={"statut": "envoyée"})


async def envoyer(fid: str) -> str:
    return (await _appel("POST", f"/facturation/{fid}/envoyer")).json().get("envoye_a") or ""


async def payer(fid: str, jour: str) -> None:
    await _appel("POST", f"/facturation/{fid}/statut", json={"statut": "payée", "date_paiement": jour})


async def pdf(fid: str) -> bytes:
    return (await _appel("GET", f"/facturation/{fid}/pdf")).content


async def document(fid: str) -> dict:
    return (await _appel("GET", f"/facturation/{fid}")).json()


async def emetteur(venture_id: str) -> dict:
    """Identité d'émetteur du jour : {emetteur, manquants}."""
    return (await _appel("GET", f"/gestion/ventures/{venture_id}/emetteur")).json()


async def tva(venture_id: str) -> dict:
    return (await _appel("GET", "/gestion/tva/suivi", params={"ventureId": venture_id})).json()


async def brouillon(venture_id: str, client: str, ttc_cents: int, libelle: str) -> dict | None:
    """Le brouillon déjà créé pour ce libellé, si la réponse de sa création s'est perdue."""
    r = await _appel("GET", "/facturation",
                     params={"type": "facture", "statut": "brouillon", "venture_id": venture_id})
    for d in r.json().get("documents", []):
        if d.get("client") != client or round((d.get("montant_ttc") or 0) * 100) != ttc_cents:
            continue
        lignes = (await document(d["id"])).get("lignes") or []
        lignes = json.loads(lignes) if isinstance(lignes, str) else lignes
        if any(str(l.get("description", "")).startswith(libelle) for l in lignes):
            return {"id": d["id"], "numero": d["numero"], "ttc_cents": ttc_cents}
    return None


async def devis_de(venture_id: str) -> list[dict]:
    r = await _appel("GET", "/facturation", params={"type": "devis", "venture_id": venture_id})
    return r.json().get("documents", [])
