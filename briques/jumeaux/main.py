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
from fastapi import Depends, FastAPI, Header, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

import montrer
import piste
import panoramax
import stockage
import ville

logger = logging.getLogger("jumeaux")
VERSION = "0.5.1"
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


@app.get("/jouer", include_in_schema=False)
def page_de_jeu():
    return FileResponse(os.path.join(_ICI, "jouer.html"))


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


# ---------------- S257 tranche 3a : jeu de piste GPS ----------------
PISTES = piste.Pistes()
_SOCKETS: dict[str, dict[str, WebSocket]] = {}   # code -> {joueur_id: websocket}


class PisteEntree(BaseModel):
    modele: Optional[str] = None        # "capitole" = parcours de démonstration
    parcours: Optional[dict] = None     # {"nom", "etapes":[{"titre","indice","latitude","longitude","rayon_m"}]}
    jumeau_id: Optional[str] = None     # pour afficher les joueurs dans le repère du jumeau


class RejoindreEntree(BaseModel):
    nom: str
    equipe: str
    consentement: bool = False


class PositionEntree(BaseModel):
    joueur: str
    jeton: str
    latitude: float
    longitude: float
    precision_m: Optional[float] = None


def _etat_public(p: piste.Partie) -> dict:
    e = p.etat()
    if p.centre_l93:
        for j in e["joueurs"]:
            pos = j["position"]
            if pos:
                x, y = ville._L93.transform(pos["longitude"], pos["latitude"])
                pos["x"], pos["z"] = round(x - p.centre_l93[0], 1), round(-(y - p.centre_l93[1]), 1)
    return e


async def _diffuser(code: str) -> None:
    try:
        etat = _etat_public(PISTES.obtenir(code))
    except piste.ErreurPiste:
        return
    for jid, ws in list(_SOCKETS.get(code, {}).items()):
        try:
            await ws.send_json({"type": "etat", "etat": etat})
        except Exception:
            _SOCKETS[code].pop(jid, None)


@app.post("/piste")
def piste_creer(corps: PisteEntree, tenant: str = Depends(tenant_actuel)):
    """Crée une partie : renvoie un code court à donner aux joueurs (aucun compte)."""
    parcours = piste.PARCOURS_CAPITOLE if corps.modele == "capitole" else corps.parcours
    if not parcours:
        raise HTTPException(422, "Donnez un parcours, ou modele='capitole'.")
    try:
        p = PISTES.creer(parcours, corps.jumeau_id)
    except piste.ErreurPiste as exc:
        raise HTTPException(422, str(exc))
    if corps.jumeau_id:
        j = stockage.lire(tenant, corps.jumeau_id)
        meta = (j or {}).get("meta") or {}
        if "centre_lat" in meta:
            p.centre_l93 = tuple(ville.zone_depuis(meta["centre_lat"], meta["centre_lon"], meta["rayon_m"])["centre_l93"])
    return {"code": p.code, "parcours": p.parcours["nom"], "etapes": len(p.parcours["etapes"]),
            "lien": f"{montrer.URL_PUBLIQUE}/jouer?code={p.code}",
            "lien_suivi": (f"{montrer.URL_PUBLIQUE}/?id={corps.jumeau_id}&suivre={p.code}" if p.centre_l93 else None),
            "vie_privee": "Les positions restent en mémoire, ne sont montrées qu'aux joueurs de la partie "
                          "et sont effacées à la fin (ou après 6 h d'inactivité)."}


@app.post("/piste/{code}/rejoindre")
def piste_rejoindre(code: str, corps: RejoindreEntree):
    try:
        p, jid, jeton = PISTES.rejoindre(code, corps.nom, corps.equipe, corps.consentement)
    except piste.ErreurPiste as exc:
        raise HTTPException(422, str(exc))
    return {"joueur": jid, "jeton": jeton, "etape": p.etape_courante(corps.equipe.strip()[:30]), "etat": _etat_public(p)}


@app.get("/piste/{code}")
def piste_etat(code: str):
    try:
        return _etat_public(PISTES.obtenir(code))
    except piste.ErreurPiste as exc:
        raise HTTPException(404, str(exc))


@app.post("/piste/{code}/position")
async def piste_position(code: str, corps: PositionEntree):
    """Repli HTTP (le WebSocket est préféré) : envoie une position, reçoit le verdict."""
    try:
        rep = PISTES.position(code, corps.joueur, corps.jeton, corps.latitude, corps.longitude, corps.precision_m)
    except piste.ErreurPiste as exc:
        raise HTTPException(422, str(exc))
    await _diffuser(code.strip().upper())
    return rep


@app.post("/piste/{code}/terminer")
async def piste_terminer(code: str, tenant: str = Depends(tenant_actuel)):
    try:
        PISTES.terminer(code)
    except piste.ErreurPiste as exc:
        raise HTTPException(404, str(exc))
    await _diffuser(code.strip().upper())
    return {"ok": True, "message": "Partie terminée, positions effacées."}


@app.websocket("/piste/{code}/ws")
async def piste_ws(ws: WebSocket, code: str, joueur: str = "", jeton: str = ""):
    code = code.strip().upper()
    try:
        PISTES.authentifier(code, joueur, jeton)
    except piste.ErreurPiste:
        await ws.close(code=4401)
        return
    await ws.accept()
    _SOCKETS.setdefault(code, {})[joueur] = ws
    try:
        await _diffuser(code)
        while True:
            msg = await ws.receive_json()
            try:
                rep = PISTES.position(code, joueur, jeton, float(msg["latitude"]), float(msg["longitude"]),
                                      msg.get("precision_m"))
            except (piste.ErreurPiste, KeyError, TypeError, ValueError) as exc:
                await ws.send_json({"type": "erreur", "message": str(exc)})
                continue
            await ws.send_json({"type": "verdict", **rep})
            await _diffuser(code)
    except WebSocketDisconnect:
        pass
    finally:
        _SOCKETS.get(code, {}).pop(joueur, None)
