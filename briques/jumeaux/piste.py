"""S257 tranche 3a — jeu de piste GPS : logique pure (parcours, parties, validation côté serveur).

Principes :
- les coordonnées de l'étape à trouver ne quittent JAMAIS le serveur : le joueur ne reçoit que l'indice ;
- la validation se fait ici (distance ≤ rayon, marge = précision GPS déclarée plafonnée) ;
- une position physiquement impossible (vitesse > VITESSE_MAX_MS) est rejetée ;
- vie privée : consentement explicite pour rejoindre, positions gardées en mémoire seulement, effacées
  à la fin de la partie ou après TTL_S d'inactivité. Rien n'est écrit sur disque.
"""
from __future__ import annotations

import math
import secrets
import threading
import time
from typing import Optional

TTL_S = 6 * 3600
VITESSE_MAX_MS = 12.0          # ~43 km/h : au-delà, ce n'est pas un piéton (ni un GPS fiable)
MARGE_PRECISION_MAX_M = 25.0   # la précision déclarée par le téléphone ne rallonge pas le rayon au-delà
RAYON_MIN_M, RAYON_MAX_M = 15.0, 200.0   # GPS urbain 5-15 m : en dessous de 15 m, injouable
ETAPES_MAX = 30
JOUEURS_MAX = 20
ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"   # sans I, L, O, 0, 1 (lisible à voix haute)

# Parcours de démonstration : Toulouse, autour du Capitole (à ajuster sur le terrain).
PARCOURS_CAPITOLE = {
    "nom": "Autour du Capitole",
    "etapes": [
        {"titre": "La place", "indice": "Là où le Capitole fait face à la foule, sous la croix occitane au sol.",
         "latitude": 43.60447, "longitude": 1.44420, "rayon_m": 40},
        {"titre": "La place Wilson", "indice": "Une place ronde, des platanes, et le grand nom d'un président américain.",
         "latitude": 43.60460, "longitude": 1.44960, "rayon_m": 50},
        {"titre": "La basilique", "indice": "La plus grande église romane d'Europe, en briques roses.",
         "latitude": 43.60890, "longitude": 1.44180, "rayon_m": 60},
    ],
}


class ErreurPiste(ValueError):
    pass


def distance_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Haversine (rayon moyen 6 371 km)."""
    p1, p2 = math.radians(lat1), math.radians(lat2)
    a = math.sin((p2 - p1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lon2 - lon1) / 2) ** 2
    return 2 * 6371000.0 * math.asin(math.sqrt(a))


def valider_parcours(parcours: dict) -> dict:
    etapes = parcours.get("etapes") or []
    if not 1 <= len(etapes) <= ETAPES_MAX:
        raise ErreurPiste(f"Un parcours a entre 1 et {ETAPES_MAX} étapes.")
    propres = []
    for i, e in enumerate(etapes, 1):
        try:
            lat, lon = float(e["latitude"]), float(e["longitude"])
        except (KeyError, TypeError, ValueError):
            raise ErreurPiste(f"Étape {i} : latitude/longitude manquantes ou invalides.")
        if not (-90 <= lat <= 90 and -180 <= lon <= 180):
            raise ErreurPiste(f"Étape {i} : coordonnées hors du globe.")
        if not str(e.get("indice", "")).strip():
            raise ErreurPiste(f"Étape {i} : il faut un indice.")
        rayon = float(e.get("rayon_m", 40))
        if not RAYON_MIN_M <= rayon <= RAYON_MAX_M:
            raise ErreurPiste(f"Étape {i} : rayon entre {RAYON_MIN_M:.0f} et {RAYON_MAX_M:.0f} m (le GPS urbain dérive de 5 à 15 m).")
        propres.append({"titre": str(e.get("titre") or f"Étape {i}")[:80], "indice": str(e["indice"]).strip()[:400],
                        "latitude": lat, "longitude": lon, "rayon_m": rayon})
    return {"nom": str(parcours.get("nom") or "Jeu de piste")[:80], "etapes": propres}


class Partie:
    def __init__(self, code: str, parcours: dict, jumeau_id: Optional[str], maintenant: float):
        self.code = code
        self.parcours = parcours
        self.jumeau_id = jumeau_id
        self.creee = self.derniere_activite = maintenant
        self.terminee = False
        self.centre_l93: Optional[tuple[float, float]] = None   # repère du jumeau, pour x/z locaux
        self.joueurs: dict[str, dict] = {}     # id -> {nom, equipe, jeton, pos, ts}
        self.equipes: dict[str, dict] = {}     # nom -> {etape, valides:[{titre, ts}]}

    # -- vues publiques (jamais les coordonnées d'une étape non validée) --
    def etape_courante(self, equipe: str) -> Optional[dict]:
        i = self.equipes[equipe]["etape"]
        if i >= len(self.parcours["etapes"]):
            return None
        e = self.parcours["etapes"][i]
        return {"numero": i + 1, "sur": len(self.parcours["etapes"]), "titre": e["titre"], "indice": e["indice"],
                "rayon_m": e["rayon_m"]}

    def etat(self) -> dict:
        return {
            "code": self.code, "parcours": self.parcours["nom"], "terminee": self.terminee,
            "etapes": len(self.parcours["etapes"]),
            "equipes": {n: {"etape": eq["etape"] + 1 if eq["etape"] < len(self.parcours["etapes"]) else None,
                            "validees": [v["titre"] for v in eq["valides"]],
                            "fini": eq["etape"] >= len(self.parcours["etapes"])}
                        for n, eq in self.equipes.items()},
            "joueurs": [{"id": jid, "nom": j["nom"], "equipe": j["equipe"],
                         "position": None if j["pos"] is None else {"latitude": j["pos"][0], "longitude": j["pos"][1]}}
                        for jid, j in self.joueurs.items()],
        }


class Pistes:
    """Registre en mémoire des parties (un seul processus). Les messages d'erreur sont destinés au joueur."""

    def __init__(self, horloge=time.time):
        self._h = horloge
        self._parties: dict[str, Partie] = {}
        self._verrou = threading.Lock()

    def _nettoyer(self) -> None:
        t = self._h()
        for code in [c for c, p in self._parties.items() if t - p.derniere_activite > TTL_S]:
            del self._parties[code]

    def creer(self, parcours: dict, jumeau_id: Optional[str] = None) -> Partie:
        propre = valider_parcours(parcours)
        with self._verrou:
            self._nettoyer()
            while True:
                code = "".join(secrets.choice(ALPHABET) for _ in range(5))
                if code not in self._parties:
                    break
            p = Partie(code, propre, jumeau_id, self._h())
            self._parties[code] = p
            return p

    def obtenir(self, code: str) -> Partie:
        with self._verrou:
            self._nettoyer()
            p = self._parties.get((code or "").strip().upper())
        if not p:
            raise ErreurPiste("Partie introuvable ou expirée.")
        return p

    def rejoindre(self, code: str, nom: str, equipe: str, consentement: bool) -> tuple[Partie, str, str]:
        if consentement is not True:
            raise ErreurPiste("Il faut accepter d'être localisé pour jouer (consentement).")
        nom, equipe = (nom or "").strip()[:30], (equipe or "").strip()[:30]
        if not nom or not equipe:
            raise ErreurPiste("Un nom de joueur et une équipe sont nécessaires.")
        p = self.obtenir(code)
        with self._verrou:
            if p.terminee:
                raise ErreurPiste("La partie est terminée.")
            if len(p.joueurs) >= JOUEURS_MAX:
                raise ErreurPiste("Partie pleine.")
            jid, jeton = secrets.token_hex(4), secrets.token_urlsafe(16)
            p.joueurs[jid] = {"nom": nom, "equipe": equipe, "jeton": jeton, "pos": None, "ts": None}
            p.equipes.setdefault(equipe, {"etape": 0, "valides": []})
            p.derniere_activite = self._h()
        return p, jid, jeton

    def authentifier(self, code: str, jid: str, jeton: str) -> tuple[Partie, dict]:
        p = self.obtenir(code)
        j = p.joueurs.get(jid)
        if not j or not secrets.compare_digest(j["jeton"], jeton or ""):
            raise ErreurPiste("Joueur inconnu ou jeton invalide.")
        return p, j

    def position(self, code: str, jid: str, jeton: str, latitude: float, longitude: float,
                 precision_m: Optional[float] = None) -> dict:
        """Enregistre une position puis tente de valider l'étape courante de l'équipe.
        Rend {"accepte", "validee", "etape", "message", ...}. Aucune coordonnée d'étape n'est renvoyée."""
        p, j = self.authentifier(code, jid, jeton)
        if not (-90 <= latitude <= 90 and -180 <= longitude <= 180):
            raise ErreurPiste("Coordonnées invalides.")
        if p.terminee:
            raise ErreurPiste("La partie est terminée.")
        t = self._h()
        with self._verrou:
            if j["pos"] is not None and j["ts"] is not None:
                dt = max(t - j["ts"], 1.0)
                v = distance_m(j["pos"][0], j["pos"][1], latitude, longitude) / dt
                if v > VITESSE_MAX_MS:
                    return {"accepte": False, "validee": False, "etape": p.etape_courante(j["equipe"]),
                            "message": "Position rejetée : déplacement trop rapide pour un piéton."}
            j["pos"], j["ts"] = (latitude, longitude), t
            p.derniere_activite = t
            eq = p.equipes[j["equipe"]]
            if eq["etape"] >= len(p.parcours["etapes"]):
                return {"accepte": True, "validee": False, "etape": None, "message": "Votre équipe a fini le parcours."}
            cible = p.parcours["etapes"][eq["etape"]]
            marge = min(max(precision_m or 0.0, 0.0), MARGE_PRECISION_MAX_M)
            d = distance_m(latitude, longitude, cible["latitude"], cible["longitude"])
            if d - marge > cible["rayon_m"]:
                return {"accepte": True, "validee": False, "etape": p.etape_courante(j["equipe"]),
                        "proximite": _proximite(d - marge, cible["rayon_m"]),
                        "message": "Pas encore au bon endroit."}
            eq["valides"].append({"titre": cible["titre"], "ts": t, "par": j["nom"]})
            eq["etape"] += 1
            fini = eq["etape"] >= len(p.parcours["etapes"])
            return {"accepte": True, "validee": True, "etape": None if fini else p.etape_courante(j["equipe"]),
                    "fini": fini, "message": f"Étape « {cible['titre']} » validée !" + (" Parcours terminé !" if fini else "")}

    def terminer(self, code: str) -> None:
        """Fin de partie : toutes les positions sont effacées."""
        p = self.obtenir(code)
        with self._verrou:
            p.terminee = True
            for j in p.joueurs.values():
                j["pos"], j["ts"] = None, None

    def supprimer(self, code: str) -> bool:
        with self._verrou:
            return self._parties.pop((code or "").strip().upper(), None) is not None


def _proximite(d_utile: float, rayon: float) -> str:  # noqa: ARG001
    """Indication grossière (chaud/froid) sans révéler la direction ni la distance exacte."""
    if d_utile <= 150:
        return "très chaud"
    if d_utile <= 400:
        return "chaud"
    if d_utile <= 1000:
        return "tiède"
    return "froid"
