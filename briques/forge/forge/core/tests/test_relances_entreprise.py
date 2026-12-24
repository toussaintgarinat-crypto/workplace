"""S287 — les relances se limitent à une structure ; sans `ventureId`, rien ne change."""
import datetime
import uuid

import pytest

from app import email, relances
from app.routers import relances as routeur
from tests.s241_outils import integration
from tests.tva_outils import facture, structure, tva, base  # noqa: F401

pytestmark = integration
J = datetime.date(2027, 4, 1)


@pytest.fixture
def envois(monkeypatch, tmp_path):
    partis = []

    async def noter(destinataire, *a):
        partis.append(destinataire)

    monkeypatch.setattr(email, "send", noter)
    monkeypatch.setattr(relances, "DB_PATH", str(tmp_path / "relances.db"))
    return partis


async def _deux():
    va, pa = await structure(nom="A")
    vb, pb = await structure(nom="B", siret="55555555500011")
    for pole, x in ((pa, "a"), (pb, "b")):
        await facture(pole, numero=f"F-{x}", client_email=f"{x}@client.fr", date_echeance="2027-03-05")
    return str(va.id), str(vb.id)


async def test_apercu_limite_a_la_structure(tva, envois):
    a, _ = await _deux()
    r = await relances.apercu("u", J, venture_id=a)
    assert [c["numero"] for c in r["a_relancer"]] == ["F-a"]


async def test_executer_n_envoie_pas_pour_b(tva, envois):
    a, _ = await _deux()
    await relances.executer("u", J, venture_id=a)
    assert envois == ["a@client.fr"]


async def test_journal_filtre(tva, envois):
    a, b = await _deux()
    await relances.executer("u", J)
    assert [l["numero"] for l in await relances.journal_de(a)] == ["F-a"]
    assert [l["numero"] for l in await relances.journal_de(b)] == ["F-b"]


async def test_sans_venture_inchange(tva, envois):
    await _deux()
    assert (await relances.apercu("u", J))["total"] == 2


async def test_structure_inconnue_ne_donne_rien(tva, envois):
    await _deux()
    assert (await relances.apercu("u", J, venture_id=str(uuid.uuid4())))["total"] == 0


def test_venture_invalide_422():
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from app.auth import get_current_user

    app = FastAPI()
    app.include_router(routeur.router)
    app.dependency_overrides[get_current_user] = lambda: type("U", (), {"sub": "u"})()
    http = TestClient(app)
    for chemin, methode in (("apercu", "get"), ("executer", "post")):
        assert getattr(http, methode)(f"/relances/impayes/{chemin}?ventureId=tout").status_code == 422
    assert http.get("/relances/journal?ventureId=tout").status_code == 422
