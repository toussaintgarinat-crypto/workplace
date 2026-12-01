"""S251b — géométrie, sources et GLB du jumeau de ville (zéro réseau : rasters synthétiques)."""
import io
import json

import httpx
import numpy as np
import pytest
import tifffile

import glb
import ville

ZONE = ville.zone_depuis(43.6045, 1.4437, 50, "test")        # 100×100 pixels d'1 m
N = ZONE["n"]
X0, Y1 = ZONE["x0"], ZONE["y1"]


def rect(c0, c1, r0, r1):
    """Anneau en Lambert-93 couvrant les colonnes c0..c1 et les lignes r0..r1 du raster."""
    xa, xb, ya, yb = X0 + c0, X0 + c1, Y1 - r0, Y1 - r1
    return [(xa, ya), (xb, ya), (xb, yb), (xa, yb), (xa, ya)]


def bati(poly, hauteur=None, cleabs="B1"):
    return {"cleabs": cleabs, "nature": "Industriel", "usage": "Commercial", "hauteur": hauteur, "polygones": [poly]}


def rasters(mns_modif=None):
    mnt = np.full((N, N), 100.0, dtype=np.float32)
    mns = mnt.copy()
    if mns_modif:
        mns_modif(mns)
    return mns, mnt


def aire_toits(maillage):
    """Aire des triangles dont les 3 sommets ont la normale +Y (= les toits)."""
    p, nr, ix = maillage["positions"], maillage["normales"], maillage["indices"].reshape(-1, 3)
    total = 0.0
    for a, b, c in ix:
        if nr[a][1] == nr[b][1] == nr[c][1] == 1:
            total += 0.5 * abs((p[b][0] - p[a][0]) * (p[c][2] - p[a][2]) - (p[c][0] - p[a][0]) * (p[b][2] - p[a][2]))
    return total


# ── Zone ────────────────────────────────────────────────────────────────────
def test_zone_est_carree_calee_sur_le_metre():
    z = ville.zone_depuis(43.6045, 1.4437, 250)
    assert z["n"] == 500 and z["x1"] - z["x0"] == 500 and z["y1"] - z["y0"] == 500
    assert abs(z["centre_l93"][0] - 574317) <= 2 and abs(z["centre_l93"][1] - 6279622) <= 2   # Capitole
    assert z["x0"] == int(z["x0"])


@pytest.mark.parametrize("rayon", [10, 49, 501, 5000])
def test_rayon_hors_bornes_refuse(rayon):
    with pytest.raises(ValueError):
        ville.zone_depuis(43.6, 1.44, rayon)


def test_coordonnees_hors_limites_refusees():
    with pytest.raises(ValueError):
        ville.zone_depuis(120, 1.44, 100)


# ── Terrain ─────────────────────────────────────────────────────────────────
def test_terrain_plat_normales_vers_le_haut_et_comptes():
    _, mnt = rasters()
    t = ville.maillage_terrain(mnt, ZONE, alt_ref=100.0)
    assert len(t["positions"]) == (N // 2) ** 2
    assert np.allclose(t["normales"], [0, 1, 0], atol=1e-5) and np.allclose(t["positions"][:, 1], 0)
    assert len(t["indices"]) == 6 * ((N // 2) - 1) ** 2 and t["indices"].max() < len(t["positions"])


def test_terrain_en_pente_a_la_bonne_altitude_et_normale_inclinee():
    mnt = np.tile(np.linspace(100, 110, N, dtype=np.float32), (N, 1))     # monte vers l'est
    t = ville.maillage_terrain(mnt, ZONE, alt_ref=100.0)
    assert t["positions"][:, 1].max() > 9.5 and t["positions"][:, 1].min() < 0.6
    n = t["normales"][len(t["normales"]) // 2]
    assert n[0] < 0 and n[1] > 0.9     # pente montante vers +X : la normale penche vers -X


# ── Bâtiments ───────────────────────────────────────────────────────────────
def test_batiment_hauteur_mesuree_par_le_lidar():
    def toit(mns): mns[30:50, 30:50] = 112.0
    mns, mnt = rasters(toit)
    maillage, fiches = ville.maillage_batiments([bati([rect(30, 50, 30, 50)], hauteur=3.0)], mns, mnt, ZONE, 100.0)
    f = fiches[0]
    assert f["source_hauteur"] == "lidar" and f["hauteur_m"] == 12.0 and f["toit_m"] == 112.0
    assert abs(aire_toits(maillage) - 400.0) < 1e-3                       # 20 m × 20 m
    assert maillage["positions"][:, 1].max() == pytest.approx(12.0)


def test_cour_interieure_n_est_pas_couverte_par_le_toit():
    def toit(mns): mns[30:50, 30:50] = 112.0
    mns, mnt = rasters(toit)
    poly = [rect(30, 50, 30, 50), rect(37, 43, 37, 43)]                    # 20×20 avec cour 6×6
    maillage, _ = ville.maillage_batiments([bati(poly)], mns, mnt, ZONE, 100.0)
    assert abs(aire_toits(maillage) - (400.0 - 36.0)) < 1e-3


def test_murs_orientes_vers_l_exterieur_et_trous_vers_la_cour():
    def toit(mns): mns[30:50, 30:50] = 112.0
    mns, mnt = rasters(toit)
    poly = [rect(30, 50, 30, 50), rect(37, 43, 37, 43)]
    m, _ = ville.maillage_batiments([bati(poly)], mns, mnt, ZONE, 100.0)
    pos, nor = m["positions"], m["normales"]
    cx = (30 + 50) / 2 - N / 2        # centre du bâtiment en X local
    cz = (30 + 50) / 2 - N / 2        # …et en Z local (ligne r ↔ Z = r - n/2)
    murs = [i for i in range(0, len(pos), 4) if nor[i][1] == 0]
    assert len(murs) == 8                                                   # 4 murs ext. + 4 murs de cour
    dehors = dedans = 0
    for i in murs:
        centre = pos[i:i + 4].mean(axis=0)
        vers_centre = np.array([centre[0] - cx, centre[2] - cz])
        sortant = float(np.dot(nor[i][[0, 2]], vers_centre)) > 0
        distance = np.abs(vers_centre).max()
        if distance > 8: dehors += sortant                                  # mur extérieur : normale s'éloigne du centre
        else: dedans += (not sortant)                                       # mur de cour : normale va VERS le centre
    assert dehors == 4 and dedans == 4


def test_repli_hauteur_bdtopo_puis_defaut_quand_le_lidar_est_absent():
    mns, mnt = rasters()
    mns[:] = np.nan
    _, fiches = ville.maillage_batiments([bati([rect(10, 20, 10, 20)], hauteur=9.5, cleabs="A"),
                                          bati([rect(60, 70, 60, 70)], hauteur=None, cleabs="B")], mns, mnt, ZONE, 100.0)
    par = {f["cleabs"]: f for f in fiches}
    assert par["A"]["source_hauteur"] == "bdtopo" and par["A"]["hauteur_m"] == 9.5
    assert par["B"]["source_hauteur"] == "defaut" and par["B"]["hauteur_m"] == 3.0


def test_batiment_dont_le_centre_est_hors_zone_est_ecarte():
    mns, mnt = rasters()
    _, fiches = ville.maillage_batiments([bati([rect(300, 310, 10, 20)], hauteur=8)], mns, mnt, ZONE, 100.0)
    assert fiches == []


# ── Végétation ──────────────────────────────────────────────────────────────
def test_vegetation_detectee_hors_batiments_seulement():
    def modif(mns):
        mns[30:50, 30:50] = 112.0          # bâtiment
        mns[70:79, 10:19] = 106.0          # arbre : 6 m de haut, hors bâtiment
    mns, mnt = rasters(modif)
    masque = ville.masque_batiments([bati([rect(30, 50, 30, 50)])], ZONE)
    m, cellules = ville.maillage_vegetation(mns, mnt, masque, ZONE, 100.0)
    assert 4 <= cellules <= 16                                              # l'arbre couvre 9×9 px = jusqu'à 16 cellules de 3 m
    assert m["positions"][:, 1].max() == pytest.approx(6.0)
    xs = m["positions"][:, 0] + N / 2                                       # colonnes de pixels
    assert xs.max() <= 21                                                   # aucune colonne dans la zone du bâtiment (30-50)


def test_pas_de_vegetation_sur_terrain_nu():
    mns, mnt = rasters()
    m, cellules = ville.maillage_vegetation(mns, mnt, np.zeros((N, N), bool), ZONE, 100.0)
    assert cellules == 0 and len(m["positions"]) == 0


# ── Orchestration + GLB ─────────────────────────────────────────────────────
def test_construire_produit_un_glb_valide_avec_la_meta():
    def modif(mns): mns[30:50, 30:50] = 112.0; mns[70:79, 10:19] = 106.0
    mns, mnt = rasters(modif)
    octets, meta = ville.construire(ZONE, mns=mns, mnt=mnt, batiments=[bati([rect(30, 50, 30, 50)])])
    doc = glb.lire_entete(octets)
    assert [m["name"] for m in doc["meshes"]] == ["terrain", "batiments", "vegetation"]
    assert meta["batiments"] == 1 and meta["hauteur_batiment_max_m"] == 12.0 and meta["sol_min_m"] == 100.0
    assert meta["licence"].startswith("Licence Ouverte") and meta["limites"]
    assert doc["asset"]["extras"]["attribution"].startswith("© IGN")


def test_construire_refuse_une_zone_sans_altitude():
    vide = np.full((N, N), np.nan, dtype=np.float32)
    with pytest.raises(ville.ErreurSource):
        ville.construire(ZONE, mns=vide, mnt=vide, batiments=[])


def test_glb_aller_retour_et_bornes():
    pos = np.array([[0, 0, 0], [1, 0, 0], [0, 2, 0]], dtype=np.float32)
    octets = glb.ecrire_glb([{"nom": "t", "positions": pos, "normales": np.tile([0, 0, 1], (3, 1)),
                              "couleurs": np.full((3, 3), 200, np.uint8), "indices": np.array([0, 1, 2])}])
    doc = glb.lire_entete(octets)
    acc = doc["accessors"][doc["meshes"][0]["primitives"][0]["attributes"]["POSITION"]]
    assert acc["count"] == 3 and acc["max"] == [1.0, 2.0, 0.0] and acc["min"] == [0.0, 0.0, 0.0]
    assert len(octets) % 4 == 0 and doc["buffers"][0]["byteLength"] > 0


def test_glb_refuse_vide_et_incoherent_et_corrompu():
    with pytest.raises(ValueError):
        glb.ecrire_glb([])
    with pytest.raises(ValueError):
        glb.ecrire_glb([{"nom": "x", "positions": np.zeros((3, 3)), "normales": np.zeros((3, 3)),
                         "couleurs": np.zeros((3, 3), np.uint8), "indices": np.array([0, 1, 9])}])
    with pytest.raises(ValueError):
        glb.lire_entete(b"pas un glb du tout, vraiment pas")


# ── Sources (transport simulé) ──────────────────────────────────────────────
def client(reponse):
    return httpx.Client(transport=httpx.MockTransport(reponse))


def tiff(tableau):
    t = io.BytesIO()
    tifffile.imwrite(t, tableau)
    return t.getvalue()


def test_raster_valide_et_nodata_en_nan():
    donnees = np.full((N, N), 120.0, dtype=np.float32)
    donnees[0, 0] = -99999
    c = client(lambda r: httpx.Response(200, content=tiff(donnees), headers={"content-type": "image/geotiff"}))
    r = ville.fetch_raster(c, ville.COUCHE_MNS, ZONE)
    assert r.shape == (N, N) and np.isnan(r[0, 0]) and r[1, 1] == 120.0


def test_raster_reponse_d_erreur_wms_est_une_erreur_source():
    c = client(lambda r: httpx.Response(200, text="<ServiceException>couche inconnue</ServiceException>",
                                        headers={"content-type": "text/xml"}))
    with pytest.raises(ville.ErreurSource, match="pas rendu de raster"):
        ville.fetch_raster(c, ville.COUCHE_MNS, ZONE)


def test_raster_mauvaise_taille_et_panne_reseau_et_http_500():
    c = client(lambda r: httpx.Response(200, content=tiff(np.zeros((10, 10), np.float32)), headers={"content-type": "image/geotiff"}))
    with pytest.raises(ville.ErreurSource, match="taille inattendue"):
        ville.fetch_raster(c, ville.COUCHE_MNS, ZONE)
    def coupe(r): raise httpx.ConnectError("réseau coupé")
    with pytest.raises(ville.ErreurSource, match="indisponible"):
        ville.fetch_raster(client(coupe), ville.COUCHE_MNS, ZONE)
    with pytest.raises(ville.ErreurSource, match="indisponible"):
        ville.fetch_raster(client(lambda r: httpx.Response(500)), ville.COUCHE_MNS, ZONE)


def test_batiments_wfs_multipolygone_3d_et_panne():
    geom = {"type": "MultiPolygon", "coordinates": [[[[X0 + 10, Y1 - 10, 140.0], [X0 + 20, Y1 - 10, 140.0],
                                                      [X0 + 20, Y1 - 20, 140.0], [X0 + 10, Y1 - 10, 140.0]]]]}
    corps = {"features": [{"geometry": geom, "properties": {"cleabs": "BAT1", "hauteur": 14.2, "nature": "X", "usage_1": "Y"}},
                          {"geometry": None, "properties": {"cleabs": "SANS_GEOM"}}]}
    r = ville.fetch_batiments(client(lambda q: httpx.Response(200, json=corps)), ZONE)
    assert r[0]["cleabs"] == "BAT1" and r[0]["hauteur"] == 14.2 and len(r[0]["polygones"][0][0]) == 4
    assert r[1]["polygones"] == []
    with pytest.raises(ville.ErreurSource):
        ville.fetch_batiments(client(lambda q: httpx.Response(503)), ZONE)


def test_geocodeur_trouve_ne_trouve_pas_et_panne():
    ok = {"features": [{"geometry": {"coordinates": [1.4437, 43.6045]}, "properties": {"label": "Place du Capitole 31000 Toulouse"}}]}
    assert ville.geocoder("capitole", client(lambda q: httpx.Response(200, json=ok))) == (43.6045, 1.4437, "Place du Capitole 31000 Toulouse")
    with pytest.raises(ville.ErreurSource, match="introuvable"):
        ville.geocoder("xyzzy", client(lambda q: httpx.Response(200, json={"features": []})))
    with pytest.raises(ville.ErreurSource, match="indisponible"):
        ville.geocoder("x", client(lambda q: httpx.Response(502)))


# ── Orientation des faces (un toit éclairé à l'envers apparaît noir) ───────
def _faces_a_l_envers(m):
    p, n, ix = m["positions"].astype(np.float64), m["normales"], m["indices"].reshape(-1, 3)
    a, b, c = p[ix[:, 0]], p[ix[:, 1]], p[ix[:, 2]]
    geom = np.cross(b - a, c - a)
    return int(((geom * n[ix[:, 0]]).sum(axis=1) < -1e-9).sum()), len(ix)


def test_toutes_les_faces_sont_orientees_comme_leur_normale():
    def modif(mns): mns[30:50, 30:50] = 112.0; mns[70:79, 10:19] = 106.0
    mns, mnt = rasters(modif)
    mnt[:, 60:] += np.linspace(0, 5, N - 60, dtype=np.float32)             # un peu de relief
    bati_t = [bati([rect(30, 50, 30, 50), rect(37, 43, 37, 43)])]
    terrain = ville.maillage_terrain(mnt, ZONE, 100.0)
    batiments, _ = ville.maillage_batiments(bati_t, mns, mnt, ZONE, 100.0)
    veg, _ = ville.maillage_vegetation(mns, mnt, ville.masque_batiments(bati_t, ZONE), ZONE, 100.0)
    for nom, m in (("terrain", terrain), ("batiments", batiments), ("vegetation", veg)):
        mauvaises, total = _faces_a_l_envers(m)
        assert total > 0 and mauvaises == 0, f"{nom} : {mauvaises}/{total} faces à l'envers"


# ── Photo aérienne (S251c) ──────────────────────────────────────────────────
def jpeg(couleur=(180, 70, 40), taille=64, haut_gauche=None):
    from PIL import Image
    im = Image.new("RGB", (taille, taille), couleur)
    if haut_gauche:                                      # carré distinctif dans le coin NORD-OUEST
        for x in range(taille // 4):
            for y in range(taille // 4):
                im.putpixel((x, y), haut_gauche)
    b = io.BytesIO()
    im.save(b, "JPEG", quality=95)
    return b.getvalue()


def _glb_texture():
    def modif(mns): mns[30:50, 30:50] = 112.0; mns[70:79, 10:19] = 106.0
    mns, mnt = rasters(modif)
    return ville.construire(ZONE, mns=mns, mnt=mnt, batiments=[bati([rect(30, 50, 30, 50)])],
                            orthophoto=jpeg())


def test_avec_photo_terrain_toits_vegetation_texturés_murs_non():
    octets, meta = _glb_texture()
    doc = glb.lire_entete(octets)
    noms = {m["name"]: m["primitives"][0] for m in doc["meshes"]}
    assert list(noms) == ["terrain", "murs", "toits", "vegetation"]
    assert all("TEXCOORD_0" in noms[k]["attributes"] for k in ("terrain", "toits", "vegetation"))
    assert "TEXCOORD_0" not in noms["murs"]["attributes"]
    assert noms["murs"]["material"] == 0 and noms["toits"]["material"] == 1
    assert doc["images"][0]["mimeType"] == "image/jpeg" and doc["textures"] and meta["photo_aerienne"] is True
    assert any("IGN Orthophotographies" in s for s in meta["sources"])
    assert any("INFÉRÉE" in l for l in meta["limites"]) and not any("pas de façades texturées" in l for l in meta["limites"])


def test_l_image_embarquee_est_le_jpeg_fourni():
    octets, _ = _glb_texture()
    doc = glb.lire_entete(octets)
    vue = doc["bufferViews"][doc["images"][0]["bufferView"]]
    import struct
    jl, = struct.unpack("<I", octets[12:16]); debut = 20 + jl + 8
    assert octets[debut + vue["byteOffset"]: debut + vue["byteOffset"] + 3] == b"\xff\xd8\xff"


def test_uv_nord_en_haut_de_la_photo():
    pos = np.array([[-50, 0, -50], [50, 0, 50], [0, 0, 0]], dtype=np.float32)   # NO, SE, centre
    uv = ville.uv_plan(pos, ZONE)
    assert np.allclose(uv[0], [0, 0]) and np.allclose(uv[1], [1, 1]) and np.allclose(uv[2], [0.5, 0.5])


def test_murs_colorés_d_après_le_toit_photographié():
    mns, mnt = rasters(lambda m: m.__setitem__((slice(30, 50), slice(30, 50)), 112.0))
    rouge = np.zeros((N, N, 3), np.uint8); rouge[:] = (200, 30, 30)
    bleu = np.zeros((N, N, 3), np.uint8); bleu[:] = (30, 30, 200)
    b = [bati([rect(30, 50, 30, 50)])]
    mr, _ = ville.maillage_batiments(b, mns, mnt, ZONE, 100.0, photo=rouge)
    mb, _ = ville.maillage_batiments(b, mns, mnt, ZONE, 100.0, photo=bleu)
    cr = mr["couleurs"][~mr["est_toit"]][0]; cb = mb["couleurs"][~mb["est_toit"]][0]
    assert cr[0] > cr[2] and cb[2] > cb[0]               # le toit rouge donne des murs plus chauds que le bleu
    assert tuple(cr) != tuple(cb)


def test_sans_photo_comportement_inchange():
    def modif(mns): mns[30:50, 30:50] = 112.0; mns[70:79, 10:19] = 106.0
    mns, mnt = rasters(modif)
    octets, meta = ville.construire(ZONE, mns=mns, mnt=mnt, batiments=[bati([rect(30, 50, 30, 50)])])
    doc = glb.lire_entete(octets)
    assert [m["name"] for m in doc["meshes"]] == ["terrain", "batiments", "vegetation"]
    assert "images" not in doc and meta["photo_aerienne"] is False


def test_photo_illisible_retombe_sur_les_couleurs_unies():
    mns, mnt = rasters(lambda m: m.__setitem__((slice(30, 50), slice(30, 50)), 112.0))
    octets, meta = ville.construire(ZONE, mns=mns, mnt=mnt, batiments=[bati([rect(30, 50, 30, 50)])],
                                    orthophoto=b"pas une image" * 200)
    assert meta["photo_aerienne"] is False and "images" not in glb.lire_entete(octets)


def test_fetch_orthophoto_succes_et_echecs():
    def client(repond):
        return httpx.Client(transport=httpx.MockTransport(repond))
    ok = jpeg(taille=64) * 40                            # > 1000 octets
    with client(lambda r: httpx.Response(200, content=ok, headers={"content-type": "image/jpeg"})) as c:
        assert ville.fetch_orthophoto(c, ZONE) == ok
    with client(lambda r: httpx.Response(200, text="<xml/>", headers={"content-type": "text/xml"})) as c:
        assert ville.fetch_orthophoto(c, ZONE) is None   # le service rend une erreur XML
    with client(lambda r: httpx.Response(503)) as c:
        assert ville.fetch_orthophoto(c, ZONE) is None
    def boum(r): raise httpx.ConnectError("x")
    with client(boum) as c:
        assert ville.fetch_orthophoto(c, ZONE) is None


def test_requete_orthophoto_demande_la_bonne_couche_et_emprise():
    vu = {}
    def repond(r):
        vu.update(dict(r.url.params)); return httpx.Response(404)
    with httpx.Client(transport=httpx.MockTransport(repond)) as c:
        ville.fetch_orthophoto(c, ZONE)
    assert vu["LAYERS"] == "ORTHOIMAGERY.ORTHOPHOTOS" and vu["CRS"] == "EPSG:2154"
    assert vu["BBOX"] == f"{ZONE['x0']},{ZONE['y0']},{ZONE['x1']},{ZONE['y1']}" and vu["FORMAT"] == "image/jpeg"


# ── S257 tranche 2 : toits en pente (MNS au mètre) ──────────────────────────
def _toit_deux_pans(mns):
    """Bâtiment 20×20, faîtage nord-sud au milieu : 106 m aux gouttières (x=30/49), 112 m au faîte (x≈40)."""
    for c in range(30, 50):
        mns[30:50, c] = 106.0 + 6.0 * (1 - abs(c + 0.5 - 40.0) / 10.0)


def test_toit_deux_pans_suit_le_mns_et_pas_un_plat():
    mns, mnt = rasters(_toit_deux_pans)
    m, fiches = ville.maillage_batiments([bati([rect(30, 50, 30, 50)])], mns, mnt, ZONE, 100.0)
    assert fiches[0]["toit"] == "pente"
    p, nr = m["positions"], m["normales"]
    toits = np.asarray(m["est_toit"])
    y = p[toits][:, 1]
    assert y.max() == pytest.approx(11.5, abs=0.8) and y.min() < 8.5          # faîte haut, gouttière basse
    # les pans sont inclinés : normales à composante X non nulle, et toujours tournées vers le ciel
    assert (nr[toits][:, 1] > 0).all() and np.abs(nr[toits][:, 0]).max() > 0.3
    # le sommet du plus haut point est au-dessus de l'axe du faîte (X local ≈ 40 - N/2)
    xs = p[toits][:, 0]
    assert abs(xs[np.argmax(y)] - (40 - N / 2)) < 2.5


def test_toit_en_pente_ne_laisse_pas_de_trou_ni_de_chevauchement():
    mns, mnt = rasters(_toit_deux_pans)
    m, _ = ville.maillage_batiments([bati([rect(30, 50, 30, 50)])], mns, mnt, ZONE, 100.0)
    p, ix, toits = m["positions"], m["indices"].reshape(-1, 3), np.asarray(m["est_toit"])
    aire_plan = 0.0
    for a, b, c in ix:
        if toits[a] and toits[b] and toits[c]:
            aire_plan += 0.5 * abs((p[b][0] - p[a][0]) * (p[c][2] - p[a][2]) - (p[c][0] - p[a][0]) * (p[b][2] - p[a][2]))
    assert aire_plan == pytest.approx(400.0, abs=1e-2)                          # projection = emprise exacte
    assert np.isfinite(p).all() and ix.max() < len(p)


def test_murs_suivent_la_ligne_de_toit_pignon():
    mns, mnt = rasters(_toit_deux_pans)
    m, _ = ville.maillage_batiments([bati([rect(30, 50, 30, 50)])], mns, mnt, ZONE, 100.0)
    p, toits = m["positions"], np.asarray(m["est_toit"])
    murs_y = p[~toits][:, 1]
    assert murs_y.max() > 10.0 and (murs_y[murs_y > -0.2]).min() < 8.5          # le haut des murs varie (pignon)


def test_mns_trouble_ou_plat_garde_le_toit_plat():
    def bruit(mns): mns[30:50, 30:50] = np.nan                                   # aucune mesure sous le bâtiment
    mns, mnt = rasters(bruit)
    _, fiches = ville.maillage_batiments([bati([rect(30, 50, 30, 50)], hauteur=8.0)], mns, mnt, ZONE, 100.0)
    assert fiches[0]["toit"] == "plat" and fiches[0]["source_hauteur"] == "bdtopo"
    mns, mnt = rasters(lambda m: m.__setitem__((slice(30, 50), slice(30, 50)), 112.0))
    _, fiches = ville.maillage_batiments([bati([rect(30, 50, 30, 50)])], mns, mnt, ZONE, 100.0)
    assert fiches[0]["toit"] == "plat"                                           # relief < 0,8 m
    mns, mnt = rasters(_toit_deux_pans)
    mns[30:50, 30:50][::2, ::2] = np.nan                                        # 25 % de trous : encore accepté
    mns[30:50, 30:50][1::2, ::2] = np.nan                                       # 50 % de trous : refusé
    _, fiches = ville.maillage_batiments([bati([rect(30, 50, 30, 50)])], mns, mnt, ZONE, 100.0)
    assert fiches[0]["toit"] == "plat"


def test_budget_de_triangles_borne_par_batiment():
    mns, mnt = rasters(_toit_deux_pans)
    m, _ = ville.maillage_batiments([bati([rect(30, 50, 30, 50)])], mns, mnt, ZONE, 100.0)
    nb_toit = int(np.asarray(m["est_toit"]).sum()) // 3
    assert 0 < nb_toit <= ville.TRIANGLES_TOIT_MAX
