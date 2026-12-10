"""Retrait des données personnelles AVANT d'envoyer un texte de prospect à un LLM.

Meilleur effort, pas une garantie : on retire ce qui est reconnaissable par motif (e-mails,
téléphones, adresses web, IBAN) et ce que le formulaire a déclaré (nom, société). Un texte libre
peut quand même identifier quelqu'un par son contexte — d'où la porte « confidentielle » de
l'appelant (jamais de LLM pour ces demandes) et la mention RGPD du site."""
from __future__ import annotations

import re

_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_URL = re.compile(r"(?:https?://|www\.)\S+", re.IGNORECASE)
_IBAN = re.compile(r"\b[A-Z]{2}\d{2}(?:[ ]?[A-Z0-9]{4}){3,7}(?:[ ]?[A-Z0-9]{1,4})?\b")
# Numéros FR (06 12 34 56 78, 0612345678, +33 6 12…) et internationaux (+ puis 8 à 14 chiffres).
_TEL = re.compile(r"(?<![\w])(?:\+|00)\d[\d .\-()]{7,16}\d|(?<![\w])0\d(?:[ .\-]?\d{2}){4}(?![\w])")


def _motif_mot(valeur: str) -> re.Pattern:
    return re.compile(r"(?<!\w)" + re.escape(valeur) + r"(?!\w)", re.IGNORECASE)


def anonymiser(texte: str, nom: str = "", societe: str = "") -> tuple[str, int]:
    """Renvoie (texte sans données personnelles, nombre de remplacements)."""
    n = 0

    def sub(motif: re.Pattern, remplacement: str, s: str) -> str:
        nonlocal n
        s, k = motif.subn(remplacement, s)
        n += k
        return s

    t = texte or ""
    t = sub(_EMAIL, "[e-mail]", t)
    t = sub(_URL, "[adresse web]", t)
    t = sub(_IBAN, "[iban]", t)
    t = sub(_TEL, "[téléphone]", t)
    societe = (societe or "").strip()
    if len(societe) >= 2:
        t = sub(_motif_mot(societe), "[société]", t)
    nom = (nom or "").strip()
    if len(nom) >= 2:
        t = sub(_motif_mot(nom), "[contact]", t)
        for morceau in re.split(r"[\s\-]+", nom):  # prénom et nom pris séparément
            if len(morceau) >= 3:
                t = sub(_motif_mot(morceau), "[contact]", t)
    return t, n
