"""S257 tranche 1 — « montre-moi X » de bout en bout.

Une seule demande : géocoder le lieu, créer (ou réutiliser) le jumeau, attendre la fin de la
construction (borné), chercher la vue de rue la plus proche du lieu demandé et rendre le lien
d'ouverture directement en vue rue. Aucune invention : pas de couverture Panoramax → on le dit et
on rend le lien de la vue 3D ; construction trop longue → statut « en_cours » + id, l'appel est
rejouable (le jumeau en cours est réutilisé, jamais dupliqué)."""
from __future__ import annotations

import math
import os
import time
from typing import Callable, Optional
from urllib.parse import urlencode

import ville

URL_PUBLIQUE = os.getenv("JUMEAUX_URL_PUBLIQUE", "http://localhost:6260").rstrip("/")
ATTENTE_MAX_S = float(os.getenv("JUMEAUX_MONTRER_ATTENTE_S", "25"))
SONDAGE_S = 0.5
DISTANCE_RUE_MAX_M = 60.0     # au-delà, la vue de rue ne montre plus « ce lieu » : on le dit

LIMITES = [
    "Zone d'environ 500 m de côté autour du lieu (rayon 250 m par défaut), pas la ville entière.",
    "Vues de rue 360° uniquement là où des contributeurs Panoramax ont roulé ; ailleurs, vue 3D seule.",
    "Modèle géométrique : volumes des bâtiments + photo aérienne ; les toits suivent le relief du MNS (au mètre, formes simplifiées), les façades sont sans texture.",
]


def _lien(identifiant: str, *, rue: bool, pano: Optional[str] = None) -> str:
    q = {"id": identifiant}
    if rue:
        q["mode"] = "rue"
        if pano:
            q["pano"] = pano
    return f"{URL_PUBLIQUE}/?{urlencode(q)}"


def trouver_existant(jumeaux: list[dict], lat: float, lon: float, rayon_m: float) -> Optional[dict]:
    """Jumeau déjà construit (ou en cours) pour ce lieu : même centre à ~15 m près, rayon suffisant."""
    for j in jumeaux:   # déjà triés du plus récent au plus ancien
        z = j.get("zone") or {}
        if j.get("statut") == "echec" or "centre_lat" not in z:
            continue
        if abs(z["centre_lat"] - lat) < 1.5e-4 and abs(z["centre_lon"] - lon) < 2e-4 and z["rayon_m"] >= rayon_m:
            return j
    return None


def _local(zone_jumeau: dict, lat: float, lon: float) -> tuple[float, float]:
    """Position (x est, z sud) du lieu demandé dans le repère du jumeau."""
    x, y = ville._L93.transform(lon, lat)
    cx, cy = zone_jumeau["centre_l93"]
    return x - cx, -(y - cy)


def vue_la_plus_proche(vues: list[dict], x: float, z: float) -> tuple[Optional[dict], float]:
    meilleure, dm = None, math.inf
    for v in vues:
        d = math.hypot(v["x"] - x, v["z"] - z)
        if d < dm:
            meilleure, dm = v, d
    return meilleure, dm


def montrer(*, tenant: str, lieu: Optional[str], latitude: Optional[float], longitude: Optional[float],
            rayon_m: float, nom: Optional[str], geocoder: Callable, lancer: Callable,
            stock, panoramas: Callable[[dict], dict], horloge=time.monotonic, dormir=time.sleep) -> dict:
    """`lancer(identifiant, zone)` démarre la construction ; `panoramas(zone)` rend {"vues": […]}.
    Lève ville.ErreurSource / ValueError (lieu introuvable, paramètres) — l'appelant les traduit."""
    if lieu and lieu.strip():
        lat, lon, libelle = geocoder(lieu.strip())
    elif latitude is not None and longitude is not None:
        lat, lon, libelle = latitude, longitude, ""
    else:
        raise ValueError("Donne un lieu (« Toulouse », « place du Capitole, Toulouse ») ou latitude + longitude.")
    zone = ville.zone_depuis(lat, lon, rayon_m, libelle)

    j = trouver_existant(stock.lister(tenant), lat, lon, rayon_m)
    reutilise = j is not None
    if j is None:
        identifiant = stock.creer(tenant, (nom or zone["libelle"]).strip()[:120], "ville", zone)
        lancer(identifiant, zone)
    else:
        identifiant = j["id"]

    debut = horloge()
    while True:
        j = stock.lire(tenant, identifiant)
        if j is None or j["statut"] != "en_cours" or horloge() - debut > ATTENTE_MAX_S:
            break
        dormir(SONDAGE_S)

    base = {"id": identifiant, "lieu": zone["libelle"], "jumeau_reutilise": reutilise, "limites": LIMITES}
    if j is None:
        return {**base, "statut": "echec", "message": "Le jumeau a disparu pendant la construction."}
    if j["statut"] == "en_cours":
        return {**base, "statut": "en_cours",
                "message": f"Construction toujours en cours après {ATTENTE_MAX_S:.0f} s : rappelle montrer pour le même lieu "
                           "dans quelques secondes (le même jumeau sera repris, pas un nouveau)."}
    if j["statut"] == "echec":
        return {**base, "statut": "echec", "message": j.get("message") or "Construction en échec."}

    meta = j["meta"] or {}
    resultat = {**base, "statut": "pret", "batiments": meta.get("batiments"),
                "attribution": meta.get("attribution"), "licence": meta.get("licence"),
                "lien_3d": _lien(identifiant, rue=False)}
    try:
        vues = panoramas(j["zone"]).get("vues", [])
        erreur_rue = None
    except Exception as exc:  # service public externe : on dit la panne, sans faire échouer le jumeau
        vues, erreur_rue = [], str(exc)

    if erreur_rue:
        resultat.update(vue_de_rue={"disponible": False, "raison": erreur_rue}, lien=resultat["lien_3d"],
                        message="Jumeau prêt, mais le service de vues de rue ne répond pas : voici la vue 3D.")
        return resultat
    x, z = _local(j["zone"], lat, lon)
    pano, dist = vue_la_plus_proche(vues, x, z)
    if pano is None or dist > DISTANCE_RUE_MAX_M:
        raison = ("Aucune vue de rue libre dans cette zone (personne ne l'a photographiée)." if pano is None else
                  f"La vue de rue la plus proche est à {dist:.0f} m du lieu demandé (> {DISTANCE_RUE_MAX_M:.0f} m) : trop loin pour le montrer.")
        resultat.update(vue_de_rue={"disponible": False, "raison": raison, "nb_vues_zone": len(vues)},
                        lien=resultat["lien_3d"], message=f"Jumeau prêt en vue 3D. {raison}")
        return resultat
    resultat.update(
        vue_de_rue={"disponible": True, "nb_vues_zone": len(vues), "distance_au_lieu_m": round(dist),
                    "date": pano["date"], "producteur": pano["producteur"], "licence": pano["licence"],
                    "attribution": "Images de rue © contributeurs Panoramax, licence indiquée (souvent CC-BY-SA-4.0) : à créditer."},
        lien=_lien(identifiant, rue=True, pano=pano["id"]),
        message="Jumeau prêt, ouvert directement en vue de rue.")
    return resultat
