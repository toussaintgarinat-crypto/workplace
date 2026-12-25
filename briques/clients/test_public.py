import pytest
from fastapi.testclient import TestClient

import public
import stockage
from domaine import echeancier, empreinte

DEVIS = {"numero": "DEVIS-1", "client": "Léa", "tva_taux": 0, "montant_ht": 1000, "montant_ttc": 1000,
         "emetteur": {"raison_sociale": "YOP", "iban": "FR76 1234"},
         "lignes": [{"description": "Site vitrine", "quantite": 1, "prixUnitaire": 1000, "tva": 0}]}


def projet(titre="Refonte", devis=DEVIS):
    return stockage.creer_projet("vA", titre, devis, echeancier("site", {"0": 100000}))


@pytest.fixture
def http():
    return TestClient(public.app, follow_redirects=False)


def test_lien_inconnu_expire_revoque_meme_404(http):
    p = projet()
    expire = stockage.creer_lien(p["id"], jours=-1)
    revoque = stockage.creer_lien(p["id"])
    stockage.revoquer(p["id"])
    reps = [http.get(f"/c/{j}") for j in ("inconnu", expire, revoque)]
    assert {r.status_code for r in reps} == {404} and len({r.text for r in reps}) == 1


def test_la_page_montre_le_devis_et_l_echeancier(http):
    r = http.get(f"/c/{stockage.creer_lien(projet()['id'])}")
    assert r.status_code == 200
    for attendu in ("Refonte", "Site vitrine", "400,00", "600,00", "article 293 B du CGI", "DEVIS-1"):
        assert attendu in r.text
    assert r.headers["cache-control"] == "no-store"
    assert r.headers["referrer-policy"] == "no-referrer"
    assert r.headers["x-robots-tag"] == "noindex"


def test_texte_hostile_inerte(http):
    j = stockage.creer_lien(projet("<script>alert(1)</script>")["id"])
    assert "<script>alert" not in http.get(f"/c/{j}").text


def test_accepter_garde_la_preuve(http):
    p = projet()
    j = stockage.creer_lien(p["id"])
    r = http.post(f"/c/{j}/decision", data={"decision": "accepte", "nom": "Léa Martin"},
                  headers={"CF-Connecting-IP": "9.9.9.9"})
    assert r.status_code == 303 and r.headers["location"] == f"/c/{j}"
    lu = stockage.lire_projet(p["id"], None)
    assert lu["statut"] == "accepte" and lu["preuve"]["ip"] == "9.9.9.9"
    assert lu["preuve"]["empreinte"] == empreinte(lu["preuve"]["instantane"])
    assert http.post(f"/c/{j}/decision", data={"decision": "refuse", "nom": "Léa"}).status_code == 409


@pytest.mark.parametrize("champs", [{"decision": "peut-être", "nom": "Léa"}, {"decision": "accepte", "nom": " L "},
                                    {"decision": "accepte", "nom": "a" * 101}, {"decision": "accepte"}])
def test_decision_invalide(http, champs):
    p = projet()
    j = stockage.creer_lien(p["id"])
    assert http.post(f"/c/{j}/decision", data=champs).status_code == 422
    assert stockage.lire_projet(p["id"], None)["statut"] == "propose"


def test_aucune_route_de_gestion(http):
    assert http.get("/projets").status_code == 404
    assert http.get("/sante").status_code == 200
    assert http.get("/docs").status_code == 404 and http.get("/openapi.json").status_code == 404


def test_prix_des_lignes_au_format_francais(http):
    r = http.get(f"/c/{stockage.creer_lien(projet()['id'])}")
    assert "1 000,00 €" in r.text.replace("\u202f", " ") and "1000 €" not in r.text
