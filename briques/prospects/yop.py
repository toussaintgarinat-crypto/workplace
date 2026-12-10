"""Lecture des demandes du site YOP (Worker Cloudflare, GET /api/dossiers).

Workplace est PRIVÉ (mesh) : c'est lui qui va chercher les demandes, le site ne l'appelle jamais.
L'accès est protégé par un jeton partagé (YOP_TOKEN côté Workplace, WORKPLACE_TOKEN côté Worker)."""
from __future__ import annotations

import os

import httpx

LOT_MAX = 20  # borne le coût LLM d'une synchronisation


class SiteIndisponible(Exception):
    pass


def configure() -> bool:
    return bool(os.getenv("YOP_URL", "").strip() and os.getenv("YOP_TOKEN", "").strip())


def recuperer(apres_id: int, client: httpx.Client | None = None) -> list[dict]:
    url = os.getenv("YOP_URL", "").strip().rstrip("/") + "/api/dossiers"
    try:
        r = (client or httpx).get(url, params={"apres_id": apres_id, "limite": LOT_MAX},
                                  headers={"X-Workplace-Token": os.getenv("YOP_TOKEN", "")}, timeout=20)
    except httpx.HTTPError as e:
        raise SiteIndisponible(f"Site injoignable ({type(e).__name__}).") from None
    if r.status_code != 200:
        raise SiteIndisponible(f"Site : HTTP {r.status_code}.")
    try:
        lot = r.json()["dossiers"]
    except (ValueError, KeyError, TypeError):
        raise SiteIndisponible("Réponse du site illisible.") from None
    if not isinstance(lot, list):
        raise SiteIndisponible("Réponse du site illisible.")
    return [d for d in lot if isinstance(d, dict) and isinstance(d.get("id"), int)][:LOT_MAX]


def identifiants_presents(client: httpx.Client | None = None) -> set[int]:
    """Numéros des demandes ENCORE présentes sur le site (GET /api/dossiers/ids). Sert à l'effacement : une demande
    supprimée du site doit disparaître ici aussi. Lève SiteIndisponible si la liste est absente, illisible ou
    incomplète — on n'efface jamais sur une liste dont on n'est pas sûr."""
    url = os.getenv("YOP_URL", "").strip().rstrip("/") + "/api/dossiers/ids"
    try:
        r = (client or httpx).get(url, headers={"X-Workplace-Token": os.getenv("YOP_TOKEN", "")}, timeout=20)
    except httpx.HTTPError as e:
        raise SiteIndisponible(f"Site injoignable ({type(e).__name__}).") from None
    if r.status_code != 200:
        raise SiteIndisponible(f"Site : HTTP {r.status_code}.")
    try:
        data = r.json()
        ids, complet = data["ids"], data["complet"]
    except (ValueError, KeyError, TypeError):
        raise SiteIndisponible("Réponse du site illisible.") from None
    if complet is not True or not isinstance(ids, list) or not all(isinstance(i, int) and not isinstance(i, bool) for i in ids):
        raise SiteIndisponible("Liste des demandes du site incomplète ou illisible : aucun effacement.")
    return set(ids)
