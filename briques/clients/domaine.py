"""Échéancier d'un devis. Argent en centimes entiers, TVA par taux (demi supérieur), jamais de `float`."""
from __future__ import annotations

import hashlib
import json
from datetime import date
from decimal import ROUND_HALF_UP, Decimal

CONDITIONS = ("accord", "validation", "date")


def _dec(x) -> Decimal:
    d = Decimal(str(x))
    if not d.is_finite():
        raise ValueError("Montant illisible.")
    return d


def _entier(d: Decimal) -> int:
    return int(d.quantize(Decimal(1), rounding=ROUND_HALF_UP))


def _cle(taux) -> str:
    return format(_dec(taux).normalize(), "f")


def bases_devis(lignes: list[dict], taux_defaut) -> dict[str, int]:
    """HT en centimes par taux."""
    bases: dict[str, Decimal] = {}
    for l in lignes:
        taux = l.get("tva")
        cle = _cle((taux_defaut or 0) if taux is None else taux)
        montant = _dec(l.get("quantite", 1)) * _dec(l.get("prixUnitaire", 0))
        bases[cle] = bases.get(cle, Decimal(0)) + montant
    cents = {cle: v * 100 for cle, v in bases.items()}
    entiers = {cle: int(v // 1) for cle, v in cents.items()}
    manque = _entier(sum(cents.values(), Decimal(0))) - sum(entiers.values())
    for cle in sorted(cents, key=lambda c: cents[c] - entiers[c], reverse=True)[:manque]:
        entiers[cle] += 1
    return entiers


def verifier(etapes: list[dict], bases: dict[str, int]) -> None:
    if not etapes:
        raise ValueError("L'échéancier est vide.")
    for e in etapes:
        if not isinstance(e.get("ht_cents"), int) or e["ht_cents"] <= 0:
            raise ValueError("Chaque étape doit avoir un montant HT supérieur à zéro.")
        if e.get("condition") not in CONDITIONS:
            raise ValueError("Condition d'étape inconnue (accord, validation ou date).")
        if e["condition"] == "date":
            try:
                date.fromisoformat(e.get("date_due") or "")
            except (ValueError, TypeError):
                raise ValueError("Une étape à date fixe demande une date (AAAA-MM-JJ).")
    somme, total = sum(e["ht_cents"] for e in etapes), sum(bases.values())
    if somme != total:
        raise ValueError(f"La somme des étapes ({somme / 100:.2f} € HT) doit égaler "
                         f"le devis ({total / 100:.2f} € HT).")


def _repartir(montant: int, restes: dict[str, int]) -> dict[str, int]:
    """Prorata de `montant` sur ce qui reste de chaque taux (plus forts restes) : jamais négatif."""
    total = sum(restes.values())
    parts = {t: montant * r // total for t, r in restes.items()}
    ordre = sorted(restes, key=lambda t: montant * restes[t] % total, reverse=True)
    for t in ordre[:montant - sum(parts.values())]:
        parts[t] += 1
    return parts


def echeancier(modele: str, bases: dict[str, int], lignes: list[dict] | None = None) -> list[dict]:
    if any(v < 0 for v in bases.values()):
        raise ValueError("Un taux de TVA a un total négatif : échéancier impossible.")
    if modele not in ("site", "lots", "etale"):
        raise ValueError("Modèle d'échéancier inconnu (site, lots ou etale).")
    if not lignes:
        if modele != "site":
            raise ValueError("Ce modèle demande le détail des étapes.")
        total = sum(bases.values())
        acompte = _entier(Decimal(total) * 40 / 100)
        lignes = [{"libelle": "Acompte à la commande", "ht_cents": acompte, "condition": "accord"},
                  {"libelle": "Solde à la livraison", "ht_cents": total - acompte,
                   "condition": "validation"}]
    verifier(lignes, bases)
    restes, etapes = dict(bases), []
    for rang, l in enumerate(lignes, 1):
        libelle = str(l.get("libelle") or "").strip()
        if not libelle:
            raise ValueError("Chaque étape doit avoir un libellé.")
        parts = dict(restes) if rang == len(lignes) else _repartir(l["ht_cents"], restes)
        restes = {t: restes[t] - parts[t] for t in restes}
        tva = sum(_entier(Decimal(v) * _dec(t) / 100) for t, v in parts.items())
        etapes.append({"rang": rang, "libelle": libelle, "ht_cents": l["ht_cents"], "parts": parts,
                       "tva_cents": tva, "montant_cents": l["ht_cents"] + tva,
                       "condition": l["condition"],
                       "date_due": l.get("date_due") if l["condition"] == "date" else None})
    return etapes


def empreinte(instantane: dict) -> str:
    brut = json.dumps(instantane, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(brut.encode()).hexdigest()
