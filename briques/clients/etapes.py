"""Le cycle d'une étape, partagé par la gestion et la page publique."""
from __future__ import annotations

from datetime import date

from fastapi import HTTPException

import carte
import forge
import stockage


def trouver(p: dict, rang: int) -> dict:
    for e in p["etapes"]:
        if e["rang"] == rang:
            return e
    raise HTTPException(404, "Étape introuvable.")


def en_cours(e: dict) -> bool:
    """Un prélèvement est parti et la banque n'a pas encore répondu."""
    return bool(e["prelevement"]) and not e["prelevement"].startswith("refuse:")


def attendu(e: dict) -> str:
    """L'état d'une étape dont on peut demander le paiement."""
    return "validee" if e["condition"] == "validation" else "a_venir"


async def facture(fid: str) -> dict | None:
    """La facture telle qu'elle est dans Forge ; None si elle n'existe plus."""
    try:
        return await forge.document(fid)
    except HTTPException as ex:
        if ex.status_code == 404:
            return None
        raise


async def rafraichir(p: dict, e: dict) -> dict:
    """Une étape « à payer » suit sa facture : soldée dans Forge, ou annulée (à redemander)."""
    if e["etat"] != "facturee":
        return e
    d = await facture(e["facture_id"])
    if d and d.get("statut") == "payée":
        stockage.maj_etape(p["id"], e["rang"], ("facturee",), etat="payee")
    elif d is None or d.get("statut") == "annulée":
        stockage.maj_etape(p["id"], e["rang"], ("facturee",), etat=attendu(e), facture_id=None,
                           facture_numero=None)
    else:
        return e
    return trouver(stockage.lire_projet(p["id"], None), e["rang"])


async def actualiser(p: dict) -> dict:
    """Pour l'affichage : Forge en panne laisse l'état connu."""
    for e in p["etapes"]:
        try:
            await rafraichir(p, e)
        except HTTPException:
            break
    await _suivre_iban(p)
    return stockage.lire_projet(p["id"], None)


async def _suivre_iban(p: dict) -> None:
    """L'IBAN affiché sur une étape à payer suit celui de Forge (le PDF déjà émis garde le sien)."""
    a_payer = [e for e in p["etapes"] if e["etat"] == "facturee"]
    if not a_payer:
        return
    try:
        iban = ((await forge.emetteur(p["venture_id"])).get("emetteur") or {}).get("iban")
    except HTTPException:
        return
    for e in a_payer:
        if iban and iban != e["iban"]:
            stockage.noter(p["id"], e["rang"], iban=iban)


def fermer_session(e: dict) -> None:
    """Payé autrement : la page Stripe encore ouverte ne doit plus encaisser."""
    if e["session_id"] and carte.configuree():
        carte.expirer(e["session_id"])


async def encaisser(p: dict, rang: int) -> None:
    """Enregistre le paiement dans Forge PUIS marque l'étape : un échec la laisse « à payer ».
    Rejouer est sans danger, Forge ne solde que ce qui reste dû."""
    e = trouver(p, rang)
    if e["etat"] != "facturee":
        raise HTTPException(409, "Cette étape n'attend pas de paiement.")
    await forge.payer(e["facture_id"], date.today().isoformat())
    stockage.maj_etape(p["id"], rang, ("facturee",), etat="payee")
