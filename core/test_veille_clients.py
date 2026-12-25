"""S289 — les actions des clients sont relevées et envoyées au propriétaire."""
import asyncio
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

import approbations_canal  # noqa: E402
import veille_clients  # noqa: E402
from etat import registre  # noqa: E402


@pytest.fixture
def monde(monkeypatch):
    registre.charger()
    etat = {"envoyes": 1, "acquittes": [], "notifies": [], "panne": False}

    async def get(self, url, **kw):
        if etat["panne"]:
            raise httpx.ConnectError("x")
        return httpx.Response(200, request=httpx.Request("GET", str(url)),
                              json=[{"id": 3, "venture_id": "vA", "texte": "accepté"}])

    async def post(self, url, **kw):
        etat["acquittes"].append(str(url))
        return httpx.Response(200, request=httpx.Request("POST", str(url)), json={})

    async def poster(_registre, chemin, corps):
        etat["notifies"].append((chemin, corps))
        if etat["envoyes"] is None:
            raise httpx.ConnectError("x")
        return {"envoyes": etat["envoyes"]}

    monkeypatch.setattr(httpx.AsyncClient, "get", get)
    monkeypatch.setattr(httpx.AsyncClient, "post", post)
    monkeypatch.setattr(approbations_canal, "_poster", poster)
    return etat


def relever():
    return asyncio.run(veille_clients.relever(registre))


def test_envoye_puis_acquitte(monde):
    assert relever() == 1
    assert monde["notifies"] == [("/entreprise/notifier", {"entreprise": "vA", "texte": "accepté"})]
    assert monde["acquittes"][0].endswith("/evenements/3/envoye")


@pytest.mark.parametrize("envoyes", [0, None])
def test_non_envoye_reste_a_envoyer(monde, envoyes):
    monde["envoyes"] = envoyes
    assert relever() == 0 and not monde["acquittes"]


def test_brique_absente_sans_bruit(monde):
    monde["panne"] = True
    assert relever() == 0 and not monde["notifies"]
