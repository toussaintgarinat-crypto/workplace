"""Cœur de Workplace — orchestrateur central.

Découvre les briques via leurs manifests et pilote l'usine à applications. Les routes
HTTP sont déclarées par domaine dans `routers/` (S114) ; ce fichier ne garde que le
cycle de vie (lifespan), la création de l'app et le montage des routers.
"""
import asyncio
import logging
import os
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import RedirectResponse

import approbations as _approbations_store
import auth
import graphe_apprentissage
import horloge
import sommeil
import modeles_gateway
import orchestrateur
import outils
import proactif
import routage_outils
from auth import exiger_session
from contexte_tenant import lire_contexte_tenant
from etat import registre
from routers import (agenda, approbations, assistant, atelier_images_video_proxy, atelier_veille_proxy,
                     dashboard, invite, clients_proxy, mail_proxy, media_proxy, profil, recherche,
                     sauvegarde_usb, studio_proxy, systeme, usine)
from routers import auth as routeur_auth
from routers import documents_entreprise, fichiers_temporaires
import veille_clients


@asynccontextmanager
async def lifespan(app: FastAPI):
    registre.charger()
    # ⚙ Cerveau fermé par défaut (S240) : le dire dans les journaux plutôt qu'en 403 muets.
    auth.avertir_si_cerveau_ferme()
    orchestrateur.init_db()
    proactif.init_db()
    horloge.init_db()
    _approbations_store.init_db()
    # Routage d'outils par embeddings (opt-in ROUTAGE_OUTILS) : on indexe AU DÉMARRAGE les
    # descriptions d'outils pour pouvoir filtrer, à chaque requête, sur les plus pertinents.
    # Best-effort : une indexation ratée (Gateway KO, numpy absent) n'empêche jamais le démarrage
    # — `filtrer_outils` laissera simplement passer tous les outils (comportement actuel).
    _specs = outils.outils_pour(registre)
    try:
        await routage_outils.indexer(_specs)
    except Exception:  # noqa: BLE001 — le routage ne doit jamais bloquer le démarrage
        logging.getLogger(__name__).warning("Routage d'outils : indexation ignorée", exc_info=True)
    # Indexation ratée (embeddings froids/Gateway pas prête) : on retente en tâche de fond au lieu
    # de rester sans routage jusqu'au prochain redémarrage.
    tache_reindexation = None
    if routage_outils.ACTIF and not routage_outils._pret:
        tache_reindexation = asyncio.create_task(routage_outils.reessayer_indexation(_specs))
    # Graphe d'apprentissage (S145) : construit après l'index embeddings, silencieux si brique absente.
    try:
        await graphe_apprentissage.charger_graphe(_specs)
    except Exception:  # noqa: BLE001
        logging.getLogger(__name__).warning("Graphe apprentissage : chargement ignoré", exc_info=True)
    # Boucle proactive en tâche de fond (rappels : agenda imminent, docs à classer).
    tache_proactif = asyncio.create_task(proactif.boucle(registre))
    # Horloge : déclenche les tâches périodiques déclarées par les briques (S29).
    tache_horloge = asyncio.create_task(horloge.boucle(registre))
    # `forge/defaut` vit en base LiteLLM depuis S240 : le Cœur veille à ce qu'il existe
    # (base vide au premier démarrage, ou réinitialisée) selon le choix de ⚙ Cerveau.
    tache_forge = asyncio.create_task(modeles_gateway.veiller_forge())
    # Briques qui dorment (S243) : endort celles qui n'ont pas servi depuis leur délai
    # d'inactivité. Inerte tant que SOMMEIL_ACTIF n'est pas posé.
    tache_sommeil = asyncio.create_task(sommeil.boucle(registre))
    # S289 — prévenir le propriétaire de ce que font ses clients.
    tache_veille_clients = asyncio.create_task(veille_clients.boucle(registre))
    yield
    tache_veille_clients.cancel()
    tache_proactif.cancel()
    if tache_reindexation:
        tache_reindexation.cancel()
    tache_horloge.cancel()
    tache_forge.cancel()
    tache_sommeil.cancel()


app = FastAPI(
    title="Workplace — Cœur",
    description="Orchestrateur central du projet Workplace. Découvre les briques via leurs manifests et pilote l'usine à applications (Ingestion→Audit→Génération→Déploiement).",
    version="0.2.0",
    lifespan=lifespan,
)

# Origines autorisées : liste explicite via CORS_ORIGINS (CSV). Défaut "*" =
# comportement historique (front servi en local). Pour durcir en déploiement,
# définir CORS_ORIGINS=https://app.${DOMAIN} dans le .env.
_cors = [o.strip() for o in os.getenv("CORS_ORIGINS", "*").split(",") if o.strip()] or ["*"]
app.add_middleware(
    CORSMiddleware,
    allow_origins=_cors,
    allow_methods=["*"],
    allow_headers=["*"],
)


# Capture du contexte de tenant (S121) : identité de l'appelant (X-User-Id / X-Org-ID /
# X-User-Token) déposée dans un contextvar pour être propagée aux briques S2S. Posée sur
# les routers qui déclenchent des appels agenda/donnees/forge. Sans en-tête → défauts
# (perso/defaut) → comportement mono-user inchangé. systeme/dashboard = lecture pure, non
# concernés (santé, assets, page HTML).
_tenant = [Depends(lire_contexte_tenant)]

app.include_router(systeme.router)
app.include_router(sauvegarde_usb.router)
app.include_router(routeur_auth.router)
app.include_router(usine.router, dependencies=_tenant)
app.include_router(dashboard.router, dependencies=[Depends(exiger_session)])


@app.get("/", include_in_schema=False)
def racine():
    # On tape l'adresse nue : mener au tableau de bord plutôt qu'à un « Not Found ».
    return RedirectResponse("/dashboard")
# Mail (S185) : session obligatoire (comme dashboard) + contexte de tenant (X-User-Id de
# session → identité forwardée à la brique mail) pour que la vue native soit isolée par
# personne, cf. core/routers/mail_proxy.py.
app.include_router(mail_proxy.router, dependencies=[Depends(exiger_session)] + _tenant)
# Clients (S288) : l'onglet « Clients » d'une entreprise, cf. core/routers/clients_proxy.py.
app.include_router(clients_proxy.router, dependencies=[Depends(exiger_session)] + _tenant)
# Studio (S187) : même motif que mail — session obligatoire + contexte de tenant, pour que
# la tuile Créations soit isolée par personne, cf. core/routers/studio_proxy.py.
app.include_router(studio_proxy.router, dependencies=[Depends(exiger_session)] + _tenant)
# Atelier Images & Vidéo : même motif que Studio — session obligatoire + contexte de
# tenant, pour que les synergies (portrait/couverture/teaser/animer) et la galerie soient
# isolées par personne, cf. core/routers/atelier_images_video_proxy.py.
app.include_router(atelier_images_video_proxy.router,
                   dependencies=[Depends(exiger_session)] + _tenant)
# Atelier Veille : même motif que Studio/Atelier Images & Vidéo — session obligatoire +
# contexte de tenant, pour que les sources RSS/digests/audio-global soient isolés par
# personne, cf. core/routers/atelier_veille_proxy.py.
app.include_router(atelier_veille_proxy.router,
                   dependencies=[Depends(exiger_session)] + _tenant)
# Fichiers de brique media (images/video/export) : session obligatoire (fichiers nommés
# par uuid, aucune notion multi-tenant côté brique) — cf. core/routers/media_proxy.py.
app.include_router(media_proxy.router, dependencies=[Depends(exiger_session)])
app.include_router(assistant.router, dependencies=_tenant)
# S245 — approbations : pas de dépendance globale, chaque route porte sa garde (clé partagée
# fail-closed pour la brique connexion et l'horloge, session pour la liste).
app.include_router(fichiers_temporaires.router)  # jeton à usage unique, sans session
app.include_router(documents_entreprise.router)  # clé partagée avec le pont
app.include_router(approbations.router)
# Déclencheurs entrants (idée OpenMausBot) : chaque route porte sa garde (session ou Bearer).
import routers.declencheurs as _declencheurs_routeur  # noqa: E402
app.include_router(_declencheurs_routeur.router)
app.include_router(agenda.router, dependencies=_tenant)
app.include_router(profil.router, dependencies=_tenant)
# S241 — recherche unifiée (Forge + Ingestion + Mémoire) : session obligatoire (garde posée
# sur la route) + contexte de tenant pour que chaque brique cherche au nom de la personne.
app.include_router(recherche.router, dependencies=_tenant)
# S181 — invitation d'un proche au mesh (setup key NetBird + QR) : gardé par session (cockpit).
app.include_router(invite.router, dependencies=[Depends(exiger_session)])
