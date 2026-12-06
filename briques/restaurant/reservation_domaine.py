"""S279a — réservations : règles PURES (aucune I/O). Créneaux, capacité, délai d'annulation.

Toutes les heures sont LOCALES au restaurant (naïves, « AAAA-MM-JJ » + « HH:MM »). Le serveur
recalcule tout : jamais la confiance du navigateur sur la capacité ou le délai."""
from __future__ import annotations

import re
from datetime import date as _date, datetime, timedelta

STATUTS = ("attente_carte", "confirmee", "arrivee", "no_show", "annulee", "expiree")
NE_COMPTE_PAS = ("annulee", "no_show", "expiree")     # ne retiennent plus de capacité
DELAI_ATTENTE_CARTE_MIN = 15                        # carte non enregistrée : la place est rendue
_HEURE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")

CFG_DEFAUT = {
    "actif": False,
    "capacite_couverts": 30,        # couverts simultanés maximum
    "duree_min": 90,                # durée d'occupation d'une réservation
    "pas_min": 30,                  # pas entre deux créneaux proposés
    "couverts_max_resa": 10,        # taille de groupe max en ligne (au-delà : appeler)
    "delai_annulation_h": 24,       # annulation gratuite jusqu'à X h avant
    "delai_min_h": 1,               # on ne réserve pas moins d'1 h à l'avance
    "avance_max_jours": 60,
    "services": [{"debut": "12:00", "fin": "14:00"}, {"debut": "19:00", "fin": "21:30"}],
    "jours_fermes": [],             # 0 = lundi … 6 = dimanche
    # S279b — empreinte de carte anti no-show (aucun débit à la réservation).
    "empreinte_exigee": False,
    "empreinte_min_couverts": 1,    # exigée à partir de X couverts (ex. 6 : grandes tablées)
    "penalite_par_couvert_cents": 2000,
    "penalite_max_cents": 10000,    # plafond DUR de la pénalité, quel que soit le groupe
    # S279c — rappel SMS/e-mail X heures avant le créneau (0 = aucun rappel).
    "rappel_h": 24,
}


def _entier(v, defaut: int, lo: int, hi: int) -> int:
    try:
        return max(lo, min(hi, int(v)))
    except (TypeError, ValueError):
        return defaut


def minutes(heure: str) -> int:
    h, m = heure.split(":")
    return int(h) * 60 + int(m)


def normaliser_config(brut: dict | None, base: dict | None = None) -> dict:
    """Réglages valides et bornés ; une valeur illisible garde l'ancienne. Jamais d'exception."""
    cfg = {**CFG_DEFAUT, **(base or {})}
    brut = brut or {}
    if brut.get("actif") is not None:
        cfg["actif"] = bool(brut["actif"])
    for k, lo, hi in (("capacite_couverts", 1, 1000), ("duree_min", 15, 360), ("pas_min", 5, 120),
                      ("couverts_max_resa", 1, 100), ("delai_annulation_h", 0, 720), ("rappel_h", 0, 168),
                      ("empreinte_min_couverts", 1, 100), ("penalite_par_couvert_cents", 0, 100_000),
                      ("penalite_max_cents", 0, 1_000_000),
                      ("delai_min_h", 0, 168), ("avance_max_jours", 1, 365)):
        if brut.get(k) is not None:
            cfg[k] = _entier(brut[k], cfg[k], lo, hi)
    if brut.get("empreinte_exigee") is not None:
        cfg["empreinte_exigee"] = bool(brut["empreinte_exigee"])
    if brut.get("services") is not None and isinstance(brut["services"], list):
        svc = []
        for s in brut["services"][:6]:
            d, f = str((s or {}).get("debut", "")), str((s or {}).get("fin", ""))
            if _HEURE.match(d) and _HEURE.match(f) and minutes(d) < minutes(f):
                svc.append({"debut": d, "fin": f})
        cfg["services"] = svc
    if brut.get("jours_fermes") is not None and isinstance(brut["jours_fermes"], list):
        cfg["jours_fermes"] = sorted({int(j) for j in brut["jours_fermes"]
                                      if isinstance(j, int) and 0 <= j <= 6})
    return cfg


def creneaux_du_jour(cfg: dict, jour: str) -> list[str]:
    """Heures de début proposables ce jour-là (vide si fermé ou date illisible)."""
    try:
        d = _date.fromisoformat(jour)
    except (TypeError, ValueError):
        return []
    if d.weekday() in cfg["jours_fermes"]:
        return []
    sortie = []
    for s in cfg["services"]:
        t = minutes(s["debut"])
        while t <= minutes(s["fin"]):
            sortie.append(f"{t // 60:02d}:{t % 60:02d}")
            t += cfg["pas_min"]
    return sortie


def _debut(jour: str, heure: str) -> datetime:
    return datetime.fromisoformat(f"{jour}T{heure}")


def couverts_occupes(resas: list[dict], jour: str, heure: str, duree_min: int) -> int:
    """Couverts déjà engagés qui chevauchent [heure, heure + durée) (réservations non annulées)."""
    a = _debut(jour, heure)
    b = a + timedelta(minutes=duree_min)
    total = 0
    for r in resas:
        if r["statut"] in NE_COMPTE_PAS or r["date"] != jour:
            continue
        ra = _debut(r["date"], r["heure"])
        if ra < b and a < ra + timedelta(minutes=duree_min):
            total += r["couverts"]
    return total


def verifier(cfg: dict, resas_du_jour: list[dict], jour: str, heure: str, couverts: int,
             maintenant: datetime) -> str | None:
    """None si la réservation est possible, sinon la RAISON (texte affichable au client)."""
    if not cfg["actif"]:
        return "Les réservations en ligne ne sont pas ouvertes."
    if not isinstance(couverts, int) or couverts < 1:
        return "Indiquez le nombre de couverts."
    if couverts > cfg["couverts_max_resa"]:
        return f"Au-delà de {cfg['couverts_max_resa']} personnes, merci de nous appeler."
    if heure not in creneaux_du_jour(cfg, jour):
        return "Ce créneau n'est pas proposé."
    debut = _debut(jour, heure)
    if debut < maintenant + timedelta(hours=cfg["delai_min_h"]):
        return "Ce créneau est trop proche ou passé."
    if debut > maintenant + timedelta(days=cfg["avance_max_jours"]):
        return "Ce jour est trop éloigné."
    if couverts_occupes(resas_du_jour, jour, heure, cfg["duree_min"]) + couverts > cfg["capacite_couverts"]:
        return "Complet sur ce créneau."
    return None


def annulation_gratuite(cfg: dict, jour: str, heure: str, maintenant: datetime) -> bool:
    """Vrai tant qu'on est avant (début − délai d'annulation)."""
    return maintenant <= _debut(jour, heure) - timedelta(hours=cfg["delai_annulation_h"])


# ── S279b — empreinte de carte & pénalité de no-show ─────────────
def empreinte_requise(cfg: dict, couverts: int) -> bool:
    return bool(cfg["empreinte_exigee"] and cfg["penalite_par_couvert_cents"] > 0
                and couverts >= cfg["empreinte_min_couverts"])


def penalite(cfg: dict, couverts: int) -> int:
    """Pénalité MAXIMALE pour ce groupe : par couvert, plafonnée. Montrée au client AVANT qu'il
    réserve ; c'est ce montant (et jamais un autre) qui pourra être débité."""
    return max(0, min(cfg["penalite_max_cents"], cfg["penalite_par_couvert_cents"] * int(couverts)))


def no_show_possible(jour: str, heure: str, maintenant: datetime) -> bool:
    """On ne déclare pas « non venu » avant l'heure de la réservation."""
    return maintenant >= _debut(jour, heure)


def proposer_table(plan: list[dict], couverts: int) -> dict | None:
    """Table LIBRE la plus petite qui accueille `couverts` (évite d'occuper une grande table pour
    deux). None si aucune : le serveur décide."""
    ok = [t for t in plan if t["statut"] == "libre" and (t["places"] or 0) >= couverts]
    return min(ok, key=lambda t: (t["places"], str(t["numero"]))) if ok else None


# ── S279c — rappels ──────────────────────────────────────────────
def rappel_du(cfg: dict, jour: str, heure: str, maintenant: datetime) -> bool:
    """Vrai quand on est dans la fenêtre [début − rappel_h, début) : trop tard = pas de rappel
    (une réservation prise 2 h avant ne reçoit pas un « rappel » absurde après coup)."""
    if not cfg["rappel_h"]:
        return False
    d = _debut(jour, heure)
    return d - timedelta(hours=cfg["rappel_h"]) <= maintenant < d
