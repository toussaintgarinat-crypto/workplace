"""Logique PURE de la brique « signature » (aucune E/S, testable seule).

Cycle de vie (strict) :
    draft -> pending_approval -> sending -> sent -> viewed -> signed
    terminaux : signed | declined | expired | cancelled | failed
`sending` est l'état intermédiaire qui rend l'envoi atomique (compare-and-set) : jamais deux
envois du même document, même en cas d'appels concurrents."""
from __future__ import annotations

import hashlib
import re

STATUTS = ("draft", "pending_approval", "sending", "sent", "viewed",
           "signed", "declined", "expired", "cancelled", "failed")
TERMINAUX = {"signed", "declined", "expired", "cancelled", "failed"}

TRANSITIONS = {
    "draft": {"pending_approval", "cancelled"},
    "pending_approval": {"sending", "cancelled"},
    "sending": {"sent", "failed"},
    "sent": {"viewed", "signed", "declined", "expired", "cancelled"},
    "viewed": {"signed", "declined", "expired", "cancelled"},
    "signed": set(), "declined": set(), "expired": set(), "cancelled": set(), "failed": set(),
}

# Événements webhook Documenso -> statut cible. DOCUMENT_SIGNED / RECIPIENT_COMPLETED /
# DOCUMENT_REMINDER_SENT = progrès partiel : consignés au journal, sans changer le statut.
EVENEMENTS_VERS_STATUT = {
    "DOCUMENT_OPENED": "viewed",
    "DOCUMENT_COMPLETED": "signed",
    "DOCUMENT_REJECTED": "declined",
    "DOCUMENT_CANCELLED": "cancelled",
    "RECIPIENT_EXPIRED": "expired",
}

NIVEAU_EIDAS = "simple"
AVERTISSEMENT_EIDAS = (
    "Signature électronique SIMPLE au sens d'eIDAS (preuve par journal d'audit et PDF scellé). "
    "Elle n'a PAS la valeur d'une signature qualifiée : pour les actes qui l'exigent, passer par "
    "un prestataire de confiance qualifié.")


class TransitionInterdite(ValueError):
    pass


def transition_permise(actuel: str, cible: str) -> bool:
    return cible in TRANSITIONS.get(actuel, set())


def verifier_transition(actuel: str, cible: str) -> None:
    if not transition_permise(actuel, cible):
        raise TransitionInterdite(f"Transition interdite : {actuel} -> {cible}")


_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]{2,}$")


def valider_signataires(signataires: list[dict], maximum: int = 10) -> list[str]:
    erreurs: list[str] = []
    if not signataires:
        return ["au moins un signataire requis"]
    if len(signataires) > maximum:
        erreurs.append(f"trop de signataires ({len(signataires)} > {maximum})")
    vus: set[str] = set()
    for i, s in enumerate(signataires, 1):
        mail = (s.get("email") or "").strip().lower()
        if not (s.get("nom") or "").strip():
            erreurs.append(f"signataire {i} : nom manquant")
        if not _EMAIL.match(mail):
            erreurs.append(f"signataire {i} : e-mail invalide")
        elif mail in vus:
            erreurs.append(f"signataire {i} : e-mail en double ({mail})")
        vus.add(mail)
    return erreurs


def empreinte(contenu: bytes) -> str:
    return hashlib.sha256(contenu).hexdigest()


def cle_idempotence(tenant: str, titre: str, empreinte_pdf: str, signataires: list[dict]) -> str:
    """Même document + mêmes signataires + même titre = même clé : jamais deux envois."""
    mails = ",".join(sorted((s.get("email") or "").strip().lower() for s in signataires))
    return hashlib.sha256("\x1f".join([tenant, titre, empreinte_pdf, mails]).encode()).hexdigest()


def positions_signatures(nb_signataires: int) -> list[dict]:
    """Zones de signature (pourcentages de la DERNIÈRE page), 2 par ligne, du bas vers le haut.
    Convention de l'API Documenso : positions et tailles en % de la page (0-100)."""
    out = []
    for i in range(nb_signataires):
        col, ligne = i % 2, i // 2
        out.append({"positionX": 8 + col * 46, "positionY": max(5, 82 - ligne * 12),
                    "width": 38, "height": 8})
    return out
