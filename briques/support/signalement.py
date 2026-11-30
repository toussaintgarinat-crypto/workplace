"""Signalement public d'un problème (S249b) : validation stricte, masquage, limite de débit.

Tout le texte reçu est une DONNÉE d'un tiers : masqué à l'entrée, stocké tel quel (jamais interprété),
balisé `<donnee_externe>` à la lecture par l'assistant (diagnostic.py).
"""
import re
import secrets
import threading
import time
from collections import deque
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field

from masque import masquer

TAILLE_CORPS_MAX = 8192
UTILISATEUR_MIN = 16  # identifiant opaque non devinable exigé pour LIRE les réponses
_RE_UTILISATEUR = re.compile(r"[A-Za-z0-9_-]{1,64}")
_RE_VERSION = re.compile(r"[A-Za-z0-9._+-]{1,32}")


class Signalement(BaseModel):
    model_config = ConfigDict(extra="forbid")
    app: str = Field(..., max_length=60)
    cle: str = Field(..., max_length=128)
    consentement: bool
    commentaire: str = Field("", max_length=2000)
    url: str = Field("", max_length=500)
    erreur_recente: str = Field("", max_length=1000)
    utilisateur: str = Field("", max_length=64)
    version: str = Field("", max_length=32)


def cles_publiques(brut: str) -> dict[str, str]:
    """`SUPPORT_SIGNAL_KEYS="app:cle,app2:cle2"` -> {app: cle}. Entrée mal formée ignorée."""
    out = {}
    for part in brut.split(","):
        app, sep, cle = part.strip().partition(":")
        if sep and app and cle:
            out[app] = cle
    return out


def cle_valide(app: str, cle: str, attendues: dict[str, str]) -> bool:
    """Temps constant ; une app inconnue est comparée à un leurre (pas d'oracle sur les apps)."""
    attendue = attendues.get(app, "")
    ok = secrets.compare_digest(cle.encode(), (attendue or "\0leurre").encode())
    return ok and bool(attendue)


def chemin_seul(url: str) -> str:
    """Chemin de l'URL uniquement : requête et fragment (jetons possibles) sont jetés."""
    try:
        p = urlsplit(url)
    except ValueError:
        return ""
    return masquer(p.path)[:200]


def nettoyer(s: Signalement) -> dict:
    """Champs prêts à stocker : masqués, bornés, identifiants réduits à un motif sûr."""
    return {
        "commentaire": masquer(s.commentaire.strip())[:2000],
        "erreur_recente": masquer(s.erreur_recente.strip())[:300],
        "chemin": chemin_seul(s.url),
        "utilisateur": s.utilisateur if _RE_UTILISATEUR.fullmatch(s.utilisateur) else "",
        "version": s.version if _RE_VERSION.fullmatch(s.version) else "",
    }


class LimiteDebit:
    """Fenêtre glissante en mémoire : `maxi` événements par `fenetre` secondes et par clé."""

    def __init__(self, maxi: int, fenetre: float, horloge=time.monotonic, cles_max: int = 5000):
        self.maxi, self.fenetre, self._h, self._cles_max = maxi, fenetre, horloge, cles_max
        self._v: dict[str, deque] = {}
        self._purge_a = 0.0
        self._verrou = threading.Lock()

    def autoriser(self, cle: str) -> bool:
        maintenant = self._h()
        with self._verrou:
            if len(self._v) > self._cles_max and maintenant - self._purge_a > 30:
                self._purge_a = maintenant  # purge au plus toutes les 30 s (pas de balayage à chaque appel)
                for k in [k for k, d in self._v.items() if not d or maintenant - d[-1] > self.fenetre]:
                    del self._v[k]
                if len(self._v) > self._cles_max:  # borne dure : on évince les plus anciennes
                    for k in sorted(self._v, key=lambda c: self._v[c][-1] if self._v[c] else 0)[:len(self._v) - self._cles_max]:
                        del self._v[k]
            d = self._v.setdefault(cle, deque())
            while d and maintenant - d[0] > self.fenetre:
                d.popleft()
            if len(d) >= self.maxi:
                return False
            d.append(maintenant)
            return True
