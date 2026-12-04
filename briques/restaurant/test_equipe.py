"""Rôles d'équipe (S268) : cuisinier / barman / serveur, liste blanche fail-closed."""
import uuid

from fastapi.testclient import TestClient

import domaine
import main

client = TestClient(main.app)


def _patron(nom="Chez Equipe"):
    r = client.post("/auth/inscription", json={
        "email": f"eq-{uuid.uuid4().hex[:8]}@exemple.fr", "mot_de_passe": "motdepasse1",
        "nom_restaurant": nom}).json()
    return {"Authorization": f"Bearer {r['session']}"}, r["restaurant"]["id"]


def _membre(h, resto, nom, role, code="1234"):
    r = client.post(f"/restaurants/{resto}/equipe", headers=h,
                    json={"nom": nom, "role": role, "code": code})
    assert r.status_code == 200, r.text
    c = client.post("/auth/equipe", json={"restaurant_id": resto, "nom": nom, "code": code})
    assert c.status_code == 200, c.text
    return {"Authorization": f"Bearer {c.json()['session']}"}, c.json()


def test_permissions_pures():
    assert domaine.role_autorise("cuisinier", "GET", "/cuisine")
    assert domaine.role_autorise("cuisinier", "PATCH", "/plats/abc")
    assert not domaine.role_autorise("cuisinier", "POST", "/plats")
    assert not domaine.role_autorise("cuisinier", "GET", "/avis")
    assert domaine.role_autorise("serveur", "POST", "/tables/t1/paiement-especes")
    assert not domaine.role_autorise("barman", "GET", "/tickets")
    assert not domaine.role_autorise("inconnu", "GET", "/cuisine")
    assert not domaine.role_autorise("serveur", "GET", "/equipe")


def test_connexion_equipe_et_mauvais_code():
    h, resto = _patron()
    _membre(h, resto, "Léa", "cuisinier")
    assert client.post("/auth/equipe", json={"restaurant_id": resto, "nom": "Léa", "code": "9999"}).status_code == 401
    assert client.post("/auth/equipe", json={"restaurant_id": resto, "nom": "Inconnu", "code": "1234"}).status_code == 401
    assert client.post(f"/restaurants/{resto}/equipe", headers=h,
                       json={"nom": "léa", "role": "serveur", "code": "1234"}).status_code == 400   # nom pris
    assert client.post(f"/restaurants/{resto}/equipe", headers=h,
                       json={"nom": "X", "role": "patron", "code": "1234"}).status_code == 400
    assert client.post(f"/restaurants/{resto}/equipe", headers=h,
                       json={"nom": "Y", "role": "serveur", "code": "12"}).status_code == 400


def test_le_cuisinier_ne_fait_que_la_cuisine_et_les_portions():
    h, resto = _patron()
    plat = client.post(f"/restaurants/{resto}/plats", headers=h,
                       json={"nom": "Pavé", "prix_cents": 1800, "categorie": "Plats", "stock": 5}).json()
    cuis, info = _membre(h, resto, "Léa", "cuisinier")
    assert info["station"] == "cuisine"
    assert client.get(f"/restaurants/{resto}/cuisine", headers=cuis).status_code == 200
    # portions OK
    r = client.patch(f"/restaurants/{resto}/plats/{plat['id']}", headers=cuis, json={"stock": 3})
    assert r.status_code == 200 and r.json()["stock"] == 3
    # mais pas le prix, ni la carte, ni les réglages, ni les tickets, ni l'équipe
    assert client.patch(f"/restaurants/{resto}/plats/{plat['id']}", headers=cuis,
                        json={"prix_cents": 1}).status_code == 403
    assert client.post(f"/restaurants/{resto}/plats", headers=cuis, json={"nom": "X"}).status_code == 403
    assert client.delete(f"/restaurants/{resto}/plats/{plat['id']}", headers=cuis).status_code == 403
    assert client.patch(f"/restaurants/{resto}", headers=cuis, json={"nom": "Hack"}).status_code == 403
    assert client.get(f"/restaurants/{resto}/tickets", headers=cuis).status_code == 403
    assert client.get(f"/restaurants/{resto}/equipe", headers=cuis).status_code == 403
    assert client.get("/restaurants", headers=cuis).status_code in (403, 404)
    assert client.get("/auth/moi", headers=cuis).status_code in (403, 404)


def test_station_imposee_et_cloisonnement_entre_restaurants():
    h, resto = _patron()
    table = client.post(f"/restaurants/{resto}/tables", headers=h, json={"numero": "1"}).json()
    a = client.post(f"/restaurants/{resto}/plats", headers=h, json={"nom": "Steak", "categorie": "Plats"}).json()
    b = client.post(f"/restaurants/{resto}/plats", headers=h, json={"nom": "Bière", "categorie": "Boissons"}).json()
    client.post(f"/t/{table['code']}/commander", json={"convive": "S", "plats": [
        {"plat_id": a["id"], "quantite": 1}, {"plat_id": b["id"], "quantite": 1}]})
    bar, _ = _membre(h, resto, "Max", "barman")
    cmds = client.get(f"/restaurants/{resto}/cuisine?station=cuisine", headers=bar).json()["commandes"]
    assert [l["nom_plat"] for c in cmds for l in c["lignes"]] == ["Bière"]      # imposé
    # un membre d'un autre resto ne voit rien ici
    h2, resto2 = _patron("Autre")
    assert client.get(f"/restaurants/{resto2}/cuisine", headers=bar).status_code == 404


def test_serveur_encaisse_mais_ne_touche_pas_a_la_carte():
    h, resto = _patron()
    t = client.post(f"/restaurants/{resto}/tables", headers=h, json={"numero": "2"}).json()
    srv, _ = _membre(h, resto, "Tom", "serveur")
    assert client.get(f"/restaurants/{resto}/tables", headers=srv).status_code == 200
    assert client.get(f"/restaurants/{resto}/tables/{t['id']}/addition", headers=srv).status_code == 200
    assert client.post(f"/restaurants/{resto}/tables", headers=srv, json={"numero": "9"}).status_code == 403
    assert client.get(f"/restaurants/{resto}/avis", headers=srv).status_code == 403


def test_revocation_desactivation_et_changement_de_code():
    h, resto = _patron()
    cuis, _ = _membre(h, resto, "Léa", "cuisinier")
    mid = client.get(f"/restaurants/{resto}/equipe", headers=h).json()["equipe"][0]["id"]
    assert "code_hache" not in str(client.get(f"/restaurants/{resto}/equipe", headers=h).json())
    client.patch(f"/restaurants/{resto}/equipe/{mid}", headers=h, json={"code": "5678"})
    assert client.get(f"/restaurants/{resto}/cuisine", headers=cuis).status_code == 401   # ancien jeton mort
    assert client.post("/auth/equipe", json={"restaurant_id": resto, "nom": "Léa", "code": "1234"}).status_code == 401
    ok = client.post("/auth/equipe", json={"restaurant_id": resto, "nom": "Léa", "code": "5678"})
    assert ok.status_code == 200
    client.patch(f"/restaurants/{resto}/equipe/{mid}", headers=h, json={"actif": False})
    assert client.post("/auth/equipe", json={"restaurant_id": resto, "nom": "Léa", "code": "5678"}).status_code == 401
    assert client.delete(f"/restaurants/{resto}/equipe/{mid}", headers=h).json()["supprime"] is True


def test_un_autre_patron_ne_gere_pas_mon_equipe():
    h, resto = _patron()
    h2, _ = _patron("Voisin")
    assert client.get(f"/restaurants/{resto}/equipe", headers=h2).status_code == 404
    assert client.post(f"/restaurants/{resto}/equipe", headers=h2,
                       json={"nom": "Z", "role": "serveur", "code": "1234"}).status_code == 404


def test_websocket_equipe_et_jeton_invalide():
    import pytest
    from starlette.websockets import WebSocketDisconnect
    h, resto = _patron()
    cuis, _ = _membre(h, resto, "Léa", "cuisinier")
    tok = cuis["Authorization"].split()[1]
    with client.websocket_connect(f"/ws/cuisine/{resto}?session={tok}"):
        pass
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect(f"/ws/cuisine/{resto}?session=m.faux.1.9999999999.x"):
            pass
