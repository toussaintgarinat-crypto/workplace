"""Relais vers la brique badgeuse (S291). Serveur à serveur : le téléphone ne lui parle jamais.
Absente ou en panne, la table marche comme avant."""
from __future__ import annotations

import os

import httpx

_TIMEOUT = 3.0


class BadgeIndisponible(Exception):
    pass


class BadgeRefus(Exception):
    def __init__(self, statut: int, detail: str):
        super().__init__(detail)
        self.statut, self.detail = statut, detail


def configure() -> bool:
    return bool(os.getenv("BADGEUSE_URL", "").strip() and os.getenv("BADGEUSE_API_KEY", "").strip())


def _appel(methode: str, chemin: str, corps: dict | None = None, jeton: str | None = None) -> dict:
    if not configure():
        raise BadgeIndisponible()
    h = {"X-API-Key": os.environ["BADGEUSE_API_KEY"].strip()}
    if jeton:
        h["X-Badge"] = jeton
    try:
        with httpx.Client(timeout=_TIMEOUT) as cl:
            r = cl.request(methode, os.environ["BADGEUSE_URL"].strip().rstrip("/") + chemin, json=corps, headers=h)
        # Seuls les refus destinés à la personne passent ; une clé refusée est une panne chez nous.
        if r.status_code in (401, 403, 409, 422, 429) and not (r.status_code == 401 and not jeton):
            detail = r.json().get("detail")
            raise BadgeRefus(r.status_code, detail if isinstance(detail, str) else "Saisie invalide.")
        r.raise_for_status()
        return r.json()
    except (httpx.HTTPError, ValueError) as e:
        raise BadgeIndisponible() from e


def demander_code(email: str, nom: str, accepte: bool) -> None:
    _appel("POST", "/api/codes", {"email": email, "nom": nom, "accepte": accepte})


def verifier(email: str, code: str) -> dict:
    return _appel("POST", "/api/codes/verifier", {"email": email, "code": code})


def passage(jeton: str, lieu: str, repere: str) -> dict:
    return _appel("POST", "/api/passages", {"lieu": lieu, "repere": repere}, jeton)["profil"]


def effacer_badge(jeton: str) -> None:
    _appel("DELETE", "/api/badge", jeton=jeton)
