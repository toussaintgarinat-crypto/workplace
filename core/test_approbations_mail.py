import asyncio
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))

import approbations_mail as m  # noqa: E402

_ENV = {"APPROBATION_MAIL_DEST": "moi@example.com", "APPROBATION_SMTP_USER": "exp@example.com",
        "APPROBATION_SMTP_PASSWORD": "pw"}


def _d(**kw):
    base = {"id": "a" * 32, "resume": "courrier_envoyer(courrier_id='x')", "expire_a": 0}
    base.update(kw)
    return base


def _env(monkeypatch, **kw):
    for k in list(_ENV) + ["APPROBATION_MAIL_FROM"]:
        monkeypatch.delenv(k, raising=False)
    for k, v in {**_ENV, **kw}.items():
        monkeypatch.setenv(k, v)


def test_non_configure_n_envoie_rien(monkeypatch):
    _env(monkeypatch, APPROBATION_MAIL_DEST="")
    envoyes = []
    monkeypatch.setattr(m, "_smtp_envoyer", lambda msg: envoyes.append(msg))
    assert asyncio.run(m.envoyer_code(_d(), "123456")) is False
    assert envoyes == []


def test_message_contient_le_code_et_va_a_l_adresse_configuree(monkeypatch):
    _env(monkeypatch)
    envoyes = []
    monkeypatch.setattr(m, "_smtp_envoyer", lambda msg: envoyes.append(msg))
    assert asyncio.run(m.envoyer_code(_d(), "123456")) is True
    msg = envoyes[0]
    assert msg["To"] == "moi@example.com" and msg["From"] == "exp@example.com"
    assert "123456" in msg["Subject"] and "123456" in msg.get_content()


def test_resume_sur_plusieurs_lignes_ne_casse_pas_le_corps(monkeypatch):
    _env(monkeypatch)
    msg = m.construire(_d(resume="a\r\nBcc: pirate@x.com"), "654321")
    assert "Bcc" not in msg.keys() and msg["To"] == "moi@example.com"


def test_panne_smtp_renvoie_false_sans_lever_ni_logguer_le_code(monkeypatch, caplog):
    _env(monkeypatch)

    def casse(msg):
        raise OSError("down 987654")
    monkeypatch.setattr(m, "_smtp_envoyer", casse)
    assert asyncio.run(m.envoyer_code(_d(), "987654")) is False
    assert "987654" not in caplog.text


def test_sans_code_rien_n_est_envoye(monkeypatch):
    _env(monkeypatch)
    monkeypatch.setattr(m, "_smtp_envoyer", lambda msg: (_ for _ in ()).throw(AssertionError))
    assert asyncio.run(m.envoyer_code(_d(), "")) is False
