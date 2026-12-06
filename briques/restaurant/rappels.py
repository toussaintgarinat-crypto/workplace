"""S279c — rappels de réservation par SMS (brique telephonie) et e-mail (brique mail).

Principe cardinal (comme le rail) : jamais de faux envoi présenté comme réel. Sans configuration
(URL + clé), `envoyer_*` renvoie « non_configure » et RIEN ne part. Les briques répondant en mode
simulé (pas de Twilio/SMTP) sont rapportées « simule ». Config par variables d'environnement :

  • TELEPHONIE_URL / TELEPHONIE_API_KEY / RESTAURANT_SMS_DE : brique SMS + numéro émetteur possédé ;
  • MAIL_URL / MAIL_API_KEY (ou MAIL_KEY) : brique mail (boîte réelle connectée, sinon envoi simulé côté brique).
"""
from __future__ import annotations

import os

import httpx

_TIMEOUT = 10.0
NON_CONFIGURE, ENVOYE, SIMULE, ECHEC, ABSENT = "non_configure", "envoye", "simule", "echec", "absent"


def _url(nom: str) -> str | None:
    v = os.getenv(nom, "").strip().rstrip("/")
    return v or None


def sms_configure() -> bool:
    return bool(_url("TELEPHONIE_URL") and os.getenv("TELEPHONIE_API_KEY") and os.getenv("RESTAURANT_SMS_DE"))


def _cle_mail() -> str:
    """MAIL_API_KEY, sinon MAIL_KEY (nom du .env racine). Vide = brique mail sans API_KEYS (dev)."""
    return os.getenv("MAIL_API_KEY") or os.getenv("MAIL_KEY") or ""


def mail_configure() -> bool:
    return bool(_url("MAIL_URL"))


def envoyer_sms(vers: str, texte: str) -> str:
    if not (vers or "").strip():
        return ABSENT
    if not sms_configure():
        return NON_CONFIGURE
    try:
        with httpx.Client(timeout=_TIMEOUT) as cl:
            r = cl.post(f"{_url('TELEPHONIE_URL')}/sms", headers={"X-API-Key": os.environ["TELEPHONIE_API_KEY"]},
                        json={"de": os.environ["RESTAURANT_SMS_DE"], "vers": vers, "corps": texte})
            r.raise_for_status()
            return SIMULE if r.json().get("mode") == "mock" else ENVOYE
    except (httpx.HTTPError, ValueError):
        return ECHEC


def envoyer_mail(vers: str, sujet: str, corps: str) -> str:
    if not (vers or "").strip():
        return ABSENT
    if not mail_configure():
        return NON_CONFIGURE
    try:
        with httpx.Client(timeout=_TIMEOUT) as cl:
            r = cl.post(f"{_url('MAIL_URL')}/mail/envoyer", headers={"X-API-Key": _cle_mail()},
                        json={"a": vers.strip(), "sujet": sujet, "corps": corps})
            r.raise_for_status()
            return ENVOYE if r.json().get("envoye") else SIMULE
    except (httpx.HTTPError, ValueError):
        return ECHEC


def composer(nom_resto: str, resa: dict, lien: str, annulation_h: int, penalite_cents: int) -> tuple[str, str]:
    """(texte court pour SMS, corps complet pour mail). Factuel : date, heure, couverts, lien."""
    quand = f"{resa['date']} à {resa['heure']}"
    base = (f"{nom_resto} : rappel de votre réservation le {quand} pour {resa['couverts']} "
            f"personne{'s' if resa['couverts'] > 1 else ''}.")
    sms = f"{base} Annuler : {lien}" if lien else f"{base} Un empêchement ? Appelez-nous."
    corps = (f"Bonjour {resa['nom']},\n\n{base}\n\n"
             + (f"Un empêchement ? Annulez en un clic : {lien}\n" if lien else "Un empêchement ? Appelez-nous.\n") +
             f"L'annulation est gratuite jusqu'à {annulation_h} h avant.")
    if penalite_cents:
        montant = f"{penalite_cents / 100:.2f}".replace(".", ",")
        corps += (f" Passé ce délai, en cas de non-présentation, jusqu'à {montant} € peuvent être "
                  "débités sur la carte enregistrée.")
    return sms, corps
