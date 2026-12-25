"""S289 — relève ce que les clients ont fait (brique `clients`) et prévient le propriétaire.

Un envoi raté laisse l'événement en attente : il repart au passage suivant.
"""
import asyncio
import logging

import httpx

import approbations_canal
import catalogue
import orchestrateur

PERIODE = 60
_log = logging.getLogger(__name__)


async def relever(registre) -> int:
    """Envoie les événements en attente ; renvoie le nombre réellement envoyé."""
    base = catalogue.base_brique(registre, "clients")
    if not base:
        return 0
    entetes, faits = orchestrateur.entetes_brique("clients"), 0
    try:
        async with httpx.AsyncClient(timeout=10) as c:
            r = await c.get(f"{base}/evenements", headers=entetes)
            r.raise_for_status()
            for e in r.json():
                recu = await approbations_canal._poster(
                    registre, "/entreprise/notifier",
                    {"entreprise": e["venture_id"], "texte": e["texte"]})
                if recu.get("envoyes"):
                    (await c.post(f"{base}/evenements/{e['id']}/envoye",
                                  headers=entetes)).raise_for_status()
                    faits += 1
    except Exception as ex:  # noqa: BLE001 — brique éteinte : on réessaiera
        _log.debug("Veille clients : %s", type(ex).__name__)
    return faits


async def boucle(registre) -> None:
    while True:
        await asyncio.sleep(PERIODE)
        await relever(registre)
