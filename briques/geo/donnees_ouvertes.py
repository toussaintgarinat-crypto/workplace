"""Faisabilité d'un jumeau numérique à partir de bases OUVERTES (S251a).

Question posée à l'assistant : « est-ce possible de faire le jumeau de Toulouse ? ».
Réponse : un VERDICT calculé par des règles explicites (jamais inventé par un LLM), avec
les chiffres, la licence, la source et ce qui n'a PAS pu être vérifié.

Source 1 : LiDAR HD de l'IGN, couverture par commune (data.gouv.fr, Licence Ouverte 2.0).
Le fichier CSV est téléchargé, mis en cache sur disque, et sa date d'extraction est rendue.

Honnêteté : réseau coupé et pas de cache → `non_verifiable` (jamais de fausse réponse) ;
plusieurs communes du même nom → `ambigu` (liste des candidates, pas de verdict) ;
type de jumeau hors périmètre de cette source → `non_verifiable` avec la raison."""
from __future__ import annotations

import csv
import logging
import os
import tempfile
import time
import unicodedata
from typing import Optional

import httpx

logger = logging.getLogger("geo.donnees_ouvertes")

DATASET_SLUG = "carte-du-lidar-hd-de-lign-par-commune-date-du-vol-et-couverture-en-france"
DATASET_URL = f"https://www.data.gouv.fr/datasets/{DATASET_SLUG}"
API_URL = os.getenv("GEO_OUVERT_API", f"https://www.data.gouv.fr/api/1/datasets/{DATASET_SLUG}/")
LICENCE = "Licence Ouverte 2.0 (Etalab) — réutilisation libre, y compris commerciale"

# Seuils du verdict (décision S251a, modifiables par env sans toucher au code).
SEUIL_COUVERTURE_PCT = float(os.getenv("GEO_OUVERT_COUVERTURE_MIN", "95"))
SEUIL_DENSITE = float(os.getenv("GEO_OUVERT_DENSITE_MIN", "10"))
AGE_ALERTE_ANS = float(os.getenv("GEO_OUVERT_AGE_ALERTE", "5"))
TTL_CACHE_S = int(os.getenv("GEO_OUVERT_TTL_S", str(7 * 24 * 3600)))
TIMEOUT_S = float(os.getenv("GEO_OUVERT_TIMEOUT_S", "60"))

TYPES_VILLE = {"ville", "commune", "quartier", "zone", "territoire"}

LIMITES = [
    "Jumeau GÉOMÉTRIQUE (relief, volumes de bâtiments, végétation) : pas de façades, de "
    "textures ni d'intérieurs.",
    "Classification automatique de l'IGN : erreurs possibles sur les toits et la végétation.",
    "La couverture « par commune » est une moyenne : un quartier précis peut avoir des "
    "dalles manquantes (zones de survol interdit).",
]


def _dossier_cache() -> str:
    base = os.getenv("GEO_OUVERT_CACHE") or os.path.join(
        os.path.dirname(os.getenv("GEO_DB", "")) or tempfile.gettempdir(), "donnees_ouvertes")
    os.makedirs(base, exist_ok=True)
    return base


def normaliser(texte: str) -> str:
    """minuscules, sans accents, tirets/apostrophes → espaces : « L'Abergement » ≈ « l abergement »."""
    t = unicodedata.normalize("NFKD", texte or "").encode("ascii", "ignore").decode()
    return " ".join("".join(c if c.isalnum() else " " for c in t.lower()).split())


def _flottant(valeur: str) -> Optional[float]:
    try:
        return float(valeur)
    except (TypeError, ValueError):
        return None


# ── Récupération du fichier (cache disque, honnête) ─────────────────────────
def _url_csv(client: httpx.Client) -> str:
    """Retrouve l'URL du CSV « par commune » via l'API data.gouv.fr (elle change à chaque
    mise à jour : on ne la code pas en dur)."""
    reponse = client.get(API_URL)
    reponse.raise_for_status()
    for ressource in reponse.json().get("resources", []):
        if str(ressource.get("format", "")).lower() == "csv" and "commune" in str(ressource.get("title", "")):
            return ressource["url"]
    raise RuntimeError("aucune ressource CSV « par commune » dans le jeu de données")


def fichier_csv(force: bool = False) -> tuple[Optional[str], Optional[str]]:
    """(chemin du CSV, avertissement). Cache valide → pas de réseau. Réseau en échec : on
    retombe sur un cache PÉRIMÉ en le disant ; sinon (None, raison)."""
    chemin = os.path.join(_dossier_cache(), "lidar_hd_par_commune.csv")
    existe = os.path.exists(chemin)
    frais = existe and (time.time() - os.path.getmtime(chemin)) < TTL_CACHE_S
    if frais and not force:
        return chemin, None
    try:
        with httpx.Client(timeout=TIMEOUT_S, follow_redirects=True) as client:
            url = _url_csv(client)
            partiel = chemin + ".part"
            with client.stream("GET", url) as flux:
                flux.raise_for_status()
                with open(partiel, "wb") as sortie:
                    for morceau in flux.iter_bytes():
                        sortie.write(morceau)
        os.replace(partiel, chemin)
        return chemin, None
    except Exception as exc:  # réseau, HTTP, JSON : jamais de verdict inventé
        logger.warning("téléchargement LiDAR HD impossible: %s", exc)
        if existe:
            return chemin, "Données possiblement périmées : le téléchargement a échoué, cache ancien utilisé."
        return None, f"Impossible de récupérer la base ouverte de l'IGN ({type(exc).__name__})."


def charger_communes(chemin: str) -> list[dict]:
    with open(chemin, encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


# ── Recherche d'une commune ─────────────────────────────────────────────────
def trouver(lieu: str, communes: list[dict]) -> list[dict]:
    """Par code INSEE exact, sinon par nom normalisé (exact d'abord ; sinon « contient »)."""
    lieu = (lieu or "").strip()
    if lieu.isdigit() or (len(lieu) == 5 and lieu[:2].isalnum() and lieu[2:].isdigit()):
        exact = [c for c in communes if c.get("code_insee") == lieu.upper()]
        if exact:
            return exact
    cible = normaliser(lieu)
    if not cible:
        return []
    exact = [c for c in communes if normaliser(c.get("nom_commune", "")) == cible]
    return exact or [c for c in communes if cible in normaliser(c.get("nom_commune", ""))][:10]


# ── Verdict (pur, testable) ─────────────────────────────────────────────────
def verdict_ville(ligne: dict) -> tuple[str, str]:
    """(verdict, raison). Règles EXPLICITES — c'est elles que le test fige."""
    couverture = _flottant(ligne.get("couverture_pct"))
    densite = _flottant(ligne.get("densite_points_par_m2"))
    dalles = _flottant(ligne.get("nombre_dalles")) or 0
    if couverture is None or couverture <= 0 or dalles <= 0:
        return "non", "Aucune dalle LiDAR HD publiée pour cette commune."
    if couverture < SEUIL_COUVERTURE_PCT:
        return "partiel", (f"Couverture {couverture:g} % (< {SEUIL_COUVERTURE_PCT:g} %) : "
                           "des zones manquent (ex. survol interdit).")
    if densite is None:
        return "partiel", "Couverture suffisante mais densité de points inconnue."
    if densite < SEUIL_DENSITE:
        return "partiel", (f"Densité {densite:g} points/m² (< {SEUIL_DENSITE:g}) : "
                           "trop faible pour des volumes de bâtiments fiables.")
    return "oui", (f"Couverture {couverture:g} % et {densite:g} points/m² : suffisant pour un "
                   "jumeau géométrique (relief, volumes de bâtiments, végétation).")


def _fiche(ligne: dict) -> dict:
    return {
        "code_insee": ligne.get("code_insee"),
        "commune": ligne.get("nom_commune"),
        "departement": ligne.get("code_departement"),
        "population": _flottant(ligne.get("population")),
        "superficie_km2": _flottant(ligne.get("superficie_km2")),
        "couverture_pct": _flottant(ligne.get("couverture_pct")),
        "nombre_dalles": _flottant(ligne.get("nombre_dalles")),
        "densite_points_par_m2": _flottant(ligne.get("densite_points_par_m2")),
        "date_vol_debut": ligne.get("date_acquisition_debut") or None,
        "date_vol_fin": ligne.get("date_acquisition_fin") or None,
        "age_ans": _flottant(ligne.get("age_lidar_ans")),
        "capteur": ligne.get("capteur_dominant") or None,
        "classification": ligne.get("classification_dominante") or None,
        "date_extraction": ligne.get("date_extraction") or None,
    }


def verifier(lieu: str, type_jumeau: str = "ville", *, communes: Optional[list[dict]] = None,
             avertissement: Optional[str] = None) -> dict:
    """Point d'entrée. `communes` injectable pour les tests (zéro réseau)."""
    base = {"lieu": lieu, "type": type_jumeau, "source": DATASET_URL, "licence": LICENCE}
    if normaliser(type_jumeau) not in TYPES_VILLE:
        return {**base, "verdict": "non_verifiable",
                "raison": ("Cette base ne dit rien sur ce type de jumeau : un objet, une pièce ou un "
                           "lieu capturé dépend de TA vidéo (Gaussian Splatting), pas d'une base ouverte."),
                "non_verifie": ["tout : type de jumeau hors du périmètre de la source LiDAR HD"]}
    if communes is None:
        chemin, avert = fichier_csv()
        if chemin is None:
            return {**base, "verdict": "non_verifiable", "raison": avert,
                    "non_verifie": ["couverture LiDAR HD de la commune"]}
        avertissement = avertissement or avert
        communes = charger_communes(chemin)
    trouvees = trouver(lieu, communes)
    if not trouvees:
        return {**base, "verdict": "non_verifiable",
                "raison": f"Aucune commune française nommée « {lieu} » dans la base de l'IGN.",
                "non_verifie": ["existence du lieu (hors France ? nom inexact ?)"]}
    if len(trouvees) > 1:
        return {**base, "verdict": "ambigu",
                "raison": "Plusieurs communes correspondent : précise le code INSEE ou le département.",
                "candidates": [{"code_insee": c["code_insee"], "commune": c["nom_commune"],
                                "departement": c["code_departement"]} for c in trouvees]}
    ligne = trouvees[0]
    verdict, raison = verdict_ville(ligne)
    resultat = {**base, "verdict": verdict, "raison": raison, "donnees": _fiche(ligne),
                "limites": LIMITES}
    age = _flottant(ligne.get("age_lidar_ans"))
    avertissements = [avertissement] if avertissement else []
    if age is not None and age >= AGE_ALERTE_ANS:
        avertissements.append(f"Données anciennes ({age:g} ans) : le bâti a pu changer depuis.")
    if avertissements:
        resultat["avertissements"] = avertissements
    return resultat
