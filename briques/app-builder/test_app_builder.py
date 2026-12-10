"""Filet hors-ligne de la brique app-builder : aucun réseau."""
import json

import pytest
from fastapi.testclient import TestClient

import main

c = TestClient(main.app)


def test_sante_et_alias():
    for chemin in ("/sante", "/health"):
        r = c.get(chemin)
        assert r.status_code == 200 and r.json()["brique"] == "app-builder"


def test_page_servie():
    r = c.get("/")
    assert r.status_code == 200 and "text/html" in r.headers["content-type"]
    assert "Strategic App Builder" in r.text


def test_questionnaire_json_valide():
    r = c.get("/questionnaire.json")
    assert r.status_code == 200
    phases = r.json()["phases"]
    assert phases and all(p["questions"] for p in phases)


def test_absence_de_fichier_donne_503(monkeypatch, tmp_path):
    monkeypatch.setattr(main, "RACINE", tmp_path)
    assert c.get("/").status_code == 503
    assert c.get("/questionnaire.json").status_code == 503
    assert c.get("/sante").json()["page"] is False


def test_fichiers_pwa_servis_et_liste_blanche():
    assert c.get("/icone.svg").status_code == 200
    assert c.get("/manifest.webmanifest").status_code == 200
    for interdit in ("main.py", "Dockerfile", "..%2fmain.py", "inconnu.txt"):
        assert c.get("/" + interdit).status_code == 404
