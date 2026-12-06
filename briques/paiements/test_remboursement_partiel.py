"""S277 — remboursement partiel au rail : cumulable, jamais au-delà du payé, passe `rembourse`
quand tout est rendu. Fournisseur mock (paiement payé d'emblée)."""
import pytest
from fastapi.testclient import TestClient

import fournisseurs
import domaine
import main
import stockage

CLE = {"X-API-Key": "k-test"}


class _Rec(fournisseurs.Mock):
    appels = []

    def rembourser(self, paiement, montant_cents=None):
        _Rec.appels.append(montant_cents)
        return super().rembourser(paiement, montant_cents)


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(main, "API_KEYS", {"k-test"})
    monkeypatch.setattr(fournisseurs, "fournisseur", lambda: _Rec())
    _Rec.appels = []
    return TestClient(main.app)


def _paiement(client, montant=1000):
    sol = main.solution_actuelle("k-test", None)
    cc = stockage.creer_compte(sol, "acct_x", domaine.COMPTE_ACTIF, nom="Resto")
    r = client.post("/paiements", headers=CLE,
                    json={"compte_connecte_id": cc["id"], "montant_cents": montant})
    assert r.status_code == 201, r.text
    return r.json()


def test_partiel_puis_solde(client):
    p = _paiement(client)
    r = client.post(f"/paiements/{p['id']}/rembourser", headers=CLE, json={"montant_cents": 300})
    assert r.status_code == 200 and r.json()["statut"] == "paye" and r.json()["rembourse_cents"] == 300
    r = client.post(f"/paiements/{p['id']}/rembourser", headers=CLE)       # le reste
    assert r.json()["statut"] == "rembourse" and r.json()["rembourse_cents"] == 1000
    assert _Rec.appels == [300, None]


def test_jamais_au_dela_du_paye(client):
    p = _paiement(client)
    client.post(f"/paiements/{p['id']}/rembourser", headers=CLE, json={"montant_cents": 800})
    r = client.post(f"/paiements/{p['id']}/rembourser", headers=CLE, json={"montant_cents": 300})
    assert r.status_code == 409
    assert client.post(f"/paiements/{p['id']}/rembourser", headers=CLE,
                       json={"montant_cents": 0}).status_code == 422
