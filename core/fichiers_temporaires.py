"""S289 — liens à usage unique pour joindre un fichier à une conversation (pont Telegram).

Le jeton, imprévisible, est la seule preuve : le pont le télécharge sans session.
En mémoire, dix minutes, une lecture.
"""
import os
import re
import secrets
import time
import unicodedata

DUREE = 600
_FICHIERS: dict[str, tuple[float, str, bytes]] = {}
_maintenant = time.monotonic


def _nom_propre(nom: str) -> str:
    nom = unicodedata.normalize("NFKD", nom or "").encode("ascii", "ignore").decode()
    nom = re.sub(r"[^A-Za-z0-9._-]+", "-", nom).strip(".-")
    return nom[-120:] or "fichier"


def _purger() -> None:
    for jeton in [j for j, (fin, _, _) in _FICHIERS.items() if fin <= _maintenant()]:
        del _FICHIERS[jeton]


def deposer(nom: str, contenu: bytes) -> str:
    """Garde le fichier et renvoie son adresse interne."""
    _purger()
    jeton, nom = secrets.token_urlsafe(32), _nom_propre(nom)
    _FICHIERS[jeton] = (_maintenant() + DUREE, nom, contenu)
    base = os.getenv("NOYAU_URL_INTERNE", "http://host.docker.internal:5100").rstrip("/")
    return f"{base}/assistant/fichier-temporaire/{jeton}/{nom}"


def lien_web(url: str) -> str:
    """La même adresse, relative : celle qu'un navigateur peut ouvrir."""
    return url[url.index("/assistant/"):]


def prendre(jeton: str) -> tuple[str, bytes] | None:
    _purger()
    trouve = _FICHIERS.pop(jeton, None)
    return (trouve[1], trouve[2]) if trouve else None
