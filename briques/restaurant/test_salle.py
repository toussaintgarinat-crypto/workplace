"""Plan de salle & statuts de tables (S269)."""
import uuid

from fastapi.testclient import TestClient

import domaine
import main

client = TestClient(main.app)


def _patron():
    r = client.post("/auth/inscription", json={
        "email": f"sa-{uuid.uuid4().hex[:8]}@exemple.fr", "mot_de_passe": "motdepasse1",
        "nom_restaurant": "Chez Salle"}).json()
    return {"Authorization": f"Bearer {r['session']}"}, r["restaurant"]["id"]


def _salle(h, resto):
    return {t["numero"]: t for t in client.get(f"/restaurants/{resto}/salle", headers=h).json()["tables"]}


def test_statut_pur():
    assert domaine.statut_table(0, 0, 0, 0) == "libre"
    assert domaine.statut_table(0, 0, 0, 0, "serveur") == "libre"
    assert domaine.statut_table(2, 1, 3000, 3000) == "commande"
    assert domaine.statut_table(2, 0, 3000, 3000) == "en_repas"
    assert domaine.statut_table(2, 0, 3000, 3000, "addition") == "a_encaisser"
    assert domaine.statut_table(2, 0, 3000, 0) == "a_cloturer"
    assert domaine.normaliser_forme("n'importe") == "carree"
    assert domaine.borner_pct(150) == 100.0 and domaine.borner_pct("x") is None


def test_positionner_une_table_et_la_retirer():
    h, resto = _patron()
    t = client.post(f"/restaurants/{resto}/tables", headers=h, json={"numero": "1"}).json()
    assert _salle(h, resto)["1"]["x"] is None                       # non placée
    r = client.patch(f"/restaurants/{resto}/tables/{t['id']}", headers=h,
                     json={"x": 30.5, "y": 120, "forme": "ronde", "places": 6, "numero": "A1"})
    assert r.status_code == 200
    s = _salle(h, resto)["A1"]
    assert (s["x"], s["y"], s["forme"], s["places"]) == (30.5, 100.0, "ronde", 6)
    client.patch(f"/restaurants/{resto}/tables/{t['id']}", headers=h, json={"x": None, "y": None})
    assert _salle(h, resto)["A1"]["x"] is None


def test_cycle_de_statut_et_appel_serveur():
    h, resto = _patron()
    t = client.post(f"/restaurants/{resto}/tables", headers=h, json={"numero": "5"}).json()
    plat = client.post(f"/restaurants/{resto}/plats", headers=h,
                       json={"nom": "Pâtes", "prix_cents": 1200, "categorie": "Plats"}).json()
    assert _salle(h, resto)["5"]["statut"] == "libre"
    client.post(f"/t/{t['code']}/commander", json={"convive": "Sarah",
                "plats": [{"plat_id": plat["id"], "quantite": 1}]})
    assert _salle(h, resto)["5"]["statut"] == "commande"
    cmd = client.get(f"/restaurants/{resto}/cuisine", headers=h).json()["commandes"][0]
    client.post(f"/restaurants/{resto}/commandes/{cmd['id']}/statut", headers=h, json={"statut": "servie"})
    assert _salle(h, resto)["5"]["statut"] == "en_repas"
    assert client.post(f"/t/{t['code']}/appeler", json={"motif": "nimporte"}).status_code == 400
    assert client.post(f"/t/{t['code']}/appeler", json={"motif": "addition"}).status_code == 200
    s = _salle(h, resto)["5"]
    assert s["statut"] == "a_encaisser" and s["appel"] == "addition" and s["reste_cents"] == 1200
    client.post(f"/restaurants/{resto}/tables/{t['id']}/appel/acquitter", headers=h)
    assert _salle(h, resto)["5"]["appel"] is None
    client.post(f"/t/{t['code']}/appeler", json={"motif": "serveur"})
    client.post(f"/restaurants/{resto}/tables/{t['id']}/paiement-especes", headers=h,
                json={"convive": "Sarah", "mode": "part"})
    assert _salle(h, resto)["5"]["statut"] == "a_cloturer"
    client.post(f"/restaurants/{resto}/tables/{t['id']}/cloturer", headers=h, json={})
    s = _salle(h, resto)["5"]
    assert s["statut"] == "libre" and s["appel"] is None            # clôture efface l'appel


def test_serveur_voit_la_salle_et_acquitte_mais_ne_deplace_pas():
    h, resto = _patron()
    t = client.post(f"/restaurants/{resto}/tables", headers=h, json={"numero": "2"}).json()
    client.post(f"/restaurants/{resto}/equipe", headers=h, json={"nom": "Tom", "role": "serveur", "code": "1234"})
    client.post(f"/restaurants/{resto}/equipe", headers=h, json={"nom": "Léa", "role": "cuisinier", "code": "1234"})
    tok = lambda n: {"Authorization": "Bearer " + client.post("/auth/equipe", json={
        "restaurant_id": resto, "nom": n, "code": "1234"}).json()["session"]}
    srv, cuis = tok("Tom"), tok("Léa")
    assert client.get(f"/restaurants/{resto}/salle", headers=srv).status_code == 200
    assert client.post(f"/restaurants/{resto}/tables/{t['id']}/appel/acquitter", headers=srv).status_code == 200
    assert client.patch(f"/restaurants/{resto}/tables/{t['id']}", headers=srv, json={"x": 1, "y": 1}).status_code == 403
    assert client.get(f"/restaurants/{resto}/salle", headers=cuis).status_code == 403


def test_cloisonnement_et_page():
    h, resto = _patron()
    h2, _ = _patron()
    t = client.post(f"/restaurants/{resto}/tables", headers=h, json={"numero": "1"}).json()
    assert client.get(f"/restaurants/{resto}/salle", headers=h2).status_code == 404
    assert client.patch(f"/restaurants/{resto}/tables/{t['id']}", headers=h2, json={"x": 1, "y": 1}).status_code == 404
    assert client.get("/salle").status_code == 200
