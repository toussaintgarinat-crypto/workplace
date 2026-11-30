"""S251b — API de la brique jumeaux : tâche de fond, isolation, échecs honnêtes, contrat manifeste."""
import json
import os
import time

import numpy as np
import pytest
from fastapi.testclient import TestClient

import glb
import main
import stockage
import ville


def un_glb():
    pos = np.array([[0, 0, 0], [1, 0, 0], [0, 1, 0]], dtype=np.float32)
    return glb.ecrire_glb([{"nom": "t", "positions": pos, "normales": np.tile([0, 0, 1], (3, 1)),
                            "couleurs": np.full((3, 3), 128, np.uint8), "indices": np.array([0, 1, 2])}])


META = {"batiments": 3, "hauteur_batiment_max_m": 20.0, "sol_min_m": 100.0, "sol_max_m": 105.0, "emprise_m": 100.0,
        "licence": "LO 2.0", "attribution": "© IGN", "limites": ["géométrique"]}


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(ville, "creer_depuis_sources", lambda zone, client=None: (un_glb(), dict(META)))
    return TestClient(main.app)


def attendre(client, identifiant, cle=None, delai=5.0):
    fin = time.time() + delai
    while time.time() < fin:
        j = client.get(f"/jumeaux/{identifiant}", headers={"X-API-Key": cle} if cle else {}).json()
        if j["statut"] != "en_cours":
            return j
        time.sleep(0.05)
    raise AssertionError("la construction ne se termine pas")


def test_cycle_complet_creer_lire_telecharger_supprimer(client):
    r = client.post("/jumeaux/ville", json={"latitude": 43.6045, "longitude": 1.4437, "rayon_m": 100, "nom": "Capitole"})
    assert r.status_code == 202 and r.json()["statut"] == "en_cours"
    ident = r.json()["id"]
    j = attendre(client, ident)
    assert j["statut"] == "pret" and j["nom"] == "Capitole" and j["meta"]["batiments"] == 3
    assert j["zone"]["rayon_m"] == 100
    f = client.get(f"/jumeaux/{ident}/modele.glb")
    assert f.status_code == 200 and f.headers["content-type"] == "model/gltf-binary"
    assert glb.lire_entete(f.content)["asset"]["version"] == "2.0"
    assert ident in [x["id"] for x in client.get("/jumeaux").json()["jumeaux"]]
    assert client.delete(f"/jumeaux/{ident}").json()["ok"] is True
    assert client.get(f"/jumeaux/{ident}").status_code == 404
    assert client.get(f"/jumeaux/{ident}/modele.glb").status_code == 404
    assert client.delete(f"/jumeaux/{ident}").status_code == 404


def test_lieu_passe_par_le_geocodeur(client, monkeypatch):
    vus = {}
    monkeypatch.setattr(ville, "geocoder", lambda lieu, c: (vus.setdefault("lieu", lieu) and 43.6, 1.44, "Adresse trouvée"))
    r = client.post("/jumeaux/ville", json={"lieu": "  place du Capitole  "})
    assert r.status_code == 202 and vus["lieu"] == "place du Capitole" and r.json()["nom"] == "Adresse trouvée"
    attendre(client, r.json()["id"])


def test_lieu_introuvable_est_refuse_en_422(client, monkeypatch):
    def introuvable(lieu, c): raise ville.ErreurSource("Lieu introuvable en France : « x ».")
    monkeypatch.setattr(ville, "geocoder", introuvable)
    r = client.post("/jumeaux/ville", json={"lieu": "x"})
    assert r.status_code == 422 and "introuvable" in r.json()["detail"]


@pytest.mark.parametrize("corps", [{}, {"lieu": "  "}, {"latitude": 43.6}, {"latitude": 43.6, "longitude": 1.4, "rayon_m": 9999},
                                   {"latitude": 999, "longitude": 1.4}])
def test_entrees_invalides_422_et_rien_n_est_cree(client, corps):
    avant = len(client.get("/jumeaux").json()["jumeaux"])
    assert client.post("/jumeaux/ville", json=corps).status_code == 422
    assert len(client.get("/jumeaux").json()["jumeaux"]) == avant


def test_source_indisponible_donne_echec_avec_la_raison(monkeypatch):
    def panne(zone, client=None): raise ville.ErreurSource("Service BD TOPO de l'IGN indisponible (ConnectError).")
    monkeypatch.setattr(ville, "creer_depuis_sources", panne)
    c = TestClient(main.app)
    j = attendre(c, c.post("/jumeaux/ville", json={"latitude": 43.6, "longitude": 1.44}).json()["id"])
    assert j["statut"] == "echec" and "BD TOPO" in j["message"]
    assert c.get(f"/jumeaux/{j['id']}/modele.glb").status_code == 404      # pas de modèle fictif


def test_erreur_inattendue_ne_tue_pas_le_thread_en_silence(monkeypatch):
    def bug(zone, client=None): raise RuntimeError("boum")
    monkeypatch.setattr(ville, "creer_depuis_sources", bug)
    c = TestClient(main.app)
    j = attendre(c, c.post("/jumeaux/ville", json={"latitude": 43.6, "longitude": 1.44}).json()["id"])
    assert j["statut"] == "echec" and "RuntimeError" in j["message"] and "boum" not in j["message"]


def test_isolation_entre_tenants(client):
    ident = client.post("/jumeaux/ville", json={"latitude": 43.6, "longitude": 1.44},
                        headers={"X-API-Key": "cle-alice"}).json()["id"]
    attendre(client, ident, "cle-alice")
    assert client.get(f"/jumeaux/{ident}", headers={"X-API-Key": "cle-alice"}).status_code == 200
    for bob in ({"X-API-Key": "cle-bob"}, {}):
        assert client.get(f"/jumeaux/{ident}", headers=bob).status_code == 404
        assert client.get(f"/jumeaux/{ident}/modele.glb", headers=bob).status_code == 404
        assert client.delete(f"/jumeaux/{ident}", headers=bob).status_code == 404
        assert ident not in [x["id"] for x in client.get("/jumeaux", headers=bob).json()["jumeaux"]]
    assert client.get(f"/jumeaux/{ident}", headers={"X-API-Key": "cle-alice"}).status_code == 200   # Bob n'a rien cassé


def test_cle_invalide_refusee_quand_des_cles_sont_configurees(client, monkeypatch):
    monkeypatch.setattr(main, "API_KEYS", {"bonne"})
    assert client.get("/jumeaux").status_code == 401
    assert client.get("/jumeaux", headers={"X-API-Key": "mauvaise"}).status_code == 401
    assert client.get("/jumeaux", headers={"X-API-Key": "bonne"}).status_code == 200


def test_trop_de_constructions_simultanees_429(client, monkeypatch):
    monkeypatch.setattr(main, "MAX_EN_COURS", 0)
    assert client.post("/jumeaux/ville", json={"latitude": 43.6, "longitude": 1.44}).status_code == 429


def test_travail_interrompu_par_un_redemarrage_devient_echec():
    ident = stockage.creer("t-redemarrage", "x", "ville", {})
    assert stockage.marquer_interrompus() >= 1
    j = stockage.lire("t-redemarrage", ident)
    assert j["statut"] == "echec" and "redémarrage" in j["message"]


def test_santé_et_page(client):
    assert client.get("/sante").json() == {"ok": True, "brique": "jumeaux", "version": main.VERSION}
    page = client.get("/")
    assert page.status_code == 200 and "Jumeaux numériques" in page.text
    assert client.get("/static/vendor/three/lib/three.module.js").status_code == 200
    assert client.get("/static/vendor/three/examples/jsm/loaders/GLTFLoader.js").status_code == 200


# ── Contrat manifeste ↔ routes ──────────────────────────────────────────────
def test_manifeste_chaque_capacite_pointe_une_vraie_route():
    manifeste = json.load(open(os.path.join(os.path.dirname(__file__), "manifest.json"), encoding="utf-8"))
    assert manifeste["version"] == main.VERSION and manifeste["port"] == 6260
    routes = {(m, r.path) for r in main.app.routes for m in getattr(r, "methods", set())}
    noms = [c["nom"] for c in manifeste["capacites"]]
    assert len(noms) == len(set(noms)) and all(n.startswith("jumeau") for n in noms)
    for cap in manifeste["capacites"]:
        assert (cap["methode"], cap["chemin"]) in routes, cap["nom"]
        for param in [p for p in cap["chemin"].replace("}", "{").split("{")[1::2]]:
            assert param in cap["params"] and cap["params"][param].get("requis"), cap["nom"]
        if cap["methode"] in ("POST", "DELETE"):
            assert cap["action"] is True, f"{cap['nom']} écrit : doit être gardée (action=true)"
            assert cap["sensibilite"] == {"POST": "reversible", "DELETE": "destructif"}[cap["methode"]]
        else:
            assert cap["action"] is False
