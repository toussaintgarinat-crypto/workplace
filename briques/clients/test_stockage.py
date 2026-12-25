import os
from pathlib import Path

import pytest

import stockage
from domaine import echeancier


@pytest.fixture
def p():
    return stockage.creer_projet("vA", "Site", {"numero": "DEVIS-1"}, echeancier("site", {"0": 1000}))


def test_projet_neuf(p):
    assert p["statut"] == "propose" and [e["etat"] for e in p["etapes"]] == ["a_venir"] * 2
    assert p["etapes"][0]["livrables"] == [] and p["etapes"][0]["parts"] == {"0": 400}


def test_lien_hache_et_revocable(p):
    j = stockage.creer_lien(p["id"])
    assert stockage.par_jeton(j)["id"] == p["id"]
    assert j.encode() not in Path(os.environ["CLIENTS_DB"]).read_bytes()
    stockage.revoquer(p["id"])
    assert stockage.par_jeton(j) is None


def test_nouveau_lien_remplace_l_ancien(p):
    ancien = stockage.creer_lien(p["id"])
    stockage.creer_lien(p["id"])
    assert stockage.par_jeton(ancien) is None


def test_lien_expire(p):
    assert stockage.par_jeton(stockage.creer_lien(p["id"], jours=-1)) is None


def test_une_seule_decision(p):
    assert stockage.decider(p["id"], "accepte", "Léa", "1.1.1.1") is True
    assert stockage.decider(p["id"], "refuse", "Léa", "1.1.1.1") is False
    preuve = stockage.lire_projet(p["id"], None)["preuve"]
    assert preuve["decision"] == "accepte" and "etat" not in preuve["instantane"]["etapes"][0]


def test_maj_etape_conditionnelle(p):
    assert stockage.maj_etape(p["id"], 1, ("a_venir",), etat="emission") is True
    assert stockage.maj_etape(p["id"], 1, ("a_venir",), etat="emission") is False
    assert stockage.lire_projet(p["id"], "vA")["etapes"][0]["etat"] == "emission"


def test_autre_structure(p):
    assert stockage.lire_projet(p["id"], "vB") is None
    assert stockage.lister("vB") == [] and len(stockage.lister("vA")) == len(stockage.lister(None)) == 1
