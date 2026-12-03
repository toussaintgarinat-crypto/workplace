"""Client de la brique `verification` (S262) pour le code d'une action DESTRUCTIVE.

Quand `VERIFICATION_URL` est défini, le Cœur ne génère, ne stocke ni n'affiche plus le code : la
brique le génère, l'envoie par e-mail à `APPROBATION_MAIL_DEST` (fixé par la configuration, jamais
par l'assistant) et le vérifie (usage unique, essais limités). Fail closed : brique injoignable →
rien n'est validable. Le code n'est jamais journalisé."""
import logging
import os
import time

import httpx

log = logging.getLogger(__name__)


def _env(nom: str) -> str:
    return (os.getenv(nom, "") or "").strip()


def actif() -> bool:
    return bool(_env("VERIFICATION_URL") and _env("APPROBATION_MAIL_DEST"))


def _entetes() -> dict:
    cle = _env("VERIFICATION_KEY")
    return {"X-API-Key": cle} if cle else {}


def _base() -> str:
    return _env("VERIFICATION_URL").rstrip("/")


async def demander(demande: dict) -> str | None:
    """Id de vérification, ou None (jamais d'exception)."""
    restant = int((demande.get("expire_a") or 0) - time.time())
    corps = {"canal": "email", "destinataire": _env("APPROBATION_MAIL_DEST"),
             "objet": " ".join(str(demande.get("resume", "")).split())[:200] or "Action destructive",
             "reference": str(demande.get("id", ""))[:120],
             "duree_s": min(3600, max(60, restant)), "essais_max": 3}
    try:
        async with httpx.AsyncClient(timeout=20) as c:
            r = await c.post(f"{_base()}/verifications/demander", json=corps, headers=_entetes())
            r.raise_for_status()
            return r.json().get("id")
    except Exception as ex:  # noqa: BLE001
        log.warning("Approbation %s : brique verification injoignable (%s)",
                    str(demande.get("id", "?"))[:8], type(ex).__name__)
        return None


def verifier(verif_id: str, code: str) -> bool | None:
    """True/False = verdict de la brique ; None = brique indisponible (fail closed, sans essai)."""
    try:
        r = httpx.post(f"{_base()}/verifications/{verif_id}/verifier", json={"code": code},
                       headers=_entetes(), timeout=5)
        r.raise_for_status()
        return bool(r.json().get("ok"))
    except Exception as ex:  # noqa: BLE001
        log.warning("verification indisponible (%s)", type(ex).__name__)
        return None
