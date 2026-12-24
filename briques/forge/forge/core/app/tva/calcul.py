"""Franchise en base de TVA : calcul pur (sans base de données). Montants HT en `Decimal`.

Les deux limites (part services, total) sont toujours testées : c'est la règle des activités
mixtes, et elle couvre les activités pures (services : total = part services ; ventes : part nulle).
"""
from __future__ import annotations

import json
from dataclasses import dataclass, fields
from datetime import date
from decimal import Decimal
from pathlib import Path

from app.tva import argent

_FICHIER = Path(__file__).with_name("seuils_tva.json")


@dataclass(frozen=True)
class Seuils:
    base_services: Decimal
    base_ventes: Decimal
    majore_services: Decimal
    majore_ventes: Decimal


@dataclass(frozen=True)
class Recette:
    jour: date
    montant: Decimal
    nature: str  # "services" | "ventes"


def seuils_annee(annee: int) -> tuple[Seuils, bool]:
    """Seuils de l'année ; `False` si elle n'a pas d'entrée (on reprend la dernière connue)."""
    config = json.loads(_FICHIER.read_text(encoding="utf-8"))
    connues = sorted(int(a) for a in config)
    retenue = max((a for a in connues if a <= annee), default=connues[0])
    valeurs = config[str(retenue)]
    return Seuils(**{f.name: Decimal(valeurs[f.name]) for f in fields(Seuils)}), retenue == annee


def seuils_applicables(annee: int, debut: date) -> Seuils:
    """Année de création : seuils × jours d'activité / 365 (BOFiP, §290)."""
    s, _ = seuils_annee(annee)
    if annee != debut.year:
        return s
    jours = (date(annee, 12, 31) - debut).days + 1
    return Seuils(**{f.name: argent.au_centime(getattr(s, f.name) * jours / 365) for f in fields(Seuils)})


def cumul(recettes, annee: int) -> tuple[Decimal, Decimal]:
    """(total, part services) de l'année civile."""
    total = services = Decimal(0)
    for r in recettes:
        if r.jour.year == annee:
            total += r.montant
            if r.nature == "services":
                services += r.montant
    return total, services


def ratio_base(recettes, annee: int, debut: date) -> Decimal:
    s = seuils_applicables(annee, debut)
    total, services = cumul(recettes, annee)
    return max(services / s.base_services, total / s.base_ventes)


def _majore_depasse(total: Decimal, services: Decimal, s: Seuils) -> bool:
    return services > s.majore_services or total > s.majore_ventes


def alertes(recettes, annee: int, debut: date) -> list[str]:
    ratio = ratio_base(recettes, annee, debut)
    out = [f"base_{p}" for p in (80, 90, 100) if ratio >= Decimal(p) / 100]
    if _majore_depasse(*cumul(recettes, annee), seuils_applicables(annee, debut)):
        out.append("majore")
    return out


def date_tva_due(recettes, debut: date) -> date | None:
    """Premier jour où la TVA est due : jour du dépassement du majoré, sinon 1er janvier qui suit
    une année au-dessus de la base. `None` tant que la franchise tient."""
    tries = sorted(recettes, key=lambda r: r.jour)
    for annee in range(debut.year, (tries[-1].jour.year if tries else debut.year) + 1):
        s = seuils_applicables(annee, debut)
        total = services = Decimal(0)
        for r in tries:
            if r.jour.year != annee:
                continue
            total += r.montant
            services += r.montant if r.nature == "services" else 0
            if _majore_depasse(total, services, s):
                return r.jour
        if services > s.base_services or total > s.base_ventes:
            return date(annee + 1, 1, 1)
    return None


def etat(statut: str, date_effet: date | None, option: bool, recettes, debut: date, jour: date) -> str:
    if statut == "assujetti":
        return "ASSUJETTI_TVA"
    due = date_tva_due(recettes, debut)
    if option or (due and jour >= due):
        return "TRANSITION_MANUELLE"
    return "ALERTE_SEUIL" if alertes(recettes, jour.year, debut) else "FRANCHISE_BASE"


def regime(date_prestation: date, date_effet: date | None, date_due: date | None) -> str:
    """Régime d'une opération selon la date de son fait générateur."""
    if date_effet and date_prestation >= date_effet:
        return "tva"
    if date_due and date_prestation >= date_due:
        return "bloque"
    return "franchise"
