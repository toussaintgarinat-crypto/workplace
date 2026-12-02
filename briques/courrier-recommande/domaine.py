"""Logique PURE de la brique « courrier-recommande » (aucune E/S, testable seule).

Cycle de vie de l'ENVOI (strict) :
    draft -> pending_approval -> sending -> sent | failed
Suivi POSTAL (distinct, ne démarre qu'après `sent`) :
    printed -> in_transit -> delivered | returned
"""
from __future__ import annotations

import hashlib
import re

STATUTS = ("draft", "pending_approval", "sending", "sent", "failed")
STATUTS_POSTAUX = ("printed", "in_transit", "delivered", "returned")

TRANSITIONS = {
    "draft": {"pending_approval"},
    "pending_approval": {"sending"},
    "sending": {"sent", "failed"},
    "sent": set(),
    "failed": set(),   # un échec ne se rejoue pas tel quel : on prépare un NOUVEAU courrier
}
TRANSITIONS_POSTALES = {
    None: {"printed", "in_transit", "delivered", "returned"},
    "printed": {"in_transit", "delivered", "returned"},
    "in_transit": {"delivered", "returned"},
    "delivered": set(),
    "returned": set(),
}


class TransitionInterdite(ValueError):
    pass


def transition_permise(actuel: str, cible: str) -> bool:
    return cible in TRANSITIONS.get(actuel, set())


def verifier_transition(actuel: str, cible: str) -> None:
    if not transition_permise(actuel, cible):
        raise TransitionInterdite(f"Transition interdite : {actuel} -> {cible}")


def transition_postale_permise(actuel: str | None, cible: str) -> bool:
    return cible in TRANSITIONS_POSTALES.get(actuel, set())


_CP = re.compile(r"^\d{5}$")


def valider_adresse(adr: dict) -> list[str]:
    """Contrôle d'adresse (France, fenêtre d'enveloppe : 6 lignes max). Retourne les erreurs."""
    erreurs = []
    if not (adr.get("nom") or "").strip():
        erreurs.append("nom manquant")
    if not (adr.get("ligne1") or "").strip():
        erreurs.append("ligne1 manquante")
    if not _CP.match((adr.get("code_postal") or "").strip()):
        erreurs.append("code postal invalide (5 chiffres)")
    if not (adr.get("ville") or "").strip():
        erreurs.append("ville manquante")
    if (adr.get("pays") or "FR").upper() not in ("FR", "FRANCE"):
        erreurs.append("seule la France est prise en charge")
    for k in ("nom", "ligne1", "ligne2", "ville"):
        if len(adr.get(k) or "") > 38:
            erreurs.append(f"{k} dépasse 38 caractères (fenêtre d'enveloppe)")
    return erreurs


def cle_idempotence(tenant: str, expediteur: dict, destinataire: dict, objet: str,
                    corps: str, reference: str) -> str:
    """Même contenu + mêmes parties + même dossier = même clé : jamais deux envois."""
    brut = "\x1f".join([tenant, repr(sorted(expediteur.items())),
                        repr(sorted(destinataire.items())), objet, corps, reference])
    return hashlib.sha256(brut.encode()).hexdigest()


def empreinte_contenu(pdf: bytes) -> str:
    return hashlib.sha256(pdf).hexdigest()


def estimer_cout_cents(nb_pages: int, avec_ar: bool = True) -> int:
    """Estimation INDICATIVE (tarif réel = contrat La Poste, à remplacer par le prestataire)."""
    return 520 + max(0, nb_pages - 1) * 15 + (180 if avec_ar else 0)
