"""Jumeau GÉOMÉTRIQUE d'une zone de ville à partir de données IGN ouvertes (S251b).

Sources (Licence Ouverte 2.0, services publics de la Géoplateforme) :
  • MNT et MNS LiDAR HD (WMS, GeoTIFF float32 en Lambert-93) : sol nu et surface (toits, arbres).
  • BD TOPO « batiment » (WFS) : emprises et hauteur déclarée des bâtiments.
Méthode : terrain = maillage du MNT ; bâtiment = emprise extrudée du sol au toit mesuré (90e
percentile du MNS dans l'emprise — repli sur la hauteur BD TOPO) ; végétation = colonnes de 3 m
là où le MNS dépasse le sol de plus de 2,5 m hors bâtiment. Sortie : un GLB (Y vers le haut,
X est, -Z nord), en mètres, origine au centre de la zone.

Honnêteté : c'est une reconstruction GÉOMÉTRIQUE — toits relevés du MNS (repli plat), pas de façades texturées,
pas d'intérieurs, classification « végétation » déduite de la hauteur (pas du LiDAR classé).
Aucune réponse inventée : source indisponible → ErreurSource, jamais un modèle fictif."""
from __future__ import annotations

import io
import logging
from typing import Callable, Optional

import httpx
import numpy as np
from PIL import Image, ImageDraw
from pyproj import Transformer

import glb

logger = logging.getLogger("jumeaux.ville")

WMS_URL = "https://data.geopf.fr/wms-r/wms"
WFS_URL = "https://data.geopf.fr/wfs/ows"
GEOCODE_URL = "https://data.geopf.fr/geocodage/search"
COUCHE_MNS = "IGNF_LIDAR-HD_MNS_ELEVATION.ELEVATIONGRIDCOVERAGE.LAMB93"
COUCHE_MNT = "IGNF_LIDAR-HD_MNT_ELEVATION.ELEVATIONGRIDCOVERAGE.LAMB93"
COUCHE_BATI = "BDTOPO_V3:batiment"
COUCHE_ORTHO = "ORTHOIMAGERY.ORTHOPHOTOS"
TEXTURE_MAX_PX = 2048        # photo aérienne : 20 cm/pixel à la source, plafonnée pour garder un GLB léger

RAYON_MIN_M, RAYON_DEFAUT_M, RAYON_MAX_M = 50, 250, 500
RESOLUTION_M = 1.0
PAS_TERRAIN = 2            # un sommet de terrain tous les 2 pixels (= 2 m)
CELLULE_VEGETATION_M = 3
SEUIL_VEGETATION_M = 2.5
HAUTEUR_MIN_M = 1.5
MAX_BATIMENTS = 6000
PAS_TOIT_M = 3.0               # S257 : maille cible des toits en pente (le MNS est au mètre)
K_TOIT_MAX = 3                 # au plus 2^3 = 8 subdivisions par arête
TRIANGLES_TOIT_MAX = 600       # par bâtiment : au-delà on réduit la finesse
TRIANGLES_TOITS_TOTAL = 120_000  # budget de toute la scène (taille du GLB, fluidité du viewer)
RELIEF_TOIT_MIN_M = 0.8        # sous ce relief (p95-p5) le toit est traité plat
NAN_TOIT_MAX = 0.3             # plus de 30 % de trous MNS sous l'emprise → repli plat
TIMEOUT_S = 90.0

LICENCE = "Licence Ouverte 2.0 (Etalab)"
ATTRIBUTION = "© IGN — LiDAR HD (MNS, MNT), BD TOPO et Orthophotographies, Licence Ouverte 2.0"
LIMITES = [
    "Jumeau GÉOMÉTRIQUE : toits en pente relevés du MNS au mètre (formes simplifiées, ni lucarnes ni cheminées fines ; toit plat quand le MNS est trouble), pas de façades texturées ni d'intérieurs.",
    "Végétation déduite de la hauteur du MNS hors bâtiments (pas de classification LiDAR).",
    "Données LiDAR de 2022-2023 : le bâti a pu changer depuis.",
]

_L93 = Transformer.from_crs(4326, 2154, always_xy=True)
_WGS = Transformer.from_crs(2154, 4326, always_xy=True)


class ErreurSource(Exception):
    """Une source ouverte n'a pas répondu correctement : on le dit, on n'invente rien."""


# ── Zone ────────────────────────────────────────────────────────────────────
def geocoder(lieu: str, client: httpx.Client) -> tuple[float, float, str]:
    try:
        r = client.get(GEOCODE_URL, params={"q": lieu, "limit": 1})
        r.raise_for_status()
        trouves = r.json().get("features", [])
    except (httpx.HTTPError, ValueError) as exc:
        raise ErreurSource(f"Géocodeur de l'IGN indisponible ({type(exc).__name__}).") from exc
    if not trouves:
        raise ErreurSource(f"Lieu introuvable en France : « {lieu} ».")
    lon, lat = trouves[0]["geometry"]["coordinates"][:2]
    return float(lat), float(lon), str(trouves[0]["properties"].get("label") or lieu)


def zone_depuis(lat: float, lon: float, rayon_m: float = RAYON_DEFAUT_M, libelle: str = "") -> dict:
    """Zone carrée en Lambert-93, côté = 2×rayon, calée sur la grille d'1 m."""
    if not (RAYON_MIN_M <= rayon_m <= RAYON_MAX_M):
        raise ValueError(f"rayon_m doit être entre {RAYON_MIN_M} et {RAYON_MAX_M} m")
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        raise ValueError("coordonnées hors limites")
    cx, cy = _L93.transform(lon, lat)
    cx, cy = round(cx), round(cy)          # centre sur un mètre entier : pixels alignés
    n = int(round(2 * rayon_m / RESOLUTION_M))
    r = n * RESOLUTION_M / 2
    return {"centre_lat": lat, "centre_lon": lon, "centre_l93": [cx, cy], "rayon_m": rayon_m,
            "x0": cx - r, "y0": cy - r, "x1": cx + r, "y1": cy + r, "n": n,
            "libelle": libelle or f"{lat:.5f}, {lon:.5f}"}


# ── Sources ─────────────────────────────────────────────────────────────────
def fetch_raster(client: httpx.Client, couche: str, zone: dict) -> np.ndarray:
    """GeoTIFF float32 (n,n), ligne 0 = nord. Nodata (< -1000) → NaN."""
    import tifffile
    n = zone["n"]
    try:
        r = client.get(WMS_URL, params={
            "SERVICE": "WMS", "VERSION": "1.3.0", "REQUEST": "GetMap", "LAYERS": couche, "STYLES": "",
            "CRS": "EPSG:2154", "BBOX": f"{zone['x0']},{zone['y0']},{zone['x1']},{zone['y1']}",
            "WIDTH": n, "HEIGHT": n, "FORMAT": "image/geotiff"})
        r.raise_for_status()
    except httpx.HTTPError as exc:
        raise ErreurSource(f"Service d'altimétrie de l'IGN indisponible ({type(exc).__name__}).") from exc
    if "tif" not in r.headers.get("content-type", ""):
        raise ErreurSource(f"L'IGN n'a pas rendu de raster pour {couche} : {r.text[:160]!r}")
    try:
        tableau = np.asarray(tifffile.imread(io.BytesIO(r.content)), dtype=np.float32)
    except Exception as exc:
        raise ErreurSource(f"Raster IGN illisible ({type(exc).__name__}).") from exc
    if tableau.shape != (n, n):
        raise ErreurSource(f"Raster IGN de taille inattendue {tableau.shape}, attendu {(n, n)}.")
    tableau[tableau < -1000] = np.nan
    return tableau


def fetch_orthophoto(client: httpx.Client, zone: dict) -> Optional[bytes]:
    """Photo aérienne IGN (JPEG) de la zone, ou None si indisponible : c'est un EMBELLISSEMENT,
    jamais une raison de refuser le jumeau (on retombe sur les couleurs unies, et on le dit)."""
    px = min(TEXTURE_MAX_PX, zone["n"] * 4)
    try:
        r = client.get(WMS_URL, params={
            "SERVICE": "WMS", "VERSION": "1.3.0", "REQUEST": "GetMap", "LAYERS": COUCHE_ORTHO, "STYLES": "",
            "CRS": "EPSG:2154", "BBOX": f"{zone['x0']},{zone['y0']},{zone['x1']},{zone['y1']}",
            "WIDTH": px, "HEIGHT": px, "FORMAT": "image/jpeg"})
        r.raise_for_status()
    except httpx.HTTPError:
        return None
    if "jpeg" not in r.headers.get("content-type", "") or len(r.content) < 1000:
        return None
    return r.content


def photo_au_metre(jpeg: bytes, n: int) -> Optional[np.ndarray]:
    """La photo ramenée à la grille d'1 m (n,n,3) uint8 — pour lire la couleur sous une emprise."""
    try:
        from PIL import Image
        with Image.open(io.BytesIO(jpeg)) as im:
            return np.asarray(im.convert("RGB").resize((n, n), Image.BILINEAR), dtype=np.uint8)
    except Exception:  # noqa: BLE001 — image illisible : pas de photo, pas de drame
        return None


def uv_plan(positions: np.ndarray, zone: dict) -> np.ndarray:
    """UV d'une projection VUE DE DESSUS : X est → u ; Z (sud) → v (origine glTF = coin haut gauche,
    donc le nord, Z négatif, est en haut de la photo)."""
    etendue = zone["n"] * RESOLUTION_M
    uv = np.empty((len(positions), 2), dtype=np.float32)
    uv[:, 0] = (positions[:, 0] + etendue / 2) / etendue
    uv[:, 1] = (positions[:, 2] + etendue / 2) / etendue
    return np.clip(uv, 0.0, 1.0)


def _extraire(m: dict, garder: np.ndarray, nom: str) -> dict:
    """Sous-maillage des sommets `garder` (bool par sommet) ; les triangles doivent être
    entièrement dedans ou dehors (vrai ici : murs et toits n'ont pas de sommets communs)."""
    nouveau = -np.ones(len(garder), dtype=np.int64)
    nouveau[garder] = np.arange(int(garder.sum()))
    tri = np.asarray(m["indices"]).reshape(-1, 3)
    ok = garder[tri].all(axis=1)
    sortie = {k: np.asarray(m[k])[garder] for k in ("positions", "normales", "couleurs")}
    sortie["indices"] = nouveau[tri[ok]].reshape(-1).astype(np.uint32)
    sortie["nom"] = nom
    return sortie


def fetch_batiments(client: httpx.Client, zone: dict) -> list[dict]:
    """Emprises BD TOPO intersectant la zone : [{polygones:[[anneau_ext, trou…]…], hauteur,…}]."""
    batiments, debut = [], 0
    while True:
        try:
            r = client.get(WFS_URL, params={
                "SERVICE": "WFS", "VERSION": "2.0.0", "REQUEST": "GetFeature", "TYPENAMES": COUCHE_BATI,
                "OUTPUTFORMAT": "application/json", "SRSNAME": "EPSG:2154", "COUNT": 1000,
                "STARTINDEX": debut, "SORTBY": "cleabs",
                "BBOX": f"{zone['x0']},{zone['y0']},{zone['x1']},{zone['y1']},EPSG:2154"})
            r.raise_for_status()
            page = r.json().get("features", [])
        except (httpx.HTTPError, ValueError) as exc:
            raise ErreurSource(f"Service BD TOPO de l'IGN indisponible ({type(exc).__name__}).") from exc
        for f in page:
            g, p = f.get("geometry") or {}, f.get("properties") or {}
            polys = g.get("coordinates", []) if g.get("type") == "MultiPolygon" else (
                [g["coordinates"]] if g.get("type") == "Polygon" else [])
            batiments.append({"cleabs": p.get("cleabs"), "nature": p.get("nature"), "usage": p.get("usage_1"),
                              "hauteur": p.get("hauteur"),
                              "polygones": [[[(float(x), float(y)) for x, y, *_ in ring] for ring in poly]
                                            for poly in polys]})
        if len(page) < 1000 or len(batiments) >= MAX_BATIMENTS:
            break
        debut += 1000
    return batiments[:MAX_BATIMENTS]


# ── Géométrie pure ──────────────────────────────────────────────────────────
def _aire_signee(ring: list[tuple]) -> float:
    return 0.5 * sum(x1 * y2 - x2 * y1 for (x1, y1), (x2, y2) in zip(ring, ring[1:] + ring[:1]))


def _orienter(ring: list[tuple], antihoraire: bool) -> list[tuple]:
    ring = ring[:-1] if len(ring) > 1 and ring[0] == ring[-1] else list(ring)
    return ring if (_aire_signee(ring) > 0) == antihoraire else ring[::-1]


def _masque(anneaux_px: list[list[tuple]], hauteur: int, largeur: int) -> np.ndarray:
    img = Image.new("L", (largeur, hauteur), 0)
    d = ImageDraw.Draw(img)
    for i, ring in enumerate(anneaux_px):
        if len(ring) >= 3:
            d.polygon(ring, fill=1 if i == 0 else 0)
    return np.array(img, dtype=bool)


def _remplir(grille: np.ndarray) -> np.ndarray:
    """NaN → médiane de la grille (le terrain n'a pas de trou ; sans valeur on met 0)."""
    sortie = grille.copy()
    manquants = np.isnan(sortie)
    if manquants.any():
        sortie[manquants] = np.nanmedian(sortie) if (~manquants).any() else 0.0
    return sortie


def maillage_terrain(mnt: np.ndarray, zone: dict, alt_ref: float) -> dict:
    sol = _remplir(mnt)
    n, pas = zone["n"], PAS_TERRAIN
    lignes = np.arange(0, n, pas)
    colonnes = np.arange(0, n, pas)
    y = (sol[np.ix_(lignes, colonnes)] - alt_ref).astype(np.float32)
    h, w = y.shape
    x = ((colonnes + 0.5) * RESOLUTION_M - n * RESOLUTION_M / 2).astype(np.float32)
    z = ((lignes + 0.5) * RESOLUTION_M - n * RESOLUTION_M / 2).astype(np.float32)   # +Z = sud
    xx, zz = np.meshgrid(x, z)
    positions = np.stack([xx, y, zz], axis=-1).reshape(-1, 3)
    dy_dz, dy_dx = np.gradient(y, z, x) if h > 1 and w > 1 else (np.zeros_like(y), np.zeros_like(y))
    normales = np.stack([-dy_dx, np.ones_like(y), -dy_dz], axis=-1).reshape(-1, 3)
    normales /= np.linalg.norm(normales, axis=1, keepdims=True)
    i = np.arange(h - 1)[:, None] * w + np.arange(w - 1)[None, :]
    a, b, c, d = i, i + 1, i + w, i + w + 1
    indices = np.stack([a, c, b, b, c, d], axis=-1).reshape(-1)
    hauteur_rel = (y - y.min()) / max(float(y.max() - y.min()), 1.0)
    base = np.array([138, 146, 126], dtype=np.float32)
    couleurs = (base[None, :] * (0.88 + 0.22 * hauteur_rel.reshape(-1, 1))).clip(0, 255).astype(np.uint8)
    return {"nom": "terrain", "positions": positions, "normales": normales, "couleurs": couleurs,
            "indices": indices.astype(np.uint32)}


def _couleur_batiment(hauteur: float) -> tuple[int, int, int]:
    t = min(max((hauteur - 3) / 30, 0.0), 1.0)           # bas = sable clair, haut = brique soutenue
    return (int(214 - 46 * t), int(196 - 82 * t), int(170 - 80 * t))


PLATRE = np.array([205, 186, 160], dtype=np.float32)     # enduit chaud : couleur de murs par défaut


def _couleur_murs(roi: np.ndarray) -> tuple[int, int, int]:
    """Couleur de mur INFÉRÉE de la photo : moyenne sous l'emprise (le toit vu d'en haut) tirée
    vers l'enduit. Ce n'est PAS la vraie façade (invisible d'en haut) : une approximation."""
    moy = roi.reshape(-1, 3).astype(np.float32).mean(axis=0)
    c = (0.4 * moy + 0.6 * PLATRE) * 0.92
    return tuple(int(v) for v in c.clip(0, 255))


def _eroder(m: np.ndarray) -> np.ndarray:
    """Masque érodé d'un pixel : les pixels de bord mêlent toit, mur et sol voisin."""
    p = np.pad(m, 1)
    return p[1:-1, 1:-1] & p[:-2, 1:-1] & p[2:, 1:-1] & p[1:-1, :-2] & p[1:-1, 2:]


def _prolonger(fen: np.ndarray, valide: np.ndarray) -> np.ndarray:
    """Remplace les pixels hors `valide` (bord du bâtiment, sol voisin) par la moyenne des voisins
    valides, de proche en proche : la ligne de toit se prolonge jusqu'à l'emprise, sans mélange avec le sol."""
    sortie = np.where(valide, fen, 0.0)
    ok = valide.copy()
    for _ in range(3):                          # le bord ne déborde que d'1 à 2 pixels
        if ok.all():
            break
        p_v, p_o = np.pad(sortie, 1), np.pad(ok, 1)
        somme = sum(np.where(p_o[a, b], p_v[a, b], 0.0) for a, b in (
            (slice(0, -2), slice(1, -1)), (slice(2, None), slice(1, -1)),
            (slice(1, -1), slice(0, -2)), (slice(1, -1), slice(2, None))))
        nombre = sum(p_o[a, b].astype(int) for a, b in (
            (slice(0, -2), slice(1, -1)), (slice(2, None), slice(1, -1)),
            (slice(1, -1), slice(0, -2)), (slice(1, -1), slice(2, None))))
        nouveau = ~ok & (nombre > 0)
        if not nouveau.any():
            break
        sortie[nouveau] = somme[nouveau] / nombre[nouveau]
        ok |= nouveau
    return sortie


def _echantillonneur_toit(mns: np.ndarray, r0: int, r1: int, c0: int, c1: int, zone: dict,
                          bas: float, haut: float, defaut: float, valide: Optional[np.ndarray] = None):
    """h(X, Z) → altitude du toit (m, absolue) par interpolation bilinéaire du MNS, bornée à
    [bas, haut] (le MNS déborde sur le sol voisin et les cheminées). Trous MNS → `defaut`."""
    fen = mns[r0:r1, c0:c1].astype(np.float64)
    if valide is not None:
        valide = valide & ~np.isnan(fen)
        fen = _prolonger(fen, valide) if valide.any() else fen
    fen = np.where(np.isnan(fen), defaut, fen)
    nl, nc = fen.shape
    cx, cy = zone["centre_l93"]

    def h(X, Z):
        col = (X + cx - zone["x0"]) / RESOLUTION_M - 0.5 - c0      # centre de pixel = +0.5
        lig = (zone["y1"] - cy + Z) / RESOLUTION_M - 0.5 - r0
        col = np.clip(col, 0, nc - 1); lig = np.clip(lig, 0, nl - 1)
        i0 = np.minimum(np.floor(lig).astype(int), max(nl - 2, 0)); j0 = np.minimum(np.floor(col).astype(int), max(nc - 2, 0))
        i1 = np.minimum(i0 + 1, nl - 1); j1 = np.minimum(j0 + 1, nc - 1)
        fi, fj = lig - i0, col - j0
        v = (fen[i0, j0] * (1 - fi) * (1 - fj) + fen[i0, j1] * (1 - fi) * fj
             + fen[i1, j0] * fi * (1 - fj) + fen[i1, j1] * fi * fj)
        return np.clip(v, bas, haut)
    return h


def _niveau_subdivision(sommets: np.ndarray, tris: np.ndarray, budget: int = TRIANGLES_TOIT_MAX) -> int:
    """k tel que les arêtes (2^k segments) approchent PAS_TOIT_M, borné par le budget de triangles."""
    t = sommets[tris.reshape(-1, 3)]
    longueur = max(float(np.linalg.norm(t[:, i] - t[:, (i + 1) % 3], axis=1).max()) for i in range(3))
    k = min(max(int(np.ceil(np.log2(max(longueur / PAS_TOIT_M, 1.0)))), 0), K_TOIT_MAX)
    while k > 0 and len(tris) // 3 * 4 ** k > budget:
        k -= 1
    return k


def _petits_triangles(N: int) -> tuple[np.ndarray, np.ndarray]:
    """Grille barycentrique d'un triangle coupé en N×N : (points (i, j), triangles en indices)."""
    ij = [(i, j) for i in range(N + 1) for j in range(N + 1 - i)]
    rang = {q: n for n, q in enumerate(ij)}
    tri = []
    for i in range(N):
        for j in range(N - i):
            tri.append((rang[(i, j)], rang[(i + 1, j)], rang[(i, j + 1)]))
            if i + j < N - 1:
                tri.append((rang[(i + 1, j)], rang[(i + 1, j + 1)], rang[(i, j + 1)]))
    return np.array(ij, dtype=np.float64), np.array(tri, dtype=np.int64)


def _toit_en_pente(sommets: list, tris: np.ndarray, k: int, h, alt_ref: float, couleur: tuple):
    """Maillage du toit : chaque triangle de l'emprise est coupé en 4^k, les sommets prennent la
    hauteur du MNS. Ombrage à plat (une normale par triangle), normale toujours vers le ciel.
    Tout est vectorisé (numpy) : ~10 ms par bâtiment. → (positions, normales, couleurs)."""
    P = np.asarray(sommets, dtype=np.float64)
    N = 2 ** k
    ij, pt = _petits_triangles(N)
    T = np.asarray(tris).reshape(-1, 3)
    A, B, C = P[T[:, 0]], P[T[:, 1]], P[T[:, 2]]
    coords = (A[:, None, :] + (B - A)[:, None, :] * ij[None, :, 0:1] / N
              + (C - A)[:, None, :] * ij[None, :, 1:2] / N)                   # (nt, M, 2) en (X, Z)
    y = h(coords[..., 0].ravel(), coords[..., 1].ravel()).reshape(coords.shape[:2]) - alt_ref
    V = np.concatenate([coords[..., :1], y[..., None], coords[..., 1:]], axis=-1)      # (nt, M, 3) (X, Y, Z)
    # earcut sort en (X, Z=-nord) : on permute 2 sommets par triangle (comme le toit plat)
    v0, v1, v2 = V[:, pt[:, 0]], V[:, pt[:, 2]], V[:, pt[:, 1]]
    n = np.cross(v1 - v0, v2 - v0)
    retourne = n[..., 1] < 0
    v1, v2 = np.where(retourne[..., None], v2, v1), np.where(retourne[..., None], v1, v2)
    n = np.where(retourne[..., None], -n, n)
    n /= np.maximum(np.linalg.norm(n, axis=-1, keepdims=True), 1e-12)
    pos = np.stack([v0, v1, v2], axis=2).reshape(-1, 3)                      # 3 sommets par triangle
    nor = np.repeat(n.reshape(-1, 3), 3, axis=0)
    return pos.tolist(), nor.tolist(), [tuple(int(x * 0.85) for x in couleur)] * len(pos)


def maillage_batiments(batiments: list[dict], mns: np.ndarray, mnt: np.ndarray, zone: dict,
                       alt_ref: float, photo: Optional[np.ndarray] = None) -> tuple[dict, list[dict]]:
    """(maillage, fiches). Fiche : cleabs, nature, usage, hauteur_m, sol_m, toit_m, source_hauteur."""
    import mapbox_earcut as earcut
    n, cx, cy = zone["n"], zone["centre_l93"][0], zone["centre_l93"][1]
    pos, nor, col, idx, fiches, est_toit = [], [], [], [], [], []
    base = 0
    tris_toits, nb_traites = 0, 0

    def vers_local(p):  # Lambert-93 → (X est, Z sud) locaux
        return (p[0] - cx, -(p[1] - cy))

    for b in batiments:
        nb_traites += 1
        for poly in b["polygones"]:
            if not poly or len(poly[0]) < 4:
                continue
            ext = _orienter(poly[0], True)
            trous = [_orienter(t, False) for t in poly[1:] if len(t) >= 4]
            mx = sum(p[0] for p in ext) / len(ext)
            my = sum(p[1] for p in ext) / len(ext)
            if not (zone["x0"] <= mx <= zone["x1"] and zone["y0"] <= my <= zone["y1"]):
                continue                                   # centre hors zone : on ne le garde pas
            # fenêtre raster de l'emprise
            px = lambda p: ((p[0] - zone["x0"]) / RESOLUTION_M, (zone["y1"] - p[1]) / RESOLUTION_M)
            ext_px = [px(p) for p in ext]
            c0 = max(int(np.floor(min(p[0] for p in ext_px))) - 1, 0)
            c1 = min(int(np.ceil(max(p[0] for p in ext_px))) + 1, n)
            r0 = max(int(np.floor(min(p[1] for p in ext_px))) - 1, 0)
            r1 = min(int(np.ceil(max(p[1] for p in ext_px))) + 1, n)
            sol_m = toit_m = None
            couleur_photo = None
            relief = None            # (bas, haut, part de trous) du MNS sous l'emprise
            if c1 > c0 and r1 > r0:
                anneaux = [[(x - c0, y - r0) for x, y in ext_px]] + [
                    [(px(p)[0] - c0, px(p)[1] - r0) for p in t] for t in trous]
                m = _masque(anneaux, r1 - r0, c1 - c0)
                vm, vt = mns[r0:r1, c0:c1][m], mnt[r0:r1, c0:c1][m]
                if photo is not None and m.any():
                    couleur_photo = _couleur_murs(photo[r0:r1, c0:c1][m])
                part_trous = float(np.isnan(vm).mean()) if len(vm) else 1.0
                vm, vt = vm[~np.isnan(vm)], vt[~np.isnan(vt)]
                if len(vm) and len(vt):
                    sol_m, toit_m = float(vt.min()), float(np.percentile(vm, 90))
                    coeur = mns[r0:r1, c0:c1][_eroder(m)]            # intérieur du toit seulement
                    coeur = coeur[~np.isnan(coeur)]
                    if len(coeur) >= 9:
                        relief = (float(np.percentile(coeur, 5)), float(np.percentile(coeur, 99)) + 0.5, part_trous,
                                  float(np.percentile(coeur, 95) - np.percentile(coeur, 5)))
            source = "lidar"
            if sol_m is None or toit_m - sol_m < HAUTEUR_MIN_M:
                h_decl = b.get("hauteur")
                if sol_m is None:
                    zone_mnt = mnt[min(max(int((zone["y1"] - my) / RESOLUTION_M), 0), n - 1),
                                   min(max(int((mx - zone["x0"]) / RESOLUTION_M), 0), n - 1)]
                    sol_m = float(zone_mnt) if not np.isnan(zone_mnt) else alt_ref
                toit_m = sol_m + (float(h_decl) if h_decl else 3.0)
                source = "bdtopo" if h_decl else "defaut"
            y_sol, y_toit = sol_m - alt_ref - 0.3, toit_m - alt_ref
            couleur = couleur_photo or _couleur_batiment(toit_m - sol_m)
            anneaux_l = [[vers_local(p) for p in ext]] + [[vers_local(p) for p in t] for t in trous]
            # toit : triangulation de l'emprise ; en pente si le MNS le justifie, sinon plat (repli)
            sommets = [p for a in anneaux_l for p in a]
            fins = np.cumsum([len(a) for a in anneaux_l]).astype(np.uint32)
            tris = earcut.triangulate_float64(np.array(sommets, dtype=np.float64).reshape(-1, 2), fins)
            h_toit, k = None, 0
            if (len(tris) and source == "lidar" and relief is not None and relief[2] <= NAN_TOIT_MAX
                    and relief[3] >= RELIEF_TOIT_MIN_M):
                bas = max(relief[0], sol_m + HAUTEUR_MIN_M)
                h_toit = _echantillonneur_toit(mns, r0, r1, c0, c1, zone, bas, max(relief[1], bas + 0.1), toit_m,
                                                valide=_eroder(m))
                reste = max(TRIANGLES_TOITS_TOTAL - tris_toits, 0)
                part = reste // max(len(batiments) - nb_traites, 1) * 2      # budget global réparti
                k = _niveau_subdivision(np.array(sommets, dtype=np.float64), np.asarray(tris),
                                        min(TRIANGLES_TOIT_MAX, max(part, len(tris) // 3)))
                tris_toits += len(tris) // 3 * 4 ** k
            # murs (le haut suit la ligne de toit quand elle est en pente : pignons)
            seg = 2 ** k
            for anneau in anneaux_l:
                for (x1, z1), (x2, z2) in zip(anneau, anneau[1:] + anneau[:1]):
                    dx, dz = x2 - x1, z2 - z1
                    long = (dx * dx + dz * dz) ** 0.5
                    if long < 1e-6:
                        continue
                    # Anneau ext. CCW en (est, nord) ; en local (X=est, Z=-nord) la normale extérieure
                    # d'une arête (dX, dZ) est (-dZ, dX). Même formule pour les trous (orientés CW).
                    nx, nz = -dz / long, dx / long
                    if h_toit is None:
                        hauts = [y_toit, y_toit]
                        xs, zs = [x1, x2], [z1, z2]
                    else:
                        t = np.arange(seg + 1) / seg
                        xs, zs = list(x1 + dx * t), list(z1 + dz * t)
                        hauts = list(h_toit(np.array(xs), np.array(zs)) - alt_ref)
                    for (xa, za, ha), (xb, zb, hb) in zip(zip(xs, zs, hauts), zip(xs[1:], zs[1:], hauts[1:])):
                        pos += [(xa, y_sol, za), (xb, y_sol, zb), (xb, hb, zb), (xa, ha, za)]
                        nor += [(nx, 0, nz)] * 4
                        col += [couleur] * 4
                        est_toit += [False] * 4
                        idx += [base, base + 1, base + 2, base, base + 2, base + 3]
                        base += 4
            if len(tris) and h_toit is not None:
                p_t, n_t, c_t = _toit_en_pente(sommets, np.asarray(tris), k, h_toit, alt_ref, couleur)
                pos += p_t; nor += n_t; col += c_t
                est_toit += [True] * len(p_t)
                idx += list(range(base, base + len(p_t)))
                base += len(p_t)
            elif len(tris):
                pos += [(x, y_toit, z) for x, z in sommets]
                nor += [(0, 1, 0)] * len(sommets)
                col += [tuple(int(c * 0.85) for c in couleur)] * len(sommets)
                est_toit += [True] * len(sommets)
                # earcut triangule dans le plan (X, Z) avec Z = -nord : l'ordre sort inversé par rapport
                # à la face avant (+Y). On permute 2 sommets par triangle, sinon le toit est éclairé à l'envers.
                idx += [base + int(t) for tri in np.asarray(tris).reshape(-1, 3) for t in (tri[0], tri[2], tri[1])]
                base += len(sommets)
            fiches.append({"cleabs": b.get("cleabs"), "nature": b.get("nature"), "usage": b.get("usage"),
                           "hauteur_m": round(toit_m - sol_m, 1), "sol_m": round(sol_m, 1),
                           "toit_m": round(toit_m, 1), "source_hauteur": source,
                           "toit": "pente" if h_toit is not None else "plat"})
    maillage = {"nom": "batiments",
                "positions": np.array(pos, dtype=np.float32).reshape(-1, 3),
                "normales": np.array(nor, dtype=np.float32).reshape(-1, 3),
                "couleurs": np.array(col, dtype=np.uint8).reshape(-1, 3),
                "indices": np.array(idx, dtype=np.uint32),
                "est_toit": np.array(est_toit, dtype=bool)}
    return maillage, fiches


def maillage_vegetation(mns: np.ndarray, mnt: np.ndarray, batiments_masque: np.ndarray, zone: dict,
                        alt_ref: float) -> tuple[dict, int]:
    n, k = zone["n"], CELLULE_VEGETATION_M
    m = (n // k) * k
    sol = _remplir(mnt)[:m, :m]
    haut = np.nan_to_num(mns[:m, :m] - mnt[:m, :m], nan=0.0)
    blocs = lambda a: a.reshape(m // k, k, m // k, k)
    h_cell = blocs(haut).max(axis=(1, 3))
    sol_cell = blocs(sol).mean(axis=(1, 3))
    part_bati = blocs(batiments_masque[:m, :m].astype(np.float32)).mean(axis=(1, 3))
    veg = (h_cell > SEUIL_VEGETATION_M) & (part_bati < 0.3)
    ii, jj = np.nonzero(veg)
    pos, nor, col, idx = [], [], [], []
    base = 0
    for i, j in zip(ii, jj):
        x0 = j * k * RESOLUTION_M - n * RESOLUTION_M / 2
        z0 = i * k * RESOLUTION_M - n * RESOLUTION_M / 2
        x1, z1 = x0 + k * RESOLUTION_M, z0 + k * RESOLUTION_M
        y0 = float(sol_cell[i, j]) - alt_ref
        y1 = y0 + float(h_cell[i, j])
        t = min(max((h_cell[i, j] - 2.5) / 20, 0.0), 1.0)
        c = (int(96 - 40 * t), int(148 - 50 * t), int(84 - 34 * t))
        faces = [((0, 1, 0), [(x0, y1, z0), (x0, y1, z1), (x1, y1, z1), (x1, y1, z0)]),
                 ((1, 0, 0), [(x1, y0, z0), (x1, y1, z0), (x1, y1, z1), (x1, y0, z1)]),
                 ((-1, 0, 0), [(x0, y0, z1), (x0, y1, z1), (x0, y1, z0), (x0, y0, z0)]),
                 ((0, 0, 1), [(x1, y0, z1), (x1, y1, z1), (x0, y1, z1), (x0, y0, z1)]),
                 ((0, 0, -1), [(x0, y0, z0), (x0, y1, z0), (x1, y1, z0), (x1, y0, z0)])]
        for normale, sommets in faces:
            pos += sommets
            nor += [normale] * 4
            col += [c] * 4
            idx += [base, base + 1, base + 2, base, base + 2, base + 3]
            base += 4
    return ({"nom": "vegetation", "positions": np.array(pos, dtype=np.float32).reshape(-1, 3),
             "normales": np.array(nor, dtype=np.float32).reshape(-1, 3),
             "couleurs": np.array(col, dtype=np.uint8).reshape(-1, 3),
             "indices": np.array(idx, dtype=np.uint32)}, int(veg.sum()))


def masque_batiments(batiments: list[dict], zone: dict) -> np.ndarray:
    n = zone["n"]
    img = Image.new("L", (n, n), 0)
    d = ImageDraw.Draw(img)
    for b in batiments:
        for poly in b["polygones"]:
            for i, ring in enumerate(poly):
                pts = [((x - zone["x0"]) / RESOLUTION_M, (zone["y1"] - y) / RESOLUTION_M) for x, y in ring]
                if len(pts) >= 3:
                    d.polygon(pts, fill=1 if i == 0 else 0)
    return np.array(img, dtype=bool)


# ── Orchestration ───────────────────────────────────────────────────────────
def construire(zone: dict, *, mns: np.ndarray, mnt: np.ndarray, batiments: list[dict],
               orthophoto: Optional[bytes] = None) -> tuple[bytes, dict]:
    """Pure : (octets GLB, méta). Les rasters, bâtiments et la photo (optionnelle) sont déjà récupérés."""
    if np.isnan(mnt).all() or np.isnan(mns).all():
        raise ErreurSource("Aucune donnée d'altitude sur cette zone (hors couverture LiDAR HD ?).")
    alt_ref = float(np.nanmin(mnt))
    photo = photo_au_metre(orthophoto, zone["n"]) if orthophoto else None
    texture = orthophoto if photo is not None else None
    terrain = maillage_terrain(mnt, zone, alt_ref)
    bati, fiches = maillage_batiments(batiments, mns, mnt, zone, alt_ref, photo=photo)
    vegetation, cellules = maillage_vegetation(mns, mnt, masque_batiments(batiments, zone), zone, alt_ref)
    if texture is not None:
        # Photo aérienne : terrain, toits et végétation sont texturés (vue de dessus, couleurs de
        # sommets neutralisées) ; les murs gardent une couleur inférée de la photo.
        for m in (terrain, vegetation):
            m["uv"] = uv_plan(m["positions"], zone)
            m["couleurs"] = np.full_like(m["couleurs"], 255)
        toits = _extraire(bati, bati["est_toit"], "toits")
        murs = _extraire(bati, ~bati["est_toit"], "murs")
        toits["uv"] = uv_plan(toits["positions"], zone)
        toits["couleurs"] = np.full_like(toits["couleurs"], 255)
        maillages = [terrain, murs, toits, vegetation]
    else:
        maillages = [terrain, bati, vegetation]
    hauteurs = [f["hauteur_m"] for f in fiches]
    meta = {
        "centre_lat": zone["centre_lat"], "centre_lon": zone["centre_lon"], "libelle": zone["libelle"],
        "rayon_m": zone["rayon_m"], "emprise_m": zone["n"] * RESOLUTION_M, "resolution_m": RESOLUTION_M,
        "sol_min_m": round(alt_ref, 1), "sol_max_m": round(float(np.nanmax(mnt)), 1),
        "batiments": len(fiches), "hauteur_batiment_max_m": max(hauteurs, default=0),
        "hauteur_batiment_moyenne_m": round(sum(hauteurs) / len(hauteurs), 1) if hauteurs else 0,
        "hauteurs_lidar": sum(1 for f in fiches if f["source_hauteur"] == "lidar"),
        "hauteurs_bdtopo_ou_defaut": sum(1 for f in fiches if f["source_hauteur"] != "lidar"),
        "cellules_vegetation": cellules, "licence": LICENCE, "attribution": ATTRIBUTION, "limites": LIMITES,
        "sources": ["IGN LiDAR HD MNS", "IGN LiDAR HD MNT", "IGN BD TOPO bâtiments"],
    }
    meta["toits_en_pente"] = sum(1 for f in fiches if f.get("toit") == "pente")
    meta["photo_aerienne"] = texture is not None
    if texture is not None:
        meta["sources"].append("IGN Orthophotographies (20 cm)")
        meta["limites"] = [l for l in meta["limites"] if "textur" not in l.lower()] + [
            "Photo aérienne plaquée vue de dessus : les toits et le sol sont réels, mais les façades "
            "n'ont pas de texture (couleur de mur INFÉRÉE de la couleur du toit) et les toits suivent le MNS au mètre (approximation).",
            "La photo date de la dernière campagne IGN : elle peut montrer des ombres, des véhicules "
            "et des chantiers d'un autre moment que le LiDAR."]
    octets = glb.ecrire_glb(maillages, texture_jpeg=texture, extras={
        k: meta[k] for k in ("libelle", "centre_lat", "centre_lon", "emprise_m", "licence", "attribution")})
    return octets, meta


def creer_depuis_sources(zone: dict, client: Optional[httpx.Client] = None) -> tuple[bytes, dict]:
    """Récupère les trois sources (réseau) puis construit. ErreurSource si l'une manque."""
    propre = client is None
    client = client or httpx.Client(timeout=TIMEOUT_S, follow_redirects=True)
    try:
        mnt = fetch_raster(client, COUCHE_MNT, zone)
        mns = fetch_raster(client, COUCHE_MNS, zone)
        batiments = fetch_batiments(client, zone)
        orthophoto = fetch_orthophoto(client, zone)
    finally:
        if propre:
            client.close()
    return construire(zone, mns=mns, mnt=mnt, batiments=batiments, orthophoto=orthophoto)
