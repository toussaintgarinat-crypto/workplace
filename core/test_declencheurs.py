"""Déclencheurs entrants. $ cd core && python3 -m pytest test_declencheurs.py -v"""
import os
os.environ.setdefault("VAULT_SECRET", "test-secret-0123456789")
os.environ.setdefault("GATEWAY_KEY", "test")
os.environ.setdefault("AUTH_SESSION_SECRET", "test-session-secret-0123456789")

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

import declencheurs  # noqa: E402
import main  # noqa: E402
import proactif  # noqa: E402


@pytest.fixture(autouse=True)
def _iso(monkeypatch, tmp_path):
    monkeypatch.setattr(declencheurs, "DB", str(tmp_path / "d.db"))
    monkeypatch.setattr(proactif, "DB", str(tmp_path / "r.db"))
    proactif.init_db()
    declencheurs._fenetres.clear()

    async def _rien(*a, **k):
        return None
    monkeypatch.setattr(proactif, "_pousser_messagerie", _rien)


def _c():
    return TestClient(main.app)


def _creer(c):
    r = c.post("/declencheurs", json={"nom": "CI"})
    assert r.status_code == 200
    return r.json()


def test_secret_montre_une_fois_et_stocke_hache():
    c = _c(); d = _creer(c)
    assert "secret" in d and "secret" not in c.get("/declencheurs").json()["declencheurs"][0]
    assert d["secret"] not in open(declencheurs.DB, "rb").read().decode("latin1")


def test_recevoir_cree_un_rappel():
    c = _c(); d = _creer(c)
    r = c.post(f"/declencheurs/{d['id']}/recevoir", content="build ok",
               headers={"Authorization": f"Bearer {d['secret']}"})
    assert r.status_code == 200
    assert any("build ok" in x["corps"] for x in proactif.lister())


def test_mauvais_secret_et_inconnu_donnent_401():
    c = _c(); d = _creer(c)
    assert c.post(f"/declencheurs/{d['id']}/recevoir", headers={"Authorization": "Bearer x"}).status_code == 401
    assert c.post(f"/declencheurs/{'0'*32}/recevoir", headers={"Authorization": "Bearer x"}).status_code == 401
    assert c.post(f"/declencheurs/{d['id']}/recevoir").status_code == 401


def test_idempotence_x_event_id():
    c = _c(); d = _creer(c)
    h = {"Authorization": f"Bearer {d['secret']}", "X-Event-Id": "e1"}
    assert c.post(f"/declencheurs/{d['id']}/recevoir", content="a", headers=h).json() == {"ok": True}
    assert c.post(f"/declencheurs/{d['id']}/recevoir", content="a", headers=h).json()["doublon"] is True
    assert len(proactif.lister()) == 1


def test_trop_gros_et_limite_de_debit():
    c = _c(); d = _creer(c); h = {"Authorization": f"Bearer {d['secret']}"}
    assert c.post(f"/declencheurs/{d['id']}/recevoir", content="x" * 20000, headers=h).status_code == 413
    declencheurs._fenetres.clear()
    codes = [c.post(f"/declencheurs/{d['id']}/recevoir", content="y", headers=h).status_code for _ in range(32)]
    assert codes[-1] == 429


def test_suppression_revoque():
    c = _c(); d = _creer(c)
    assert c.delete(f"/declencheurs/{d['id']}").status_code == 200
    assert c.post(f"/declencheurs/{d['id']}/recevoir",
                  headers={"Authorization": f"Bearer {d['secret']}"}).status_code == 401


# ── Outils de l'assistant ────────────────────────────────────────────────────
import json  # noqa: E402

import outils  # noqa: E402


def _run(coro):
    import asyncio
    return asyncio.run(coro)


def test_outils_creer_confirmation_puis_lister_supprimer():
    r = json.loads(_run(outils.executer("declencheur_creer", {"nom": "CI"}, None)))
    assert r["confirmation_requise"] is True and declencheurs.lister("perso") == []
    r = json.loads(_run(outils.executer("declencheur_creer", {"nom": "CI", "confirme": True}, None)))
    assert r["secret"] and r["chemin"].endswith("/recevoir")
    liste = json.loads(_run(outils.executer("declencheur_lister", {}, None)))["declencheurs"]
    assert [x["nom"] for x in liste] == ["CI"] and "secret" not in liste[0]
    assert json.loads(_run(outils.executer("declencheur_supprimer", {"id": r["id"]}, None)))["confirmation_requise"]
    assert json.loads(_run(outils.executer("declencheur_supprimer", {"id": r["id"], "confirme": True}, None)))["ok"]
