"""Stations (cuisine / bar) et services (entrée / plat / dessert) — S267."""
import uuid

from fastapi.testclient import TestClient

import domaine
import main

client = TestClient(main.app)


def _resto():
    r = client.post("/auth/inscription", json={
        "email": f"st-{uuid.uuid4().hex[:8]}@exemple.fr", "mot_de_passe": "motdepasse1",
        "nom_restaurant": "Chez Station"}).json()
    return {"Authorization": f"Bearer {r['session']}"}, r["restaurant"]["id"]


def _plat(h, resto, **c):
    return client.post(f"/restaurants/{resto}/plats", headers=h, json=c).json()


def test_deduction_depuis_la_categorie():
    assert domaine.deduire_station("Boissons") == "bar"
    assert domaine.deduire_station("Bières") == "bar"
    assert domaine.deduire_station("Plats") == "cuisine"
    assert domaine.deduire_service("Entrées") == "entree"
    assert domaine.deduire_service("Desserts") == "dessert"
    assert domaine.deduire_service("Plats") == "plat"
    assert domaine.normaliser_station("nimporte", "Vins") == "bar"      # invalide → déduit
    assert domaine.normaliser_service("Entrée") == "entree"


def test_plat_recoit_station_et_service_par_defaut_et_modifiables():
    h, resto = _resto()
    assert _plat(h, resto, nom="Mojito", categorie="Cocktails")["station"] == "bar"
    p = _plat(h, resto, nom="Tartare", categorie="Entrées")
    assert (p["station"], p["service"]) == ("cuisine", "entree")
    r = client.patch(f"/restaurants/{resto}/plats/{p['id']}", headers=h,
                     json={"service": "plat"}).json()
    assert r["service"] == "plat"
    forcé = _plat(h, resto, nom="Café gourmand", categorie="Desserts", station="bar")
    assert forcé["station"] == "bar" and forcé["service"] == "dessert"


def test_commande_mixte_scindee_par_station_et_files_separees():
    h, resto = _resto()
    table = client.post(f"/restaurants/{resto}/tables", headers=h, json={"numero": "7"}).json()
    plat = _plat(h, resto, nom="Entrecôte", prix_cents=2200, categorie="Plats")
    biere = _plat(h, resto, nom="Bière", prix_cents=500, categorie="Boissons")
    r = client.post(f"/t/{table['code']}/commander", json={"convive": "Sarah", "plats": [
        {"plat_id": plat["id"], "quantite": 1}, {"plat_id": biere["id"], "quantite": 2}]})
    assert r.status_code == 200
    cuisine = client.get(f"/restaurants/{resto}/cuisine?station=cuisine", headers=h).json()["commandes"]
    bar = client.get(f"/restaurants/{resto}/cuisine?station=bar", headers=h).json()["commandes"]
    assert [l["nom_plat"] for c in cuisine for l in c["lignes"]] == ["Entrecôte"]
    assert [l["nom_plat"] for c in bar for l in c["lignes"]] == ["Bière"]
    assert cuisine[0]["lignes"][0]["service"] == "plat"
    tout = client.get(f"/restaurants/{resto}/cuisine", headers=h).json()["commandes"]
    assert len(tout) == 2
    # statuts indépendants : le bar sert sa commande, la cuisine garde la sienne
    client.post(f"/restaurants/{resto}/commandes/{bar[0]['id']}/statut", headers=h,
                json={"statut": "servie"})
    assert len(client.get(f"/restaurants/{resto}/cuisine", headers=h).json()["commandes"]) == 1
    # l'addition reste commune : 2200 + 2×500
    add = client.get(f"/t/{table['code']}/addition").json()
    assert add["total_cents"] == 3200


def test_ecran_bar_servi():
    assert client.get("/bar").status_code == 200
