"""Domaine PUR de la vente à emporter / en livraison (S270) — aucune I/O.

Règles métier testables seules : distance à vol d'oiseau et zone de livraison, horaires
d'ouverture et créneaux, réglages normalisés, calcul des frais/totaux. Tout ce que le client
envoie est RECALCULÉ côté serveur à partir de ces fonctions : jamais de confiance au navigateur
(distance, frais, total, ouverture).
"""
from __future__ import annotations

import math
import re
from datetime import datetime, timedelta

MODES = ("emporter", "livraison")
# Cycle de vie d'une vente. « attente_paiement » = stock réservé, argent pas encore encaissé :
# la cuisine ne la voit PAS (la commande ne part en cuisine qu'une fois payée).
STATUTS = ("attente_paiement", "en_preparation", "prete", "en_livraison", "terminee", "annulee")
STATUTS_ACTIFS = ("en_preparation", "prete", "en_livraison")
JOURS = ("lun", "mar", "mer", "jeu", "ven", "sam", "dim")   # datetime.weekday() : lundi = 0
PAS_CRENEAU_MIN = 15
RAYON_MAX_KM = 100.0

CONFIG_DEFAUT = {
    "emporter_actif": False, "livraison_actif": False,
    "adresse": "", "lat": None, "lon": None,
    "rayon_km": 3.0, "frais_cents": 0, "franco_cents": 0, "minimum_cents": 0,
    "prep_min": 20, "trajet_min": 15, "en_pause": False,
    "attente_dynamique": False,   # S282c : OPT-IN — sinon délai fixe `prep_min` (beaucoup de restos ne chronomètrent pas)
    "min_par_plat": 3, "cuisiniers": 1,   # S277b : charge de la cuisine → délai de retrait dynamique
    "fuseau": "Europe/Paris", "horaires": {},
    "retention_jours": 30,     # RGPD : anonymisation des ventes terminées après N jours
}


# ── Distance et zone ──────────────────────────────────────────────────────────────
def distance_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Distance à vol d'oiseau (haversine) en km. Ce n'est PAS la distance par la route."""
    r = 6371.0088
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(min(1.0, math.sqrt(a)))


def dans_la_zone(cfg: dict, lat: float | None, lon: float | None) -> tuple[bool, float | None]:
    """(dans_la_zone, distance_km). FAIL-CLOSED : sans position du restaurant ou du client,
    sans rayon valide, la réponse est « hors zone »."""
    if lat is None or lon is None or cfg.get("lat") is None or cfg.get("lon") is None:
        return False, None
    d = distance_km(cfg["lat"], cfg["lon"], lat, lon)
    rayon = cfg.get("rayon_km") or 0
    return (rayon > 0 and d <= rayon), round(d, 2)


# ── Horaires ──────────────────────────────────────────────────────────────────────
_HHMM = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)$")


def _minutes(hhmm: str) -> int | None:
    m = _HHMM.match(str(hhmm or "").strip())
    return int(m.group(1)) * 60 + int(m.group(2)) if m else None


def normaliser_horaires(brut) -> dict:
    """{ "lun": [["11:30","14:00"], …], … } — plages valides uniquement (début < fin), triées.
    Jour absent ou sans plage = fermé ce jour-là."""
    out: dict = {}
    if not isinstance(brut, dict):
        return out
    for jour in JOURS:
        plages = []
        for p in (brut.get(jour) or []):
            if not isinstance(p, (list, tuple)) or len(p) != 2:
                continue
            a, b = _minutes(p[0]), _minutes(p[1])
            if a is None or b is None or a >= b:
                continue
            plages.append([f"{a // 60:02d}:{a % 60:02d}", f"{b // 60:02d}:{b % 60:02d}"])
        if plages:
            out[jour] = sorted(plages)
    return out


def ouvert_a(horaires: dict, quand: datetime) -> bool:
    """Le restaurant prend-il des commandes à `quand` (heure LOCALE du restaurant) ?
    Plage [début, fin[ : on ne prend plus de commande à l'heure de fermeture."""
    t = quand.hour * 60 + quand.minute
    for debut, fin in horaires.get(JOURS[quand.weekday()], []):
        if _minutes(debut) <= t < _minutes(fin):
            return True
    return False


def creneaux(horaires: dict, maintenant: datetime, delai_min: int,
             horizon_h: int = 36, maxi: int = 48) -> list[datetime]:
    """Créneaux proposables (pas de 15 min) : au plus tôt `maintenant + délai`, dans les plages
    d'ouverture, sur `horizon_h` heures. Heures LOCALES naïves, croissantes."""
    debut = maintenant + timedelta(minutes=max(0, delai_min))
    # arrondi au prochain multiple de 15 min
    reste = (debut.minute % PAS_CRENEAU_MIN)
    if reste or debut.second or debut.microsecond:
        debut = debut.replace(second=0, microsecond=0) + timedelta(
            minutes=(PAS_CRENEAU_MIN - reste) if reste else PAS_CRENEAU_MIN)
    fin = maintenant + timedelta(hours=horizon_h)
    out: list[datetime] = []
    cur = debut
    while cur <= fin and len(out) < maxi:
        if ouvert_a(horaires, cur):
            out.append(cur)
        cur += timedelta(minutes=PAS_CRENEAU_MIN)
    return out


# ── Réglages ──────────────────────────────────────────────────────────────────────
def _entier(brut, defaut: int, mini: int = 0, maxi: int = 10_000_000) -> int:
    try:
        return max(mini, min(maxi, int(brut)))
    except (TypeError, ValueError):
        return defaut


def _reel(brut, defaut: float, mini: float, maxi: float) -> float:
    try:
        return max(mini, min(maxi, float(brut)))
    except (TypeError, ValueError):
        return defaut


def normaliser_config(brut: dict | None, base: dict | None = None) -> dict:
    """Réglages valides (bornés). `brut` ne contient que les champs modifiés ; `base` = état
    courant. Aucune exception : une valeur illisible garde l'ancienne."""
    cfg = {**CONFIG_DEFAUT, **(base or {})}
    brut = brut or {}
    for k in ("emporter_actif", "livraison_actif", "en_pause"):
        if k in brut and brut[k] is not None:
            cfg[k] = bool(brut[k])
    if "adresse" in brut and brut["adresse"] is not None:
        cfg["adresse"] = str(brut["adresse"]).strip()[:300]
    # Position géocodée du restaurant : posée par le SERVEUR (jamais par un champ de l'API
    # publique ou du PATCH, qui ne les exposent pas) ; relue ici depuis la base.
    for k, borne in (("lat", 90.0), ("lon", 180.0)):
        if k in brut:
            v = brut[k]
            cfg[k] = (float(v) if isinstance(v, (int, float)) and abs(v) <= borne else None)
    if "rayon_km" in brut and brut["rayon_km"] is not None:
        cfg["rayon_km"] = _reel(brut["rayon_km"], cfg["rayon_km"], 0.0, RAYON_MAX_KM)
    for k, defaut, maxi in (("frais_cents", 0, 100_000), ("franco_cents", 0, 10_000_000),
                            ("minimum_cents", 0, 10_000_000)):
        if k in brut and brut[k] is not None:
            cfg[k] = _entier(brut[k], cfg[k], 0, maxi)
    if "prep_min" in brut and brut["prep_min"] is not None:
        cfg["prep_min"] = _entier(brut["prep_min"], cfg["prep_min"], 0, 240)
    if brut.get("attente_dynamique") is not None:
        cfg["attente_dynamique"] = bool(brut["attente_dynamique"])
    if "min_par_plat" in brut and brut["min_par_plat"] is not None:
        cfg["min_par_plat"] = _entier(brut["min_par_plat"], cfg["min_par_plat"], 0, 60)
    if "cuisiniers" in brut and brut["cuisiniers"] is not None:
        cfg["cuisiniers"] = _entier(brut["cuisiniers"], cfg["cuisiniers"], 1, 20)
    if "trajet_min" in brut and brut["trajet_min"] is not None:
        cfg["trajet_min"] = _entier(brut["trajet_min"], cfg["trajet_min"], 0, 240)
    if "horaires" in brut and brut["horaires"] is not None:
        cfg["horaires"] = normaliser_horaires(brut["horaires"])
    if "retention_jours" in brut and brut["retention_jours"] is not None:
        cfg["retention_jours"] = _entier(brut["retention_jours"], cfg["retention_jours"], 1, 3650)
    if "fuseau" in brut and brut["fuseau"]:
        cfg["fuseau"] = str(brut["fuseau"]).strip()[:64]
    return cfg


# ── Totaux ────────────────────────────────────────────────────────────────────────
def frais_livraison(cfg: dict, sous_total_cents: int) -> int:
    """Frais fixes ; offerts dès `franco_cents` (0 = pas de franco)."""
    franco = cfg.get("franco_cents") or 0
    if franco > 0 and sous_total_cents >= franco:
        return 0
    return cfg.get("frais_cents") or 0


def delai_cuisine_min(cfg: dict, charge: dict, propres: dict | None = None,
                      en_minutes: bool = False) -> int:
    """Temps d'attente dû à la CHARGE des postes (S277b). `charge` et `propres` : portions par
    station (cuisine/bar) — déjà en préparation (sur place + autres ventes) et celles de la
    commande demandée. Les stations travaillent en parallèle : le délai est celui de la plus
    chargée ; `cuisiniers` divise le travail de chaque poste. Renvoie des minutes arrondies au-dessus."""
    # S282b : `en_minutes` = les charges sont déjà des MINUTES de travail (temps propre à chaque
    # plat, sinon `min_par_plat`) ; sinon ce sont des portions à multiplier par `min_par_plat`.
    par_plat = 1 if en_minutes else (cfg.get("min_par_plat") or 0)
    eq = max(1, cfg.get("cuisiniers") or 1)
    pire = 0.0
    for st in set(charge) | set(propres or {}):
        portions = (charge.get(st) or 0) + ((propres or {}).get(st) or 0)
        pire = max(pire, portions * par_plat / eq)
    return int(math.ceil(pire))


def calculer_totaux(cfg: dict, mode: str, sous_total_cents: int) -> dict:
    frais = frais_livraison(cfg, sous_total_cents) if mode == "livraison" else 0
    return {"sous_total_cents": sous_total_cents, "frais_cents": frais,
            "total_cents": sous_total_cents + frais}


def verifier_vente(cfg: dict, mode: str, sous_total_cents: int, ouvert: bool) -> str | None:
    """Premier motif de refus (message client) ou None si la vente est possible."""
    if mode not in MODES:
        return "Mode de commande invalide."
    if not cfg.get(f"{mode}_actif"):
        return ("La livraison n'est pas proposée par ce restaurant." if mode == "livraison"
                else "La vente à emporter n'est pas proposée par ce restaurant.")
    if cfg.get("en_pause"):
        return "Le restaurant ne prend plus de commandes pour le moment."
    if not ouvert:
        return "Le restaurant est fermé à cette heure."
    if sous_total_cents <= 0:
        return "Panier vide."
    if mode == "livraison" and sous_total_cents < (cfg.get("minimum_cents") or 0):
        return "Minimum de commande pour la livraison non atteint."
    return None


def telephone_valide(brut: str) -> str | None:
    """Numéro nettoyé (chiffres, + initial) ou None. 8 à 15 chiffres."""
    s = re.sub(r"[^\d+]", "", str(brut or ""))
    if s.startswith("+"):
        s = "+" + re.sub(r"\D", "", s[1:])
    chiffres = re.sub(r"\D", "", s)
    return s if 8 <= len(chiffres) <= 15 else None


def statut_global(statuts_commandes: list[str]) -> str:
    """Statut de la vente vu de la cuisine : « prête » quand TOUTES ses commandes (cuisine +
    bar) sont prêtes/servies, sinon « en préparation »."""
    if statuts_commandes and all(s in ("prete", "servie") for s in statuts_commandes):
        return "prete"
    return "en_preparation"


# Transitions manuelles autorisées (la cuisine, elle, pilote « en préparation → prête » via les
# statuts de commande). « annulée » ne rembourse PAS automatiquement (pas d'API de remboursement
# dans le rail) : le restaurateur doit rembourser à la main — l'interface le dit.
TRANSITIONS = {
    "en_preparation": ("prete", "annulee"),
    "prete": ("en_livraison", "terminee", "annulee"),
    "en_livraison": ("terminee", "annulee"),
}


def transition_permise(statut_actuel: str, statut_voulu: str, mode: str) -> bool:
    if statut_voulu not in TRANSITIONS.get(statut_actuel, ()):
        return False
    return not (statut_voulu == "en_livraison" and mode != "livraison")
