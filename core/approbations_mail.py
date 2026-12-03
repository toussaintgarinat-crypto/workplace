"""Envoi du code à 6 chiffres d'une action DESTRUCTIVE par e-mail (S261) : double vérification.

Le code ne passe ni par Telegram ni par les logs : il part sur un AUTRE canal (e-mail), vers une
adresse FIXÉE PAR LA CONFIGURATION (`APPROBATION_MAIL_DEST`), jamais par l'assistant. Un Telegram
compromis seul ne suffit donc pas à valider. Best-effort et fail closed : sans configuration ou
en cas de panne SMTP, rien n'est envoyé et l'action destructive reste non validable.

Expéditeur : un compte SMTP dédié (`APPROBATION_SMTP_*`), distinct de la brique `mail` (lecture de
boîte) pour que l'assistant ne puisse pas relire le code."""
import asyncio
import logging
import os
import smtplib
import time
from email.message import EmailMessage

log = logging.getLogger(__name__)


def _env(nom: str, defaut: str = "") -> str:
    return (os.getenv(nom, defaut) or "").strip()


def configure() -> bool:
    return all(_env(n) for n in ("APPROBATION_MAIL_DEST", "APPROBATION_SMTP_USER",
                                 "APPROBATION_SMTP_PASSWORD"))


def _une_ligne(texte: str) -> str:
    return " ".join(str(texte).split())   # aucun saut de ligne : pas d'injection d'en-tête


def construire(demande: dict, code: str) -> EmailMessage:
    msg = EmailMessage()
    user = _env("APPROBATION_SMTP_USER")
    msg["From"] = _env("APPROBATION_MAIL_FROM") or user
    msg["To"] = _env("APPROBATION_MAIL_DEST")
    msg["Subject"] = f"Workplace — code de validation : {code}"
    expire = demande.get("expire_a") or 0
    minutes = max(0, int((expire - time.time()) // 60)) if expire else 0
    msg.set_content(
        "Une action DESTRUCTIVE attend ta validation sur Telegram.\n\n"
        f"Action : {_une_ligne(demande.get('resume', ''))}\n\n"
        f"Code à saisir dans Telegram : {code}\n\n"
        f"Valable encore environ {minutes} min, 3 essais.\n"
        "Si tu n'es pas à l'origine de cette demande, ne saisis rien : elle expirera.\n")
    return msg


def _smtp_envoyer(msg: EmailMessage) -> None:
    hote = _env("APPROBATION_SMTP_HOST", "smtp.gmail.com")
    port = int(_env("APPROBATION_SMTP_PORT", "587"))
    with smtplib.SMTP(hote, port, timeout=15) as s:
        s.starttls()
        s.login(_env("APPROBATION_SMTP_USER"), _env("APPROBATION_SMTP_PASSWORD"))
        s.send_message(msg)


async def envoyer_code(demande: dict, code: str) -> bool:
    """True si l'e-mail est parti. Ne lève jamais ; ne journalise jamais le code."""
    if not code or not configure():
        return False
    try:
        await asyncio.to_thread(_smtp_envoyer, construire(demande, code))
        return True
    except Exception as ex:  # noqa: BLE001 — jamais bloquant
        log.warning("Approbation %s : e-mail du code impossible (%s)",
                    str(demande.get("id", "?"))[:8], type(ex).__name__)
        return False
