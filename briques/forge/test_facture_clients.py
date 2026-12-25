"""S288 — l'adaptateur sert l'espace clients : adresse, taux, PDF et refus lisibles."""
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import main
from test_gestion_s265 import _Rep


class _RepPdf(_Rep):
    content = b"%PDF-x"
    headers = {"content-disposition": 'attachment; filename="FACT-1.pdf"'}


@pytest.fixture
def faux_core(monkeypatch):
    appels, reponses = [], {}

    async def faux(client, methode, chemin, **kw):
        appels.append((methode, chemin, kw.get("json")))
        return reponses.get((methode, chemin), _Rep(200, {}))

    monkeypatch.setattr(main, "_appel_protege", faux)
    return appels, reponses


@pytest.fixture
def http():
    return TestClient(main.app)


def test_creer_transmet_l_adresse(http, faux_core):
    appels, _ = faux_core
    r = http.post("/facturation", json={"client": "Léa", "adresse_client": "1 rue A",
                                        "lignes": [{"description": "a", "prix_unitaire": 1}]})
    assert r.status_code == 200
    assert appels[-1][2]["clientAdresse"] == "1 rue A"


def test_lire_rend_l_adresse_et_le_taux(http, faux_core):
    _, rep = faux_core
    rep[("GET", "/api/facturation/f1")] = _Rep(200, {"clientAdresse": "1 rue A", "tvaRaux": 20})
    r = http.get("/facturation/f1")
    assert r.json()["client_adresse"] == "1 rue A" and r.json()["tva_taux"] == 20


def test_pdf_relaye(http, faux_core):
    _, rep = faux_core
    rep[("GET", "/api/facturation/f1/pdf")] = _RepPdf(200, {})
    r = http.get("/facturation/f1/pdf")
    assert r.headers["content-type"] == "application/pdf" and r.content == b"%PDF-x"


def test_pdf_409_garde_le_detail(http, faux_core):
    _, rep = faux_core
    rep[("GET", "/api/facturation/f1/pdf")] = _Rep(409, {"detail": "PDF impossible, il manque : adresse du client"})
    r = http.get("/facturation/f1/pdf")
    assert r.status_code == 409 and "adresse du client" in r.json()["detail"]


def test_emission_refusee_garde_le_detail(http, faux_core):
    _, rep = faux_core
    rep[("PATCH", "/api/facturation/f1")] = _Rep(409, {"detail": "Franchise : la facture ne peut pas porter de TVA."})
    r = http.post("/facturation/f1/statut", json={"statut": "envoyée"})
    assert r.status_code == 409
    assert r.json()["detail"] == "Franchise : la facture ne peut pas porter de TVA."


def test_pdf_reste_ferme_avec_x_entreprise(http, faux_core):
    r = http.get("/facturation/f1/pdf", headers={"X-Entreprise": "vA"})
    assert r.status_code == 403


def test_modifier_l_adresse_d_un_devis(http, faux_core):
    appels, rep = faux_core
    rep[("GET", "/api/facturation/d1")] = _Rep(200, {"type": "devis", "numero": "D-1"})
    rep[("PATCH", "/api/facturation/d1")] = _Rep(200, {"id": "d1", "numero": "D-1"})
    r = http.post("/facturation/d1/modifier", json={"adresse_client": "2 rue B"})
    assert r.status_code == 200
    assert appels[-1] == ("PATCH", "/api/facturation/d1", {"clientAdresse": "2 rue B"})


def test_l_adresse_d_une_facture_emise_ne_change_plus(http, faux_core):
    _, rep = faux_core
    rep[("GET", "/api/facturation/f1")] = _Rep(200, {"type": "facture", "statut": "envoyée", "numero": "F-1"})
    assert http.post("/facturation/f1/modifier", json={"adresse_client": "2 rue B"}).status_code == 409


def test_l_assistant_peut_saisir_l_adresse_du_client():
    manifeste = json.loads((Path(__file__).parent / "manifest.json").read_text())
    par_nom = {c["nom"]: c for c in manifeste["capacites"]}
    for nom in ("forge_facture_creer", "forge_facture_modifier"):
        assert "adresse_client" in par_nom[nom]["params"], nom
