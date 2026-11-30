"""Vues de rue 360° (Panoramax) : conversion dans le repère du jumeau, déduplication, échecs honnêtes."""
import httpx
import pytest
from fastapi.testclient import TestClient

import main
import panoramax
import stockage
import ville
from test_api import META, un_glb, attendre

LAT, LON = 43.6045, 1.4437
ZONE = ville.zone_depuis(LAT, LON, 250, "test")


def feature(lon, lat, date="2024-09-02", azimut=90, producteur="barnes38", identifiant="p", sd=True, licence="CC-BY-SA-4.0"):
    return {"id": identifiant, "geometry": {"type": "Point", "coordinates": [lon, lat]},
            "properties": {"view:azimuth": azimut, "datetime": date + "T10:00:00+00:00",
                           "geovisio:producer": producteur, "license": licence},
            "assets": {"sd": {"href": f"https://x/{identifiant}/sd.jpg"} if sd else None,
                       "hd": {"href": f"https://x/{identifiant}/hd.jpg"}, "thumb": {"href": f"https://x/{identifiant}/t.jpg"}}}


def client_http(corps=None, statut=200, erreur=None, vus=None):
    def repond(req):
        if vus is not None:
            vus.append(dict(req.url.params))
        if erreur:
            raise erreur
        return httpx.Response(statut, json=corps if corps is not None else {"features": []})
    return httpx.Client(transport=httpx.MockTransport(repond))


def L93(lon, lat):
    return ville._L93.transform(lon, lat)


def test_la_position_est_exprimee_dans_le_repere_du_jumeau():
    cx, cy = ZONE["centre_l93"]
    lon_e, lat_e = ville._WGS.transform(cx + 100, cy)          # 100 m à l'EST du centre
    lon_n, lat_n = ville._WGS.transform(cx, cy + 100)          # 100 m au NORD
    corps = {"features": [feature(lon_e, lat_e, identifiant="est"), feature(lon_n, lat_n, identifiant="nord")]}
    with client_http(corps) as c:
        vues = {v["id"]: v for v in panoramax.chercher(ZONE, c)["vues"]}
    assert abs(vues["est"]["x"] - 100) < 1 and abs(vues["est"]["z"]) < 1
    assert abs(vues["nord"]["z"] + 100) < 1 and abs(vues["nord"]["x"]) < 1     # nord = Z négatif


def test_bbox_envoyee_couvre_la_zone_en_lon_lat():
    vus = []
    with client_http(vus=vus) as c:
        panoramax.chercher(ZONE, c)
    lon0, lat0, lon1, lat1 = (float(v) for v in vus[0]["bbox"].split(","))
    assert lon0 < LON < lon1 and lat0 < LAT < lat1 and 0.003 < lon1 - lon0 < 0.01


def test_une_seule_vue_par_cellule_la_plus_recente():
    corps = {"features": [feature(LON, LAT, date="2022-05-01", identifiant="vieille"),
                          feature(LON, LAT, date="2026-01-01", identifiant="neuve"),
                          feature(LON, LAT, date="2024-01-01", identifiant="milieu")]}
    with client_http(corps) as c:
        r = panoramax.chercher(ZONE, c)
    assert [v["id"] for v in r["vues"]] == ["neuve"] and r["images_trouvees"] == 3


def test_vues_inutilisables_ecartees():
    cx, cy = ZONE["centre_l93"]
    lon2, lat2 = ville._WGS.transform(cx + 50, cy)
    corps = {"features": [feature(LON, LAT, sd=False, identifiant="sans_image"),
                          feature(lon2, lat2, azimut=None, identifiant="sans_cap"),
                          {"id": "casse"}, feature(LON, LAT, identifiant="bonne")]}
    with client_http(corps) as c:
        assert [v["id"] for v in panoramax.chercher(ZONE, c)["vues"]] == ["bonne"]


def test_licence_et_producteur_ne_sont_jamais_inventes():
    corps = {"features": [{"id": "a", "geometry": {"coordinates": [LON, LAT]},
                           "properties": {"view:azimuth": 1}, "assets": {"sd": {"href": "https://x/sd.jpg"}}}]}
    with client_http(corps) as c:
        v = panoramax.chercher(ZONE, c)["vues"][0]
    assert v["licence"] == "inconnue" and v["producteur"] == "inconnu"


def test_aucune_image_est_une_liste_vide_pas_une_erreur():
    with client_http({"features": []}) as c:
        assert panoramax.chercher(ZONE, c)["vues"] == []


@pytest.mark.parametrize("kw", [{"statut": 503}, {"erreur": httpx.ConnectError("x")}])
def test_service_en_panne_leve_une_erreur_explicite(kw):
    with client_http(**kw) as c:
        with pytest.raises(panoramax.ErreurPanoramax, match="Panoramax indisponible"):
            panoramax.chercher(ZONE, c)


# ── Route ───────────────────────────────────────────────────────────────────
@pytest.fixture
def api(monkeypatch):
    meta = dict(META, centre_lat=LAT, centre_lon=LON, rayon_m=250, libelle="test")
    monkeypatch.setattr(ville, "creer_depuis_sources", lambda zone, client=None: (un_glb(), dict(meta)))
    main._CACHE_PANOS.clear()
    appels = []
    def faux(zone, client=None):
        appels.append(zone["rayon_m"]); return {"vues": [{"id": "v1"}], "images_trouvees": 1, "attribution": "A"}
    monkeypatch.setattr(panoramax, "chercher", faux)
    return TestClient(main.app), appels


def test_route_panoramas_et_cache(api):
    c, appels = api
    i = c.post("/jumeaux/ville", json={"lieu": "x", "rayon_m": 250}).json()["id"] if False else None
    ident = _creer(c)
    r1 = c.get(f"/jumeaux/{ident}/panoramas"); r2 = c.get(f"/jumeaux/{ident}/panoramas")
    assert r1.status_code == 200 and r1.json()["vues"] == [{"id": "v1"}] and r2.json() == r1.json()
    assert appels == [250]                               # le 2e appel vient du cache


def _creer(c, cle=None):
    import ville as v
    ville_geo = lambda lieu, client: (LAT, LON, "test")
    import pytest as _p
    mp = _p.MonkeyPatch(); mp.setattr(v, "geocoder", ville_geo)
    try:
        h = {"X-API-Key": cle} if cle else {}
        ident = c.post("/jumeaux/ville", json={"lieu": "x", "rayon_m": 250}, headers=h).json()["id"]
        attendre(c, ident, cle)
        return ident
    finally:
        mp.undo()


def test_route_jumeau_inconnu_404_et_echec_amont_502(api, monkeypatch):
    c, _ = api
    assert c.get("/jumeaux/inexistant/panoramas").status_code == 404
    ident = _creer(c)
    main._CACHE_PANOS.clear()
    def casse(zone, client=None): raise panoramax.ErreurPanoramax("Panoramax indisponible (X).")
    monkeypatch.setattr(panoramax, "chercher", casse)
    r = c.get(f"/jumeaux/{ident}/panoramas")
    assert r.status_code == 502 and "Panoramax indisponible" in r.json()["detail"]
