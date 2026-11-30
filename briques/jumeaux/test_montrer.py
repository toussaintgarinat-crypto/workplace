"""S257 tranche 1 — « montre-moi X » : un appel, un lien en vue rue, ou l'aveu honnête."""
import pytest
from fastapi.testclient import TestClient

import main
import montrer
import stockage
import ville
from test_api import META, un_glb, attendre

LAT, LON = 43.6045, 1.4437


def _vue(id_, x, z, date="2024-05-01"):
    return {"id": id_, "x": x, "z": z, "azimut": 90, "date": date, "producteur": "Alice", "licence": "CC-BY-SA-4.0",
            "sd": "https://x/sd.jpg", "hd": None, "miniature": None}


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(ville, "creer_depuis_sources", lambda zone, client=None: (un_glb(), dict(META)))
    monkeypatch.setattr(ville, "geocoder", lambda lieu, c: (LAT, LON, "Place du Capitole 31000 Toulouse"))
    return TestClient(main.app)


def _avec_vues(monkeypatch, vues, erreur=None):
    def faux(zone):
        if erreur:
            raise main.panoramax.ErreurPanoramax(erreur)
        return {"vues": vues}
    monkeypatch.setattr(main, "_panoramas_de_zone", faux)


def test_montre_moi_donne_un_lien_vue_rue_sur_la_vue_la_plus_proche(client, monkeypatch):
    _avec_vues(monkeypatch, [_vue("loin", 40, 40), _vue("proche", 3, -4), _vue("moyen", 20, 0)])
    r = client.post("/jumeaux/montrer", json={"lieu": "Capitole Toulouse"}, headers={"X-API-Key": "t1"})
    d = r.json()
    assert r.status_code == 200 and d["statut"] == "pret" and d["vue_de_rue"]["disponible"] is True
    assert d["lien"].endswith(f"/?id={d['id']}&mode=rue&pano=proche") and "mode=rue" not in d["lien_3d"]
    assert d["vue_de_rue"]["distance_au_lieu_m"] == 5 and d["vue_de_rue"]["licence"] == "CC-BY-SA-4.0"
    assert d["limites"] and "500 m" in d["limites"][0]
    assert client.get(f"/jumeaux/{d['id']}/modele.glb", headers={"X-API-Key": "t1"}).status_code == 200


def test_zone_sans_couverture_le_dit_et_donne_la_vue_3d(client, monkeypatch):
    _avec_vues(monkeypatch, [])
    d = client.post("/jumeaux/montrer", json={"lieu": "x"}, headers={"X-API-Key": "t2"}).json()
    assert d["statut"] == "pret" and d["vue_de_rue"]["disponible"] is False
    assert "Aucune vue de rue" in d["message"] and "mode=rue" not in d["lien"] and d["lien"] == d["lien_3d"]


def test_vue_trop_loin_du_lieu_n_est_pas_presentee_comme_le_lieu(client, monkeypatch):
    _avec_vues(monkeypatch, [_vue("lointaine", 150, 0)])
    d = client.post("/jumeaux/montrer", json={"lieu": "x"}, headers={"X-API-Key": "t3"}).json()
    assert d["vue_de_rue"]["disponible"] is False and "150 m" in d["vue_de_rue"]["raison"]
    assert "mode=rue" not in d["lien"]


def test_panne_panoramax_ne_fait_pas_echouer_le_jumeau(client, monkeypatch):
    _avec_vues(monkeypatch, [], erreur="Panoramax indisponible (ConnectError).")
    d = client.post("/jumeaux/montrer", json={"lieu": "x"}, headers={"X-API-Key": "t4"}).json()
    assert d["statut"] == "pret" and "ne répond pas" in d["message"] and d["vue_de_rue"]["disponible"] is False


def test_deuxieme_demande_reprend_le_meme_jumeau(client, monkeypatch):
    _avec_vues(monkeypatch, [_vue("p", 1, 1)])
    h = {"X-API-Key": "t5"}
    a = client.post("/jumeaux/montrer", json={"lieu": "x"}, headers=h).json()
    b = client.post("/jumeaux/montrer", json={"lieu": "x"}, headers=h).json()
    assert b["id"] == a["id"] and b["jumeau_reutilise"] is True and a["jumeau_reutilise"] is False
    assert len(client.get("/jumeaux", headers=h).json()["jumeaux"]) == 1


def test_autre_tenant_ne_reutilise_pas_le_jumeau_d_un_autre(client, monkeypatch):
    _avec_vues(monkeypatch, [_vue("p", 1, 1)])
    a = client.post("/jumeaux/montrer", json={"lieu": "x"}, headers={"X-API-Key": "alice"}).json()
    b = client.post("/jumeaux/montrer", json={"lieu": "x"}, headers={"X-API-Key": "bob"}).json()
    assert a["id"] != b["id"]


def test_construction_trop_longue_rend_en_cours_puis_reprend(monkeypatch):
    monkeypatch.setattr(montrer, "ATTENTE_MAX_S", 0.2)
    monkeypatch.setattr(montrer, "SONDAGE_S", 0.05)
    import threading
    libere = threading.Event()
    def lent(zone, client=None):
        libere.wait(5); return un_glb(), dict(META)
    monkeypatch.setattr(ville, "creer_depuis_sources", lent)
    monkeypatch.setattr(ville, "geocoder", lambda lieu, c: (LAT, LON, "Toulouse"))
    monkeypatch.setattr(main, "_panoramas_de_zone", lambda z: {"vues": [_vue("p", 1, 1)]})
    c = TestClient(main.app); h = {"X-API-Key": "lent"}
    a = c.post("/jumeaux/montrer", json={"lieu": "x"}, headers=h).json()
    assert a["statut"] == "en_cours" and "rappelle" in a["message"]
    libere.set(); attendre(c, a["id"], "lent")
    b = c.post("/jumeaux/montrer", json={"lieu": "x"}, headers=h).json()
    assert b["statut"] == "pret" and b["id"] == a["id"]


def test_echec_de_construction_rendu_tel_quel(monkeypatch):
    def panne(zone, client=None): raise ville.ErreurSource("Service BD TOPO de l'IGN indisponible (ConnectError).")
    monkeypatch.setattr(ville, "creer_depuis_sources", panne)
    monkeypatch.setattr(ville, "geocoder", lambda lieu, c: (LAT, LON, "Toulouse"))
    c = TestClient(main.app)
    d = c.post("/jumeaux/montrer", json={"lieu": "x"}, headers={"X-API-Key": "e"}).json()
    assert d["statut"] == "echec" and "BD TOPO" in d["message"] and "lien" not in d


def test_un_jumeau_en_echec_n_est_pas_reutilise(client, monkeypatch):
    _avec_vues(monkeypatch, [])
    zone = ville.zone_depuis(LAT, LON, 250, "x")
    ident = stockage.creer("rejeu", "x", "ville", zone); stockage.echouer(ident, "panne")
    d = client.post("/jumeaux/montrer", json={"lieu": "x"}, headers={"X-API-Key": "rejeu"}).json()
    assert d["id"] != ident


@pytest.mark.parametrize("corps", [{}, {"lieu": " "}, {"latitude": 43.6}, {"lieu": "x", "rayon_m": 9999}])
def test_entrees_invalides_422(client, corps):
    assert client.post("/jumeaux/montrer", json=corps).status_code == 422


def test_lieu_introuvable_422(monkeypatch):
    def non(lieu, c): raise ville.ErreurSource("Lieu introuvable en France : « x ».")
    monkeypatch.setattr(ville, "geocoder", non)
    assert TestClient(main.app).post("/jumeaux/montrer", json={"lieu": "x"}).status_code == 422


def test_la_page_sait_ouvrir_la_vue_rue_depuis_le_lien():
    page = TestClient(main.app).get("/").text
    assert 'get("mode") !== "rue"' in page and "ouvrirDirectement()" in page and 'q.get("pano")' in page
