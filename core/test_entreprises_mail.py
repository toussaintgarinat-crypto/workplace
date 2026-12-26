"""S287 — le mail d'une entreprise : ouvert seulement si son adresse est réglée, et cadré."""
import asyncio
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

import assistant  # noqa: E402
import entreprises  # noqa: E402
import main  # noqa: E402
import outils_communs  # noqa: E402
from etat import registre  # noqa: E402

PRO = "contact@yourownpro.com"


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


def test_mail_ferme_sans_adresse_ouvert_avec():
    assert "mail_lister" not in dans("vA", lambda: entreprises.outils_autorises(registre))
    entreprises.definir("vA", mail=PRO)
    permis = dans("vA", lambda: entreprises.outils_autorises(registre))
    assert {"mail_lister", "mail_lire", "mail_brouillon_repondre", "mail_composer",
            "mail_brouillon_envoyer", "mail_supprimer"} <= permis
    assert not {"mail_compte_connecter", "mail_demarchage_preparer", "mail_filtre_creer"} & permis


def test_entete_d_adresse():
    entreprises.definir("vA", mail=PRO)
    assert dans("vA", lambda: outils_communs._entetes_brique("mail"))["X-Adresse"] == PRO
    assert "X-Adresse" not in outils_communs._entetes_brique("mail")
    assert "X-Adresse" not in dans("vA", lambda: outils_communs._entetes_brique("agenda"))
    # entreprise sans adresse : jamais la boîte générale, la brique refusera
    assert dans("vB", lambda: outils_communs._entetes_brique("mail"))["X-Adresse"] == "aucune"


def test_consignes_nomment_l_adresse():
    sans = dans("vA", assistant.consignes_entreprise)
    entreprises.definir("vA", mail=PRO)
    avec = dans("vA", assistant.consignes_entreprise)
    assert PRO not in sans and "le mail" in sans.split("en « Général »")[0].split("Ouvert ici")[1]
    assert PRO in avec and "la base de connaissances, la mémoire" in avec


@pytest.fixture
def web(monkeypatch):
    import auth
    from routers import mail_proxy

    async def lister(_):
        return [{"id": "vA", "nom": "A", "agenda": "occupe"}]

    vus = []

    class Faux:
        def __init__(self, **kw): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *a): return False

        async def get(self, url, headers=None):
            vus.append(headers)
            return type("R", (), {"text": '<head><script src="/static/purify.min.js"></script></head>',
                                  "status_code": 200})()

        async def request(self, methode, url, params=None, headers=None, content=None):
            vus.append(headers)
            return type("R", (), {"content": b"{}", "status_code": 200, "headers": {}})()

    monkeypatch.setattr(entreprises, "lister", lister)
    monkeypatch.setattr(mail_proxy.httpx, "AsyncClient", Faux)
    main.app.dependency_overrides[auth.exiger_session] = lambda: {"sub": "u"}
    main.app.dependency_overrides[auth.exiger_session_api] = lambda: {"sub": "u"}
    yield TestClient(main.app), vus
    main.app.dependency_overrides.clear()


def test_reglage_web_de_l_adresse(web):
    http, _ = web
    assert http.patch("/assistant/entreprises/vA", json={"mail": " Contact@YourOwnPro.com "}).status_code == 200
    assert entreprises.reglage("vA") == {"agenda": "occupe", "calendrier_id": None, "mail": PRO}
    assert http.patch("/assistant/entreprises/vA", json={"mail": "pas une adresse"}).status_code == 400
    assert http.patch("/assistant/entreprises/vA", json={}).status_code == 400
    assert http.patch("/assistant/entreprises/vA", json={"mail": ""}).status_code == 200
    assert entreprises.reglage("vA")["mail"] is None


def test_onglet_mail_d_une_entreprise(web):
    http, vus = web
    assert http.get("/mail-app/e/vA/").status_code == 404
    entreprises.definir("vA", mail=PRO)
    page = http.get("/mail-app/e/vA/").text
    assert "window.MAIL_API_BASE='/mail-app/e/vA'" in page and "/mail-app/e/vA/static/" in page
    assert http.get("/mail-app/e/vA/mail", headers={"X-Adresse": "moi@x.fr"}).status_code == 200
    assert [v["X-Adresse"] for v in vus] == [PRO, PRO]
    http.get("/mail-app/mail", headers={"X-Adresse": "moi@x.fr"})
    assert "X-Adresse" not in vus[-1]
