"""S279c — rappels de réservation : fenêtre, une seule fois, honnêteté de l'envoi, lien d'annulation."""
import asyncio
from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient

import main
import rappels
import reservation_domaine as rd
import stockage
from test_rail import _resto_avec_table_commandee

client = TestClient(main.app)


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    main._LIMITES_VENTE.clear()
    monkeypatch.setenv("RESTAURANT_PUBLIC_URL", "https://resto.test")
    for k in ("TELEPHONIE_URL", "TELEPHONIE_API_KEY", "RESTAURANT_SMS_DE", "MAIL_URL", "MAIL_API_KEY", "MAIL_KEY"):
        monkeypatch.delenv(k, raising=False)
    yield


def _cfg(**kw):
    return rd.normaliser_config({"actif": True, **kw})


def test_fenetre_de_rappel():
    cfg = _cfg(rappel_h=24)
    midi = datetime(2030, 1, 10, 12, 0)
    assert rd.rappel_du(cfg, "2030-01-10", "20:00", midi) is True
    assert rd.rappel_du(cfg, "2030-01-11", "20:00", midi) is False          # trop tôt (32 h)
    assert rd.rappel_du(cfg, "2030-01-10", "11:00", midi) is False          # créneau passé
    assert rd.rappel_du(_cfg(rappel_h=0), "2030-01-10", "20:00", midi) is False   # désactivé


def test_config_rappel_bornee():
    assert rd.normaliser_config({"rappel_h": 99999})["rappel_h"] == 168
    assert rd.normaliser_config({"rappel_h": "abc"})["rappel_h"] == 24


def test_composer_lien_et_penalite():
    resa = {"date": "2030-01-10", "heure": "20:00", "couverts": 4, "nom": "Léa"}
    sms, mail = rappels.composer("Chez Zoé", resa, "https://x/r?c=abc", 24, 5000)
    assert "https://x/r?c=abc" in sms and "4 personnes" in sms
    assert "50,00 €" in mail and "gratuite jusqu'à 24 h" in mail
    sms2, _ = rappels.composer("Chez Zoé", resa, "", 24, 0)
    assert "https://" not in sms2


def test_envoi_non_configure_ne_ment_pas():
    assert rappels.envoyer_sms("+33600000000", "x") == rappels.NON_CONFIGURE
    assert rappels.envoyer_mail("a@b.fr", "s", "c") == rappels.NON_CONFIGURE
    assert rappels.envoyer_mail("", "s", "c") == rappels.ABSENT


def _resa_proche(h, rid, heures=3, email="lea@example.com"):
    """Réservation confirmée dans `heures` h, créée directement en base (l'API refuse < délai_min)."""
    cfg_r = client.patch(f"/restaurants/{rid}/reservations/config", headers=h, json={
        "actif": True, "capacite_couverts": 20, "delai_min_h": 0, "rappel_h": 24,
        "services": [{"debut": "00:00", "fin": "23:30"}]})
    assert cfg_r.status_code == 200
    quand = datetime.now() + timedelta(hours=heures)
    minute = (quand.minute // 30) * 30
    quand = quand.replace(minute=minute, second=0, microsecond=0) + timedelta(minutes=30)
    r = client.post(f"/r/{rid}/reservation", json={
        "nom": "Léa", "telephone": "+33611223344", "email": email,
        "date": quand.strftime("%Y-%m-%d"), "heure": quand.strftime("%H:%M"), "couverts": 2})
    assert r.status_code == 201, r.text
    return r.json()


def test_rappel_envoye_une_seule_fois(monkeypatch):
    h, _code, rid = _resto_avec_table_commandee()
    resa = _resa_proche(h, rid)
    envois = []
    monkeypatch.setattr(rappels, "envoyer_sms", lambda v, t: envois.append(("sms", v, t)) or rappels.ENVOYE)
    monkeypatch.setattr(rappels, "envoyer_mail", lambda v, s, c: envois.append(("mail", v, c)) or rappels.ENVOYE)
    assert asyncio.run(main.envoyer_rappels()) >= 1
    assert asyncio.run(main.envoyer_rappels()) == 0                       # déjà pris
    sms = [e for e in envois if e[0] == "sms" and e[1] == "+33611223344"]
    assert len(sms) == 1 and f"/reserver/{rid}?c={resa['code']}" in sms[0][2]
    lu = client.get(f"/restaurants/{rid}/reservations", headers=h, params={"date": resa["date"]}).json()
    ligne = next(x for x in lu["reservations"] if x["id"] == resa["id"])
    assert ligne["rappel_sms"] == "envoye" and ligne["rappel_mail"] == "envoye" and ligne["rappel_le"]


def test_pas_de_rappel_si_annulee(monkeypatch):
    h, _code, rid = _resto_avec_table_commandee()
    resa = _resa_proche(h, rid)
    assert client.post(f"/r/{rid}/reservation/{resa['code']}/annuler").status_code == 200
    monkeypatch.setattr(rappels, "envoyer_sms", lambda *a: pytest.fail("rappel pour une annulée"))
    monkeypatch.setattr(rappels, "envoyer_mail", lambda *a: pytest.fail("rappel pour une annulée"))
    assert all(d["resa"]["id"] != resa["id"] for d in stockage.resas_a_rappeler(
        lambda f: datetime.now()))
