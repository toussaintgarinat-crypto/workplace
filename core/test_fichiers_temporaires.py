"""S289 — un fichier envoyé dans la conversation : lien à usage unique, jamais hors entreprise."""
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


@pytest.fixture(autouse=True)
def reglages(monkeypatch, tmp_path):
    monkeypatch.setattr(entreprises, "CHEMIN", tmp_path / "entreprises.json")
    registre.charger()
    fichiers_temporaires._FICHIERS.clear()


def chemin(url):
    return url[url.index("/assistant/"):]


def dans(venture_id, fn):
    jeton = entreprises.ACTIVE.set({"id": venture_id, "nom": "A"})
    try:
        return fn()
    finally:
        entreprises.ACTIVE.reset(jeton)


def test_une_seule_lecture_et_nom_propre():
    url = fichiers_temporaires.deposer('../Fac\r\nture "3" é.pdf', b"%PDF")
    nom = url.rsplit("/", 1)[1]
    assert nom.endswith(".pdf") and not set(nom) - set("abcdefghijklmnopqrstuvwxyz"
                                                         "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._-")
    c = TestClient(main.app)
    r = c.get(chemin(url))
    assert r.content == b"%PDF" and nom in r.headers["content-disposition"]
    assert c.get(chemin(url)).status_code == 404


def test_lien_expire(monkeypatch):
    url = fichiers_temporaires.deposer("a.pdf", b"x")
    monkeypatch.setattr(fichiers_temporaires, "_maintenant", lambda: 10**12)
    assert TestClient(main.app).get(chemin(url)).status_code == 404


def test_outil_propose_seulement_en_entreprise():
    noms = lambda: {s["function"]["name"] for s in outils.outils_pour(registre)}
    assert "entreprise_envoyer_pdf" not in noms()
    assert "entreprise_envoyer_pdf" in dans("vA", noms)
    assert "entreprise_envoyer_pdf" in dans("vA", lambda: entreprises.outils_autorises(registre))


def forge(monkeypatch, code, vus):
    async def get(self, url, **kw):
        vus.append((str(url), kw.get("headers") or {}))
        return httpx.Response(code, content=b"%PDF-1", request=httpx.Request("GET", str(url)),
                              headers={"content-disposition": 'attachment; filename="FACT-3.pdf"'})

    monkeypatch.setattr(httpx.AsyncClient, "get", get)


def executer(args):
    return dans("vA", lambda: asyncio.run(outils.executer("entreprise_envoyer_pdf", args, registre)))


def test_pdf_demande_avec_l_entreprise_puis_joint(monkeypatch):
    vus = []
    forge(monkeypatch, 200, vus)
    r = json.loads(executer({"document_id": "f1"}))
    assert vus[0][0].endswith("/facturation/f1/pdf") and vus[0][1]["X-Entreprise"] == "vA"
    assert r["ok"] and r["nom"] == "FACT-3.pdf" and r["url_interne"].endswith("/FACT-3.pdf")


def test_document_d_une_autre_entreprise(monkeypatch):
    forge(monkeypatch, 403, [])
    r = executer({"document_id": "fB"})
    assert "url_interne" not in r and "Impossible" in r and not fichiers_temporaires._FICHIERS


def test_identifiant_piege(monkeypatch):
    vus = []
    forge(monkeypatch, 200, vus)
    assert "Impossible" in executer({"document_id": "../gestion/ventures"}) and not vus
