"""Vues « rue » 360° du jumeau, depuis Panoramax (images de rue LIBRES, type Street View).

Panoramax = commun numérique ouvert (IGN, OpenStreetMap France…). API STAC publique, sans clé :
  GET https://api.panoramax.xyz/api/search?bbox=lon_min,lat_min,lon_max,lat_max&limit=N
Les images (`assets.sd` 2048 px, `assets.hd`) sont servies avec CORS ouvert : le navigateur les
charge DIRECTEMENT, ce module ne fait que dire OÙ elles sont dans le repère du jumeau.

Licence des images : celle de chaque photo (CC-BY-SA-4.0 constatée sur le Capitole) → attribution au
producteur + partage à l'identique. Elle est renvoyée avec chaque vue, jamais supposée.
Honnêteté : on ne trouve des vues que là où des contributeurs ont roulé ; ailleurs, liste vide.
"""
from __future__ import annotations

from typing import Optional

import httpx

import ville

API = "https://api.panoramax.xyz/api/search"
CELLULE_M = 6.0              # une seule vue par cellule de 6 m (il y en a des centaines côte à côte)
MAX_VUES = 600
TIMEOUT_S = 60.0
ATTRIBUTION = "Images de rue © contributeurs Panoramax (licence indiquée sur chaque vue, souvent CC-BY-SA-4.0)"


class ErreurPanoramax(RuntimeError):
    pass


def _bbox_wgs(zone: dict) -> str:
    lon0, lat0 = ville._WGS.transform(zone["x0"], zone["y0"])
    lon1, lat1 = ville._WGS.transform(zone["x1"], zone["y1"])
    return f"{min(lon0, lon1)},{min(lat0, lat1)},{max(lon0, lon1)},{max(lat0, lat1)}"


def _en_vue(f: dict, zone: dict) -> Optional[dict]:
    try:
        lon, lat = f["geometry"]["coordinates"][:2]
        x_l93, y_l93 = ville._L93.transform(lon, lat)
        cx, cy = zone["centre_l93"]
        p, a = f["properties"], f.get("assets", {})
        return {
            "id": f["id"], "x": round(x_l93 - cx, 2), "z": round(-(y_l93 - cy), 2),   # X est, Z sud
            "azimut": p.get("view:azimuth"), "date": (p.get("datetime") or "")[:10],
            "producteur": p.get("geovisio:producer") or "inconnu", "licence": p.get("license") or "inconnue",
            "sd": (a.get("sd") or {}).get("href"), "hd": (a.get("hd") or {}).get("href"),
            "miniature": (a.get("thumb") or {}).get("href"),
        }
    except (KeyError, TypeError, ValueError):
        return None


def _une_par_cellule(vues: list[dict]) -> list[dict]:
    """Garde, par cellule de CELLULE_M, la vue la plus RÉCENTE (les images les plus à jour)."""
    meilleures: dict[tuple, dict] = {}
    for v in vues:
        if not v["sd"] or v["azimut"] is None:
            continue
        cle = (int(v["x"] // CELLULE_M), int(v["z"] // CELLULE_M))
        if cle not in meilleures or v["date"] > meilleures[cle]["date"]:
            meilleures[cle] = v
    return sorted(meilleures.values(), key=lambda v: (v["x"], v["z"]))[:MAX_VUES]


def chercher(zone: dict, client: Optional[httpx.Client] = None) -> dict:
    """Vues 360° dans la zone, positions dans le repère du jumeau. Lève ErreurPanoramax si le
    service est injoignable (la liste VIDE signifie « aucune image ici », pas « panne »)."""
    propre = client is None
    client = client or httpx.Client(timeout=TIMEOUT_S, follow_redirects=True)
    try:
        r = client.get(API, params={"bbox": _bbox_wgs(zone), "limit": 10000})
        r.raise_for_status()
        corps = r.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise ErreurPanoramax(f"Panoramax indisponible ({type(exc).__name__}).") from exc
    finally:
        if propre:
            client.close()
    brutes = [v for v in (_en_vue(f, zone) for f in corps.get("features", [])) if v]
    vues = _une_par_cellule(brutes)
    return {"vues": vues, "images_trouvees": len(brutes), "attribution": ATTRIBUTION}
