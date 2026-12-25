"""Le cycle d'une étape, partagé par la gestion et la page publique."""
from __future__ import annotations

from datetime import date

from fastapi import HTTPException

import forge
import stockage


def trouver(p: dict, rang: int) -> dict:
    for e in p["etapes"]:
        if e["rang"] == rang:
            return e
    raise HTTPException(404, "Étape introuvable.")


async def encaisser(p: dict, rang: int) -> None:
    """Enregistre le paiement dans Forge PUIS marque l'étape : un échec la laisse « à payer ».
    Rejouer est sans danger, Forge ne solde que ce qui reste dû."""
    e = trouver(p, rang)
    if e["etat"] != "facturee":
        raise HTTPException(409, "Cette étape n'attend pas de paiement.")
    await forge.payer(e["facture_id"], date.today().isoformat())
    stockage.maj_etape(p["id"], rang, ("facturee",), etat="payee")
