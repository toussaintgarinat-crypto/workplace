import json
import re
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

import main

client = TestClient(main.app)


def _faux(monkeypatch, routes):
    def get(url, timeout=None, headers=None):
        assert headers and headers.get("Host") == "127.0.0.1:6240"
        chemin = url.removeprefix(main.STUDIO_URL)
        if chemin not in routes:
            return httpx.Response(404, request=httpx.Request("GET", url))
        v = routes[chemin]
        if isinstance(v, Exception):
            raise v
        return httpx.Response(200, json=v, request=httpx.Request("GET", url))
    monkeypatch.setattr(main.httpx, "get", get)


def test_sante_saine_meme_studio_eteint(monkeypatch):
    _faux(monkeypatch, {"/api/health": httpx.ConnectError("x")})
    assert client.get("/sante").json() == {"status": "ok", "version": main.VERSION, "studio": {"joint": False}}


def test_statut_et_injoignable(monkeypatch):
    _faux(monkeypatch, {"/api/health": {"status": "ok", "version": "9.9"}})
    assert client.get("/studio/statut").json()["version_studio"] == "9.9"
    _faux(monkeypatch, {"/api/health": httpx.ConnectError("x")})
    r = client.get("/studio/statut")
    assert r.status_code == 503 and "Lancer Game Studio" in r.json()["detail"]


def test_mondes_sans_contenu_complet(monkeypatch):
    _faux(monkeypatch, {"/api/universes": [{"id": "u1", "name": "Éclipse", "updated_at": "t", "gros": {"x": 1}}]})
    assert client.get("/studio/mondes").json() == {"mondes": [{"id": "u1", "name": "Éclipse", "updated_at": "t"}]}


def test_validation_et_id_invalide(monkeypatch):
    _faux(monkeypatch, {"/api/universes/u1/validation": {"valid": True, "errors": []}})
    assert client.get("/studio/mondes/u1/validation").json()["valid"] is True
    assert client.get("/studio/mondes/inconnu/validation").status_code == 404
    assert client.get("/studio/mondes/a%20b/validation").status_code == 422


def test_cle_api_exigee_si_configuree(monkeypatch):
    monkeypatch.setattr(main, "API_KEYS", {"k"})
    _faux(monkeypatch, {"/api/health": {"version": "1"}})
    assert client.get("/studio/statut").status_code == 401
    assert client.get("/studio/statut", headers={"X-API-Key": "k"}).status_code == 200


def test_manifeste_contrat():
    m = json.loads((Path(__file__).parent / "manifest.json").read_text())
    assert m["version"] == main.VERSION and m["port"] == 6270
    reelles = {(me, re.sub(r"\{[^}]+\}", "{}", r.path)) for r in main.app.routes for me in getattr(r, "methods", set())}
    for c in m["capacites"]:
        assert (c["methode"], re.sub(r"\{[^}]+\}", "{}", c["chemin"])) in reelles, c["nom"]
        assert c["methode"] == "GET" and c["action"] is False   # pont lecture seule
