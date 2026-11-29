"""Client GlitchTip en LECTURE (API Sentry-compatible, formes réelles 6.2.6). Tout ce qui sort
est masqué ici, avant d'atteindre le stockage ou l'assistant. Messages d'erreur fixes
(jamais de jeton ni d'URL)."""
import json
import os
import re
from typing import Optional

import httpx

from masque import masquer, masquer_json

_SLUG = re.compile(r"[a-z0-9][a-z0-9_-]{0,59}")
_ID = re.compile(r"[0-9]{1,18}")
_EVENEMENT_MAX = 20000
_TEXTE_MAX = 300
_ORG_DEFAUT = "workplace"
_NIVEAUX = {"fatal", "error", "warning", "info", "debug"}


def _entier(v) -> int:
    try:
        return max(0, int(v))
    except (TypeError, ValueError):
        return 0


class ErreurGlitchTip(Exception):
    pass


class GlitchTip:
    def __init__(self, url: str, jeton: str, transport: Optional[httpx.BaseTransport] = None,
                 organisation: Optional[str] = None):
        self._url = url.rstrip("/")
        self._org = organisation or os.getenv("GLITCHTIP_ORG", _ORG_DEFAUT)
        if not _SLUG.fullmatch(self._org):
            raise ErreurGlitchTip("organisation invalide")
        self._client = httpx.Client(transport=transport, timeout=10.0,
                                    headers={"Authorization": f"Bearer {jeton}"})

    def close(self) -> None:
        self._client.close()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    def _get(self, chemin: str):
        try:
            r = self._client.get(f"{self._url}{chemin}")
        except httpx.HTTPError:
            raise ErreurGlitchTip("GlitchTip injoignable") from None
        if r.status_code == 404:
            return None
        if r.status_code != 200:
            raise ErreurGlitchTip(f"GlitchTip a répondu {r.status_code}")
        try:
            return r.json()
        except (ValueError, RecursionError):
            raise ErreurGlitchTip("réponse GlitchTip illisible") from None

    def issues(self, app: str) -> list[dict]:
        if not _SLUG.fullmatch(app):
            raise ErreurGlitchTip("nom d'application invalide")
        brut = self._get(f"/api/0/projects/{self._org}/{app}/issues/")
        if brut is None:  # 404 : mauvaise organisation/projet (le « projet inconnu » du spike est un 200 + [])
            raise ErreurGlitchTip("projet GlitchTip introuvable")
        if not isinstance(brut, list):
            raise ErreurGlitchTip("réponse GlitchTip illisible")
        sortie = []
        for i in brut:
            if not isinstance(i, dict):
                continue
            niveau = str(i.get("level", "error"))
            sortie.append({
                "source_id": str(i.get("id", "")),
                "titre": masquer(str(i.get("title") or ""))[:_TEXTE_MAX],
                "culprit": masquer(str(i.get("culprit") or ""))[:_TEXTE_MAX],
                "niveau": niveau if niveau in _NIVEAUX else "error",
                "occurrences": _entier(i.get("count")),
                "utilisateurs": _entier(i.get("userCount")),
                "premier_vu": str(i.get("firstSeen") or ""),
                "dernier_vu": str(i.get("lastSeen") or ""),
            })
        return [s for s in sortie if _ID.fullmatch(s["source_id"])]

    def dernier_evenement(self, source_id: str) -> Optional[dict]:
        if not _ID.fullmatch(str(source_id)):
            raise ErreurGlitchTip("identifiant d'incident invalide")
        ev = self._get(f"/api/0/issues/{source_id}/events/latest/")
        if ev is None:
            return None
        if not isinstance(ev, dict):
            raise ErreurGlitchTip("réponse GlitchTip illisible")
        propre = masquer_json(ev)
        texte = json.dumps(propre)
        if len(texte) > _EVENEMENT_MAX:
            # la borne porte sur la réponse RE-sérialisée (chaque guillemet devient \\") :
            # on réduit l'extrait du JSON déjà masqué jusqu'à tenir
            n = _EVENEMENT_MAX - 200
            while n > 0 and len(json.dumps({"tronque": True, "extrait": texte[:n]})) > _EVENEMENT_MAX:
                n -= max(1, (len(json.dumps({"tronque": True, "extrait": texte[:n]})) - _EVENEMENT_MAX) // 2)
            return {"tronque": True, "extrait": texte[:max(n, 0)]}
        return propre
