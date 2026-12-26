"""Relais vers la brique badgeuse (S291). Serveur à serveur : le téléphone ne lui parle jamais.
Absente ou en panne, la table marche comme avant."""
from __future__ import annotations

import os

import httpx

_TIMEOUT = 3.0
_TIMEOUT_CODE = 15.0   # l'envoi du code attend la boîte mail (10 s côté badgeuse)


class BadgeIndisponible(Exception):
    pass


class BadgeRefus(Exception):
    def __init__(self, statut: int, detail: str):
        super().__init__(detail)
        self.statut, self.detail = statut, detail


def configure() -> bool:
    return bool(os.getenv("BADGEUSE_URL", "").strip() and os.getenv("BADGEUSE_API_KEY", "").strip())


def _appel(methode: str, chemin: str, corps: dict | None = None, jeton: str | None = None,
           delai: float = _TIMEOUT) -> dict:
    if not configure():
        raise BadgeIndisponible()
    h = {"X-API-Key": os.environ["BADGEUSE_API_KEY"].strip()}
    if jeton:
        h["X-Badge"] = jeton
    try:
        with httpx.Client(timeout=delai) as cl:
            r = cl.request(methode, os.environ["BADGEUSE_URL"].strip().rstrip("/") + chemin, json=corps, headers=h)
        # Seuls les refus destinés à la personne passent ; une clé refusée est une panne chez nous.
        detail = r.json().get("detail") if r.status_code >= 400 else None
        if r.status_code in (403, 409, 422, 429) or (r.status_code == 401 and detail == "Badge inconnu."):
            raise BadgeRefus(r.status_code, detail if isinstance(detail, str) else "Saisie invalide.")
        r.raise_for_status()
        return r.json()
    except (httpx.HTTPError, ValueError) as e:
        raise BadgeIndisponible() from e


def demander_code(email: str, nom: str, accepte: bool) -> None:
    _appel("POST", "/api/codes", {"email": email, "nom": nom, "accepte": accepte},
           delai=_TIMEOUT_CODE)


def verifier(email: str, code: str) -> dict:
    return _appel("POST", "/api/codes/verifier", {"email": email, "code": code})


def passage(jeton: str, lieu: str, repere: str) -> dict:
    return _appel("POST", "/api/passages", {"lieu": lieu, "repere": repere}, jeton)["profil"]


def effacer_badge(jeton: str) -> None:
    _appel("DELETE", "/api/badge", jeton=jeton)


def moi(jeton: str) -> dict:
    """Ce que la personne peut voir : son profil et ses passages chez cette application."""
    return {**_appel("GET", "/api/moi", jeton=jeton), **_appel("GET", "/api/moi/passages", jeton=jeton)}


def effacer_profil(jeton: str) -> None:
    _appel("DELETE", "/api/moi", jeton=jeton)
