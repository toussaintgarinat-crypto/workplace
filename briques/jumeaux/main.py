"""Brique « jumeaux » — jumeaux numériques géométriques (S251b, port 6260).

Crée le jumeau 3D d'une zone de ville à partir de données IGN ouvertes (LiDAR HD + BD TOPO),
le catalogue, le sert en GLB et l'affiche dans un viewer web. La création est une TÂCHE DE FOND
(quelques secondes) : on rend un id tout de suite, l'assistant relit l'état.
Aucune réponse inventée : source indisponible → statut « echec » avec la raison."""
from __future__ import annotations

import hashlib
import logging
import os
import threading
from typing import Optional

import httpx
from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

import montrer
import panoramax
import stockage
import ville

logger = logging.getLogger("jumeaux")
VERSION = "0.3.0"
MAX_EN_COURS = int(os.getenv("JUMEAUX_MAX_EN_COURS", "2"))

app = FastAPI(title="Jumeaux — jumeaux numériques géométriques", version=VERSION)
_cors = [o.strip() for o in os.getenv("CORS_ORIGINS", "*").split(",") if o.strip()] or ["*"]
app.add_middleware(CORSMiddleware, allow_origins=_cors, allow_methods=["*"], allow_headers=["*"])
API_KEYS = {k.strip() for k in os.getenv("API_KEYS", "").split(",") if k.strip()}

_ICI = os.path.dirname(os.path.abspath(__file__))
app.mount("/static", StaticFiles(directory=os.path.join(_ICI, "static")), name="static")


@app.on_event("startup")
def _demarrage():
    n = stockage.marquer_interrompus()
    if n:
        logger.warning("%d création(s) interrompue(s) par un redémarrage marquée(s) en échec", n)


def tenant_actuel(x_api_key: Optional[str] = Header(None), authorization: Optional[str] = Header(None)) -> str:
    """Même contrat que geo : la clé API identifie le tenant par son empreinte (non réversible)."""
    presentee = x_api_key or (authorization or "").removeprefix("Bearer ").strip() or None
    if API_KEYS:
        if presentee not in API_KEYS:
            raise HTTPException(401, "Clé API manquante ou invalide (header X-API-Key).")
    elif not presentee:
        return "public"
    return hashlib.sha256((presentee or "public").encode()).hexdigest()[:16]


class VilleEntree(BaseModel):
    lieu: Optional[str] = None            # « place du Capitole, Toulouse »
    latitude: Optional[float] = None
    longitude: Optional[float] = None
    rayon_m: float = ville.RAYON_DEFAUT_M
    nom: Optional[str] = None


@app.get("/", include_in_schema=False)
def accueil():
    return FileResponse(os.path.join(_ICI, "front.html"))


@app.get("/sante")
def sante():
    return {"ok": True, "brique": "jumeaux", "version": VERSION}


def _travail(identifiant: str, zone: dict) -> None:
    try:
        octets, meta = ville.creer_depuis_sources(zone)
        stockage.terminer(identifiant, octets, meta)
        logger.info("jumeau %s prêt (%d bâtiments, %.1f Mo)", identifiant, meta["batiments"], len(octets) / 1e6)
    except ville.ErreurSource as exc:
        stockage.echouer(identifiant, str(exc))
    except Exception as exc:  # jamais de thread qui meurt en silence
        logger.exception("jumeau %s : erreur inattendue", identifiant)
        stockage.echouer(identifiant, f"Erreur inattendue pendant la construction ({type(exc).__name__}).")


@app.post("/jumeaux/ville", status_code=202)
def creer_jumeau_ville(corps: VilleEntree, tenant: str = Depends(tenant_actuel)):
    """Lance la construction (tâche de fond) et rend l'id. Le chemin « lieu » passe par le
    géocodeur de l'IGN (France) ; sinon latitude + longitude."""
    if stockage.en_cours() >= MAX_EN_COURS:
        raise HTTPException(429, f"Déjà {MAX_EN_COURS} constructions en cours : réessaie dans un instant.")
    try:
        if corps.lieu and corps.lieu.strip():
            with httpx.Client(timeout=20, follow_redirects=True) as client:
                lat, lon, libelle = ville.geocoder(corps.lieu.strip(), client)
        elif corps.latitude is not None and corps.longitude is not None:
            lat, lon, libelle = corps.latitude, corps.longitude, ""
        else:
            raise HTTPException(422, "Donne un lieu (« place du Capitole, Toulouse ») ou latitude + longitude.")
        zone = ville.zone_depuis(lat, lon, corps.rayon_m, libelle)
    except ville.ErreurSource as exc:
        raise HTTPException(422, str(exc))
    except ValueError as exc:
        raise HTTPException(422, str(exc))
    nom = (corps.nom or zone["libelle"]).strip()[:120]
    identifiant = stockage.creer(tenant, nom, "ville", zone)
    threading.Thread(target=_travail, args=(identifiant, zone), daemon=True, name=f"jumeau-{identifiant}").start()
    return {"id": identifiant, "statut": "en_cours", "nom": nom,
            "note": "Construction en cours (quelques secondes) : relis l'état avec jumeau_lire."}


@app.get("/jumeaux")
def lister_jumeaux(tenant: str = Depends(tenant_actuel)):
    return {"jumeaux": stockage.lister(tenant)}


class MontrerEntree(BaseModel):
    lieu: Optional[str] = None
    latitude: Optional[float] = None
    longitude: Optional[float] = None
    rayon_m: float = ville.RAYON_DEFAUT_M
    nom: Optional[str] = None


def _lancer(identifiant: str, zone: dict) -> None:
    threading.Thread(target=_travail, args=(identifiant, zone), daemon=True, name=f"jumeau-{identifiant}").start()


@app.post("/jumeaux/montrer")
def montrer_lieu(corps: MontrerEntree, tenant: str = Depends(tenant_actuel)):
    """« Montre-moi X » : crée (ou reprend) le jumeau, attend la fin (≤ ~25 s), rend le lien
    d'ouverture en vue de rue sur la vue la plus proche du lieu, ou dit pourquoi il n'y en a pas."""
    if stockage.en_cours() >= MAX_EN_COURS:
        raise HTTPException(429, f"Déjà {MAX_EN_COURS} constructions en cours : réessaie dans un instant.")

    def geo(lieu: str):
        with httpx.Client(timeout=20, follow_redirects=True) as client:
            return ville.geocoder(lieu, client)

    try:
        return montrer.montrer(tenant=tenant, lieu=corps.lieu, latitude=corps.latitude, longitude=corps.longitude,
                               rayon_m=corps.rayon_m, nom=corps.nom, geocoder=geo, lancer=_lancer,
                               stock=stockage, panoramas=_panoramas_de_zone)
    except (ville.ErreurSource, ValueError) as exc:
        raise HTTPException(422, str(exc))


@app.get("/jumeaux/{identifiant}")
def lire_jumeau(identifiant: str, tenant: str = Depends(tenant_actuel)):
    j = stockage.lire(tenant, identifiant)
    if not j:
        raise HTTPException(404, "Jumeau introuvable.")
    return j


@app.get("/jumeaux/{identifiant}/modele.glb")
def modele_glb(identifiant: str, tenant: str = Depends(tenant_actuel)):
    chemin = stockage.chemin_glb(tenant, identifiant)
    if not chemin:
        raise HTTPException(404, "Modèle indisponible (jumeau inconnu, en cours ou en échec).")
    return FileResponse(chemin, media_type="model/gltf-binary", filename=f"{identifiant}.glb")


_CACHE_PANOS: dict = {}          # (tenant, id) -> (instant, réponse) ; 1 h, évite de rappeler Panoramax


def _panoramas_de_zone(zone_jumeau: dict) -> dict:
    z = ville.zone_depuis(zone_jumeau["centre_lat"], zone_jumeau["centre_lon"], zone_jumeau["rayon_m"],
                          zone_jumeau.get("libelle", ""))
    return panoramax.chercher(z)


@app.get("/jumeaux/{identifiant}/panoramas")
def panoramas_jumeau(identifiant: str, tenant: str = Depends(tenant_actuel)):
    """Vues de rue 360° LIBRES (Panoramax) autour du jumeau, positionnées dans son repère.
    Les images sont chargées directement par le navigateur ; ici on donne OÙ elles sont."""
    import time
    j = stockage.lire(tenant, identifiant)
    if not j:
        raise HTTPException(404, "Jumeau introuvable.")
    meta = j.get("meta") or {}
    if j.get("statut") != "pret" or "centre_lat" not in meta:
        raise HTTPException(409, "Jumeau pas encore prêt.")
    cle = (tenant, identifiant)
    vu = _CACHE_PANOS.get(cle)
    if vu and time.time() - vu[0] < 3600:
        return vu[1]
    zone = ville.zone_depuis(meta["centre_lat"], meta["centre_lon"], meta["rayon_m"], meta.get("libelle", ""))
    try:
        rep = panoramax.chercher(zone)
    except panoramax.ErreurPanoramax as exc:
        raise HTTPException(502, str(exc))
    _CACHE_PANOS[cle] = (time.time(), rep)
    return rep


@app.delete("/jumeaux/{identifiant}")
def supprimer_jumeau(identifiant: str, tenant: str = Depends(tenant_actuel)):
    if not stockage.supprimer(tenant, identifiant):
        raise HTTPException(404, "Jumeau introuvable.")
    return {"ok": True, "supprime": identifiant}
