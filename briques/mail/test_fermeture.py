"""Avec `MAIL_KEY`, plus rien ne se lit ni ne s'envoie sans clé. `MAIL_TENANT_COMMUN` garde la
boîte commune : le Cœur arrive sous plusieurs identités (web, Telegram, horloge)."""
import re

import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

import main

client = TestClient(main.app)
# Publiques par nature : santé, coquille de la page (aucune donnée), QR du courrier postal.
PUBLIQUES = {"/sante", "/", "/static/purify.min.js", "/repondre/{token}"}


@pytest.fixture(autouse=True)
def _ferme(monkeypatch):
    monkeypatch.setenv("MAIL_KEY", "cle-coeur")
    monkeypatch.delenv("MAIL_TENANT_COMMUN", raising=False)


def test_toute_route_de_donnees_refuse_sans_la_cle():
    ouvertes = []
    for route in main.app.routes:
        if not isinstance(route, APIRoute) or route.path in PUBLIQUES:
            continue
        chemin = re.sub(r"\{[^}]+\}", "x", route.path)
        for methode in route.methods:
            for entetes in ({}, {"X-API-Key": "devinee"}):
                r = client.request(methode, chemin, headers=entetes, json={})
                if r.status_code != 401:
                    ouvertes.append((methode, route.path, r.status_code))
    assert not ouvertes


def test_boite_commune_quelle_que_soit_l_identite(monkeypatch):
    monkeypatch.setenv("MAIL_TENANT_COMMUN", "public")
    for entetes in ({"X-API-Key": "cle-coeur"}, {"Authorization": "Bearer cle-coeur"},
                    {"X-API-Key": "cle-coeur", "X-User-Id": "Toussaint"}):
        assert main.tenant_actuel(entetes.get("X-API-Key"), entetes.get("Authorization"),
                                  entetes.get("X-User-Id")) == "public"
