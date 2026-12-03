import itertools
import re
import time

import pytest
from fastapi.testclient import TestClient

import canaux
import main
import stockage

client = TestClient(main.app)
ENVOIS: list = []
_N = itertools.count()


@pytest.fixture(autouse=True)
def _reel(monkeypatch):
    ENVOIS.clear()
    monkeypatch.setenv("VERIFICATION_MODE", "reel")
    monkeypatch.setenv("VERIFICATION_SMTP_USER", "exp@example.com")
    monkeypatch.setenv("VERIFICATION_SMTP_PASSWORD", "pw")
    monkeypatch.setenv("TELEPHONIE_URL", "http://tel")
    monkeypatch.setenv("VERIFICATION_SMS_DE", "+33600000000")
    monkeypatch.setattr(canaux, "_smtp", lambda m: ENVOIS.append(("email", m["To"], m["Subject"], m.get_content())))
    monkeypatch.setattr(canaux, "_post_sms", lambda c: (ENVOIS.append(("sms", c["vers"], "", c["corps"])), 200)[1])


def _dem(**kw):
    base = {"canal": "email", "destinataire": f"moi{next(_N)}@example.com", "objet": "courrier recommandé"}
    base.update(kw)
    return client.post("/verifications/demander", json=base)


def _code():
    return re.search(r"\b(\d{6})\b", ENVOIS[-1][2] + ENVOIS[-1][3]).group(1)


def test_sante_dit_les_canaux():
    j = client.get("/sante").json()
    assert j["brique"] == "verification" and j["canaux"] == {"email": True, "sms": True}


def test_demande_email_puis_bon_code_usage_unique():
    r = _dem()
    assert r.status_code == 200 and r.json()["envoye"] is True
    assert "123456" not in r.text and "code" not in {k for k in r.json() if k == "code"}
    vid = r.json()["id"]
    ok = client.post(f"/verifications/{vid}/verifier", json={"code": _code()}).json()
    assert ok["ok"] is True
    deux = client.post(f"/verifications/{vid}/verifier", json={"code": _code()}).json()
    assert deux["ok"] is False and deux["raison"] == "deja_utilise"


def test_la_reponse_ne_contient_jamais_le_code():
    r = _dem()
    assert _code() not in r.text


def test_sms_part_par_telephonie():
    r = _dem(canal="sms", destinataire="+33612345678")
    assert r.status_code == 200 and ENVOIS[-1][0] == "sms" and "courrier recommandé" in ENVOIS[-1][3]


def test_mauvais_code_compte_les_essais_puis_bloque():
    vid = _dem().json()["id"]
    bon = _code()
    faux = "000000" if bon != "000000" else "111111"
    assert client.post(f"/verifications/{vid}/verifier", json={"code": faux}).json()["restants"] == 2
    assert client.post(f"/verifications/{vid}/verifier", json={"code": faux}).json()["restants"] == 1
    r = client.post(f"/verifications/{vid}/verifier", json={"code": faux}).json()
    assert r["raison"] == "essais_epuises"
    assert client.post(f"/verifications/{vid}/verifier", json={"code": bon}).json()["ok"] is False


def test_code_expire(monkeypatch):
    vid = _dem(duree_s=60).json()["id"]
    bon = _code()
    reel = time.time
    monkeypatch.setattr(stockage.time, "time", lambda: reel() + 120)
    assert client.post(f"/verifications/{vid}/verifier", json={"code": bon}).json()["raison"] == "expire"


def test_format_de_code_invalide_est_un_essai_rate():
    vid = _dem().json()["id"]
    r = client.post(f"/verifications/{vid}/verifier", json={"code": "12ab56"}).json()
    assert r["ok"] is False and r["restants"] == 2
    assert client.post(f"/verifications/{vid}/verifier", json={"code": "١٢٣٤٥٦"}).json()["ok"] is False


def test_le_code_n_est_pas_stocke_en_clair():
    vid = _dem().json()["id"]
    bon = _code()
    with stockage._conn() as c:
        ligne = str(dict(c.execute("SELECT * FROM verifications WHERE id=?", (vid,)).fetchone()))
    assert bon not in ligne


def test_destinataire_invalide_et_canal_inconnu():
    assert _dem(destinataire="pas-un-mail").status_code == 422
    assert _dem(canal="sms", destinataire="0612345678").status_code == 422
    assert _dem(canal="pigeon").status_code == 422


def test_liste_blanche_de_destinataires(monkeypatch):
    monkeypatch.setenv("VERIFICATION_DESTINATAIRES_AUTORISES", "liste@example.com")
    assert _dem(destinataire="autre@example.com").status_code == 403
    assert _dem(destinataire="LISTE@example.com").status_code == 200


def test_cadence_limitee_par_destinataire(monkeypatch):
    monkeypatch.setenv("VERIFICATION_MAX_PAR_HEURE", "2")
    d = "cadence@example.com"
    assert _dem(destinataire=d).status_code == 200
    assert _dem(destinataire=d).status_code == 200
    assert _dem(destinataire=d).status_code == 429


def test_delai_minimum_entre_deux_codes(monkeypatch):
    monkeypatch.setenv("VERIFICATION_DELAI_MIN_S", "60")
    d = "delai@example.com"
    assert _dem(destinataire=d).status_code == 200
    assert _dem(destinataire=d).status_code == 429


def test_dry_run_n_envoie_rien(monkeypatch):
    monkeypatch.setenv("VERIFICATION_MODE", "dry_run")
    r = _dem(destinataire="dry@example.com")
    assert r.status_code == 200 and r.json()["envoye"] is False and ENVOIS == []


def test_reel_sans_canal_configure_refuse(monkeypatch):
    monkeypatch.delenv("VERIFICATION_SMTP_PASSWORD")
    assert _dem(destinataire="nocanal@example.com").status_code == 503


def test_echec_d_envoi_donne_502_et_ne_fuit_pas_le_code(monkeypatch, caplog):
    def casse(m):
        raise OSError("boom")
    monkeypatch.setattr(canaux, "_smtp", casse)
    r = _dem(destinataire="echec@example.com")
    assert r.status_code == 502 and True
    assert not re.search(r"\b\d{6}\b", caplog.text)


def test_isolation_entre_tenants(monkeypatch):
    monkeypatch.setenv("VERIFICATION_API_KEYS", "cle-a,cle-b")
    r = client.post("/verifications/demander", headers={"X-API-Key": "cle-a"},
                    json={"canal": "email", "destinataire": "iso@example.com", "objet": "x"})
    vid = r.json()["id"]
    bon = _code()
    autre = client.post(f"/verifications/{vid}/verifier", headers={"X-API-Key": "cle-b"}, json={"code": bon}).json()
    assert autre["ok"] is False and autre["raison"] == "introuvable"
    assert client.get(f"/verifications/{vid}", headers={"X-API-Key": "cle-b"}).status_code == 404
    assert client.post("/verifications/demander", headers={"X-API-Key": "mauvaise"},
                       json={"canal": "email", "destinataire": "a@b.co", "objet": "x"}).status_code == 401


def test_objet_multiligne_ne_casse_pas_le_message():
    _dem(destinataire="ml@example.com", objet="a\r\nBcc: pirate@x.com")
    assert "a Bcc: pirate@x.com" in ENVOIS[-1][3]   # aplati sur UNE ligne : jamais un en-tête
