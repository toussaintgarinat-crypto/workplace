"""Géocodage d'adresses (France) via la Base Adresse Nationale (api-adresse.data.gouv.fr).

Service public, sans clé. SEUL le texte de l'adresse y est envoyé (jamais le nom, le
téléphone ni le contenu de la commande). Fail-closed : si le service est injoignable ou si
l'adresse n'est pas reconnue avec assez de certitude, on ne devine rien — l'appelant refuse
la livraison (le client peut choisir « à emporter »).

`GEOCODAGE_URL` permet de pointer un autre service compatible BAN (ex. instance interne)."""
from __future__ import annotations

import os

import httpx

_TIMEOUT = 5.0
SCORE_MIN = 0.5


class GeocodageIndisponible(Exception):
    """Le service de géocodage ne répond pas (réseau, 5xx) — distinct d'une adresse inconnue."""


def _base() -> str:
    return os.getenv("GEOCODAGE_URL", "https://api-adresse.data.gouv.fr").rstrip("/")


def geocoder(adresse: str) -> dict | None:
    """{lat, lon, label, score} pour la meilleure correspondance, None si adresse inconnue /
    trop imprécise. Lève GeocodageIndisponible si le service est injoignable."""
    q = " ".join(str(adresse or "").split())[:200]
    if len(q) < 5:
        return None
    try:
        with httpx.Client(timeout=_TIMEOUT) as cl:
            r = cl.get(f"{_base()}/search/", params={"q": q, "limit": 1})
        if r.status_code >= 500:
            raise GeocodageIndisponible(f"HTTP {r.status_code}")
        if r.status_code != 200:
            return None
        feats = r.json().get("features") or []
    except (httpx.HTTPError, ValueError) as e:
        raise GeocodageIndisponible(str(e)) from e
    if not feats:
        return None
    f = feats[0]
    p = f.get("properties") or {}
    try:
        lon, lat = f["geometry"]["coordinates"][:2]
        score = float(p.get("score", 0))
    except (KeyError, TypeError, ValueError):
        return None
    if score < SCORE_MIN:
        return None
    return {"lat": float(lat), "lon": float(lon), "label": p.get("label") or q, "score": score}
