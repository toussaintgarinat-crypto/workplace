"""S275 — côté rail : le client_secret + la clé publiable sont renvoyés, et un paiement « créé »
est relu chez le prestataire (indépendamment du webhook). Aucun réseau : faux PaymentIntent."""
import types

import pytest
from fastapi.testclient import TestClient

import domaine
import fournisseurs
import main
import stockage

CLE = {"X-API-Key": "k-test"}


class _FauxStripe(fournisseurs.Stripe):
    statut_pi = "requires_payment_method"
    annules = []

    def __init__(self):
        pass

    def creer_paiement(self, compte, montant_cents, devise, commission_cents, description):
        return {"ref_externe": "pi_test_1", "statut": domaine.PAIEMENT_CREE,
                "client_secret": "pi_test_1_secret_x", "cle_publique": "pk_test_abc", "mode": "stripe"}

    def statut_paiement(self, paiement):
        return {"succeeded": domaine.PAIEMENT_PAYE, "canceled": domaine.PAIEMENT_ECHOUE}.get(
            _FauxStripe.statut_pi, paiement["statut"])

    def annuler_paiement(self, paiement):
        _FauxStripe.annules.append(paiement["ref_externe"])
        _FauxStripe.statut_pi = "canceled"


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(main, "API_KEYS", {"k-test"})
    monkeypatch.setattr(fournisseurs, "fournisseur", lambda: _FauxStripe())
    _FauxStripe.statut_pi = "requires_payment_method"
    _FauxStripe.annules = []
    return TestClient(main.app)


def _compte_actif(client):
    sol = main.solution_actuelle("k-test", None)
    c = stockage.creer_compte(sol, "acct_x", domaine.COMPTE_ACTIF, nom="Resto")
    return c["id"]


def test_paiement_renvoie_client_secret_et_cle_publique(client):
    r = client.post("/paiements", headers=CLE, json={
        "compte_connecte_id": _compte_actif(client), "montant_cents": 1500})
    assert r.status_code == 201
    j = r.json()
    assert j["statut"] == "cree" and j["client_secret"].startswith("pi_test_1_secret")
    assert j["cle_publique"] == "pk_test_abc"


def test_lecture_relit_le_prestataire_et_passe_payee_sans_webhook(client):
    pid = client.post("/paiements", headers=CLE, json={
        "compte_connecte_id": _compte_actif(client), "montant_cents": 1500}).json()["id"]
    assert client.get(f"/paiements/{pid}", headers=CLE).json()["statut"] == "cree"
    _FauxStripe.statut_pi = "succeeded"
    assert client.get(f"/paiements/{pid}", headers=CLE).json()["statut"] == "paye"


def test_annuler_un_paiement_non_confirme_le_rend_inutilisable(client):
    pid = client.post("/paiements", headers=CLE, json={
        "compte_connecte_id": _compte_actif(client), "montant_cents": 900}).json()["id"]
    r = client.post(f"/paiements/{pid}/annuler", headers=CLE)
    assert r.json()["statut"] == "echoue" and _FauxStripe.annules == ["pi_test_1"]


def test_annuler_un_paiement_deja_paye_ne_touche_a_rien(client):
    pid = client.post("/paiements", headers=CLE, json={
        "compte_connecte_id": _compte_actif(client), "montant_cents": 900}).json()["id"]
    _FauxStripe.statut_pi = "succeeded"
    r = client.post(f"/paiements/{pid}/annuler", headers=CLE)
    assert r.json()["statut"] == "paye" and _FauxStripe.annules == []
