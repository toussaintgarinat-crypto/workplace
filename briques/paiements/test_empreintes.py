"""S279b — empreintes de carte côté rail : enregistrée seulement après relecture, débit unique
hors-session, refus banque ≠ faux payé, libération, cloisonnement par solution."""
import pytest
from fastapi.testclient import TestClient

import domaine
import fournisseurs
import main
import stockage

CLE = {"X-API-Key": "k-test"}
AUTRE = {"X-API-Key": "k-autre"}


class _Faux(fournisseurs.Mock):
    si_statut = "cree"          # ce que « Stripe » répond à la relecture
    debit = domaine.PAIEMENT_PAYE
    debits, liberes = [], []

    def creer_empreinte(self, compte, description):
        return {"customer_ref": "cus_1", "setup_ref": "seti_1", "statut": "cree",
                "client_secret": "seti_1_secret", "cle_publique": "pk_test_x", "mode": "stripe"}

    def statut_empreinte(self, e):
        if _Faux.si_statut == "enregistree":
            return {"statut": "enregistree", "pm_ref": "pm_1", "marque": "visa", "last4": "4242"}
        return {"statut": e["statut"]}

    def debiter_empreinte(self, compte, e, montant, devise, commission, description):
        _Faux.debits.append((montant, commission))
        return {"ref_externe": "pi_pen", "statut": _Faux.debit, "mode": "stripe"}

    def liberer_empreinte(self, e):
        _Faux.liberes.append(e["id"])


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(main, "API_KEYS", {"k-test", "k-autre"})
    monkeypatch.setattr(fournisseurs, "fournisseur", lambda: _Faux())
    _Faux.si_statut, _Faux.debit, _Faux.debits, _Faux.liberes = "cree", domaine.PAIEMENT_PAYE, [], []
    return TestClient(main.app)


def _empreinte(client, cle=CLE):
    sol = main.solution_actuelle(cle["X-API-Key"], None)
    cpt = stockage.creer_compte(sol, "acct_x", domaine.COMPTE_ACTIF, nom="Resto")["id"]
    r = client.post("/empreintes", headers=cle, json={"compte_connecte_id": cpt})
    assert r.status_code == 201
    return r.json()


def test_empreinte_creee_renvoie_secret_et_n_est_pas_enregistree_sur_parole(client):
    e = _empreinte(client)
    assert e["statut"] == "cree" and e["client_secret"] == "seti_1_secret" and e["cle_publique"] == "pk_test_x"
    assert client.get(f"/empreintes/{e['id']}", headers=CLE).json()["statut"] == "cree"
    assert client.post(f"/empreintes/{e['id']}/debiter", headers=CLE, json={"montant_cents": 500}).status_code == 409
    assert _Faux.debits == []


def test_relecture_enregistre_puis_un_seul_debit(client):
    e = _empreinte(client)
    _Faux.si_statut = "enregistree"
    lu = client.get(f"/empreintes/{e['id']}", headers=CLE).json()
    assert lu["statut"] == "enregistree" and lu["last4"] == "4242" and "client_secret" not in lu
    r = client.post(f"/empreintes/{e['id']}/debiter", headers=CLE,
                    json={"montant_cents": 2000, "commission_bps": 100})
    assert r.status_code == 201 and r.json()["statut"] == "paye" and r.json()["commission_cents"] == 20
    assert _Faux.debits == [(2000, 20)]
    # Double clic / rejeu : pas de second débit.
    assert client.post(f"/empreintes/{e['id']}/debiter", headers=CLE, json={"montant_cents": 2000}).status_code == 409
    assert len(_Faux.debits) == 1


def test_refus_banque_402_jamais_un_faux_paye_et_redebitable(client):
    e = _empreinte(client)
    _Faux.si_statut = "enregistree"
    client.get(f"/empreintes/{e['id']}", headers=CLE)
    _Faux.debit = domaine.PAIEMENT_ECHOUE
    assert client.post(f"/empreintes/{e['id']}/debiter", headers=CLE, json={"montant_cents": 900}).status_code == 402
    assert client.get(f"/empreintes/{e['id']}", headers=CLE).json()["statut"] == "enregistree"
    _Faux.debit = domaine.PAIEMENT_PAYE
    assert client.post(f"/empreintes/{e['id']}/debiter", headers=CLE, json={"montant_cents": 900}).status_code == 201


def test_liberation_idempotente_et_bloque_le_debit(client):
    e = _empreinte(client)
    _Faux.si_statut = "enregistree"
    client.get(f"/empreintes/{e['id']}", headers=CLE)
    assert client.post(f"/empreintes/{e['id']}/liberer", headers=CLE).json()["statut"] == "liberee"
    assert client.post(f"/empreintes/{e['id']}/liberer", headers=CLE).json()["statut"] == "liberee"
    assert _Faux.liberes == [e["id"]]                       # détachée une seule fois
    assert client.post(f"/empreintes/{e['id']}/debiter", headers=CLE, json={"montant_cents": 500}).status_code == 409


def test_cloisonnement_par_solution_et_authentification(client):
    e = _empreinte(client)
    for chemin, m in ((f"/empreintes/{e['id']}", "get"), (f"/empreintes/{e['id']}/liberer", "post")):
        assert getattr(client, m)(chemin, headers=AUTRE).status_code == 404
        assert getattr(client, m)(chemin).status_code in (401, 403)
    assert client.post(f"/empreintes/{e['id']}/debiter", headers=AUTRE, json={"montant_cents": 5}).status_code == 404


def test_compte_non_pret_refuse_et_mock_enregistre_d_emblee(client, monkeypatch):
    sol = main.solution_actuelle("k-test", None)
    cpt = stockage.creer_compte(sol, "acct_y", domaine.COMPTE_INCOMPLET, nom="X")["id"]
    assert client.post("/empreintes", headers=CLE, json={"compte_connecte_id": cpt}).status_code == 409
    monkeypatch.setattr(fournisseurs, "fournisseur", lambda: fournisseurs.Mock())
    cpt2 = stockage.creer_compte(sol, "acct_z", domaine.COMPTE_ACTIF, nom="Y")["id"]
    r = client.post("/empreintes", headers=CLE, json={"compte_connecte_id": cpt2}).json()
    assert r["statut"] == "enregistree" and r["mode"] == "mock"
