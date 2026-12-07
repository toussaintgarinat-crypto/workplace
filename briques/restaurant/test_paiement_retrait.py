"""S285 — à emporter payé au retrait : option du restaurateur, jamais pour la livraison."""
import uuid
from datetime import datetime

import pytest
from fastapi.testclient import TestClient

import main
from test_livraison import TOUS_LES_JOURS, _geocodage  # noqa: F401  (fixture autouse)

client = TestClient(main.app)


def _monde(retrait: bool, prod: bool = False, monkeypatch=None):
    r = client.post("/auth/inscription", json={
        "email": f"ret-{uuid.uuid4().hex[:8]}@exemple.fr", "mot_de_passe": "motdepasse1",
        "nom_restaurant": "Nami Test"}).json()
    h = {"Authorization": f"Bearer {r['session']}"}
    resto = r["restaurant"]["id"]
    assert client.patch(f"/restaurants/{resto}/vente/config", headers=h, json={
        "emporter_actif": True, "livraison_actif": True, "adresse": "resto", "rayon_km": 3,
        "paiement_retrait": retrait, "horaires": TOUS_LES_JOURS}).status_code == 200
    plat = client.post(f"/restaurants/{resto}/plats", headers=h, json={
        "nom": "Ramen", "prix_cents": 1400, "stock": 5, "categorie": "Plats"}).json()
    return h, resto, plat


def _cmd(resto, plat, mode="emporter"):
    return client.post(f"/r/{resto}/vente/commander", json={
        "mode": mode, "nom": "Camille", "telephone": "06 12 34 56 78", "adresse": "proche",
        "plats": [{"plat_id": plat["id"], "quantite": 1}]})


def test_retrait_en_production_sans_rail(monkeypatch):
    monkeypatch.setenv("RESTAURANT_ENV", "prod")
    h, resto, plat = _monde(True)
    info = client.get(f"/r/{resto}/vente").json()
    assert info["paiement"] == "retrait" and info["paiement_demo"] is False
    r = _cmd(resto, plat)
    assert r.status_code == 200, r.text
    assert r.json()["a_payer_au_retrait"] is True and r.json()["demo"] is False
    # La commande part en cuisine, mais n'est PAS marquée payée.
    vente = client.get(f"/restaurants/{resto}/ventes", headers=h).json()["ventes"][0]
    assert vente["statut"] == "en_preparation" and vente["moyen"] == "retrait" and vente["paye_le"] is None
    # Remise au client : la vente est terminée et devient payée.
    for s in ("prete", "terminee"):
        assert client.post(f"/restaurants/{resto}/ventes/{vente['id']}/statut", headers=h,
                           json={"statut": s}).status_code == 200
    hist = client.get(f"/restaurants/{resto}/ventes?toutes=true", headers=h).json()["ventes"]
    assert hist[0]["paye_le"] is not None


def test_livraison_refusee_sans_paiement_en_ligne(monkeypatch):
    monkeypatch.setenv("RESTAURANT_ENV", "prod")
    h, resto, plat = _monde(True)
    assert _cmd(resto, plat, "livraison").status_code == 503


def test_sans_option_la_prod_refuse_toujours(monkeypatch):
    monkeypatch.setenv("RESTAURANT_ENV", "prod")
    h, resto, plat = _monde(False)
    assert client.get(f"/r/{resto}/vente").json()["paiement"] is None
    assert _cmd(resto, plat).status_code == 503
