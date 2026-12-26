"""S227 : GET /ventures/{id}/dossier — agrégateur avec repli honnête par section."""
from __future__ import annotations

from types import SimpleNamespace

import httpx
import pytest

from app.auth import UserContext, get_current_user
import app.routers.ventures as ventures_mod


def _fake_user():
    return UserContext(sub="user-1", nom="Bob", avatar_emoji="🦊", org_id=None)


class _FakeResult:
    def __init__(self, rows=None):
        self._rows = rows or []

    def scalars(self):
        return self

    def all(self):
        return self._rows

    def scalar_one_or_none(self):
        return self._rows[0] if self._rows else None


class _FakeSession:
    def __init__(self, rows_by_call):
        # rows_by_call : liste de listes, une par appel .execute() consécutif
        # (venture, poles, audit_missions dans cet ordre côté handler).
        self._rows_by_call = list(rows_by_call)

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def execute(self, *a, **k):
        rows = self._rows_by_call.pop(0) if self._rows_by_call else []
        return _FakeResult(rows)


def _mk_venture(**kw):
    base = dict(
        id="11111111-1111-1111-1111-111111111111", owner_id="user-1",
        geo_object_id="geo-1", audit_id="audit-1", profil_entreprise={"organisation": "SARL"},
    )
    base.update(kw)
    return SimpleNamespace(**base)


@pytest.mark.parametrize("scenario", ["nominal", "geo_en_panne", "audit_en_panne", "deux_en_panne"])
async def test_dossier_agrege(client, app, monkeypatch, scenario):
    # NB : cette brique expose `client` (httpx.AsyncClient nu, sans .app — cf.
    # conftest.py) et `app` comme deux fixtures distinctes ; le fixture `app`
    # porte les dependency_overrides (même convention que test_ventures_s227.py).
    app.dependency_overrides[get_current_user] = _fake_user
    v = _mk_venture()
    monkeypatch.setattr(ventures_mod, "SessionLocal",
                        lambda: _FakeSession(rows_by_call=[[v], [], []]))
    monkeypatch.setattr(ventures_mod.settings, "GEO_URL", "http://geo.test")
    monkeypatch.setattr(ventures_mod.settings, "AUDIT_URL", "http://audit.test")
    monkeypatch.setattr(ventures_mod.settings, "INGESTION_URL", "http://ingestion.test")

    # `httpx.AsyncClient.get` est patché au niveau CLASSE : ça intercepte aussi
    # bien les appels sortants du routeur (geo/audit/ingestion, un nouveau
    # AsyncClient à chaque appel) QUE le `client` de test lui-même (qui est
    # aussi un AsyncClient, câblé sur l'ASGITransport de l'app). Pour toute URL
    # qui ne correspond à aucune brique externe simulée (i.e. l'appel du test
    # vers /api/ventures/...), on relaie vers l'implémentation d'origine —
    # sinon le test intercepterait sa propre requête vers l'app et ne
    # l'exécuterait jamais.
    _orig_get = httpx.AsyncClient.get

    async def _fake_get(self, url, **kw):
        url = str(url)
        if scenario in ("geo_en_panne", "deux_en_panne") and "geo.test" in url:
            raise httpx.ConnectError("geo down")
        if scenario in ("audit_en_panne", "deux_en_panne") and "audit.test" in url:
            raise httpx.ConnectError("audit down")
        if "geo.test" in url:
            return httpx.Response(200, json={"id": "geo-1", "metadata": {"nom": "Acme"}})
        if "audit.test" in url:
            return httpx.Response(200, json={"id": "audit-1", "statut": "termine"})
        if "ingestion.test" in url:
            return httpx.Response(200, json={"total": 0, "offset": 0, "documents": []})
        return await _orig_get(self, url, **kw)

    monkeypatch.setattr(httpx.AsyncClient, "get", _fake_get)

    r = await client.get(f"/api/ventures/{v.id}/dossier")
    app.dependency_overrides.clear()
    assert r.status_code == 200
    body = r.json()
    assert body["profilEntreprise"] == {"organisation": "SARL"}
    if scenario == "geo_en_panne":
        assert body["identite"]["statut"] == "indisponible"
        assert body["identite"]["geoObjectId"] == "geo-1"
        assert body["audit"]["id"] == "audit-1"
    elif scenario == "audit_en_panne":
        assert body["audit"]["statut"] == "indisponible"
        assert body["audit"]["auditId"] == "audit-1"
        assert body["identite"]["id"] == "geo-1"
    elif scenario == "deux_en_panne":
        assert body["identite"]["statut"] == "indisponible"
        assert body["audit"]["statut"] == "indisponible"
    else:
        assert body["identite"]["id"] == "geo-1"
        assert body["audit"]["id"] == "audit-1"


@pytest.mark.parametrize("helper", ["identite", "audit"])
async def test_dossier_corps_malforme_degrade_sans_500(client, app, monkeypatch, helper):
    """200 mais corps non-JSON sur geo OU sur audit : repli honnête, pas de 500
    (revue post-implémentation ; puis revue post-fusion wave 2 — les deux
    helpers avaient dérivé l'un de l'autre une fois déjà, `_lire_audit_business`
    n'était couvert que par ricochet via `_lire_identite`)."""
    app.dependency_overrides[get_current_user] = _fake_user
    v = _mk_venture()
    monkeypatch.setattr(ventures_mod, "SessionLocal",
                        lambda: _FakeSession(rows_by_call=[[v], [], []]))
    monkeypatch.setattr(ventures_mod.settings, "GEO_URL", "http://geo.test")
    monkeypatch.setattr(ventures_mod.settings, "AUDIT_URL", "http://audit.test")
    monkeypatch.setattr(ventures_mod.settings, "INGESTION_URL", "http://ingestion.test")

    _orig_get = httpx.AsyncClient.get

    async def _fake_get(self, url, **kw):
        url = str(url)
        # r.json() lève json.JSONDecodeError (sous-classe ValueError) sur le
        # helper ciblé par ce cas de paramétrage ; l'autre reste nominal.
        if "geo.test" in url:
            if helper == "identite":
                return httpx.Response(200, content=b"<html>pas du json</html>",
                                      headers={"content-type": "text/html"})
            return httpx.Response(200, json={"id": "geo-1", "metadata": {"nom": "Acme"}})
        if "audit.test" in url:
            if helper == "audit":
                return httpx.Response(200, content=b"<html>pas du json</html>",
                                      headers={"content-type": "text/html"})
            return httpx.Response(200, json={"id": "audit-1", "statut": "termine"})
        if "ingestion.test" in url:
            return httpx.Response(200, json={"total": 0, "offset": 0, "documents": []})
        return await _orig_get(self, url, **kw)

    monkeypatch.setattr(httpx.AsyncClient, "get", _fake_get)

    r = await client.get(f"/api/ventures/{v.id}/dossier")
    app.dependency_overrides.clear()
    assert r.status_code == 200
    body = r.json()
    if helper == "identite":
        assert body["identite"]["statut"] == "indisponible"
        assert body["identite"]["geoObjectId"] == "geo-1"
        assert body["audit"]["id"] == "audit-1"  # les autres sections restent intactes
    else:
        assert body["audit"]["statut"] == "indisponible"
        assert body["audit"]["auditId"] == "audit-1"
        assert body["identite"]["id"] == "geo-1"  # les autres sections restent intactes


async def test_dossier_documents_corps_inattendu_degrade_sans_500(client, app, monkeypatch):
    """200 mais corps JSON qui n'est pas un objet (liste brute) sur ingestion : repli à []."""
    app.dependency_overrides[get_current_user] = _fake_user
    v = _mk_venture()
    monkeypatch.setattr(ventures_mod, "SessionLocal",
                        lambda: _FakeSession(rows_by_call=[[v], [], []]))
    monkeypatch.setattr(ventures_mod.settings, "GEO_URL", "http://geo.test")
    monkeypatch.setattr(ventures_mod.settings, "AUDIT_URL", "http://audit.test")
    monkeypatch.setattr(ventures_mod.settings, "INGESTION_URL", "http://ingestion.test")

    _orig_get = httpx.AsyncClient.get

    async def _fake_get(self, url, **kw):
        url = str(url)
        if "geo.test" in url:
            return httpx.Response(200, json={"id": "geo-1", "metadata": {"nom": "Acme"}})
        if "audit.test" in url:
            return httpx.Response(200, json={"id": "audit-1", "statut": "termine"})
        if "ingestion.test" in url:
            # 200, JSON valide, mais pas un dict : .get("documents", []) planterait
            # sans le isinstance() guard.
            return httpx.Response(200, json=["oups", "pas-un-objet"])
        return await _orig_get(self, url, **kw)

    monkeypatch.setattr(httpx.AsyncClient, "get", _fake_get)

    r = await client.get(f"/api/ventures/{v.id}/dossier")
    app.dependency_overrides.clear()
    assert r.status_code == 200
    body = r.json()
    # Fix 3 (revue post-fusion) : "documents" est désormais une enveloppe
    # {statut, documents}, plus un [] bare — indiscernable sinon de « le client
    # n'a vraiment aucun document ».
    assert body["documents"] == {"statut": "indisponible", "documents": []}
    assert body["identite"]["id"] == "geo-1"  # les autres sections restent intactes


async def test_dossier_documents_indisponible_ingestion_injoignable(client, app, monkeypatch):
    """S227 fix (revue post-fusion, Fix 3) : INGESTION_URL configuré mais brique
    injoignable → repli honnête {"statut": "indisponible", ...}, pas un [] bare
    indiscernable d'un client sans aucun document."""
    app.dependency_overrides[get_current_user] = _fake_user
    v = _mk_venture()
    monkeypatch.setattr(ventures_mod, "SessionLocal",
                        lambda: _FakeSession(rows_by_call=[[v], [], []]))
    monkeypatch.setattr(ventures_mod.settings, "GEO_URL", "http://geo.test")
    monkeypatch.setattr(ventures_mod.settings, "AUDIT_URL", "http://audit.test")
    monkeypatch.setattr(ventures_mod.settings, "INGESTION_URL", "http://ingestion.test")

    _orig_get = httpx.AsyncClient.get

    async def _fake_get(self, url, **kw):
        url = str(url)
        if "geo.test" in url:
            return httpx.Response(200, json={"id": "geo-1", "metadata": {"nom": "Acme"}})
        if "audit.test" in url:
            return httpx.Response(200, json={"id": "audit-1", "statut": "termine"})
        if "ingestion.test" in url:
            raise httpx.ConnectError("ingestion down")
        return await _orig_get(self, url, **kw)

    monkeypatch.setattr(httpx.AsyncClient, "get", _fake_get)

    r = await client.get(f"/api/ventures/{v.id}/dossier")
    app.dependency_overrides.clear()
    assert r.status_code == 200
    body = r.json()
    assert body["documents"] == {"statut": "indisponible", "documents": []}
    assert body["identite"]["id"] == "geo-1"  # les autres sections restent intactes
    assert body["audit"]["id"] == "audit-1"


async def test_dossier_identite_introuvable_sur_404_geo(client, app, monkeypatch):
    """S227 fix (revue post-fusion, Fix 5) : un 404 de geo (objet supprimé,
    mauvais tenant, ...) est distinct d'une panne de transport — "introuvable",
    pas "indisponible"."""
    app.dependency_overrides[get_current_user] = _fake_user
    v = _mk_venture()
    monkeypatch.setattr(ventures_mod, "SessionLocal",
                        lambda: _FakeSession(rows_by_call=[[v], [], []]))
    monkeypatch.setattr(ventures_mod.settings, "GEO_URL", "http://geo.test")
    monkeypatch.setattr(ventures_mod.settings, "AUDIT_URL", "http://audit.test")
    monkeypatch.setattr(ventures_mod.settings, "INGESTION_URL", "http://ingestion.test")

    _orig_get = httpx.AsyncClient.get

    async def _fake_get(self, url, **kw):
        url = str(url)
        if "geo.test" in url:
            return httpx.Response(404, json={"detail": "Not found"})
        if "audit.test" in url:
            return httpx.Response(200, json={"id": "audit-1", "statut": "termine"})
        if "ingestion.test" in url:
            return httpx.Response(200, json={"total": 0, "offset": 0, "documents": []})
        return await _orig_get(self, url, **kw)

    monkeypatch.setattr(httpx.AsyncClient, "get", _fake_get)

    r = await client.get(f"/api/ventures/{v.id}/dossier")
    app.dependency_overrides.clear()
    assert r.status_code == 200
    body = r.json()
    assert body["identite"]["statut"] == "introuvable"
    assert body["identite"]["geoObjectId"] == "geo-1"
    assert body["audit"]["id"] == "audit-1"  # les autres sections restent intactes


async def test_lire_identite_url_invalide_degrade_sans_500(monkeypatch):
    """S227 (revue post-fusion, wave 2, Fix E) : `httpx.InvalidURL` (levée sur
    une URL malformée, ex. opérateur ayant mal renseigné GEO_URL) ne sous-classe
    PAS `httpx.HTTPError` — sans l'élargir dans le `except`, une URL cassée
    aurait fait 500 tout le dossier au lieu du repli honnête habituel."""
    monkeypatch.setattr(ventures_mod.settings, "GEO_URL", "http://[::1")
    resultat = await ventures_mod._lire_identite("geo-1")
    assert resultat == {"statut": "indisponible", "geoObjectId": "geo-1"}


async def test_dossier_404_venture_inexistante(client, app, monkeypatch):
    """S227 (revue post-fusion, wave 2, Fix cheap) : la branche "venture
    n'existe pas du tout" du 404 (distincte de "venture d'autrui", déjà
    couverte par test_client_lecture_404_sur_autre_venture) n'avait aucun test
    dédié. Session fake dont le SELECT venture ne renvoie aucune ligne."""
    app.dependency_overrides[get_current_user] = _fake_user
    vid = "99999999-9999-9999-9999-999999999999"
    monkeypatch.setattr(ventures_mod, "SessionLocal",
                        lambda: _FakeSession(rows_by_call=[[]]))
    r = await client.get(f"/api/ventures/{vid}/dossier")
    app.dependency_overrides.clear()
    assert r.status_code == 404


async def test_dossier_ouvert_au_compte_de_service(client, app, monkeypatch):
    """S289 : depuis Telegram l'adaptateur parle en compte de service (comme les pôles, S230)."""
    app.dependency_overrides[get_current_user] = lambda: UserContext(
        sub="service", nom="s", avatar_emoji="🤖", org_id=None, est_service=True)
    v = _mk_venture(geo_object_id=None, audit_id=None)
    monkeypatch.setattr(ventures_mod, "SessionLocal", lambda: _FakeSession(rows_by_call=[[v], [], []]))

    async def sans_documents(_vid):
        return {"statut": "indisponible"}

    monkeypatch.setattr(ventures_mod, "_lister_documents", sans_documents)
    r = await client.get(f"/api/ventures/{v.id}/dossier")
    app.dependency_overrides.clear()
    assert r.status_code == 200, r.text
