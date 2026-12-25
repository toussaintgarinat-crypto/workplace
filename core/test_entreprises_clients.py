"""S288 — l'espace clients d'une entreprise : capacités cadrées, en-tête, onglet relayé."""
import os
import sys
import tempfile

_T = tempfile.mkdtemp()
os.environ.setdefault("VAULT_SECRET", "test-secret-0123456789")
os.environ.setdefault("GATEWAY_KEY", "test")
os.environ.setdefault("AUTH_SESSION_SECRET", "test-session-secret-0123456789")
sys.path.insert(0, os.path.dirname(__file__))

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

import entreprises  # noqa: E402
import main  # noqa: E402
import outils  # noqa: E402
import outils_communs  # noqa: E402
from etat import registre  # noqa: E402

CAPACITES = {"clients_projets_lister", "clients_projet_creer", "clients_lien_generer",
             "clients_demander_paiement"}


@pytest.fixture(autouse=True)
def reglages(monkeypatch, tmp_path):
    monkeypatch.setattr(entreprises, "CHEMIN", tmp_path / "entreprises.json")
    registre.charger()


def dans(venture_id, fn):
    jeton = entreprises.ACTIVE.set({"id": venture_id, "nom": "A"})
    try:
        return fn()
    finally:
        entreprises.ACTIVE.reset(jeton)


def test_capacites_ouvertes_et_cadrees():
    assert CAPACITES <= dans("vA", lambda: entreprises.outils_autorises(registre))
    for nom in CAPACITES:
        assert dans("vA", lambda: entreprises.cadrer(nom, {}, registre))["venture_id"] == "vA"
        with pytest.raises(ValueError):
            dans("vA", lambda: entreprises.cadrer(nom, {"venture_id": "vB"}, registre))


def test_entete_entreprise():
    assert dans("vA", lambda: outils_communs._entetes_brique("clients"))["X-Entreprise"] == "vA"
    assert "X-Entreprise" not in outils_communs._entetes_brique("clients")
    assert "X-Entreprise" not in dans("vA", lambda: outils_communs._entetes_brique("agenda"))


def test_ce_qui_touche_le_client_demande_un_accord():
    caps = outils._capacites_dynamiques(registre)
    assert caps["clients_projets_lister"]["action"] is False
    assert caps["clients_projet_creer"]["action"] is True
    for nom in ("clients_lien_generer", "clients_demander_paiement"):
        assert caps[nom]["action"] is True and caps[nom]["sensibilite"] == "donnees"


@pytest.fixture
def web(monkeypatch):
    import auth
    from routers import clients_proxy

    vus = []

    class Faux:
        def __init__(self, **kw): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *a): return False

        async def request(self, methode, url, params=None, headers=None, content=None):
            vus.append((url, headers))
            if url.endswith("/"):
                return type("R", (), {"text": "<head></head>", "content": b"<head></head>",
                                      "status_code": 200, "headers": {"content-type": "text/html"}})()
            return type("R", (), {"content": b"[]", "status_code": 200, "headers": {}})()

    monkeypatch.setattr(clients_proxy.httpx, "AsyncClient", Faux)
    monkeypatch.setenv("CLIENTS_KEY", "k-clients")
    main.app.dependency_overrides[auth.exiger_session] = lambda: {"sub": "u"}
    yield TestClient(main.app), vus
    main.app.dependency_overrides.clear()


def test_onglet_relaye_et_cadre(web):
    http, vus = web
    page = http.get("/clients-app/e/vA/").text
    assert "window.CLIENTS_API_BASE='/clients-app/e/vA'" in page and "CLIENTS_VENTURE='vA'" in page
    assert http.get("/clients-app/e/vA/projets", headers={"X-Entreprise": "vB", "X-API-Key": "x"}).status_code == 200
    url, entetes = vus[-1]
    assert url.endswith("/projets")
    assert entetes["X-Entreprise"] == "vA" and entetes["X-API-Key"] == "k-clients"
    assert http.get("/clients-app/e/v'x/").status_code == 404


def test_sans_session_refus(monkeypatch):
    import auth

    monkeypatch.setattr(auth, "AUTH_ENABLED", True)
    r = TestClient(main.app, follow_redirects=False).get("/clients-app/e/vA/projets")
    assert r.status_code == 303 and "/auth/login" in r.headers["location"]


def test_requete_d_une_autre_origine_refusee(web):
    http, vus = web
    for entetes in ({"Sec-Fetch-Site": "same-site"}, {"Origin": "https://ailleurs.example"}):
        assert http.post("/clients-app/e/vA/projets/x/etapes/1/paiement", headers=entetes).status_code == 403
    assert not vus
