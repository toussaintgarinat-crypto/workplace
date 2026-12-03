"""Canaux d'envoi du code : e-mail (SMTP) et SMS (brique `telephonie`). Chacun renvoie True/False,
ne lève jamais et ne journalise JAMAIS le code."""
from __future__ import annotations

import logging
import os
import smtplib
from email.message import EmailMessage

import httpx

log = logging.getLogger("verification.canaux")


def _env(nom: str, defaut: str = "") -> str:
    return (os.getenv(nom, defaut) or "").strip()


def une_ligne(texte: str, maxi: int = 80) -> str:
    return " ".join(str(texte).split())[:maxi]


def texte(code: str, objet: str, duree_s: int) -> str:
    return (f"Workplace : code {code} pour « {une_ligne(objet)} ». Valable {max(1, duree_s // 60)} min. "
            "Ne le communique à personne.")


def email_configure() -> bool:
    return all(_env(n) for n in ("VERIFICATION_SMTP_USER", "VERIFICATION_SMTP_PASSWORD"))


def sms_configure() -> bool:
    return all(_env(n) for n in ("TELEPHONIE_URL", "VERIFICATION_SMS_DE"))


def configure(canal: str) -> bool:
    return {"email": email_configure, "sms": sms_configure}.get(canal, lambda: False)()


def _smtp(msg: EmailMessage) -> None:
    with smtplib.SMTP(_env("VERIFICATION_SMTP_HOST", "smtp.gmail.com"),
                      int(_env("VERIFICATION_SMTP_PORT", "587")), timeout=15) as s:
        s.starttls()
        s.login(_env("VERIFICATION_SMTP_USER"), _env("VERIFICATION_SMTP_PASSWORD"))
        s.send_message(msg)


def envoyer_email(destinataire: str, code: str, objet: str, duree_s: int) -> bool:
    try:
        m = EmailMessage()
        m["From"] = _env("VERIFICATION_MAIL_FROM") or _env("VERIFICATION_SMTP_USER")
        m["To"] = destinataire
        m["Subject"] = f"Workplace — code de vérification : {code}"
        m.set_content(texte(code, objet, duree_s) + "\n\nSi tu n'es pas à l'origine de cette demande, ignore ce message.\n")
        _smtp(m)
        return True
    except Exception as ex:  # noqa: BLE001
        log.warning("e-mail de vérification impossible (%s)", type(ex).__name__)
        return False


def _post_sms(corps: dict) -> int:
    entetes = {"X-API-Key": _env("TELEPHONIE_KEY")} if _env("TELEPHONIE_KEY") else {}
    r = httpx.post(_env("TELEPHONIE_URL").rstrip("/") + "/sms", json=corps, headers=entetes, timeout=15)
    return r.status_code


def envoyer_sms(destinataire: str, code: str, objet: str, duree_s: int) -> bool:
    try:
        statut = _post_sms({"de": _env("VERIFICATION_SMS_DE"), "vers": destinataire,
                            "corps": texte(code, objet, duree_s), "confirme": True})
        return statut < 300
    except Exception as ex:  # noqa: BLE001
        log.warning("SMS de vérification impossible (%s)", type(ex).__name__)
        return False


def envoyer(canal: str, destinataire: str, code: str, objet: str, duree_s: int) -> bool:
    f = {"email": envoyer_email, "sms": envoyer_sms}.get(canal)
    return bool(f and f(destinataire, code, objet, duree_s))
