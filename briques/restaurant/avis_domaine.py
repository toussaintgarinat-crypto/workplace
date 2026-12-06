"""S282 — lien d'avis Google : règles PURES (aucune I/O).

Honnêteté (règles Google + droit de la consommation) : le lien est proposé à TOUS les clients,
quelle que soit leur note. Aucun filtrage par la note. Le retour privé (commentaire interne)
reste facultatif et ne remplace jamais le lien."""
from __future__ import annotations

from urllib.parse import urlsplit

# Hôtes acceptés pour un lien d'avis Google (page d'avis, fiche Maps, liens courts g.page / goo.gl).
_HOTES = ("google.com", "google.fr", "g.page", "goo.gl", "maps.app.goo.gl", "g.co")
CFG_DEFAUT = {"url": ""}


def url_avis_valide(url) -> str:
    """URL https d'un domaine Google, sans identifiants, ≤ 500 car. ; sinon chaîne vide."""
    u = (url or "").strip() if isinstance(url, str) else ""
    if not u or len(u) > 500:
        return ""
    try:
        p = urlsplit(u)
    except ValueError:
        return ""
    h = (p.hostname or "").lower()
    if p.scheme != "https" or p.username or p.password or not h:
        return ""
    if not any(h == d or h.endswith("." + d) for d in _HOTES):
        return ""
    return u


def normaliser_config(brut: dict | None, base: dict | None = None) -> dict:
    """`url` vide = désactivé. Une valeur invalide est refusée (renvoie la base), jamais d'exception."""
    cfg = {**CFG_DEFAUT, **(base or {})}
    if isinstance(brut, dict) and "url" in brut:
        v = brut["url"]
        if v in ("", None):
            cfg["url"] = ""
        else:
            cfg["url"] = url_avis_valide(v) or cfg["url"]
    return cfg


def proposition(cfg: dict, note: int) -> dict:
    """Ce que voit le client après son avis : le lien est identique pour toutes les notes."""
    url = (cfg or {}).get("url") or ""
    return {"lien_google": url or None, "retour_prive": True}
