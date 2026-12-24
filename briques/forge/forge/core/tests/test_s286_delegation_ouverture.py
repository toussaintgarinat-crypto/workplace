"""Une structure partagée par FORGE_DELEGATIONS s'ouvre, pas seulement se liste."""
from tests.s241_outils import base, integration  # noqa: F401
from tests.test_tva_validation import api  # noqa: F401
from tests.tva_outils import tva  # noqa: F401

pytestmark = integration


def _humain():
    """Utilisateur connecté au navigateur (pas le compte de service)."""
    import types

    from app.auth import get_current_user
    from app.main import app

    u = types.SimpleNamespace(sub="u", email="", org_id=None, est_service=False, venture_scopes=[])
    app.dependency_overrides[get_current_user] = lambda: u


async def _structure_de(proprietaire: str):
    from app.db import SessionLocal
    from app.models import Poles, Ventures

    async with SessionLocal() as s:
        v = Ventures(nom="Partagée", owner_id=proprietaire)
        s.add(v)
        await s.flush()
        p = Poles(nom="Ventes", type="sales", venture_id=str(v.id), owner_id=proprietaire)
        s.add(p)
        await s.commit()
        return str(v.id), str(p.id)


async def test_ouvrir_une_structure_partagee(api, monkeypatch):
    _humain()
    monkeypatch.setenv("FORGE_DELEGATIONS", "u:assistant")
    vid, pid = await _structure_de("assistant")
    assert (await api.get(f"/api/ventures/{vid}")).status_code == 200
    assert (await api.get(f"/api/poles/{pid}")).status_code == 200
    assert pid in [p["id"] for p in (await api.get("/api/poles")).json()]


async def test_sans_partage_la_structure_reste_invisible(api, monkeypatch):
    _humain()
    monkeypatch.setenv("FORGE_DELEGATIONS", "u:assistant")
    vid, pid = await _structure_de("un-autre")
    assert (await api.get(f"/api/ventures/{vid}")).status_code == 404
    assert (await api.get(f"/api/poles/{pid}")).status_code == 404
    assert pid not in [p["id"] for p in (await api.get("/api/poles")).json()]


async def test_poles_d_une_structure_d_autrui_ni_listes_ni_ajoutes(api, monkeypatch):
    _humain()
    monkeypatch.setenv("FORGE_DELEGATIONS", "u:assistant")
    partagee, _ = await _structure_de("assistant")
    autre, _ = await _structure_de("un-autre")
    assert len((await api.get(f"/api/ventures/{partagee}/poles")).json()) == 1
    assert (await api.get(f"/api/ventures/{autre}/poles")).status_code == 404
    assert (await api.post(f"/api/ventures/{autre}/poles", json={"nom": "Intrus"})).status_code == 404
