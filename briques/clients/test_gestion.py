import json

import pytest
from fastapi.testclient import TestClient

import forge
import main

CLE = {"X-API-Key": "k"}


def devis(**surcharge):
    d = {"id": "d1", "numero": "DEVIS-1", "type": "devis", "client": "Léa", "email": "lea@example.org",
         "client_adresse": "1 rue A", "venture_id": "vA", "tva_taux": 0, "montant_ht": 1000.0,
         "montant_ttc": 1000.0, "emetteur": {"raison_sociale": "YOP", "iban": "FR76"},
         "lignes": json.dumps([{"description": "Site", "quantite": 1, "prixUnitaire": 1000, "tva": 0}])}
    return {**d, **surcharge}


@pytest.fixture
def faux(monkeypatch):
    monkeypatch.setenv("CLIENTS_KEY", "k")
    courant = {"d": devis()}

    async def lire(did):
        return courant["d"]

    async def tva(vid):
        return {"actif": False}

    monkeypatch.setattr(forge, "devis", lire)
    monkeypatch.setattr(forge, "tva", tva)
    return courant


@pytest.fixture
def http(faux):
    return TestClient(main.app)


def creer(http, entetes=CLE, **corps):
    return http.post("/projets", headers=entetes, json={
        "venture_id": "vA", "devis_id": "d1", "titre": "Site vitrine", "modele": "site", **corps})


def test_sans_cle(http):
    assert http.get("/projets").status_code == 401


def test_cle_non_configuree_jamais_ouvert(http, monkeypatch):
    monkeypatch.delenv("CLIENTS_KEY")
    assert http.get("/projets", headers=CLE).status_code == 503


def test_creation_nominale(http):
    r = creer(http)
    assert r.status_code == 201
    assert [e["montant_cents"] for e in r.json()["etapes"]] == [40000, 60000]
    assert r.json()["a_faire"] == "envoyer le lien au client"
    assert r.json()["devis"]["numero"] == "DEVIS-1"


def test_devis_avec_tva(http, faux):
    faux["d"] = devis(tva_taux=20, montant_ttc=1200.0,
                      lignes=[{"description": "Site", "prixUnitaire": 1000, "tva": 20}])
    assert [e["montant_cents"] for e in creer(http).json()["etapes"]] == [48000, 72000]


@pytest.mark.parametrize("surcharge,code,mot", [
    ({"venture_id": "vB"}, 404, "introuvable"),
    ({"venture_id": None}, 404, "introuvable"),
    ({"type": "facture"}, 422, "devis"),
    ({"email": ""}, 422, "e-mail"),
    ({"client_adresse": None}, 422, "adresse"),
    ({"montant_ht": 999.0}, 422, "total"),
])
def test_devis_refuse(http, faux, surcharge, code, mot):
    faux["d"] = devis(**surcharge)
    r = creer(http)
    assert r.status_code == code and mot in r.json()["detail"]
    assert http.get("/projets", headers=CLE).json() == []


def test_echeancier_faux_422(http):
    r = creer(http, modele="lots", etapes=[{"libelle": "a", "ht_cents": 1, "condition": "accord"}])
    assert r.status_code == 422 and "somme" in r.json()["detail"]


def test_une_autre_structure_ne_voit_rien(http):
    pid = creer(http).json()["id"]
    b = {**CLE, "X-Entreprise": "vB"}
    assert http.get("/projets", headers=b).json() == []
    assert http.get(f"/projets/{pid}", headers=b).status_code == 404
    assert http.get("/projets?venture_id=vA", headers=b).status_code == 403
    assert creer(http, entetes=b).status_code == 403


def test_lien_genere_puis_revoque(http, monkeypatch):
    monkeypatch.setenv("CLIENTS_PUBLIC_URL", "https://clients.example.org/")
    pid = creer(http).json()["id"]
    r = http.post(f"/projets/{pid}/lien", headers=CLE).json()
    assert r["lien"].startswith("https://clients.example.org/c/") and r["expire_le"]
    assert http.get(f"/projets/{pid}", headers=CLE).json()["a_faire"] == "attend le client"
    assert http.delete(f"/projets/{pid}/lien", headers=CLE).status_code == 200
    assert http.get(f"/projets/{pid}", headers=CLE).json()["a_faire"] == "envoyer le lien au client"


def test_forge_injoignable_502(monkeypatch):
    monkeypatch.setenv("CLIENTS_KEY", "k")
    monkeypatch.setenv("FORGE_ADAPTATEUR_URL", "http://127.0.0.1:1")
    r = creer(TestClient(main.app))
    assert r.status_code == 502


def test_page_sans_cle_et_sans_donnees(http):
    creer(http)
    r = http.get("/")
    assert r.status_code == 200 and "CLIENTS_API_BASE" in r.text and "</head>" in r.text
    assert "Léa" not in r.text and "innerHTML" not in r.text


def test_devis_de_la_structure(http, monkeypatch):
    vu = []

    async def lister(vid):
        vu.append(vid)
        return [{"id": "d1", "numero": "DEVIS-1", "client": "Léa", "montant_ht": 1000.0}]

    monkeypatch.setattr(forge, "devis_de", lister)
    assert http.get("/devis?venture_id=vA", headers=CLE).json()[0]["id"] == "d1" and vu == ["vA"]
    assert http.get("/devis", headers=CLE).status_code == 422
    assert http.get("/devis?venture_id=vB", headers={**CLE, "X-Entreprise": "vA"}).status_code == 403
