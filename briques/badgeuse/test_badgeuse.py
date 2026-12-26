import re
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

import main
import stockage

c = TestClient(main.app)
A, B = {"X-API-Key": "cle-a"}, {"X-API-Key": "cle-b"}


@pytest.fixture(autouse=True)
def mail(monkeypatch):
    boite = []
    monkeypatch.setattr(main, "envoyer_mail", lambda vers, sujet, corps: boite.append(corps) or True)
    return boite


def _adresse():
    return f"{uuid.uuid4().hex}@ex.fr"


def _code(mail, email, nom="Sam"):
    r = c.post("/api/codes", json={"email": email, "nom": nom, "accepte": True}, headers=A)
    assert r.status_code == 202, r.text
    return re.search(r"\b\d{6}\b", mail[-1]).group()


def _badge(mail, email=None, nom="Sam"):
    email = email or _adresse()
    r = c.post("/api/codes/verifier", json={"email": email, "code": _code(mail, email, nom)}, headers=A)
    return {**A, "X-Badge": r.json()["badge"]}


def test_inscription_puis_badge(mail):
    e = _adresse()
    moi = c.get("/api/moi", headers=_badge(mail, e)).json()["profil"]
    assert moi["nom"] == "Sam" and moi["email"] == e


def test_code_rejoue_refuse(mail):
    e = _adresse()
    corps = {"email": e, "code": _code(mail, e)}
    assert c.post("/api/codes/verifier", json=corps, headers=A).status_code == 200
    assert c.post("/api/codes/verifier", json=corps, headers=A).status_code == 403


def test_cinq_essais(mail):
    e = _adresse()
    bon = _code(mail, e)
    faux = "000000" if bon != "000000" else "111111"
    for _ in range(5):
        assert c.post("/api/codes/verifier", json={"email": e, "code": faux}, headers=A).status_code == 403
    assert c.post("/api/codes/verifier", json={"email": e, "code": bon}, headers=A).status_code == 403


def test_refus_de_saisie(mail):
    assert c.post("/api/codes", json={"email": _adresse(), "nom": "S", "accepte": False}, headers=A).status_code == 409
    assert c.post("/api/codes", json={"email": "pas-un-mail", "nom": "S", "accepte": True}, headers=A).status_code == 422
    assert c.post("/api/codes", json={"email": _adresse(), "nom": "  ", "accepte": True}, headers=A).status_code == 422


def test_trois_codes_par_dix_minutes(mail):
    e = _adresse()
    for _ in range(3):
        _code(mail, e)
    assert c.post("/api/codes", json={"email": e, "nom": "S", "accepte": True}, headers=A).status_code == 429


def test_mail_simule_503_sans_profil(monkeypatch):
    monkeypatch.setattr(main, "envoyer_mail", lambda *a: False)
    e = _adresse()
    assert c.post("/api/codes", json={"email": e, "nom": "Sam", "accepte": True}, headers=A).status_code == 503
    with stockage._conn() as db:
        for table in ("profils", "codes"):
            assert not db.execute(f"SELECT 1 FROM {table} WHERE email=?", (e,)).fetchone()


def test_nom_change_seulement_apres_verification(mail):
    e = _adresse()
    h = _badge(mail, e, "Sam")
    _code(mail, e, "Autre")
    assert c.get("/api/moi", headers=h).json()["profil"]["nom"] == "Sam"


def test_cloisonnement(mail):
    h = _badge(mail)
    assert c.post("/api/passages", json={"lieu": "r1", "repere": "4"}, headers=h).json()["profil"]["nom"] == "Sam"
    assert len(c.get("/api/moi/passages", headers=h).json()["passages"]) == 1
    assert c.get("/api/moi/passages", headers={**h, **B}).json()["passages"] == []


def test_purge_365_jours(mail):
    h = _badge(mail)
    c.post("/api/passages", json={"lieu": "vieux", "repere": "1"}, headers=h)
    with stockage._conn() as db:
        db.execute("UPDATE passages SET le=? WHERE lieu='vieux'",
                   ((datetime.now(timezone.utc) - timedelta(days=366)).isoformat(),))
    c.post("/api/passages", json={"lieu": "neuf", "repere": "1"}, headers=h)
    assert [p["lieu"] for p in c.get("/api/moi/passages", headers=h).json()["passages"]] == ["neuf"]


def test_revoquer_un_telephone(mail):
    h = _badge(mail)
    assert c.delete("/api/badge", headers=h).status_code == 200
    assert c.get("/api/moi", headers=h).status_code == 401


def test_effacement(mail):
    h = _badge(mail)
    c.post("/api/passages", json={"lieu": "efface", "repere": "1"}, headers=h)
    assert c.delete("/api/moi", headers=h).status_code == 200
    assert c.get("/api/moi", headers=h).status_code == 401
    with stockage._conn() as db:
        assert not db.execute("SELECT 1 FROM passages WHERE lieu='efface'").fetchone()


def test_cles(monkeypatch):
    assert c.get("/api/moi", headers={"X-API-Key": "faux"}).status_code == 401
    monkeypatch.setenv("BADGEUSE_KEYS", "")
    assert c.get("/api/moi", headers=A).status_code == 503
    assert c.get("/sante").status_code == 200


def test_envoi_simule_par_la_brique_mail_est_refuse(monkeypatch):
    class R:
        def __init__(self, mode): self.mode = mode
        def raise_for_status(self): pass
        def json(self): return {"envoye": True, "mode": self.mode}
    monkeypatch.undo()
    monkeypatch.setenv("MAIL_URL", "http://mail")
    for mode, attendu in (("simule", False), ("reel", True)):
        monkeypatch.setattr(main.httpx, "post", lambda *a, _m=mode, **k: R(_m))
        assert main.envoyer_mail("a@ex.fr", "s", "c") is attendu


def test_adresse_a_plusieurs_destinataires_refusee(mail):
    for e in ("x1,victime@ex.fr", "x;victime@ex.fr", "<victime@ex.fr>"):
        assert c.post("/api/codes", json={"email": e, "nom": "S", "accepte": True}, headers=A).status_code == 422


def test_plafond_global_d_envois(mail):
    main._DEMANDES.clear()
    for _ in range(main.PLAFOND_ENVOIS):
        _code(mail, _adresse())
    assert c.post("/api/codes", json={"email": _adresse(), "nom": "S", "accepte": True}, headers=A).status_code == 429
    main._DEMANDES.clear()
