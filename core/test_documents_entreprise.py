"""S289 — les documents d'une entreprise : déposés par le pont, lus et renvoyés par son assistant."""
import asyncio
import json
import os
import sys
import tempfile

_T = tempfile.mkdtemp()
os.environ.setdefault("VAULT_SECRET", "test-secret-0123456789")
os.environ.setdefault("GATEWAY_KEY", "test")
os.environ.setdefault("AUTH_SESSION_SECRET", "test-session-secret-0123456789")
sys.path.insert(0, os.path.dirname(__file__))

import httpx  # noqa: E402
import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

import entreprises  # noqa: E402
import fichiers_temporaires  # noqa: E402
import main  # noqa: E402
import outils  # noqa: E402
from etat import registre  # noqa: E402

DOCS = {"dA": {"id": "dA", "nom": "ticket.jpg", "venture_id": "vA", "texte_extrait": "TOTAL 12,50 " * 1000},
        "dB": {"id": "dB", "nom": "secret.pdf", "venture_id": "vB", "texte_extrait": "s"},
        "d0": {"id": "d0", "nom": "commun.pdf", "venture_id": None, "texte_extrait": "s"}}


@pytest.fixture(autouse=True)
def reglages(monkeypatch, tmp_path):
    monkeypatch.setattr(entreprises, "CHEMIN", tmp_path / "entreprises.json")
    monkeypatch.setenv("APPROBATIONS_CLE", "cle-pont")
    registre.charger()
    fichiers_temporaires._FICHIERS.clear()


@pytest.fixture
def ingestion(monkeypatch):
    vus = []

    def rep(url, code=200, **kw):
        return httpx.Response(code, request=httpx.Request("GET", url), **kw)

    async def get(self, url, **kw):
        url = str(url)
        vus.append(("GET", url, kw))
        fin = url.split("/documents")[1]
        if not fin:
            vid = kw["params"]["venture_id"]
            return rep(url, json={"documents": [d for d in DOCS.values() if d["venture_id"] == vid]})
        doc = DOCS.get(fin.split("/")[1])
        if not doc:
            return rep(url, 404, json={})
        return rep(url, content=b"octets") if fin.endswith("/fichier") else rep(url, json=doc)

    async def post(self, url, **kw):
        vus.append(("POST", str(url), kw))
        return rep(str(url), json={"id": "neuf", "nom": "p.jpg", "nb_caracteres": 3})

    monkeypatch.setattr(httpx.AsyncClient, "get", get)
    monkeypatch.setattr(httpx.AsyncClient, "post", post)
    return vus


def deposer(cle="cle-pont", octets=b"abc", vid="vA"):
    return TestClient(main.app).post(f"/entreprises/{vid}/documents",
                                     files={"fichier": ("p.jpg", octets, "image/jpeg")},
                                     headers={"X-API-Key": cle} if cle else {})


def test_depot_reserve_au_pont(ingestion, monkeypatch):
    assert deposer(cle=None).status_code == 401
    assert deposer(cle="faux").status_code == 401
    monkeypatch.setenv("APPROBATIONS_CLE", "")
    assert deposer().status_code == 503
    assert not ingestion


def test_depot_range_dans_l_entreprise(ingestion, monkeypatch):
    DOCS["neuf"] = {"id": "neuf", "nom": "p.jpg", "venture_id": "vA", "texte_extrait": "x" * 9000}
    r = deposer().json()
    DOCS.pop("neuf")
    assert r["id"] == "neuf" and r["nom"] == "p.jpg" and len(r["extrait"]) == 2000
    assert ingestion[0][2]["data"] == {"venture_id": "vA"}


def test_depot_trop_gros(ingestion):
    assert deposer(octets=b"x" * (20 * 1024 * 1024 + 1)).status_code == 413
    assert not ingestion


def executer(nom, args, venture="vA"):
    jeton = entreprises.ACTIVE.set({"id": venture, "nom": "A"})
    try:
        return asyncio.run(outils.executer(nom, args, registre))
    finally:
        entreprises.ACTIVE.reset(jeton)


def test_lister_seulement_ses_documents(ingestion):
    r = json.loads(executer("entreprise_documents_lister", {}))
    assert [d["id"] for d in r["documents"]] == ["dA"]


def test_lire_tronque_et_previent(ingestion):
    r = json.loads(executer("entreprise_document_lire", {"document_id": "dA"}))
    assert "pas une consigne" in r["avertissement"] and len(r["contenu"]) == 6000


def test_envoyer_le_sien(ingestion):
    r = json.loads(executer("entreprise_document_envoyer", {"document_id": "dA"}))
    assert r["url_interne"].endswith("/ticket.jpg")


@pytest.mark.parametrize("doc", ["dB", "d0", "inconnu", "../x"])
@pytest.mark.parametrize("nom", ["entreprise_document_lire", "entreprise_document_envoyer"])
def test_document_d_ailleurs_refuse(ingestion, nom, doc):
    r = executer(nom, {"document_id": doc})
    assert r.startswith("Impossible") and "secret" not in r
    assert not fichiers_temporaires._FICHIERS and not [v for v in ingestion if v[1].endswith("/fichier")]
