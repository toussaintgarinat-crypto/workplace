"""S284 — module Hygiène (HACCP) : règles PURES (aucune I/O).

Outil de SUIVI et de PREUVE (relevés, nettoyage, lots/DLC). Il n'atteste PAS la conformité
réglementaire : la responsabilité reste celle de l'exploitant (plan de maîtrise sanitaire)."""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

TYPES_APPAREIL = ("frigo", "congelateur", "chaud", "autre")
# Plages usuelles proposées à la création (modifiables) : frigo 0–4 °C, congélateur ≤ −18 °C,
# maintien au chaud ≥ 63 °C.
PLAGES_DEFAUT = {"frigo": (0.0, 4.0), "congelateur": (-30.0, -18.0), "chaud": (63.0, 100.0), "autre": (-30.0, 100.0)}
FREQUENCES_NETTOYAGE = ("quotidien", "hebdo", "mensuel")
STATUTS_LOT = ("en_stock", "ouvert", "consomme", "jete")
_PERIODE_J = {"quotidien": 1, "hebdo": 7, "mensuel": 30}


def _reel(v, defaut=None):
    try:
        return float(str(v).replace(",", "."))
    except (TypeError, ValueError):
        return defaut


def normaliser_appareil(brut: dict) -> dict | None:
    """Appareil valide ou None (nom vide / plage incohérente)."""
    nom = str((brut or {}).get("nom") or "").strip()[:60]
    if not nom:
        return None
    type_ = brut.get("type") if brut.get("type") in TYPES_APPAREIL else "frigo"
    lo_d, hi_d = PLAGES_DEFAUT[type_]
    lo, hi = _reel(brut.get("temp_min"), lo_d), _reel(brut.get("temp_max"), hi_d)
    if lo > hi:
        return None
    try:
        freq = max(1, min(168, int(brut.get("frequence_h") or 12)))
    except (TypeError, ValueError):
        freq = 12
    return {"nom": nom, "type": type_, "temp_min": lo, "temp_max": hi, "frequence_h": freq}


def releve_conforme(appareil: dict, valeur) -> bool | None:
    """None si la valeur n'est pas un nombre ; sinon True/False selon la plage de l'appareil."""
    v = _reel(valeur)
    if v is None or not (-100 <= v <= 300):
        return None
    return appareil["temp_min"] <= v <= appareil["temp_max"]


def normaliser_tache(brut: dict) -> dict | None:
    nom = str((brut or {}).get("nom") or "").strip()[:100]
    if not nom:
        return None
    freq = brut.get("frequence") if brut.get("frequence") in FREQUENCES_NETTOYAGE else "quotidien"
    return {"nom": nom, "zone": str(brut.get("zone") or "").strip()[:60], "frequence": freq}


def _dt(iso: str | None) -> datetime | None:
    try:
        d = datetime.fromisoformat(iso) if iso else None
        return d if d is None or d.tzinfo else d.replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return None


def releve_du(appareil: dict, dernier_iso: str | None, maintenant: datetime) -> bool:
    """Un relevé est dû si le dernier date de plus de `frequence_h` heures (ou n'existe pas)."""
    d = _dt(dernier_iso)
    return d is None or maintenant - d >= timedelta(hours=appareil["frequence_h"])


def tache_due(tache: dict, derniere_iso: str | None, maintenant: datetime) -> bool:
    """Quotidien : pas fait AUJOURD'HUI (jour local fourni) ; hebdo/mensuel : plus de 7/30 jours."""
    d = _dt(derniere_iso)
    if d is None:
        return True
    if tache["frequence"] == "quotidien":
        return d.astimezone(maintenant.tzinfo).date() < maintenant.date()    # jour LOCAL du restaurant
    return maintenant - d >= timedelta(days=_PERIODE_J[tache["frequence"]])


def date_iso(v) -> str | None:
    """AAAA-MM-JJ valide ou None."""
    try:
        return date.fromisoformat(str(v).strip()[:10]).isoformat()
    except (TypeError, ValueError):
        return None


def dlc_ouverture(dlc_origine: str | None, ouvert_le: date, jours_apres_ouverture) -> str | None:
    """DLC d'un produit OUVERT : ouverture + N jours, sans jamais dépasser la DLC d'origine."""
    try:
        n = int(jours_apres_ouverture)
    except (TypeError, ValueError):
        return dlc_origine
    if n < 0:
        return dlc_origine
    calcul = ouvert_le + timedelta(days=n)
    orig = date_iso(dlc_origine)
    if orig and date.fromisoformat(orig) < calcul:
        return orig
    return calcul.isoformat()


def dlc_effective(lot: dict) -> str | None:
    return lot.get("dlc_ouverture") or lot.get("dlc")


def etat_dlc(lot: dict, aujourdhui: date, alerte_j: int = 2) -> str:
    """perime | bientot | ok | sans_dlc (un lot consommé/jeté n'a plus d'état)."""
    if lot.get("statut") in ("consomme", "jete"):
        return "clos"
    d = date_iso(dlc_effective(lot))
    if not d:
        return "sans_dlc"
    reste = (date.fromisoformat(d) - aujourdhui).days
    return "perime" if reste < 0 else "bientot" if reste <= alerte_j else "ok"


def normaliser_lot(brut: dict) -> dict | None:
    produit = str((brut or {}).get("produit") or "").strip()[:100]
    if not produit:
        return None
    try:
        jours = brut.get("jours_apres_ouverture")
        jours = None if jours in (None, "") else max(0, min(365, int(jours)))
    except (TypeError, ValueError):
        jours = None
    return {"produit": produit, "fournisseur": str(brut.get("fournisseur") or "").strip()[:100],
            "numero_lot": str(brut.get("numero_lot") or "").strip()[:60],
            "origine": str(brut.get("origine") or "").strip()[:60],
            "quantite": str(brut.get("quantite") or "").strip()[:40],
            "dlc": date_iso(brut.get("dlc")), "jours_apres_ouverture": jours}
