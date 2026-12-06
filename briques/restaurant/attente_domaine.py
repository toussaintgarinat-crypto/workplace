"""S282d — temps d'attente cuisine : règles PURES (aucune I/O).

Réglage de BASE du restaurant (pas de la livraison) : il sert à tout le monde — délai annoncé
à emporter/livraison, mais aussi attente estimée pour les tables (serveurs, cuisine).
OPT-IN : beaucoup de restaurants ne chronomètrent pas → désactivé par défaut."""
from __future__ import annotations

import math

CFG_DEFAUT = {"actif": False, "min_par_plat": 3, "min_par_ingredient": 0, "cuisiniers": 1}


def _entier(v, defaut: int, lo: int, hi: int) -> int:
    try:
        return max(lo, min(hi, int(v)))
    except (TypeError, ValueError):
        return defaut


def normaliser_config(brut: dict | None, base: dict | None = None) -> dict:
    """Valeurs bornées ; une valeur illisible garde l'ancienne. Jamais d'exception."""
    cfg = {**CFG_DEFAUT, **(base or {})}
    brut = brut if isinstance(brut, dict) else {}
    if brut.get("actif") is not None:
        cfg["actif"] = bool(brut["actif"])
    for k, lo, hi in (("min_par_plat", 0, 60), ("min_par_ingredient", 0, 30), ("cuisiniers", 1, 20)):
        if brut.get(k) is not None:
            cfg[k] = _entier(brut[k], cfg[k], lo, hi)
    return cfg


def temps_portion(cfg: dict, prep_plat=None, prep_format=None, nb_ingredients: int = 0) -> int:
    """Minutes pour UNE portion. Priorité : temps de la TAILLE choisie, puis temps propre du plat,
    sinon base générale + minutes par ingrédient × nombre d'ingrédients de la recette."""
    if prep_format:
        return int(prep_format)
    if prep_plat:
        return int(prep_plat)
    return (cfg.get("min_par_plat") or 0) + (cfg.get("min_par_ingredient") or 0) * max(0, nb_ingredients)


def delai_min(cfg: dict, minutes_par_poste: dict) -> int:
    """Attente d'un poste = travail en minutes ÷ personnes ; les postes (cuisine/bar) travaillent
    en parallèle : on retient le plus chargé. Arrondi au-dessus. 0 si l'option est désactivée."""
    if not cfg.get("actif"):
        return 0
    eq = max(1, cfg.get("cuisiniers") or 1)
    pire = max((m for m in (minutes_par_poste or {}).values()), default=0)
    return int(math.ceil(pire / eq))
