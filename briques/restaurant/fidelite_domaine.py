"""S280 — fidélité : règles PURES (aucune I/O). Identifiant client, points, code de vérification.

Le client est identifié par un e-mail OU un téléphone (au choix), vérifié par un code à 6 chiffres.
Les points ne sont crédités que sur un paiement CARTE confirmé par le rail (jamais avant)."""
from __future__ import annotations

import hashlib
import hmac
import re
import secrets

CANAUX = ("email", "tel")
CODE_VALIDITE_MIN = 10
CODE_ESSAIS_MAX = 5
_EMAIL = re.compile(r"^[^@\s]{1,64}@[^@\s]{1,120}\.[^@\s]{2,20}$")

CFG_DEFAUT = {"actif": False, "points_par_euro": 1, "seuil_recompense": 100, "recompense": ""}


def normaliser_config(brut: dict | None, base: dict | None = None) -> dict:
    """Réglages valides et bornés ; une valeur illisible garde l'ancienne. Jamais d'exception."""
    cfg = {**CFG_DEFAUT, **(base or {})}
    brut = brut or {}
    if brut.get("actif") is not None:
        cfg["actif"] = bool(brut["actif"])
    for k, lo, hi in (("points_par_euro", 1, 100), ("seuil_recompense", 1, 100_000)):
        if brut.get(k) is not None:
            try:
                cfg[k] = max(lo, min(hi, int(brut[k])))
            except (TypeError, ValueError):
                pass
    if brut.get("recompense") is not None:
        cfg["recompense"] = str(brut["recompense"]).strip()[:120]
    return cfg


def normaliser_identifiant(canal: str, valeur: str) -> str | None:
    """Clé canonique (e-mail en minuscules ; téléphone = chiffres, « + » initial conservé),
    ou None si invalide."""
    v = (valeur or "").strip()
    if canal == "email":
        v = v.lower()
        return v if _EMAIL.match(v) else None
    if canal == "tel":
        plus = "+" if v.startswith("+") else ""
        chiffres = re.sub(r"\D", "", v)
        return plus + chiffres if 8 <= len(chiffres) <= 15 else None
    return None


def points_pour(montant_cents: int, points_par_euro: int) -> int:
    """Points gagnés sur un montant HORS pourboire : `points_par_euro` par euro entier."""
    return max(0, int(montant_cents)) * max(0, int(points_par_euro)) // 100


def recompense_possible(points: int, cfg: dict) -> bool:
    return bool(cfg["recompense"]) and points >= cfg["seuil_recompense"]


def nouveau_code() -> str:
    return f"{secrets.randbelow(1_000_000):06d}"


def hacher_code(code: str, secret: bytes, client_id: str) -> str:
    return hmac.new(secret, f"{client_id}:{code}".encode(), hashlib.sha256).hexdigest()


def masquer(canal: str, identifiant: str) -> str:
    if canal == "email":
        nom, _, dom = identifiant.partition("@")
        return f"{nom[:1]}***@{dom}"
    return identifiant[:3] + "***" + identifiant[-2:]
