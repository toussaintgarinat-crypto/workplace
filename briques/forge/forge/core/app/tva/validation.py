"""Validation d'une facture (sortie du brouillon) : une seule règle, appelée par tous les chemins."""
from __future__ import annotations

import datetime
import json
import re

from fastapi import HTTPException

from app import delegation
from app.emetteur import emetteur_de_pole
from app.tva import argent, calcul, service

MENTION = "TVA non applicable, article 293 B du CGI"
_NUMERO = re.compile(r"^FR[0-9A-Z]{2}(\d{9})$")


def numero_valide(numero: str, siren: str) -> bool:
    m = _NUMERO.match(numero or "")
    return bool(m) and m.group(1) == siren


def valider(doc, reg, jour: datetime.date, date_due: datetime.date | None = None) -> None:
    """Fige le régime et la mention sur `doc`, ou lève 409."""
    prestation = service._jour(doc.date_prestation) or service._jour(doc.date_emission) or jour
    nature = doc.nature_operation or service._nature_defaut(reg)
    effet = reg.date_effet if reg.statut == "assujetti" else None
    regime = calcul.regime(prestation, effet, date_due)
    taxee = any(argent.dec(l.get("tva", doc.tva_taux)) > 0 for l in json.loads(doc.lignes or "[]"))
    if regime == "bloque":
        raise HTTPException(409, f"La TVA est due depuis le {date_due:%d/%m/%Y} : confirme le passage à la "
                                 "TVA (Facturation, suivi TVA) avant d'émettre cette facture.")
    if regime == "franchise" and taxee:
        raise HTTPException(409, "En franchise de TVA, les lignes doivent être à 0 % de TVA.")
    if regime == "tva" and not numero_valide(reg.numero_tva, reg.siren):
        raise HTTPException(409, "Numéro de TVA intracommunautaire absent ou invalide.")
    if regime == "tva" and not taxee:
        raise HTTPException(409, "Cette opération est soumise à la TVA : aucune ligne n'en porte.")
    doc.regime_tva = regime
    doc.mention_tva = MENTION if regime == "franchise" else ""
    doc.date_prestation = prestation.isoformat()
    doc.nature_operation = nature
    doc.date_emission = doc.date_emission or jour.isoformat()


async def appliquer(doc, nouveau_statut: str) -> None:
    """À appeler AVANT de poser le statut. Sans effet sur un devis ou une facture déjà validée."""
    if (doc.type != "facture" or nouveau_statut in service.NON_VALIDES
            or doc.statut not in service.NON_VALIDES or doc.emetteur_fige or doc.regime_tva):
        return
    emetteur = await emetteur_de_pole(doc.pole_id) if doc.pole_id else None
    reg = await service.reglage(service.siren_de(emetteur), delegation.groupe(doc.user_id))
    if reg:
        recettes = await service.recettes(reg)
        livraison = service._jour(doc.date_prestation) or service._jour(doc.date_emission) or datetime.date.today()
        if (doc.nature_operation or service._nature_defaut(reg)) == "ventes":
            recettes = [*recettes, calcul.Recette(livraison, argent.dec(doc.total_ht), "ventes")]
        valider(doc, reg, datetime.date.today(), calcul.date_tva_due(recettes, reg.debut_activite))
        if doc.regime_tva == "tva":
            emetteur = {**emetteur, "tva_intracom": reg.numero_tva}
    if emetteur:
        doc.emetteur_fige = emetteur


async def signaler_livraison(doc, auteur: str) -> None:
    """Une vente compte dès sa livraison : contrôler les seuils sans attendre le paiement."""
    jour = service._jour(doc.date_prestation)
    if doc.type == "facture" and doc.nature_operation == "ventes" and jour:
        await service.verifier(await service.siren_de_facture(doc), doc.user_id, jour.year, auteur)


async def verrouillee(doc) -> bool:
    """Facture émise sous un SIREN où le module est actif : lignes et montants sont définitifs."""
    emise = doc.emetteur_fige or doc.regime_tva or doc.statut not in service.NON_VALIDES
    if doc.type != "facture" or not emise:
        return False
    return await service.reglage_de_document(doc) is not None
