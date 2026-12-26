"""Brique « restaurant » — commande & paiement à table par QR, multi-tenant.

Produit autonome (port 6010). Trois surfaces, une seule frontière de données :

  • BACK-OFFICE restaurateur (authentifié) : compte → restaurant(s) → carte, tables/QR,
    file cuisine, tablette d'addition. Tout est cloisonné par compte : un restaurateur
    ne voit JAMAIS le restaurant d'un autre (fail-closed, prouvé par test_isolation).

  • CLIENT (public, via le CODE de table du QR) : carte, commande par convive, et
    paiement de sa PART (mock honnête en démo). Aucune connexion : le code de table
    est la capability qui n'ouvre QUE ce restaurant / cette table.

  • TEMPS RÉEL (WebSocket) : la cuisine reçoit les commandes en direct ; la tablette et
    les clients voient le « reste à payer » bouger en direct.

Paiement : MOCK assumé pour l'incrément 1 (marqué « démo » côté UI, aucune fausse
promesse). Stripe Connect réel = incrément suivant.
"""
import asyncio
import io
import logging
import os
import sqlite3
from contextvars import ContextVar
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
from typing import Optional
from zoneinfo import ZoneInfo

import httpx
from fastapi import Depends, FastAPI, Header, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, Response
from pydantic import BaseModel, Field

import appro
import appro_domaine
import auth
import badge
import domaine
import carte_ia
import caisse as cs
import fidelite_domaine as fd
import avis_domaine as ad
import attente_domaine as ad_att
import geocodage
import plan_ia
import rail
import rappels
import hygiene
import hygiene_api
import soiree_api
import reservation_domaine as rd
import souvenir
import stockage
import vente_distance as vd
from temps_reel import diffuseur

def _lire_version() -> str:
    """Version unique = celle du manifeste (plus de numéro en dur qui dérive)."""
    try:
        return json.loads((Path(__file__).parent / "manifest.json").read_text())["version"]
    except Exception:
        return "inconnue"


VERSION = _lire_version()
app = FastAPI(title="Restaurant — commande & paiement à table", version=VERSION)

# Origines navigateur autorisées (CSV via CORS_ORIGINS). Défaut "*" = dev/démo.
_cors = [o.strip() for o in os.getenv("CORS_ORIGINS", "*").split(",") if o.strip()] or ["*"]
app.add_middleware(CORSMiddleware, allow_origins=_cors, allow_methods=["*"], allow_headers=["*"])

# Requête arrivée d'internet : le tunnel Cloudflare pose CF-Connecting-IP (absent en local).
_INTERNET: ContextVar[bool] = ContextVar("internet", default=False)


@app.middleware("http")
async def _marquer_internet(request: Request, call_next):
    _INTERNET.set("cf-connecting-ip" in request.headers)
    return await call_next(request)

_ICI = Path(__file__).parent


@app.on_event("startup")
def _verifier_prod():
    # Refuse de démarrer en prod avec le secret de dev (sessions forgeables).
    auth.verifier_secret_pour_prod()
    # Garantit le compte admin de service (id déterministe = ADMIN_COMPTE_ID), pour que
    # l'assistant soit reconnu god-mode dès le premier appel /service (S167). Idempotent.
    stockage.ensure_admin(os.getenv("ADMIN_COMPTE_ID", "admin"))


_TACHES: set = set()


@app.on_event("startup")
async def _demarrer_reconciliateur():
    """Réconciliateur des paiements carte (S275) : rattrape le client qui a payé puis fermé la page."""
    if os.getenv("RESTAURANT_RECONCILIATEUR", "1") != "0":
        t = asyncio.create_task(_boucle_reconciliation())
        _TACHES.add(t)           # référence forte : sinon le ramasse-miettes peut tuer la tâche
        t.add_done_callback(_TACHES.discard)


@app.on_event("startup")
async def _demarrer_webhooks_caisse():
    """Livraison des webhooks de caisse (S281) : boîte d'envoi avec reprises."""
    if os.getenv("RESTAURANT_WEBHOOKS", "1") != "0":
        t = asyncio.create_task(_boucle_webhooks())
        _TACHES.add(t)
        t.add_done_callback(_TACHES.discard)


@app.on_event("startup")
async def _demarrer_rappels():
    """Rappels de réservation (S279c) : SMS + e-mail avant le créneau, une seule fois."""
    if os.getenv("RESTAURANT_RAPPELS", "1") != "0":
        t = asyncio.create_task(_boucle_rappels())
        _TACHES.add(t)
        t.add_done_callback(_TACHES.discard)


HYGIENE_PERIODE_S = 600


async def _boucle_hygiene():
    """Alertes hygiène (S284) : relevé hors plage/en retard, DLC proche — un mail par objet et par jour."""
    while True:
        await asyncio.sleep(HYGIENE_PERIODE_S)
        try:
            for rid in await asyncio.to_thread(stockage.restaurants_ids):
                await asyncio.to_thread(hygiene.envoyer_alertes, rid)
        except Exception:                             # noqa: BLE001
            pass


@app.on_event("startup")
async def _demarrer_hygiene():
    if os.getenv("RESTAURANT_HYGIENE_ALERTES", "1") != "0":
        t = asyncio.create_task(_boucle_hygiene())
        _TACHES.add(t)
        t.add_done_callback(_TACHES.discard)


_LOG = logging.getLogger("restaurant.paiements")
RECONCILIATION_PERIODE_S = 20
ALERTE_ATTENTE_MIN = 5
_ALERTES_VUES: set = set()      # une alerte log par paiement bloqué


async def reconcilier_paiements() -> int:
    """Un tour : relit au rail chaque paiement carte ouvert (ventes + tables). Renvoie le nombre
    d'éléments traités. Ne lève jamais : un rail en panne se réessaie au tour suivant."""
    n = 0
    if not rail.configure():
        return 0
    for v in await asyncio.to_thread(stockage.ventes_en_attente_rail):
        try:
            await _finaliser_vente(v)
            n += 1
        except Exception as e:                        # noqa: BLE001
            _LOG.warning(f"[S275] réconciliation vente {v['id']} : {type(e).__name__}")
    for r in await asyncio.to_thread(stockage.restaurants_ids):
        for b in await asyncio.to_thread(stockage.paiements_bloques, r, ALERTE_ATTENTE_MIN):
            if b["id"] not in _ALERTES_VUES:
                _ALERTES_VUES.add(b["id"])
                _LOG.warning(f"[S277] paiement carte bloqué > {ALERTE_ATTENTE_MIN} min "
                             f"({b['type']} {b['id']}, resto {r}).")
    for a in await asyncio.to_thread(stockage.paiements_attente_ouverts):
        try:
            await _finaliser_paiement_table(a)
            n += 1
        except Exception as e:                        # noqa: BLE001
            _LOG.warning(f"[S275] réconciliation paiement {a['id']} : {type(e).__name__}")
    return n


async def _boucle_reconciliation():
    while True:
        await asyncio.sleep(RECONCILIATION_PERIODE_S)
        try:
            await reconcilier_paiements()
        except Exception:                             # noqa: BLE001
            pass


RAPPELS_PERIODE_S = 60


async def envoyer_rappels() -> int:
    """Un tour : envoie les rappels dus. Le droit d'envoyer est pris ATOMIQUEMENT avant l'envoi
    (jamais deux rappels, même à deux processus) ; un envoi raté n'est pas rejoué à l'infini.
    Le résultat par canal est noté sur la réservation. Renvoie le nombre de rappels traités."""
    base = os.getenv("RESTAURANT_PUBLIC_URL", "").strip().rstrip("/")
    n = 0
    dus = await asyncio.to_thread(stockage.resas_a_rappeler,
                                  lambda fuseau: _maintenant_local({"fuseau": fuseau}))
    for d in dus:
        r, cfg = d["resa"], d["cfg"]
        if not await asyncio.to_thread(stockage.prendre_rappel, r["id"]):
            continue
        lien = f"{base}/reserver/{d['restaurant_id']}?c={r['code']}" if base else ""
        sms, corps = rappels.composer(d["resto_nom"], r, lien, cfg["delai_annulation_h"],
                                      r["consentement_cents"])
        res_sms = await asyncio.to_thread(rappels.envoyer_sms, r["telephone"], sms)
        res_mail = await asyncio.to_thread(rappels.envoyer_mail, r["email"],
                                           f"{d['resto_nom']} — rappel de votre réservation", corps)
        await asyncio.to_thread(stockage.noter_rappel, r["id"], res_sms, res_mail)
        n += 1
    return n


async def _boucle_rappels():
    while True:
        await asyncio.sleep(RAPPELS_PERIODE_S)
        try:
            await envoyer_rappels()
        except Exception as e:                        # noqa: BLE001
            _LOG.warning(f"[S279c] rappels : {type(e).__name__}")


# ── Anti-brute-force minimal (en mémoire) sur les routes d'auth ──
import time as _time
from collections import deque

_TENTATIVES: dict[str, deque] = {}
_MAX_TENTATIVES = int(os.getenv("RESTAURANT_MAX_TENTATIVES", "10"))   # par fenêtre
_FENETRE = 300                                                       # 5 min


def _anti_abus(cle: str):
    """Limite les tentatives (login/inscription) par clé (email/IP) sur une fenêtre glissante."""
    maintenant = _time.time()
    d = _TENTATIVES.setdefault(cle, deque())
    while d and d[0] < maintenant - _FENETRE:
        d.popleft()
    if len(d) >= _MAX_TENTATIVES:
        raise HTTPException(429, "Trop de tentatives. Réessayez dans quelques minutes.")
    d.append(maintenant)


# ── Dépendance d'authentification (restaurateur) ─────────────────
def _jeton(authorization: Optional[str], x_session: Optional[str]) -> str | None:
    return (authorization or "").removeprefix("Bearer ").strip() or x_session


def _membre_valide(jeton: str | None) -> dict | None:
    """Membre d'équipe correspondant à un jeton « m.… » valide (actif, version à jour)."""
    s = auth.lire_jeton_membre(jeton)
    if not s:
        return None
    mb = stockage.membre_par_id(s["membre_id"])
    if not mb or not mb["actif"] or mb["jeton_version"] != s["version"]:
        return None
    return mb


def compte_actuel(request: Request, authorization: Optional[str] = Header(None),
                  x_session: Optional[str] = Header(None)) -> str:
    """Résout le compte connecté depuis le jeton de session (Bearer ou X-Session).

    Vérifie la crypto/expiration PUIS que la VERSION du jeton correspond à celle du compte
    en base : un changement de mot de passe ou « déconnexion partout » incrémente la version
    et invalide tous les anciens jetons. Fail-closed : tout écart → 401.

    S268 — un jeton d'ÉQUIPE (« m.… ») est résolu vers le compte PROPRIÉTAIRE de son restaurant
    (pour réutiliser les fonctions cloisonnées), mais seulement sur SON restaurant et pour les
    actions autorisées à son rôle (liste blanche `domaine.role_autorise`) — sinon 403/404."""
    jeton = _jeton(authorization, x_session)
    if jeton and jeton.startswith("m."):
        mb = _membre_valide(jeton)
        if not mb:
            raise HTTPException(401, "Session équipe invalide ou révoquée.")
        rid = request.path_params.get("restaurant_id")
        if rid != mb["restaurant_id"]:
            raise HTTPException(404, "Restaurant introuvable.")
        prefixe = f"/restaurants/{rid}"
        sous = request.url.path[len(prefixe):] if request.url.path.startswith(prefixe) else ""
        if not domaine.role_autorise(mb["role"], request.method, sous):
            raise HTTPException(403, "Action non autorisée pour votre rôle.")
        request.state.role = mb["role"]
        return mb["proprietaire"]
    s = auth.lire_session(jeton)
    if not s:
        raise HTTPException(401, "Session manquante ou invalide. Connectez-vous.")
    if stockage.version_compte(s["compte_id"]) != s["version"]:
        raise HTTPException(401, "Session révoquée. Reconnectez-vous.")
    return s["compte_id"]


def _role_equipe(request: Request) -> str | None:
    """Rôle d'équipe de l'appelant (None = patron/propriétaire)."""
    return getattr(request.state, "role", None)


# ── Authentification de SERVICE role-aware (capacités du Cœur, S167) ──────────────
# service_garde garde le chemin `/service/*` piloté par le Cœur. Au-delà de la CLÉ DE
# SERVICE (RESTAURANT_KEY → X-API-Key, le droit d'emprunter la surface — fail-closed 503 si
# absente), il lit l'IDENTITÉ de l'appelant (X-Compte-Id, injecté par le Cœur) et son RÔLE
# en base pour décider du périmètre : admin = accès total (bypass) ; tenant = ses restos.
# Fini le « clé unique = tout ouvert ». Cf. ADR docs/decisions/2026-07-13-surface-de-service-role-admin.md.
_log = logging.getLogger("restaurant.service")
_ADMIN_ID = os.getenv("ADMIN_COMPTE_ID", "admin")


class ContexteService:
    """Identité résolue d'un appel /service : qui appelle et avec quel rôle."""
    def __init__(self, compte_id: str, role: str):
        self.compte_id = compte_id
        self.role = role

    @property
    def est_admin(self) -> bool:
        return self.role == "admin"


def service_garde(x_api_key: Optional[str] = Header(None),
                  x_compte_id: Optional[str] = Header(None)) -> ContexteService:
    """Garde role-aware du chemin `/service/*`. Vérifie la clé de service PUIS résout
    l'appelant : X-Compte-Id → rôle en base → contexte {compte_id, role}.

    Fail-closed : pas de clé configurée → 503 ; clé fausse → 401 ; compte appelant inconnu
    → 403. Repli DÉPRÉCIÉ (rollout mono-user) : X-Compte-Id absent = admin + log d'alerte
    (à retirer avant le multi-user, cf. runbook C de l'ADR)."""
    attendue = os.getenv("RESTAURANT_KEY")
    if not attendue:
        raise HTTPException(503, "Chemin de service non configuré (RESTAURANT_KEY absent).")
    if x_api_key != attendue:
        raise HTTPException(401, "Clé de service invalide.")
    if not x_compte_id:
        _log.warning("Appel /service sans X-Compte-Id : repli admin déprécié (S167).")
        return ContexteService(compte_id=_ADMIN_ID, role="admin")
    role = stockage.role_du_compte(x_compte_id)
    if role is None:
        raise HTTPException(403, "Compte appelant inconnu.")
    return ContexteService(compte_id=x_compte_id, role=role)


def resoudre_compte_resto(ctx: ContexteService, restaurant_id: str) -> str:
    """Résout le compte AU NOM DUQUEL agir sur `restaurant_id`, selon le rôle (S167).

    - admin  → bypass : agit comme le PROPRIÉTAIRE du resto (peut viser n'importe lequel) ;
    - tenant → doit POSSÉDER le resto, sinon 404 (on ne divulgue pas l'existence d'un resto
      d'autrui). Renvoie le compte_id à passer aux fonctions `stockage.*`."""
    proprietaire = stockage.compte_du_restaurant(restaurant_id)
    if not proprietaire:
        raise HTTPException(404, "Restaurant introuvable.")
    if not ctx.est_admin and proprietaire != ctx.compte_id:
        raise HTTPException(404, "Restaurant introuvable.")
    return proprietaire


# ── Diffusion d'un changement de carte ───────────────────────────
async def _diffuser_carte_modifiee(restaurant_id: str, message: dict):
    """Prévient à la fois la cuisine (tablette/écran staff) ET les clients des tables ouvertes
    (canal CARTE du resto) qu'un plat a changé → ils rafraîchissent leur carte. Sert les
    bascules dispo/prix, l'ajout en lot, et les RUPTURES de stock automatiques."""
    await diffuseur.diffuser(diffuseur.canal_cuisine(restaurant_id), message)
    await diffuseur.diffuser(diffuseur.canal_carte(restaurant_id), message)


# ── Modèles ──────────────────────────────────────────────────────
class Inscription(BaseModel):
    email: str
    mot_de_passe: str
    nom: str = ""
    nom_restaurant: str = ""          # crée un 1er restaurant à l'inscription (optionnel)


class Connexion(BaseModel):
    email: str
    mot_de_passe: str


class ChangerMotDePasse(BaseModel):
    ancien: str
    nouveau: str


class CreerRestaurant(BaseModel):
    nom: str
    devise: str = "EUR"
    tva_taux: float = 10.0


class MajRestaurant(BaseModel):
    nom: Optional[str] = None
    devise: Optional[str] = None
    tva_taux: Optional[float] = None
    pin_requis: Optional[bool] = None     # exiger un code partagé pour rejoindre une table (S82)


class CreerTable(BaseModel):
    numero: str = ""                   # NOM affiché ; vide → numéro interne
    forme: Optional[str] = None        # carree | ronde | rect | ovale | longue | comptoir
    places: Optional[int] = None
    x: Optional[float] = None          # % du plan ; x ET y requis pour placer la table
    y: Optional[float] = None


class PlatEntree(BaseModel):
    nom: str
    description: str = ""
    prix_cents: int = 0
    photo: str = ""                    # URL ou data-URL (photo prise au téléphone)
    categorie: str = ""                # section de carte (Entrées, Plats, Boissons…)
    plat_du_jour: bool = False
    formats: list = []                 # tailles : [{taille:"50cl", prix_cents:700}] (vide = prix unique)
    stock: Optional[int] = None        # unités restantes ; None = stock illimité (défaut)
    station: str = ""                  # cuisine | bar ; vide = déduit de la catégorie
    service: str = ""                  # entree | plat | dessert ; vide = déduit de la catégorie
    prep_min: Optional[int] = None     # minutes pour préparer UNE portion ; vide = réglage général


class MajPlat(BaseModel):
    nom: Optional[str] = None
    description: Optional[str] = None
    prix_cents: Optional[int] = None
    photo: Optional[str] = None
    categorie: Optional[str] = None
    disponible: Optional[bool] = None
    plat_du_jour: Optional[bool] = None
    formats: Optional[list] = None     # remplace les tailles ; [] = repasser en prix unique
    stock: Optional[int] = None        # réappro : entier = unités ; null = repasser en illimité
    station: Optional[str] = None      # cuisine | bar
    service: Optional[str] = None      # entree | plat | dessert
    prep_min: Optional[int] = None     # minutes/portion ; null = repasser au réglage général


class ReordonnerPlats(BaseModel):
    ids: list[str] = []                # nouvelle suite des id de plats (S104 cliquer-déposer)


class ImporterCarte(BaseModel):
    contenu_base64: str = ""           # l'ancienne carte (photo/PDF) en base64 (data-URI toléré)
    url: str = ""                      # …ou par URL
    nom_fichier: str = ""              # aide l'OCR à deviner le format (ex. carte.pdf)


class GenererCarte(BaseModel):
    concept: str = ""                  # description du restaurant (cuisine, ambiance, gamme…)
    sections: list = []                # catégories voulues (optionnel ; sinon le modèle choisit)
    par_section: int = 6               # nb de plats par section (borné côté serveur)


class PlatsEnLot(BaseModel):
    plats: list = []                   # [{nom, description, prix_cents, categorie, plat_du_jour}]


class StatutCommande(BaseModel):
    statut: str                        # en_cuisine | prete | servie


class PaiementEspeces(BaseModel):
    convive: str
    pourboire_cents: int = 0
    mode: str = "part"                 # part | egal | libre (S83 — répartition flexible)
    parts: int = 0                     # nb de convives pour un partage égal
    montant_cents: int = 0             # montant choisi pour un paiement libre


class Cloturer(BaseModel):
    force: bool = False                # clôturer malgré un reste dû (départ assumé par le resto)


class Commander(BaseModel):
    convive: str = ""                  # convive par défaut si une ligne n'en porte pas
    # [{plat_id, quantite, format?, convive?, notes?}] — multi-convive « pour qui » par ligne (S81)
    plats: list = []


class PayerPart(BaseModel):
    convive: str
    pourboire_cents: int = 0
    mode: str = "part"                 # part | egal | libre (S83) | tournee (S85 « je régale »)
    parts: int = 0                     # nb de convives pour un partage égal
    montant_cents: int = 0             # montant choisi pour un paiement libre


class NommerTable(BaseModel):
    nom: str = ""                          # surnom rigolo de la tablée (S85), vide = retirer


class Rejoindre(BaseModel):
    pin: str = ""                          # code à saisir pour rejoindre une table protégée


class AvisEntree(BaseModel):
    convive: str = ""                      # qui laisse l'avis (défaut normalisé serveur)
    note: int = 0                          # 1–5 étoiles (validé serveur)
    commentaire: str = ""                  # texte libre optionnel


# ── Santé ────────────────────────────────────────────────────────
@app.get("/sante")
def sante():
    return {"ok": True, "brique": "restaurant", "version": VERSION}


# ── Auth ─────────────────────────────────────────────────────────
@app.post("/auth/inscription")
def inscription(corps: Inscription):
    email = corps.email.strip().lower()
    _anti_abus("insc:" + email)
    if not email or not corps.mot_de_passe:
        raise HTTPException(400, "Email et mot de passe requis.")
    if len(corps.mot_de_passe) < 8:
        raise HTTPException(400, "Mot de passe trop court (8 caractères minimum).")
    try:
        compte = stockage.creer_compte(email, auth.hacher_mot_de_passe(corps.mot_de_passe), corps.nom)
    except sqlite3.IntegrityError:
        raise HTTPException(409, "Un compte existe déjà avec cet email.")
    resto = None
    if corps.nom_restaurant.strip():
        resto = stockage.creer_restaurant(compte["id"], corps.nom_restaurant)
    return {"compte": compte, "restaurant": resto, "session": auth.creer_session(compte["id"], 1)}


@app.post("/auth/connexion")
def connexion(corps: Connexion):
    _anti_abus("conn:" + corps.email.strip().lower())
    compte = stockage.compte_par_email(corps.email)
    if not compte or not auth.verifier_mot_de_passe(corps.mot_de_passe, compte["mot_de_passe"]):
        raise HTTPException(401, "Email ou mot de passe incorrect.")
    return {"compte": {"id": compte["id"], "email": compte["email"], "nom": compte["nom"]},
            "session": auth.creer_session(compte["id"], compte["jeton_version"])}


class MajTablePlan(BaseModel):
    x: Optional[float] = None          # % du plan ; x ET y à null = retirer du plan
    y: Optional[float] = None
    forme: Optional[str] = None        # carree | ronde | rect | ovale | longue | comptoir
    places: Optional[int] = None
    numero: Optional[str] = None


class Appel(BaseModel):
    motif: str = "serveur"             # serveur | addition


class ConnexionEquipe(BaseModel):
    restaurant_id: str
    nom: str
    code: str


class MembreEntree(BaseModel):
    nom: str
    role: str                       # cuisinier | barman | serveur
    code: str                       # 4 caractères minimum


class MajMembre(BaseModel):
    role: Optional[str] = None
    actif: Optional[bool] = None
    code: Optional[str] = None


@app.post("/auth/equipe")
def connexion_equipe(corps: ConnexionEquipe):
    """Connexion d'un membre d'équipe (cuisinier/barman/serveur) : restaurant + nom + code."""
    _anti_abus(f"equipe:{corps.restaurant_id}:{corps.nom.strip().lower()}")
    mb = stockage.membre_pour_connexion(corps.restaurant_id, corps.nom)
    if (not mb or not mb["actif"]
            or not auth.verifier_mot_de_passe(corps.code, mb["code_hache"])):
        raise HTTPException(401, "Nom ou code incorrect.")
    return {"session": auth.creer_jeton_membre(mb["id"], mb["jeton_version"]),
            "role": mb["role"], "nom": mb["nom"], "restaurant_id": mb["restaurant_id"],
            "station": domaine.STATION_DU_ROLE.get(mb["role"])}


def _code_valide(code: str) -> str:
    if len((code or "").strip()) < 4:
        raise HTTPException(400, "Le code doit faire 4 caractères au minimum.")
    return code.strip()


@app.get("/restaurants/{restaurant_id}/equipe")
def lister_equipe(restaurant_id: str, compte_id: str = Depends(compte_actuel)):
    _exige_resto(compte_id, restaurant_id)
    return {"equipe": stockage.lister_membres(compte_id, restaurant_id) or []}


@app.post("/restaurants/{restaurant_id}/equipe")
def ajouter_membre(restaurant_id: str, corps: MembreEntree, compte_id: str = Depends(compte_actuel)):
    _exige_resto(compte_id, restaurant_id)
    try:
        mb = stockage.creer_membre(compte_id, restaurant_id, corps.nom, corps.role,
                                   auth.hacher_mot_de_passe(_code_valide(corps.code)))
    except ValueError as e:
        raise HTTPException(400, str(e))
    if not mb:
        raise HTTPException(404, "Restaurant introuvable.")
    return mb


@app.patch("/restaurants/{restaurant_id}/equipe/{membre_id}")
def modifier_membre(restaurant_id: str, membre_id: str, corps: MajMembre,
                    compte_id: str = Depends(compte_actuel)):
    _exige_resto(compte_id, restaurant_id)
    code = auth.hacher_mot_de_passe(_code_valide(corps.code)) if corps.code is not None else None
    try:
        mb = stockage.maj_membre(compte_id, restaurant_id, membre_id, corps.role, corps.actif, code)
    except ValueError as e:
        raise HTTPException(400, str(e))
    if not mb:
        raise HTTPException(404, "Membre introuvable.")
    return mb


@app.delete("/restaurants/{restaurant_id}/equipe/{membre_id}")
def supprimer_membre(restaurant_id: str, membre_id: str, compte_id: str = Depends(compte_actuel)):
    _exige_resto(compte_id, restaurant_id)
    if not stockage.supprimer_membre(compte_id, restaurant_id, membre_id):
        raise HTTPException(404, "Membre introuvable.")
    return {"supprime": True}


@app.get("/auth/moi")
def moi(compte_id: str = Depends(compte_actuel)):
    c = stockage.compte_par_id(compte_id)
    if not c:
        raise HTTPException(401, "Compte introuvable.")
    return c


@app.post("/auth/mot-de-passe")
def changer_mot_de_passe(corps: ChangerMotDePasse, compte_id: str = Depends(compte_actuel)):
    """Change le mot de passe (vérifie l'ancien) → révoque toutes les autres sessions.
    Renvoie une nouvelle session valide pour l'appareil courant."""
    if len(corps.nouveau) < 8:
        raise HTTPException(400, "Nouveau mot de passe trop court (8 caractères minimum).")
    hache = stockage._hash_compte(compte_id)
    if not hache or not auth.verifier_mot_de_passe(corps.ancien, hache):
        raise HTTPException(403, "Ancien mot de passe incorrect.")
    version = stockage.changer_mot_de_passe(compte_id, auth.hacher_mot_de_passe(corps.nouveau))
    return {"ok": True, "session": auth.creer_session(compte_id, version)}


@app.post("/auth/deconnexion-partout")
def deconnexion_partout(compte_id: str = Depends(compte_actuel)):
    """Invalide toutes les sessions du compte (appareil perdu/volé). Renvoie une session neuve."""
    version = stockage.deconnecter_partout(compte_id)
    return {"ok": True, "session": auth.creer_session(compte_id, version)}


# ── Restaurants ──────────────────────────────────────────────────
@app.post("/restaurants")
def creer_restaurant(corps: CreerRestaurant, compte_id: str = Depends(compte_actuel)):
    return stockage.creer_restaurant(compte_id, corps.nom, corps.devise, corps.tva_taux)


@app.patch("/restaurants/{restaurant_id}")
def maj_restaurant(restaurant_id: str, corps: MajRestaurant, compte_id: str = Depends(compte_actuel)):
    r = stockage.maj_restaurant(compte_id, restaurant_id, corps.model_dump(exclude_unset=True))
    if not r:
        raise HTTPException(404, "Restaurant introuvable.")
    return r


@app.get("/restaurants")
def lister_restaurants(compte_id: str = Depends(compte_actuel)):
    return {"restaurants": stockage.lister_restaurants(compte_id),
            "url_publique": os.getenv("RESTAURANT_PUBLIC_URL", "").strip().rstrip("/")}


def _exige_resto(compte_id: str, restaurant_id: str) -> dict:
    r = stockage.lire_restaurant(compte_id, restaurant_id)
    if not r:
        # 404 et non 403 : on ne révèle même pas l'existence d'un resto d'autrui.
        raise HTTPException(404, "Restaurant introuvable.")
    return r


@app.get("/restaurants/{restaurant_id}")
def lire_restaurant(restaurant_id: str, compte_id: str = Depends(compte_actuel)):
    return _exige_resto(compte_id, restaurant_id)


# ── Rail de paiement (branchement sur la brique paiements 6020, S166) ─
# Règle métier partagée entre le back-office (login) et le chemin /service (assistant) :
# une seule implémentation, deux portes.
def _etat_rail_payload(restaurant_id: str) -> dict:
    """État HONNÊTE du rail pour ce resto (configuré ? compte connecté ? encaisse ?)."""
    rail_compte = stockage.rail_compte_de(restaurant_id)
    if not rail.configure():
        return {"configure": False, "compte_id": rail_compte, "peut_encaisser": False,
                "message": "Rail non configuré (PAIEMENTS_URL / PAIEMENTS_API_KEY absents) : "
                           "les paiements en ligne restent en démo (mock honnête)."}
    etat = rail.statut_compte(rail_compte) if rail_compte else None
    return {"configure": True, "compte_id": rail_compte,
            "statut": (etat or {}).get("statut"),
            "peut_encaisser": bool(etat and etat.get("peut_encaisser")),
            "message": "Rail configuré." if rail_compte else
                       "Rail configuré, mais aucun compte vendeur : activez le rail pour "
                       "encaisser en ligne pour de vrai."}


def _activer_rail_payload(compte_id: str, restaurant_id: str, nom_resto: str) -> dict:
    """Crée (ou retrouve) le compte connecté du resto dans le rail et renvoie le lien
    d'onboarding hébergé (KYC chez le prestataire, pas ici)."""
    if not rail.configure():
        raise HTTPException(503, "Rail non configuré (PAIEMENTS_URL / PAIEMENTS_API_KEY absents).")
    existant = stockage.rail_compte_de(restaurant_id)
    if existant:
        etat = rail.statut_compte(existant) or {}
        return {"compte_id": existant, "statut": etat.get("statut"),
                "peut_encaisser": bool(etat.get("peut_encaisser")),
                "message": "Rail déjà activé pour ce restaurant."}
    try:
        cree = rail.creer_compte(nom_resto)
    except httpx.HTTPError:
        raise HTTPException(502, "Le rail de paiement est injoignable — réessayez plus tard.")
    stockage.definir_rail_compte(compte_id, restaurant_id, cree["compte_id"])
    return {"compte_id": cree["compte_id"], "statut": cree["statut"],
            "onboarding_url": cree["onboarding_url"],
            "message": "Compte de paiement créé. Terminez l'onboarding via le lien pour "
                       "encaisser en ligne pour de vrai."}


@app.get("/restaurants/{restaurant_id}/rail")
def etat_rail(restaurant_id: str, compte_id: str = Depends(compte_actuel)):
    """État HONNÊTE du branchement du rail pour ce restaurant. Sert le bandeau du back-office
    (« paiements en ligne réels » vs « démo mock »). Lecture seule."""
    _exige_resto(compte_id, restaurant_id)
    return _etat_rail_payload(restaurant_id)


@app.post("/restaurants/{restaurant_id}/rail/activer")
def activer_rail(restaurant_id: str, compte_id: str = Depends(compte_actuel)):
    """Active les paiements en ligne RÉELS : crée le compte connecté du restaurant dans le
    rail et renvoie son lien d'onboarding hébergé. Tant que l'onboarding n'est pas terminé,
    `/t/{code}/payer` reste en mock honnête."""
    resto = _exige_resto(compte_id, restaurant_id)
    return _activer_rail_payload(compte_id, restaurant_id, resto["nom"])


# ── Tables (+ QR) ────────────────────────────────────────────────
@app.post("/restaurants/{restaurant_id}/tables")
async def creer_table(restaurant_id: str, corps: CreerTable, compte_id: str = Depends(compte_actuel)):
    _exige_resto(compte_id, restaurant_id)
    t = stockage.creer_table(compte_id, restaurant_id, corps.numero, corps.forme, corps.places,
                             corps.x, corps.y)
    if not t:
        raise HTTPException(404, "Restaurant introuvable.")
    await diffuseur.diffuser(diffuseur.canal_cuisine(restaurant_id), {"type": "plan_modifie"})
    return t


@app.get("/restaurants/{restaurant_id}/tables")
def lister_tables(restaurant_id: str, compte_id: str = Depends(compte_actuel)):
    _exige_resto(compte_id, restaurant_id)
    return {"tables": stockage.lister_tables(compte_id, restaurant_id) or []}


@app.delete("/restaurants/{restaurant_id}/tables/{table_id}")
def supprimer_table(restaurant_id: str, table_id: str, compte_id: str = Depends(compte_actuel)):
    if not stockage.supprimer_table(compte_id, restaurant_id, table_id):
        raise HTTPException(404, "Table introuvable.")
    return {"supprime": True}


def _url_publique(request: Request) -> str:
    """Base d'URL vue par le SMARTPHONE du client (pour le contenu du QR).

    Priorité à RESTAURANT_PUBLIC_URL (ex. l'URL du tunnel/Proxmox) ; sinon on déduit de
    la requête. Sur localhost, le QR ne sera pas joignable depuis un téléphone : c'est
    attendu en dev — définir RESTAURANT_PUBLIC_URL une fois la brique exposée."""
    base = os.getenv("RESTAURANT_PUBLIC_URL", "").strip().rstrip("/")
    return base or str(request.base_url).rstrip("/")


@app.get("/restaurants/{restaurant_id}/tables/{table_id}/qr.svg")
def qr_table(restaurant_id: str, table_id: str, request: Request,
             compte_id: str = Depends(compte_actuel)):
    """QR code SVG d'une table, généré LOCALEMENT (souverain). Encode l'URL client."""
    _exige_resto(compte_id, restaurant_id)
    tables = stockage.lister_tables(compte_id, restaurant_id) or []
    table = next((t for t in tables if t["id"] == table_id), None)
    if not table:
        raise HTTPException(404, "Table introuvable.")
    try:
        import segno
    except ImportError:
        raise HTTPException(501, "Générateur QR indisponible (segno non installé).")
    url = f"{_url_publique(request)}/carte/{table['code']}"
    buf = io.BytesIO()
    segno.make(url, error="m").save(buf, kind="svg", scale=6, border=2)
    return Response(content=buf.getvalue(), media_type="image/svg+xml",
                    headers={"X-URL-Client": url})


# ── Plats (la carte) ─────────────────────────────────────────────
@app.get("/restaurants/{restaurant_id}/salle")
def plan_salle(restaurant_id: str, compte_id: str = Depends(compte_actuel)):
    """Plan de salle : chaque table avec position, forme, places et STATUT en direct."""
    _exige_resto(compte_id, restaurant_id)
    return {"tables": stockage.plan_de_salle(compte_id, restaurant_id) or []}


@app.patch("/restaurants/{restaurant_id}/tables/{table_id}")
async def maj_table(restaurant_id: str, table_id: str, corps: MajTablePlan,
                    compte_id: str = Depends(compte_actuel)):
    """Place / configure une table sur le plan (patron seulement : hors liste blanche équipe)."""
    _exige_resto(compte_id, restaurant_id)
    r = stockage.maj_table_plan(compte_id, restaurant_id, table_id, corps.model_dump(exclude_unset=True))
    if not r:
        raise HTTPException(404, "Table introuvable.")
    await diffuseur.diffuser(diffuseur.canal_cuisine(restaurant_id), {"type": "plan_modifie"})
    return r


class AnalysePlan(BaseModel):
    images: list[str] = Field(..., max_length=plan_ia.MAX_IMAGES)


@app.post("/restaurants/{restaurant_id}/salle/analyser")
async def analyser_plan(restaurant_id: str, corps: AnalysePlan, compte_id: str = Depends(compte_actuel)):
    """Propose un plan de salle depuis des images extraites d'une vidéo (PATRON seul, hors liste
    blanche des rôles). Ne modifie rien : le patron valide puis applique côté interface."""
    _exige_resto(compte_id, restaurant_id)
    erreur = plan_ia.verifier_images(corps.images)
    if erreur:
        raise HTTPException(422, erreur)
    _anti_abus(f"plan:{compte_id}")
    return await plan_ia.proposer(corps.images)


@app.post("/restaurants/{restaurant_id}/tables/{table_id}/appel/acquitter")
async def acquitter(restaurant_id: str, table_id: str, compte_id: str = Depends(compte_actuel)):
    _exige_resto(compte_id, restaurant_id)
    if not stockage.acquitter_appel(compte_id, restaurant_id, table_id):
        raise HTTPException(404, "Table introuvable.")
    await diffuseur.diffuser(diffuseur.canal_cuisine(restaurant_id), {"type": "plan_modifie"})
    return {"ok": True}


@app.post("/restaurants/{restaurant_id}/plats")
def creer_plat(restaurant_id: str, corps: PlatEntree, compte_id: str = Depends(compte_actuel)):
    _exige_resto(compte_id, restaurant_id)
    p = stockage.creer_plat(compte_id, restaurant_id, corps.nom, corps.description,
                            corps.prix_cents, corps.photo, corps.plat_du_jour, corps.categorie,
                            corps.formats, corps.stock, corps.station, corps.service, corps.prep_min)
    if not p:
        raise HTTPException(404, "Restaurant introuvable.")
    return p


@app.get("/restaurants/{restaurant_id}/plats")
def lister_plats(restaurant_id: str, compte_id: str = Depends(compte_actuel)):
    _exige_resto(compte_id, restaurant_id)
    return {"plats": stockage.lister_plats(compte_id, restaurant_id) or []}


@app.patch("/restaurants/{restaurant_id}/plats/{plat_id}")
async def maj_plat(request: Request, restaurant_id: str, plat_id: str, corps: MajPlat,
                   compte_id: str = Depends(compte_actuel)):
    _exige_resto(compte_id, restaurant_id)
    champs = corps.model_dump(exclude_unset=True)
    if _role_equipe(request) and set(champs) - set(domaine.CHAMPS_PLAT_EQUIPE):
        raise HTTPException(403, "Votre rôle ne peut changer que les portions et la disponibilité.")
    p = stockage.maj_plat(compte_id, restaurant_id, plat_id, champs)
    if not p:
        raise HTTPException(404, "Plat introuvable.")
    # Une bascule de dispo / un prix / un stock change la carte vue par les clients : on
    # prévient la cuisine ET les clients des tables ouvertes pour qu'ils rafraîchissent leur carte.
    await _diffuser_carte_modifiee(restaurant_id, {"type": "carte_modifiee", "plat": p})
    return p


@app.post("/restaurants/{restaurant_id}/plats/reordonner")
async def reordonner_plats(restaurant_id: str, corps: ReordonnerPlats,
                           compte_id: str = Depends(compte_actuel)):
    """Réordonne les plats par cliquer-déposer (S104). `ids` = la nouvelle suite ; chaque
    plat reçoit son rang comme `ordre`. La carte client (triée par `ordre`) suit aussitôt."""
    _exige_resto(compte_id, restaurant_id)
    plats = stockage.reordonner_plats(compte_id, restaurant_id, corps.ids)
    if plats is None:
        raise HTTPException(404, "Restaurant introuvable.")
    await _diffuser_carte_modifiee(restaurant_id, {"type": "carte_reordonnee"})
    return {"plats": plats}


@app.delete("/restaurants/{restaurant_id}/plats/{plat_id}")
def supprimer_plat(restaurant_id: str, plat_id: str, compte_id: str = Depends(compte_actuel)):
    if not stockage.supprimer_plat(compte_id, restaurant_id, plat_id):
        raise HTTPException(404, "Plat introuvable.")
    return {"supprime": True}


# ── Assistant carte : importer l'ancienne carte (OCR → proposition) ──
@app.post("/restaurants/{restaurant_id}/carte/importer")
async def importer_carte(restaurant_id: str, corps: ImporterCarte,
                         compte_id: str = Depends(compte_actuel)):
    """Lit une ANCIENNE carte (photo/PDF) et PROPOSE des plats structurés — ne PERSISTE rien.

    Synergie : OCR délégué à la brique « vision », structuration au LLM Gateway. Le
    restaurateur valide/corrige le résultat, puis l'ajoute via /plats/lot. Repli honnête :
    si l'OCR ne lit rien (ou les briques sont éteintes), `plats` est vide et `note` le dit."""
    _exige_resto(compte_id, restaurant_id)
    if not corps.contenu_base64 and not corps.url:
        raise HTTPException(422, "Fournir l'ancienne carte (contenu_base64 ou url).")
    return await carte_ia.importer(contenu_base64=corps.contenu_base64, url=corps.url,
                                   nom_fichier=corps.nom_fichier)


@app.post("/restaurants/{restaurant_id}/carte/generer")
async def generer_carte(restaurant_id: str, corps: GenererCarte,
                        compte_id: str = Depends(compte_actuel)):
    """GÉNÈRE une carte à partir d'un concept et PROPOSE des plats — ne PERSISTE rien.

    Même flux que l'import (le restaurateur valide/corrige puis ajoute via /plats/lot), mais
    sans document : la matière vient du LLM Gateway. Repli honnête : `plats` vide + `note`."""
    _exige_resto(compte_id, restaurant_id)
    if not corps.concept.strip():
        raise HTTPException(422, "Décris le concept du restaurant à générer.")
    return await carte_ia.generer(corps.concept, corps.sections or None, corps.par_section)


async def _ajouter_plats_lot(compte_id: str, restaurant_id: str, plats: list) -> dict:
    """Ajoute une liste de plats validés (règle partagée back-office / service). Ignore les
    entrées sans nom ; diffuse un rafraîchissement de carte si au moins un plat est créé."""
    crees = []
    for p in (plats or []):
        if not isinstance(p, dict) or not str(p.get("nom") or "").strip():
            continue
        plat = stockage.creer_plat(
            compte_id, restaurant_id, str(p.get("nom")), str(p.get("description") or ""),
            int(p.get("prix_cents") or 0), str(p.get("photo") or ""),
            bool(p.get("plat_du_jour")), str(p.get("categorie") or ""),
            p.get("formats") or [], p.get("stock"))
        if plat:
            crees.append(plat)
    if crees:
        await _diffuser_carte_modifiee(restaurant_id, {"type": "carte_modifiee", "lot": len(crees)})
    return {"ajoutes": len(crees), "plats": crees}


@app.post("/restaurants/{restaurant_id}/plats/lot")
async def ajouter_plats_lot(restaurant_id: str, corps: PlatsEnLot,
                            compte_id: str = Depends(compte_actuel)):
    """Ajoute en une fois une liste de plats VALIDÉS (l'« Ajouter à ma carte » de l'import)."""
    _exige_resto(compte_id, restaurant_id)
    return await _ajouter_plats_lot(compte_id, restaurant_id, corps.plats)


# ── Chemin de SERVICE : back-office piloté par le Cœur (capacités MCP, S166→S167) ──
# Gardé par service_garde : clé de service RESTAURANT_KEY + IDENTITÉ de l'appelant
# (X-Compte-Id → rôle en base). admin = accès à TOUT resto (bypass) ; tenant = SES restos.
# resoudre_compte_resto tranche le périmètre et renvoie le compte propriétaire au nom
# duquel agir (404 hors périmètre). Ainsi l'assistant gère tout le back-office à la voix
# sans mot de passe. Cf. ADR docs/decisions/2026-07-13-surface-de-service-role-admin.md.

# ---- Découverte & contexte (lecture) ----
@app.get("/service/restaurants")
def service_lister_restaurants(ctx: ContexteService = Depends(service_garde)):
    """Liste les restaurants visibles par l'appelant (admin = tous ; tenant = les siens) —
    pour que l'assistant DÉCOUVRE seul les ids sans qu'on les lui fournisse (S103). Lecture."""
    restos = stockage.lister_tous_restaurants() if ctx.est_admin \
        else stockage.lister_restaurants(ctx.compte_id)
    return {"restaurants": restos}


@app.get("/service/restaurants/{restaurant_id}")
def service_infos_resto(restaurant_id: str, ctx: ContexteService = Depends(service_garde)):
    """Infos d'un resto (nom, devise, TVA) — donne le contexte à l'assistant. Lecture."""
    resoudre_compte_resto(ctx, restaurant_id)   # garde de périmètre
    r = stockage.restaurant_public(restaurant_id)
    if not r:
        raise HTTPException(404, "Restaurant introuvable.")
    return r


@app.get("/service/restaurants/{restaurant_id}/plats")
def service_lister_plats(restaurant_id: str, ctx: ContexteService = Depends(service_garde)):
    """Carte complète (vue restaurateur) — pour que l'assistant sache ce qui existe déjà."""
    compte_id = resoudre_compte_resto(ctx, restaurant_id)
    return {"plats": stockage.lister_plats(compte_id, restaurant_id) or []}


# ---- Setup restaurant (création & réglages) ----
@app.post("/service/restaurants")
def service_creer_restaurant(corps: CreerRestaurant, ctx: ContexteService = Depends(service_garde)):
    """CRÉE un restaurant (setup complet à la voix). Rattaché au compte appelant (admin de
    service en mono-user ; le tenant crée pour lui-même). ACTION : confirme=true requis."""
    return stockage.creer_restaurant(ctx.compte_id, corps.nom, corps.devise, corps.tva_taux)


@app.patch("/service/restaurants/{restaurant_id}")
def service_editer_restaurant(restaurant_id: str, corps: MajRestaurant,
                              ctx: ContexteService = Depends(service_garde)):
    """Modifie un restaurant (nom, devise, taux de TVA, PIN de table). ACTION."""
    compte_id = resoudre_compte_resto(ctx, restaurant_id)
    r = stockage.maj_restaurant(compte_id, restaurant_id, corps.model_dump(exclude_unset=True))
    if not r:
        raise HTTPException(404, "Restaurant introuvable.")
    return r


@app.get("/service/restaurants/{restaurant_id}/rail")
def service_etat_rail(restaurant_id: str, ctx: ContexteService = Depends(service_garde)):
    """État HONNÊTE du rail de paiement (configuré ? compte connecté ? encaisse en ligne ?).
    Lecture seule — dit franchement si l'on est en démo (mock) ou en réel."""
    resoudre_compte_resto(ctx, restaurant_id)
    return _etat_rail_payload(restaurant_id)


@app.post("/service/restaurants/{restaurant_id}/rail/activer")
def service_activer_rail(restaurant_id: str, ctx: ContexteService = Depends(service_garde)):
    """Active les paiements en ligne RÉELS : crée le compte connecté et renvoie le LIEN
    d'onboarding (le KYC se finit au navigateur, chez le prestataire — pas d'encaissement
    magique). Tant que l'onboarding n'est pas terminé, le paiement reste en mock. ACTION."""
    compte_id = resoudre_compte_resto(ctx, restaurant_id)
    r = stockage.restaurant_public(restaurant_id)
    return _activer_rail_payload(compte_id, restaurant_id, r["nom"])


# ---- Carte (générer, importer un lot, réordonner, plats CRUD) ----
@app.post("/service/restaurants/{restaurant_id}/carte/generer")
async def service_generer_carte(restaurant_id: str, corps: GenererCarte,
                                ctx: ContexteService = Depends(service_garde)):
    """GÉNÈRE une proposition de carte depuis un concept (« une carte de pizzeria ») via l'IA
    — ne PERSISTE rien. L'assistant présente les plats, puis persiste ceux retenus via
    restaurant_carte_importer_lot. Repli honnête si l'IA est éteinte (plats vide + note)."""
    resoudre_compte_resto(ctx, restaurant_id)
    if not corps.concept.strip():
        raise HTTPException(422, "Décris le concept du restaurant à générer.")
    return await carte_ia.generer(corps.concept, corps.sections or None, corps.par_section)


@app.post("/service/restaurants/{restaurant_id}/plats/lot")
async def service_importer_lot(restaurant_id: str, corps: PlatsEnLot,
                               ctx: ContexteService = Depends(service_garde)):
    """Ajoute EN UNE FOIS une liste de plats validés (la carte générée/importée, retenue).
    ACTION : confirme=true requis (persiste et change la carte vue par les clients)."""
    compte_id = resoudre_compte_resto(ctx, restaurant_id)
    return await _ajouter_plats_lot(compte_id, restaurant_id, corps.plats)


@app.post("/service/restaurants/{restaurant_id}/plats/reordonner")
async def service_reordonner_plats(restaurant_id: str, corps: ReordonnerPlats,
                                   ctx: ContexteService = Depends(service_garde)):
    """Réordonne les plats de la carte (`ids` = nouvelle suite). ACTION."""
    compte_id = resoudre_compte_resto(ctx, restaurant_id)
    plats = stockage.reordonner_plats(compte_id, restaurant_id, corps.ids)
    if plats is None:
        raise HTTPException(404, "Restaurant introuvable.")
    await _diffuser_carte_modifiee(restaurant_id, {"type": "carte_reordonnee"})
    return {"plats": plats}


@app.post("/service/restaurants/{restaurant_id}/plats")
async def service_creer_plat(restaurant_id: str, corps: PlatEntree,
                             ctx: ContexteService = Depends(service_garde)):
    """Ajoute un plat (action). Diffuse aux tables pour rafraîchir la carte."""
    compte_id = resoudre_compte_resto(ctx, restaurant_id)
    p = stockage.creer_plat(compte_id, restaurant_id, corps.nom, corps.description,
                            corps.prix_cents, corps.photo, corps.plat_du_jour, corps.categorie,
                            corps.formats, corps.stock, corps.station, corps.service)
    if not p:
        raise HTTPException(404, "Restaurant introuvable.")
    await _diffuser_carte_modifiee(restaurant_id, {"type": "carte_modifiee", "plat": p})
    return p


@app.patch("/service/restaurants/{restaurant_id}/plats/{plat_id}")
async def service_maj_plat(restaurant_id: str, plat_id: str, corps: MajPlat,
                           ctx: ContexteService = Depends(service_garde)):
    """Modifie un plat (prix, dispo, plat du jour…) (action)."""
    compte_id = resoudre_compte_resto(ctx, restaurant_id)
    p = stockage.maj_plat(compte_id, restaurant_id, plat_id, corps.model_dump(exclude_unset=True))
    if not p:
        raise HTTPException(404, "Plat introuvable.")
    await _diffuser_carte_modifiee(restaurant_id, {"type": "carte_modifiee", "plat": p})
    return p


@app.delete("/service/restaurants/{restaurant_id}/plats/{plat_id}")
def service_supprimer_plat(restaurant_id: str, plat_id: str,
                           ctx: ContexteService = Depends(service_garde)):
    """Supprime un plat (action)."""
    compte_id = resoudre_compte_resto(ctx, restaurant_id)
    if not stockage.supprimer_plat(compte_id, restaurant_id, plat_id):
        raise HTTPException(404, "Plat introuvable.")
    return {"supprime": True}


# ---- Tables (créer, lister, supprimer) ----
@app.post("/service/restaurants/{restaurant_id}/tables")
async def service_creer_table(restaurant_id: str, corps: CreerTable,
                              ctx: ContexteService = Depends(service_garde)):
    """Crée une table (numéro visible) + son code d'accès. ACTION."""
    compte_id = resoudre_compte_resto(ctx, restaurant_id)
    t = stockage.creer_table(compte_id, restaurant_id, corps.numero, corps.forme, corps.places,
                             corps.x, corps.y)
    if not t:
        raise HTTPException(404, "Restaurant introuvable.")
    await diffuseur.diffuser(diffuseur.canal_cuisine(restaurant_id), {"type": "plan_modifie"})
    return t


@app.get("/service/restaurants/{restaurant_id}/tables")
def service_lister_tables(restaurant_id: str, ctx: ContexteService = Depends(service_garde)):
    """Liste les tables (id, numéro, code) — pour retrouver une table avant de la supprimer
    ou de lire son addition. Lecture seule."""
    compte_id = resoudre_compte_resto(ctx, restaurant_id)
    return {"tables": stockage.lister_tables(compte_id, restaurant_id) or []}


@app.delete("/service/restaurants/{restaurant_id}/tables/{table_id}")
def service_supprimer_table(restaurant_id: str, table_id: str,
                            ctx: ContexteService = Depends(service_garde)):
    """Supprime une table. ACTION irréversible : confirme=true requis."""
    compte_id = resoudre_compte_resto(ctx, restaurant_id)
    if not stockage.supprimer_table(compte_id, restaurant_id, table_id):
        raise HTTPException(404, "Table introuvable.")
    return {"supprime": True}


# ---- Cuisine (file, statut, annulation) ----
@app.get("/service/restaurants/{restaurant_id}/cuisine")
def service_cuisine(restaurant_id: str, toutes: bool = False, station: str = "",
                    ctx: ContexteService = Depends(service_garde)):
    """File cuisine (commandes actives, ou toutes si `toutes=true`) — pour retrouver l'id
    d'une commande avant de la passer « prête » ou de l'annuler. Lecture seule."""
    compte_id = resoudre_compte_resto(ctx, restaurant_id)
    cmds = stockage.lister_commandes_cuisine(compte_id, restaurant_id, actives_seulement=not toutes,
                                             station=station)
    return {"commandes": cmds or []}


@app.post("/service/restaurants/{restaurant_id}/commandes/{commande_id}/statut")
async def service_statut_commande(restaurant_id: str, commande_id: str, corps: StatutCommande,
                                  ctx: ContexteService = Depends(service_garde)):
    """Change le statut d'une commande (en_cuisine → prete → servie) (« passe la 12 en prêt »).
    ACTION. Diffuse en direct à la cuisine et à la table."""
    compte_id = resoudre_compte_resto(ctx, restaurant_id)
    return await _changer_statut_commande(compte_id, restaurant_id, commande_id, corps.statut)


@app.delete("/service/restaurants/{restaurant_id}/commandes/{commande_id}")
async def service_annuler_commande(restaurant_id: str, commande_id: str,
                                   ctx: ContexteService = Depends(service_garde)):
    """Annule une commande envoyée en cuisine (erreur). ACTION irréversible : confirme=true."""
    compte_id = resoudre_compte_resto(ctx, restaurant_id)
    return await _annuler_commande(compte_id, restaurant_id, commande_id)


# ---- Consultation (addition, ventes du jour, avis) ----
@app.get("/service/restaurants/{restaurant_id}/tables/{table_id}/addition")
def service_addition(restaurant_id: str, table_id: str,
                     ctx: ContexteService = Depends(service_garde)):
    """Addition en cours d'une table (détail + reste à payer). Lecture seule."""
    compte_id = resoudre_compte_resto(ctx, restaurant_id)
    if not any(t["id"] == table_id for t in (stockage.lister_tables(compte_id, restaurant_id) or [])):
        raise HTTPException(404, "Table introuvable.")
    return stockage.etat_table(restaurant_id, table_id)


@app.get("/service/restaurants/{restaurant_id}/tickets")
def service_tickets(restaurant_id: str, limite: int = 50,
                    ctx: ContexteService = Depends(service_garde)):
    """Ventes du jour / historique : tickets archivés aux clôtures (compta). Lecture seule."""
    compte_id = resoudre_compte_resto(ctx, restaurant_id)
    return {"tickets": stockage.lister_tickets(compte_id, restaurant_id, limite) or []}


@app.get("/service/restaurants/{restaurant_id}/avis")
def service_avis(restaurant_id: str, limite: int = 50,
                 ctx: ContexteService = Depends(service_garde)):
    """Synthèse des avis clients (moyenne, nombre, derniers commentaires). Lecture seule."""
    compte_id = resoudre_compte_resto(ctx, restaurant_id)
    return stockage.resume_avis(compte_id, restaurant_id, limite)


# ── Cuisine (vue restaurateur) ───────────────────────────────────
@app.get("/restaurants/{restaurant_id}/cuisine")
def file_cuisine(request: Request, restaurant_id: str, toutes: bool = False, station: str = "",
                 compte_id: str = Depends(compte_actuel)):
    """File d'une station : `?station=cuisine` ou `?station=bar` (vide = toutes). Un cuisinier
    ne voit que la cuisine, un barman que le bar (imposé serveur, quoi que dise l'URL)."""
    _exige_resto(compte_id, restaurant_id)
    station = domaine.STATION_DU_ROLE.get(_role_equipe(request) or "", station)
    cmds = stockage.lister_commandes_cuisine(compte_id, restaurant_id, actives_seulement=not toutes,
                                             station=station)
    return {"commandes": cmds or []}


async def _changer_statut_commande(compte_id: str, restaurant_id: str,
                                   commande_id: str, statut: str, station: str = "") -> dict:
    """Change le statut d'une commande (règle partagée) + diffusion cuisine & table.
    `station` non vide = verrou : la commande doit appartenir à cette station (403 sinon)."""
    res = stockage.maj_statut_commande(compte_id, restaurant_id, commande_id, statut,
                                       station=station)
    if res == "autre_station":
        raise HTTPException(403, "Cette commande n'est pas de votre station.")
    if not res:
        raise HTTPException(404, "Commande introuvable ou statut invalide.")
    await diffuseur.diffuser(diffuseur.canal_cuisine(restaurant_id),
                             {"type": "statut_commande", "commande": res})
    await diffuseur.diffuser(diffuseur.canal_table(res["table_id"]),
                             {"type": "statut_commande", "commande": res})
    return res


async def _annuler_commande(compte_id: str, restaurant_id: str, commande_id: str) -> dict:
    """Annule une commande (règle partagée) : la retire de la file ET de l'addition (stock
    non recrédité, pas de trace — choix produit) + diffusion cuisine & table."""
    res = stockage.supprimer_commande(compte_id, restaurant_id, commande_id)
    if not res:
        raise HTTPException(404, "Commande introuvable.")
    etat = stockage.etat_table(restaurant_id, res["table_id"])
    await diffuseur.diffuser(diffuseur.canal_cuisine(restaurant_id),
                             {"type": "commande_supprimee", "commande_id": commande_id,
                              "table_id": res["table_id"], "etat": etat})
    await diffuseur.diffuser(diffuseur.canal_table(res["table_id"]),
                             {"type": "commande_supprimee", "etat": etat})
    return {"supprime": True, "etat": etat}


@app.post("/restaurants/{restaurant_id}/commandes/{commande_id}/statut")
async def changer_statut(request: Request, restaurant_id: str, commande_id: str,
                         corps: StatutCommande, compte_id: str = Depends(compte_actuel)):
    _exige_resto(compte_id, restaurant_id)
    station = domaine.STATION_DU_ROLE.get(_role_equipe(request) or "", "")
    return await _changer_statut_commande(compte_id, restaurant_id, commande_id, corps.statut,
                                          station=station)


@app.delete("/restaurants/{restaurant_id}/commandes/{commande_id}")
async def annuler_commande(restaurant_id: str, commande_id: str,
                           compte_id: str = Depends(compte_actuel)):
    """Annule une commande déjà envoyée en cuisine (erreur/annulation) — RÉSERVÉ AU STAFF."""
    _exige_resto(compte_id, restaurant_id)
    return await _annuler_commande(compte_id, restaurant_id, commande_id)


# ── Tablette d'addition (vue restaurateur) ───────────────────────
@app.get("/restaurants/{restaurant_id}/tables/{table_id}/addition")
def addition_resto(restaurant_id: str, table_id: str, compte_id: str = Depends(compte_actuel)):
    _exige_resto(compte_id, restaurant_id)
    if not any(t["id"] == table_id for t in (stockage.lister_tables(compte_id, restaurant_id) or [])):
        raise HTTPException(404, "Table introuvable.")
    return stockage.etat_table(restaurant_id, table_id)


@app.post("/restaurants/{restaurant_id}/tables/{table_id}/paiement-especes")
async def paiement_especes(restaurant_id: str, table_id: str, corps: PaiementEspeces,
                           compte_id: str = Depends(compte_actuel)):
    """Le restaurateur valide manuellement qu'un convive a payé au comptoir (espèces)."""
    _exige_resto(compte_id, restaurant_id)
    if not any(t["id"] == table_id for t in (stockage.lister_tables(compte_id, restaurant_id) or [])):
        raise HTTPException(404, "Table introuvable.")
    res = stockage.enregistrer_paiement(restaurant_id, table_id, corps.convive, "especes",
                                        corps.pourboire_cents, corps.mode, corps.parts,
                                        corps.montant_cents)
    if not res:
        raise HTTPException(400, "Rien à encaisser (déjà réglé, table soldée ou montant nul).")
    etat = stockage.etat_table(restaurant_id, table_id)
    await diffuseur.diffuser(diffuseur.canal_table(table_id), {"type": "paiement", "etat": etat})
    await diffuseur.diffuser(diffuseur.canal_cuisine(restaurant_id),
                             {"type": "paiement", "table_id": table_id, "etat": etat})
    return {"paiement": res, "etat": etat}


@app.post("/restaurants/{restaurant_id}/tables/{table_id}/cloturer")
async def cloturer_table(restaurant_id: str, table_id: str, corps: Cloturer,
                         compte_id: str = Depends(compte_actuel)):
    """Clôt la table : archive un ticket et la remet à zéro pour le groupe suivant.
    Refuse s'il reste à payer (sauf `force`). C'est ce qui rend une table réutilisable."""
    _exige_resto(compte_id, restaurant_id)
    ticket = stockage.cloturer_table(compte_id, restaurant_id, table_id, corps.force)
    if not ticket:
        raise HTTPException(409, "Clôture impossible : table vide, inconnue, ou reste à payer "
                                 "(utilisez force pour clôturer malgré tout).")
    etat = stockage.etat_table(restaurant_id, table_id)   # nouvelle session → vierge
    await diffuseur.diffuser(diffuseur.canal_table(table_id), {"type": "cloture", "etat": etat})
    await diffuseur.diffuser(diffuseur.canal_cuisine(restaurant_id),
                             {"type": "cloture", "table_id": table_id, "etat": etat})
    return {"ticket": ticket, "etat": etat}


@app.get("/restaurants/{restaurant_id}/tickets")
def tickets(restaurant_id: str, limite: int = 50, compte_id: str = Depends(compte_actuel)):
    """Historique des tickets archivés (clôtures) — compta du restaurateur."""
    _exige_resto(compte_id, restaurant_id)
    return {"tickets": stockage.lister_tickets(compte_id, restaurant_id, limite) or []}


@app.get("/restaurants/{restaurant_id}/avis")
def avis(restaurant_id: str, limite: int = 50, compte_id: str = Depends(compte_actuel)):
    """Synthèse des avis clients (moyenne, nombre, derniers) — vue restaurateur."""
    _exige_resto(compte_id, restaurant_id)
    return stockage.resume_avis(compte_id, restaurant_id, limite)


# ── CLIENT (public, via le code de table du QR) ──────────────────
def _table_par_code(code: str) -> dict:
    t = stockage.table_par_code(code)
    if not t:
        raise HTTPException(404, "Table inconnue (QR invalide).")
    return t


def _exige_adhesion(table: dict, jeton: Optional[str]):
    """Garde les actions client (commander / régler / voir l'addition) quand le restaurant
    EXIGE un code (pin_requis). Dans ce cas, seule une requête portant un jeton d'adhésion
    valide pour la SESSION COURANTE de CETTE table passe (fail-closed). Si le restaurant
    n'exige pas de code (table ouverte, défaut historique) : aucun jeton requis — l'existant
    n'est pas cassé."""
    resto = stockage.restaurant_public(table["restaurant_id"]) or {}
    if not resto.get("pin_requis"):
        return
    s = stockage.session_de_table(table["id"])
    j = auth.lire_jeton_table(jeton)
    if not s or not j or j["table_id"] != table["id"] or j["session_id"] != s.numero:
        raise HTTPException(403, "Rejoignez la table avec le code pour continuer.")


@app.get("/t/{code}")
def vue_client(code: str):
    """Tout ce qu'il faut au smartphone du client : resto, table, carte disponible, et l'état
    de session (faut-il un code, la table est-elle déjà démarrée) pour afficher la bonne porte."""
    t = _table_par_code(code)
    resto = stockage.restaurant_public(t["restaurant_id"]) or {}
    s = stockage.session_de_table(t["id"])
    return {"restaurant": resto, "table": {"id": t["id"], "numero": t["numero"], "code": code},
            "carte": stockage.carte_publique(t["restaurant_id"]),
            "nom_session": stockage.nom_session_courant(t["id"]),
            "session": {"pin_requis": bool(resto.get("pin_requis")),
                        "demarree": bool(s and s.demarree),
                        "session_id": s.numero if s else 1}}


# ── Badge à la table (S291) ──────────────────────────────────────
class CorpsBadgeCode(BaseModel):
    email: str = Field(max_length=200)
    nom: str = Field(max_length=40)
    accepte: bool = False


class CorpsBadgeVerif(BaseModel):
    email: str = Field(max_length=200)
    code: str = Field(max_length=12)


class CorpsBadgePassage(BaseModel):
    miens: list[str] = Field(default_factory=list, max_length=20)   # prénoms tapés sur CE téléphone
    accepte_fidelite: bool = False


async def _badgeuse(fonction, *args):
    try:
        return await asyncio.to_thread(fonction, *args)
    except badge.BadgeRefus as e:
        raise HTTPException(e.statut, e.detail)
    except badge.BadgeIndisponible:
        raise HTTPException(503, "Le badge n'est pas disponible. Continuez avec votre prénom.")


def _cle_convive(table_id: str, session: int, convive: str) -> str:
    """Preuve que ce téléphone est celui qui a badgé sous ce nom, pour cette session de table."""
    return auth._signer(f"c.{table_id}.{session}.{convive.lower()}".encode())


def _exige_noms_libres(table_id: str, corps, cle: Optional[str]) -> None:
    session, reserves = stockage.convives_badges(table_id)
    for ligne in corps.plats:
        brut = ligne.get("convive") if isinstance(ligne, dict) else None
        nom = domaine.Convive.normaliser(brut, domaine.Convive.normaliser(corps.convive))
        if nom.lower() in reserves and cle != _cle_convive(table_id, session, nom):
            raise HTTPException(409, f"« {nom} » est déjà pris par un badge à cette table : "
                                     "choisissez un autre prénom.")


def _fidelite_active(restaurant_id: str) -> bool:
    c = stockage.config_fidelite_publique(restaurant_id)
    return bool(c and c["cfg"]["actif"])


@app.get("/t/{code}/badge")
def badge_disponible(code: str):
    t = _table_par_code(code)
    return {"disponible": badge.configure(), "fidelite": _fidelite_active(t["restaurant_id"])}


@app.post("/t/{code}/badge/code", status_code=202)
async def badge_code(code: str, corps: CorpsBadgeCode, request: Request):
    _table_par_code(code)
    _limiter_vente(request, "badge", 30)     # toute la salle partage l'IP du Wi-Fi
    await _badgeuse(badge.demander_code, corps.email, corps.nom, corps.accepte)
    return {"envoye": True}


@app.post("/t/{code}/badge/verifier")
async def badge_verifier(code: str, corps: CorpsBadgeVerif, request: Request):
    _table_par_code(code)
    _limiter_vente(request, "badgev", 20)
    res = await _badgeuse(badge.verifier, corps.email, corps.code)
    return {"badge": res["badge"]}


@app.post("/t/{code}/badge/passage")
async def badge_passage(code: str, corps: CorpsBadgePassage, x_badge: Optional[str] = Header(None),
                        x_table_session: Optional[str] = Header(None)):
    """Un téléphone reconnu s'assoit : son surnom devient le convive, son passage est noté."""
    t = _table_par_code(code)
    _exige_adhesion(t, x_table_session)
    if not x_badge:
        raise HTTPException(401, "Badge inconnu.")
    rid = t["restaurant_id"]
    profil = await _badgeuse(badge.passage, x_badge, rid, str(t["numero"]))
    convive = stockage.badge_convive(t["id"], profil["id"], profil["nom"], corps.miens)
    jeton = None
    if _fidelite_active(rid):
        cid = stockage.fid_lier_badge(rid, profil["email"], profil["nom"], corps.accepte_fidelite)
        jeton = auth.creer_jeton_fidelite(cid) if cid else None
    return {"convive": convive, "fidelite_jeton": jeton,
            "cle_convive": _cle_convive(t["id"], stockage.convives_badges(t["id"])[0], convive)}


@app.get("/t/{code}/badge/moi")
async def badge_moi(code: str, x_badge: Optional[str] = Header(None)):
    _table_par_code(code)
    if not x_badge:
        raise HTTPException(401, "Badge inconnu.")
    return await _badgeuse(badge.moi, x_badge)


@app.delete("/t/{code}/badge/moi")
async def badge_effacer(code: str, x_badge: Optional[str] = Header(None)):
    """Droit à l'effacement : profil, téléphones reconnus et passages."""
    _table_par_code(code)
    if not x_badge:
        raise HTTPException(401, "Badge inconnu.")
    profil = (await _badgeuse(badge.moi, x_badge))["profil"]
    await _badgeuse(badge.effacer_profil, x_badge)
    stockage.oublier_profil_badge(profil.get("id", ""))
    return {"efface": True}


@app.delete("/t/{code}/badge")
async def badge_oublier(code: str, x_badge: Optional[str] = Header(None)):
    _table_par_code(code)
    if x_badge:
        await _badgeuse(badge.effacer_badge, x_badge)
    return {"oublie": True}


@app.post("/t/{code}/demarrer")
async def demarrer_table(code: str):
    """Le 1er appareil DÉMARRE la tablée. Si le restaurant exige un code, on génère un PIN à
    partager (affiché à l'écran) ; sinon la table est ouverte et on délivre directement le
    jeton d'adhésion. 409 si la table est déjà démarrée (→ rejoindre avec le code)."""
    t = _table_par_code(code)
    resto = stockage.restaurant_public(t["restaurant_id"]) or {}
    if not resto.get("pin_requis"):
        s = stockage.session_de_table(t["id"])
        return {"pin_requis": False, "session_id": s.numero,
                "jeton": auth.creer_jeton_table(t["id"], s.numero)}
    res = stockage.demarrer_session(t["id"])
    if not res:
        raise HTTPException(404, "Table inconnue (QR invalide).")
    if not res["nouveau"]:
        raise HTTPException(409, "Table déjà démarrée — rejoignez-la avec le code.")
    # Prévient les autres appareils de la table : leur écran bascule « Démarrer » → « Rejoindre ».
    await diffuseur.diffuser(diffuseur.canal_table(t["id"]), {"type": "session", "demarree": True})
    return {"pin_requis": True, "session_id": res["session_id"], "pin": res["pin"],
            "jeton": auth.creer_jeton_table(t["id"], res["session_id"])}


@app.post("/t/{code}/rejoindre")
def rejoindre_table(code: str, corps: Rejoindre):
    """Un appareil supplémentaire REJOINT la tablée en saisissant le code. Anti-brute-force
    par table (même fenêtre que l'auth). Renvoie le jeton d'adhésion, ou 403 (code incorrect)."""
    t = _table_par_code(code)
    _anti_abus("pin:" + t["id"])
    res = stockage.rejoindre_session(t["id"], corps.pin)
    if not res:
        raise HTTPException(403, "Code incorrect.")
    return {"session_id": res["session_id"],
            "jeton": auth.creer_jeton_table(t["id"], res["session_id"])}


@app.post("/t/{code}/commander")
async def commander(code: str, corps: Commander, x_table_session: Optional[str] = Header(None),
                    x_badge_convive: Optional[str] = Header(None)):
    t = _table_par_code(code)
    _exige_adhesion(t, x_table_session)
    _exige_noms_libres(t["id"], corps, x_badge_convive)
    # Un panier peut désormais mêler plusieurs convives (« pour qui » par ligne) → une
    # commande par convive (groupage délégué au domaine pur).
    res = stockage.creer_commandes(t["restaurant_id"], t["id"], corps.plats, corps.convive)
    if not res:
        raise HTTPException(400, "Commande vide ou plats indisponibles.")
    # Cuisine en direct : une carte par convive (la file reste lisible par personne).
    for cmd in res["commandes"]:
        await diffuseur.diffuser(diffuseur.canal_cuisine(t["restaurant_id"]),
                                 {"type": "nouvelle_commande", "table_numero": t["numero"],
                                  "table_id": t["id"], "commande": cmd})
    etat = stockage.etat_table(t["restaurant_id"], t["id"])
    await diffuseur.diffuser(diffuseur.canal_table(t["id"]), {"type": "commande", "etat": etat})
    # Stock épuisé par cette commande → la carte change pour TOUTES les tables : on diffuse
    # une rupture pour que les clients (et la cuisine) rafraîchissent leur carte en direct.
    if res["ruptures"]:
        await _diffuser_carte_modifiee(t["restaurant_id"],
                                       {"type": "rupture", "plats": res["ruptures"]})
    return {"commandes": res["commandes"], "ruptures": res["ruptures"], "etat": etat}


@app.post("/t/{code}/appeler")
async def appeler_serveur(code: str, corps: Appel):
    """Le client appelle le serveur ou demande l'addition (capability du QR). Prévient en
    direct les écrans staff (salle, cuisine) ; effacé par le serveur ou à la clôture."""
    t = _table_par_code(code)
    r = stockage.poser_appel(t["id"], corps.motif)
    if not r:
        raise HTTPException(400, "Motif invalide (serveur | addition).")
    await diffuseur.diffuser(diffuseur.canal_cuisine(t["restaurant_id"]),
                             {"type": "appel", "table_id": t["id"], "numero": t["numero"],
                              "appel": corps.motif})
    return {"ok": True, "appel": corps.motif}


@app.get("/t/{code}/addition")
def addition_client(code: str, x_table_session: Optional[str] = Header(None)):
    t = _table_par_code(code)
    _exige_adhesion(t, x_table_session)
    # `paiement_reel` : la carte est réellement débitée (rail actif) — sinon la page affiche
    # honnêtement « paiement de démonstration ».
    reel = bool(stockage.rail_compte_de(t["restaurant_id"]) and rail.configure())
    return stockage.etat_table(t["restaurant_id"], t["id"]) | {"paiement_reel": reel}


@app.post("/t/{code}/payer")
async def payer(code: str, corps: PayerPart, x_table_session: Optional[str] = Header(None)):
    """Le client règle en ligne, selon la RÉPARTITION choisie (sa part / partage égal / montant
    libre — S83). Montant borné serveur. Si le RAIL de paiement est activé pour ce restaurant
    (compte connecté qui peut encaisser, S166), l'encaissement passe par la brique paiements
    (argent réel en mode Stripe) ; sinon, repli MOCK honnête (démo). Le repli est SILENCIEUX
    côté flux mais explicite dans la réponse (`demo`) : jamais de faux encaissement réel."""
    t = _table_par_code(code)
    _exige_adhesion(t, x_table_session)
    rid = t["restaurant_id"]

    # Branchement rail : si activé, on ouvre d'ABORD le paiement dans le rail (le vrai argent),
    # PUIS on écrit le paiement local. Le montant est calculé une fois (règle anti-surpaiement
    # partagée). Le pourboire fait partie de ce que la carte débite.
    via_rail = False
    rail_compte = stockage.rail_compte_de(rid)
    if rail_compte and rail.configure():
        convive, montant = stockage.prevoir_paiement(rid, t["id"], corps.convive, corps.mode,
                                                     corps.parts, corps.montant_cents)
        if montant <= 0:
            raise HTTPException(400, "Rien à payer (déjà réglé, table soldée ou montant nul).")
        pourboire = max(0, int(corps.pourboire_cents or 0))
        try:
            paiement = await asyncio.to_thread(rail.encaisser, rail_compte, montant + pourboire,
                                               f"Restaurant — table {t['id']}")
            via_rail = True
        except (httpx.HTTPError, ValueError):
            via_rail = False   # rail injoignable / compte pas prêt → repli mock honnête
        else:
            if not rail.est_paye(paiement):
                # Rail RÉEL : paiement seulement OUVERT. L'addition n'est soldée qu'à la
                # confirmation relue côté rail (/payer/{attente}/confirmer ou réconciliateur).
                if not paiement.get("client_secret") or not paiement.get("cle_publique"):
                    await asyncio.to_thread(rail.annuler_paiement, paiement["id"])
                    raise HTTPException(502, "Le paiement par carte n'est pas disponible pour le "
                                             "moment. Vous n'avez pas été débité.")
                attente = stockage.creer_paiement_attente(
                    rid, t["id"], convive, corps.mode, corps.parts, corps.montant_cents,
                    pourboire, montant + pourboire, paiement["id"])
                return {"a_payer": True, "attente_id": attente, "demo": False,
                        "montant_cents": montant, "pourboire_cents": pourboire,
                        "paiement": {"client_secret": paiement["client_secret"],
                                     "cle_publique": paiement["cle_publique"]}}

    if not via_rail and not _mock_autorise():
        raise HTTPException(503, "Le paiement en ligne n'est pas disponible. Réglez au comptoir.")
    res = stockage.enregistrer_paiement(rid, t["id"], corps.convive,
                                        "rail" if via_rail else "mock",
                                        corps.pourboire_cents, corps.mode, corps.parts,
                                        corps.montant_cents)
    if not res:
        raise HTTPException(400, "Rien à payer (déjà réglé, table soldée ou montant nul).")
    etat = stockage.etat_table(rid, t["id"])
    await _diffuser_paiement_table(rid, t["id"], etat)
    return {"paiement": res, "etat": etat, "demo": not via_rail}


async def _diffuser_paiement_table(rid: str, table_id: str, etat: dict) -> None:
    await diffuseur.diffuser(diffuseur.canal_table(table_id), {"type": "paiement", "etat": etat})
    await diffuseur.diffuser(diffuseur.canal_cuisine(rid),
                             {"type": "paiement", "table_id": table_id, "etat": etat})


DELAI_ATTENTE_CARTE_TABLE_MIN = 30


async def _finaliser_paiement_table(a: dict) -> str:
    """Rapproche UN paiement de table par carte de l'état réel du rail → 'regle' | 'attente' |
    'annule'. N'écrit le règlement local QU'après lecture `paye` côté rail, et une seule fois
    (clore_paiement_attente est atomique). Si l'addition a entre-temps été soldée par d'autres,
    la carte est remboursée plutôt que de garder l'argent sans contrepartie."""
    if a["statut"] != "attente":
        return "regle" if a["statut"] == "regle" else "annule"
    p = await asyncio.to_thread(rail.lire_paiement, a["rail_paiement_id"])
    if p is None:
        return "attente"
    if p.get("statut") == "cree":
        age = (datetime.now(timezone.utc) - datetime.fromisoformat(a["cree_le"])).total_seconds() / 60
        if age < DELAI_ATTENTE_CARTE_TABLE_MIN:
            return "attente"
        p = await asyncio.to_thread(rail.annuler_paiement, a["rail_paiement_id"])
        if p is None:
            return "attente"
    if p.get("statut") == "paye":
        if not stockage.clore_paiement_attente(a["id"], "regle"):
            return "regle"           # un autre appel l'a déjà soldé
        res = await asyncio.to_thread(
            stockage.enregistrer_paiement, a["restaurant_id"], a["table_id"], a["convive"], "rail",
            a["pourboire_cents"], a["mode"], a["parts"], a["montant_demande_cents"])
        if not res:
            await asyncio.to_thread(rail.rembourser, a["rail_paiement_id"])   # plus rien à devoir
        elif res["montant_cents"] + a["pourboire_cents"] < a["charge_cents"]:
            # Reste plus faible que prévu (un autre convive a payé entre-temps) : l'écart est
            # rendu au client par un remboursement PARTIEL (S277) ; s'il échoue, il est loggé.
            ecart = a["charge_cents"] - (res["montant_cents"] + a["pourboire_cents"])
            if not await asyncio.to_thread(rail.rembourser, a["rail_paiement_id"], ecart):
                _LOG.warning(f"[S277] paiement {a['rail_paiement_id']} : {ecart} cts à rembourser "
                             "(remboursement partiel refusé — à régulariser).")
        await _diffuser_paiement_table(a["restaurant_id"], a["table_id"],
                                       stockage.etat_table(a["restaurant_id"], a["table_id"]))
        return "regle"
    if p.get("statut") in ("echoue", "rembourse"):
        stockage.clore_paiement_attente(a["id"], "annule")
        return "annule"
    return "attente"


@app.post("/t/{code}/payer/{attente_id}/confirmer")
async def payer_confirmer(code: str, attente_id: str, x_table_session: Optional[str] = Header(None)):
    """Après la confirmation de la carte (Stripe.js) : relit le paiement côté rail avant de
    solder l'addition. Le navigateur n'est pas cru."""
    t = _table_par_code(code)
    _exige_adhesion(t, x_table_session)
    a = stockage.paiement_attente(attente_id)
    if not a or a["table_id"] != t["id"]:
        raise HTTPException(404, "Paiement introuvable.")
    etat = await _finaliser_paiement_table(a)
    return {"etat": etat, "table": stockage.etat_table(t["restaurant_id"], t["id"])}


@app.post("/t/{code}/payer/{attente_id}/abandonner")
async def payer_abandonner(code: str, attente_id: str, x_table_session: Optional[str] = Header(None)):
    """Le convive ferme la fenêtre de carte : on annule le paiement ouvert (sauf s'il est déjà
    passé — alors on le solde, l'argent a bougé)."""
    t = _table_par_code(code)
    _exige_adhesion(t, x_table_session)
    a = stockage.paiement_attente(attente_id)
    if not a or a["table_id"] != t["id"]:
        raise HTTPException(404, "Paiement introuvable.")
    if a["statut"] == "attente":
        p = await asyncio.to_thread(rail.annuler_paiement, a["rail_paiement_id"])
        if p is not None and p.get("statut") != "paye":
            stockage.clore_paiement_attente(a["id"], "annule")
        else:
            await _finaliser_paiement_table(a)
    return {"etat": (stockage.paiement_attente(attente_id) or a)["statut"]}


@app.post("/t/{code}/nommer")
async def nommer_tablee(code: str, corps: NommerTable,
                        x_table_session: Optional[str] = Header(None)):
    """Les convives donnent un nom RIGOLO à leur tablée (« Les Gloutons ») — S85. Souvenir
    affiché côté client (pas imprimé sur le ticket fiscal). Nom vide = retirer le surnom.
    Diffuse à la table pour que tous les appareils voient le nouveau nom en direct."""
    t = _table_par_code(code)
    _exige_adhesion(t, x_table_session)
    nom = stockage.nommer_session(t["id"], corps.nom)
    if nom is None:
        raise HTTPException(404, "Table inconnue (QR invalide).")
    await diffuseur.diffuser(diffuseur.canal_table(t["id"]),
                             {"type": "nom_session", "nom_session": nom})
    return {"nom_session": nom}


@app.get("/t/{code}/resume")
async def resume_soiree(code: str, lang: str = "fr",
                        x_table_session: Optional[str] = Header(None)):
    """Petit SOUVENIR de fin de repas (surnom + plats partagés + total) — S85. Ton festif
    délégué au LLM via la Gateway, repli FACTUEL local honnête si l'assistant est hors ligne
    (`genere_par` dit toujours la vérité)."""
    t = _table_par_code(code)
    _exige_adhesion(t, x_table_session)
    resto = stockage.restaurant_public(t["restaurant_id"]) or {}
    etat = stockage.etat_table(t["restaurant_id"], t["id"])
    res = await souvenir.resumer(
        restaurant_nom=resto.get("nom") or "le restaurant", table_numero=t["numero"],
        nom_session=etat.get("nom_session") or "", convives=etat["convives"],
        total_cents=etat["total_cents"], devise=resto.get("devise") or "EUR",
        lang=(lang if lang in ("fr", "en", "es") else "fr"))
    return res


@app.post("/t/{code}/avis")
def laisser_avis(code: str, corps: AvisEntree, x_table_session: Optional[str] = Header(None)):
    """Le client laisse un avis (note 1–5 + commentaire) via le QR de sa table. Un avis par
    convive et par visite (re-soumettre corrige le sien). Note validée serveur."""
    t = _table_par_code(code)
    _exige_adhesion(t, x_table_session)
    res = stockage.enregistrer_avis(t["restaurant_id"], t["id"], corps.convive, corps.note,
                                    corps.commentaire)
    if not res:
        raise HTTPException(400, "Note invalide (attendu : 1 à 5 étoiles).")
    return {"avis": res, "merci": True,
            **ad.proposition(stockage.config_avis_publique(t["restaurant_id"]), res["note"])}


@app.get("/restaurants/{restaurant_id}/attente/config")
def attente_cfg_lire(restaurant_id: str, compte_id: str = Depends(compte_actuel)):
    _exige_resto(compte_id, restaurant_id)
    return {"config": stockage.config_attente(restaurant_id)}


@app.patch("/restaurants/{restaurant_id}/attente/config")
def attente_cfg_maj(restaurant_id: str, corps: dict, compte_id: str = Depends(compte_actuel)):
    """Réglage de BASE du restaurant : calcul d'attente cuisine (opt-in)."""
    _exige_resto(compte_id, restaurant_id)
    return {"config": stockage.enregistrer_config_attente(compte_id, restaurant_id, corps)}


@app.get("/restaurants/{restaurant_id}/attente")
def attente_actuelle(restaurant_id: str, compte_id: str = Depends(compte_actuel)):
    """Attente estimée MAINTENANT par poste (serveurs, cuisine). Vide si l'option est désactivée."""
    _exige_resto(compte_id, restaurant_id)
    att = stockage.config_attente(restaurant_id)
    if not att["actif"]:
        return {"actif": False, "postes": {}}
    charge = stockage.charge_postes(restaurant_id, att)
    return {"actif": True, "postes": {st: ad_att.delai_min(att, {st: m}) for st, m in charge.items()}}


@app.get("/restaurants/{restaurant_id}/avis/config")
def avis_cfg_lire(restaurant_id: str, compte_id: str = Depends(compte_actuel)):
    _exige_resto(compte_id, restaurant_id)
    return {"config": stockage.config_avis(compte_id, restaurant_id)}


@app.patch("/restaurants/{restaurant_id}/avis/config")
def avis_cfg_maj(restaurant_id: str, corps: dict, compte_id: str = Depends(compte_actuel)):
    """Lien d'avis Google (https, domaine Google). Lien invalide → 400, vide = désactivé."""
    _exige_resto(compte_id, restaurant_id)
    url = (corps or {}).get("url")
    if url not in (None, "") and not ad.url_avis_valide(url):
        raise HTTPException(400, "Lien d'avis invalide (https et domaine Google attendus).")
    return {"config": stockage.enregistrer_config_avis(compte_id, restaurant_id, corps)}


# ── WebSockets ───────────────────────────────────────────────────
@app.websocket("/ws/cuisine/{restaurant_id}")
async def ws_cuisine(ws: WebSocket, restaurant_id: str, session: str = ""):
    """Canal cuisine/tablette (STAFF) : exige une session valide (version à jour) ET la
    propriété du resto."""
    mb = _membre_valide(session) if session.startswith("m.") else None
    s = None if mb else auth.lire_session(session)
    ok = (mb is not None and mb["restaurant_id"] == restaurant_id) or (
        s and stockage.version_compte(s["compte_id"]) == s["version"]
        and stockage.lire_restaurant(s["compte_id"], restaurant_id))
    if not ok:
        await ws.close(code=4401)        # 4401 = non autorisé (fail-closed)
        return
    canal = diffuseur.canal_cuisine(restaurant_id)
    await diffuseur.abonner(canal, ws)
    try:
        while True:
            await ws.receive_text()      # on ignore l'entrée : canal de diffusion seulement
    except WebSocketDisconnect:
        pass
    finally:
        await diffuseur.desabonner(canal, ws)


@app.websocket("/ws/t/{code}")
async def ws_table(ws: WebSocket, code: str):
    """Canal d'une table (CLIENT) : ouvert via le code du QR (capability), sans compte.

    Abonné à DEUX canaux : sa table (addition en direct) ET la carte du resto (rupture de
    stock / changement de carte qui touche toutes les tables ouvertes)."""
    t = stockage.table_par_code(code)
    if not t:
        await ws.close(code=4404)
        return
    canal = diffuseur.canal_table(t["id"])
    canal_carte = diffuseur.canal_carte(t["restaurant_id"])
    await diffuseur.abonner(canal, ws)
    await diffuseur.abonner_aussi(canal_carte, ws)
    try:
        while True:
            await ws.receive_text()
    except WebSocketDisconnect:
        pass
    finally:
        await diffuseur.desabonner(canal, ws)
        await diffuseur.desabonner(canal_carte, ws)


# ── Fronts (servis par la brique) ────────────────────────────────
def _page(nom: str) -> str:
    return (_ICI / nom).read_text(encoding="utf-8")


app.include_router(hygiene_api.creer_routeur(compte_actuel, _exige_resto, _role_equipe))


async def _diffuser_soiree(restaurant_id: str) -> None:
    """La soirée a avancé : les téléphones des tables et les écrans du personnel relisent."""
    for canal in (diffuseur.canal_carte(restaurant_id), diffuseur.canal_cuisine(restaurant_id)):
        await diffuseur.diffuser(canal, {"type": "soiree"})


app.include_router(soiree_api.creer_routeur(
    compte_actuel=compte_actuel, exige_resto=_exige_resto, table_par_code=_table_par_code,
    exige_adhesion=_exige_adhesion, cle_convive=_cle_convive,
    limiter=lambda *a: _limiter_vente(*a), diffuser=_diffuser_soiree,
    service_garde=service_garde, resoudre_compte_resto=resoudre_compte_resto))


@app.get("/hygiene", response_class=HTMLResponse)
def front_hygiene():
    """Page Hygiène (équipe : saisie ; patron : tout, aussi dans le back-office)."""
    return _page("hygiene.html")


@app.get("/hygiene_ui.js", include_in_schema=False)
def front_hygiene_js():
    from fastapi.responses import FileResponse
    return FileResponse(_ICI / "hygiene_ui.js", media_type="application/javascript")


@app.get("/manipulation_directe.js", include_in_schema=False)
def front_socle_manipulation():
    """Socle « manipulation directe » (S101/S102) : menu contextuel + modale, servi au
    back-office. Source unique synchronisée par outils/sync_socle.sh (cf. en-tête)."""
    from fastapi.responses import FileResponse
    return FileResponse(_ICI / "manipulation_directe.js", media_type="application/javascript")


@app.get("/", response_class=HTMLResponse)
def front_back_office():
    """Back-office restaurateur (connexion + carte + tables/QR + cuisine + additions)."""
    return _page("back_office.html")


# ── Stock de produits, recettes, fournisseurs, commandes fournisseur (S271) ──
# PATRON uniquement : aucune de ces routes n'est dans la liste blanche des rôles d'équipe.
class FournisseurEntree(BaseModel):
    nom: Optional[str] = Field(None, max_length=200)
    contact: Optional[str] = Field(None, max_length=200)
    email: Optional[str] = Field(None, max_length=200)
    telephone: Optional[str] = Field(None, max_length=60)
    note: Optional[str] = Field(None, max_length=200)
    delai_jours: Optional[int] = None
    jours_couverture: Optional[int] = None


class ProduitEntree(BaseModel):
    nom: Optional[str] = Field(None, max_length=120)
    unite: Optional[str] = Field(None, max_length=20)
    stock: Optional[float] = None
    seuil: Optional[float] = None
    lot: Optional[float] = None
    fournisseur_id: Optional[str] = None


class MouvementProduit(BaseModel):
    motif: str
    quantite: float


class LigneRecette(BaseModel):
    produit_id: str
    quantite: float


class Recette(BaseModel):
    lignes: list[LigneRecette] = Field(..., max_length=60)


class LigneBon(BaseModel):
    produit_id: str
    quantite: float


class BonEntree(BaseModel):
    fournisseur_id: str
    lignes: list[LigneBon] = Field(..., min_length=1, max_length=200)
    note: str = Field("", max_length=300)


class StatutBon(BaseModel):
    statut: str


def _ok_appro(res, msg="Introuvable."):
    if res is None or res is False:
        raise HTTPException(404, msg)
    return res


def _valeur(fn, *a):
    try:
        return fn(*a)
    except ValueError as e:
        raise HTTPException(422, str(e))


@app.get("/restaurants/{restaurant_id}/fournisseurs")
def lister_fournisseurs(restaurant_id: str, compte_id: str = Depends(compte_actuel)):
    return {"fournisseurs": _ok_appro(appro.lister_fournisseurs(compte_id, restaurant_id), "Restaurant introuvable.")}


@app.post("/restaurants/{restaurant_id}/fournisseurs")
def creer_fournisseur(restaurant_id: str, corps: FournisseurEntree, compte_id: str = Depends(compte_actuel)):
    return _ok_appro(_valeur(appro.creer_fournisseur, compte_id, restaurant_id, corps.model_dump(exclude_unset=True)),
                     "Restaurant introuvable.")


@app.patch("/restaurants/{restaurant_id}/fournisseurs/{fid}")
def maj_fournisseur(restaurant_id: str, fid: str, corps: FournisseurEntree, compte_id: str = Depends(compte_actuel)):
    return _ok_appro(_valeur(appro.maj_fournisseur, compte_id, restaurant_id, fid, corps.model_dump(exclude_unset=True)))


@app.delete("/restaurants/{restaurant_id}/fournisseurs/{fid}")
def supprimer_fournisseur(restaurant_id: str, fid: str, compte_id: str = Depends(compte_actuel)):
    _ok_appro(appro.supprimer_fournisseur(compte_id, restaurant_id, fid))
    return {"supprime": True}


@app.get("/restaurants/{restaurant_id}/produits")
def lister_produits(restaurant_id: str, compte_id: str = Depends(compte_actuel)):
    return {"produits": _ok_appro(appro.lister_produits(compte_id, restaurant_id), "Restaurant introuvable."),
            "unites": list(appro_domaine.UNITES)}


@app.post("/restaurants/{restaurant_id}/produits")
def creer_produit(restaurant_id: str, corps: ProduitEntree, compte_id: str = Depends(compte_actuel)):
    return _ok_appro(_valeur(appro.creer_produit, compte_id, restaurant_id, corps.model_dump(exclude_unset=True)),
                     "Restaurant introuvable.")


@app.patch("/restaurants/{restaurant_id}/produits/{pid}")
def maj_produit(restaurant_id: str, pid: str, corps: ProduitEntree, compte_id: str = Depends(compte_actuel)):
    # Le stock ne se change QUE par mouvement tracé (réception / perte / inventaire).
    ch = corps.model_dump(exclude_unset=True)
    ch.pop("stock", None)
    return _ok_appro(_valeur(appro.maj_produit, compte_id, restaurant_id, pid, ch))


@app.delete("/restaurants/{restaurant_id}/produits/{pid}")
def supprimer_produit(restaurant_id: str, pid: str, compte_id: str = Depends(compte_actuel)):
    _ok_appro(appro.supprimer_produit(compte_id, restaurant_id, pid))
    return {"supprime": True}


@app.post("/restaurants/{restaurant_id}/produits/{pid}/mouvement")
def mouvement_produit(restaurant_id: str, pid: str, corps: MouvementProduit, compte_id: str = Depends(compte_actuel)):
    return _ok_appro(_valeur(appro.mouvement, compte_id, restaurant_id, pid, corps.motif, corps.quantite))


@app.get("/restaurants/{restaurant_id}/plats/{plat_id}/recette")
def lire_recette(restaurant_id: str, plat_id: str, compte_id: str = Depends(compte_actuel)):
    return {"lignes": _ok_appro(appro.lire_recette(compte_id, restaurant_id, plat_id))}


@app.put("/restaurants/{restaurant_id}/plats/{plat_id}/recette")
def definir_recette(restaurant_id: str, plat_id: str, corps: Recette, compte_id: str = Depends(compte_actuel)):
    return {"lignes": _ok_appro(_valeur(appro.definir_recette, compte_id, restaurant_id, plat_id,
                                        [l.model_dump() for l in corps.lignes]))}


@app.get("/restaurants/{restaurant_id}/appro/suggestions")
def suggestions_appro(restaurant_id: str, jours: int = 7, compte_id: str = Depends(compte_actuel)):
    return _ok_appro(appro.suggestions(compte_id, restaurant_id, jours), "Restaurant introuvable.")


@app.post("/restaurants/{restaurant_id}/appro/bons")
def creer_bon(restaurant_id: str, corps: BonEntree, compte_id: str = Depends(compte_actuel)):
    return _ok_appro(_valeur(appro.creer_bon, compte_id, restaurant_id, corps.fournisseur_id,
                             [l.model_dump() for l in corps.lignes], corps.note), "Restaurant introuvable.")


@app.get("/restaurants/{restaurant_id}/appro/bons")
def lister_bons(restaurant_id: str, compte_id: str = Depends(compte_actuel)):
    return {"bons": _ok_appro(appro.lister_bons(compte_id, restaurant_id), "Restaurant introuvable.")}


@app.post("/restaurants/{restaurant_id}/appro/bons/{bid}/statut")
def statut_bon(restaurant_id: str, bid: str, corps: StatutBon, compte_id: str = Depends(compte_actuel)):
    return _ok_appro(_valeur(appro.changer_statut_bon, compte_id, restaurant_id, bid, corps.statut))


@app.get("/restaurants/{restaurant_id}/appro/bons/{bid}/export")
def export_bon(restaurant_id: str, bid: str, format: str = "txt", compte_id: str = Depends(compte_actuel)):
    """Bon de commande à envoyer : texte (mail/SMS/WhatsApp) ou CSV (tableur)."""
    b = _ok_appro(appro.lire_bon(compte_id, restaurant_id, bid))
    resto = stockage.lire_restaurant(compte_id, restaurant_id) or {}
    if format == "csv":
        return Response(appro_domaine.csv_bon(b["lignes"]), media_type="text/csv; charset=utf-8",
                        headers={"Content-Disposition": f'attachment; filename="bon-{b["numero"]}.csv"'})
    txt = appro_domaine.texte_bon(resto.get("nom") or "Restaurant", b["fournisseur"], b["lignes"],
                                  b["numero"], b["note"])
    return Response(txt, media_type="text/plain; charset=utf-8")


# ── Vente à emporter / en livraison (S270) ───────────────────────
class MajVenteCfg(BaseModel):
    emporter_actif: Optional[bool] = None
    livraison_actif: Optional[bool] = None
    adresse: Optional[str] = None
    rayon_km: Optional[float] = None
    frais_cents: Optional[int] = None
    franco_cents: Optional[int] = None
    minimum_cents: Optional[int] = None
    prep_min: Optional[int] = None
    trajet_min: Optional[int] = None
    en_pause: Optional[bool] = None
    paiement_retrait: Optional[bool] = None
    horaires: Optional[dict] = None
    fuseau: Optional[str] = None
    retention_jours: Optional[int] = None


class LigneVente(BaseModel):
    plat_id: str
    quantite: int = Field(1, ge=1, le=50)
    format: str = Field("", max_length=40)
    notes: str = Field("", max_length=200)


class CommandeVente(BaseModel):
    mode: str
    nom: str = Field(..., min_length=1, max_length=80)
    telephone: str = Field(..., max_length=30)
    adresse: str = Field("", max_length=300)
    creneau: str = Field("", max_length=20)     # "" = dès que possible ; sinon AAAA-MM-JJTHH:MM
    notes: str = Field("", max_length=300)
    plats: list[LigneVente] = Field(..., min_length=1, max_length=40)


class VerifierAdresse(BaseModel):
    adresse: str = Field(..., max_length=300)


class StatutVente(BaseModel):
    statut: str


_LIMITES_VENTE: dict[str, deque] = {}


def _limiter_vente(request: Request, action: str, maxi: int, fenetre: int = 600):
    """Anti-abus minimal par IP (le géocodage et la commande sont des routes PUBLIQUES)."""
    ip = request.headers.get("cf-connecting-ip") or (request.client.host if request.client else "?")
    cle, maintenant = f"{action}:{ip}", _time.time()
    d = _LIMITES_VENTE.setdefault(cle, deque())
    while d and d[0] < maintenant - fenetre:
        d.popleft()
    if len(d) >= maxi:
        raise HTTPException(429, "Trop de demandes. Réessayez dans quelques minutes.")
    d.append(maintenant)


def _maintenant_local(cfg: dict) -> datetime:
    """Heure LOCALE (naïve) du restaurant — les horaires s'expriment dans son fuseau."""
    try:
        return datetime.now(ZoneInfo(cfg.get("fuseau") or "Europe/Paris")).replace(tzinfo=None)
    except Exception:
        return datetime.utcnow()


def _mock_autorise() -> bool:
    """Le paiement MOCK n'est toléré qu'en dev/démo. En prod, sans rail utilisable, la vente en
    ligne est REFUSÉE : jamais de commande « payée » par un faux encaissement avec de vrais clients.
    Même refus pour toute requête venue d'internet."""
    return not _INTERNET.get() and os.getenv("RESTAURANT_ENV", "").lower() != "prod"


def _paiement_en_ligne(restaurant_id: str, cfg: dict | None = None) -> str | None:
    """'rail' (argent réel), 'retrait' (S285 : à emporter payé sur place, option du restaurateur),
    'mock' (démo, hors prod) ou None (vente en ligne indisponible). 'retrait' ne vaut QUE pour
    l'emporter : la livraison exige toujours un paiement en ligne."""
    if stockage.rail_compte_de(restaurant_id) and rail.configure():
        return "rail"
    if cfg and cfg.get("paiement_retrait") and cfg.get("emporter_actif"):
        return "retrait"
    return "mock" if _mock_autorise() else None


def _delai_min(cfg: dict, mode: str, charge: dict | None = None,
               propres: dict | None = None, att: dict | None = None) -> int:
    """Délai avant retrait/livraison : préparation de base (`prep_min`, plancher) OU, si le
    restaurant a ACTIVÉ le calcul d'attente (réglage de base `att`, S282d), la charge réelle des
    postes (sur place + autres ventes + cette commande, en minutes), puis le trajet pour une
    livraison."""
    prep = cfg.get("prep_min") or 0
    if att and att.get("actif"):
        travail = {st: (charge or {}).get(st, 0) + (propres or {}).get(st, 0)
                   for st in set(charge or {}) | set(propres or {})}
        prep = max(prep, ad_att.delai_min(att, travail))
    return prep + (cfg.get("trajet_min") or 0 if mode == "livraison" else 0)


def _iso_local(d: datetime) -> str:
    return d.strftime("%Y-%m-%dT%H:%M")


def _resto_vente(restaurant_id: str) -> dict:
    """Réglages d'un resto qui vend à distance, sinon 404 (rien n'est révélé d'un resto qui
    ne propose pas ce service)."""
    info = stockage.config_vente_publique(restaurant_id)
    if not info or not (info["cfg"]["emporter_actif"] or info["cfg"]["livraison_actif"]):
        raise HTTPException(404, "Ce restaurant ne propose pas la commande à emporter ni la livraison.")
    return info


@app.get("/r/{restaurant_id}/vente")
def vente_info(restaurant_id: str):
    """Tout ce qu'il faut à la page publique de commande à distance : modes, frais, minimum,
    zone, ouverture, créneaux et carte COMMANDABLE (plats en rupture exclus)."""
    info = _resto_vente(restaurant_id)
    cfg = info["cfg"]
    maintenant = _maintenant_local(cfg)
    ouvert = (not cfg["en_pause"]) and vd.ouvert_a(cfg["horaires"], maintenant)
    pay = _paiement_en_ligne(restaurant_id, cfg)
    att = stockage.config_attente(restaurant_id)
    charge = stockage.charge_postes(restaurant_id, att)
    return {
        "restaurant": {"nom": info["nom"], "devise": info["devise"]},
        "modes": {"emporter": cfg["emporter_actif"], "livraison": cfg["livraison_actif"]},
        "ouvert": ouvert, "en_pause": cfg["en_pause"],
        "adresse": cfg["adresse"], "rayon_km": cfg["rayon_km"],
        "frais_cents": cfg["frais_cents"], "franco_cents": cfg["franco_cents"],
        "minimum_cents": cfg["minimum_cents"],
        "delai_min": {"emporter": _delai_min(cfg, "emporter", charge, None, att),
                      "livraison": _delai_min(cfg, "livraison", charge, None, att)},
        "creneaux": {m: [_iso_local(d) for d in vd.creneaux(cfg["horaires"], maintenant,
                                                            _delai_min(cfg, m, charge, None, att))]
                     for m in vd.MODES},
        "paiement": pay, "paiement_demo": pay == "mock",
        "carte": stockage.carte_publique(restaurant_id)}


@app.post("/r/{restaurant_id}/vente/adresse")
async def vente_verifier_adresse(request: Request, restaurant_id: str, corps: VerifierAdresse):
    """Le client vérifie son adresse AVANT de remplir le panier : dans la zone ou non, à quelle
    distance (à vol d'oiseau). Le serveur re-vérifie toujours à la commande."""
    info = _resto_vente(restaurant_id)
    cfg = info["cfg"]
    if not cfg["livraison_actif"]:
        raise HTTPException(400, "La livraison n'est pas proposée par ce restaurant.")
    _limiter_vente(request, "adresse", 30)
    try:
        pos = await asyncio.to_thread(geocodage.geocoder, corps.adresse)
    except geocodage.GeocodageIndisponible:
        raise HTTPException(503, "Impossible de vérifier l'adresse pour le moment. "
                                 "Essayez plus tard ou choisissez « à emporter ».")
    if not pos:
        raise HTTPException(422, "Adresse introuvable : indiquez numéro, rue, code postal et ville.")
    ok, dist = vd.dans_la_zone(cfg, pos["lat"], pos["lon"])
    return {"adresse": pos["label"], "dans_la_zone": ok, "distance_km": dist,
            "rayon_km": cfg["rayon_km"]}


@app.post("/r/{restaurant_id}/vente/commander")
async def vente_commander(request: Request, restaurant_id: str, corps: CommandeVente):
    """Commande à emporter / livrée, PAYÉE EN LIGNE avant de partir en cuisine.

    Tout est recalculé ICI : zone (adresse géocodée côté serveur), ouverture, créneau, prix,
    frais, total. Stock décompté atomiquement, tout-ou-rien. Si le paiement échoue, le stock
    est rendu et rien ne part en cuisine."""
    info = _resto_vente(restaurant_id)
    cfg, mode = info["cfg"], corps.mode
    _limiter_vente(request, "commande", 10)
    if mode not in vd.MODES or not cfg.get(f"{mode}_actif"):
        raise HTTPException(400, "Mode de commande non proposé par ce restaurant.")
    tel = vd.telephone_valide(corps.telephone)
    if not tel:
        raise HTTPException(422, "Numéro de téléphone invalide.")
    pay = _paiement_en_ligne(restaurant_id, cfg)
    if pay == "retrait" and mode != "emporter":
        pay = "mock" if _mock_autorise() else None      # la livraison se paie en ligne
    if pay is None:
        raise HTTPException(503, "Le paiement en ligne n'est pas disponible pour ce restaurant.")

    # Zone (livraison) : l'adresse est géocodée par le SERVEUR, jamais lue du navigateur.
    position, distance, adresse = None, None, ""
    if mode == "livraison":
        try:
            position = await asyncio.to_thread(geocodage.geocoder, corps.adresse)
        except geocodage.GeocodageIndisponible:
            raise HTTPException(503, "Impossible de vérifier l'adresse pour le moment. "
                                     "Essayez plus tard ou choisissez « à emporter ».")
        if not position:
            raise HTTPException(422, "Adresse introuvable : indiquez numéro, rue, code postal et ville.")
        ok, distance = vd.dans_la_zone(cfg, position["lat"], position["lon"])
        if not ok:
            raise HTTPException(422, f"Adresse hors de la zone de livraison "
                                     f"({distance} km, rayon {cfg['rayon_km']} km).")
        adresse = position["label"]

    # Créneau : « dès que possible » exige d'être ouvert maintenant ; sinon il doit figurer
    # dans les créneaux réellement proposés (ouverture + délai de préparation respectés).
    maintenant = _maintenant_local(cfg)
    items = [l.model_dump() for l in corps.plats]
    # Délai RÉEL : la charge des postes (sur place + autres ventes) et cette commande comptent.
    att = stockage.config_attente(restaurant_id)
    delai = _delai_min(cfg, mode, stockage.charge_postes(restaurant_id, att),
                       stockage.portions_par_poste(restaurant_id, items, att), att)
    if corps.creneau:
        permis = [_iso_local(d) for d in vd.creneaux(cfg["horaires"], maintenant, delai)]
        if corps.creneau not in permis:
            raise HTTPException(422, "Ce créneau n'est plus disponible : la cuisine est chargée. "
                                     + (f"Premier créneau possible : {permis[0][11:]}." if permis else ""))
        pret_pour, ouvert = corps.creneau, True
    else:
        ouvert = vd.ouvert_a(cfg["horaires"], maintenant)
        pret_pour = _iso_local(maintenant + timedelta(minutes=delai))

    try:
        vente = await asyncio.to_thread(
            stockage.reserver_vente, restaurant_id, cfg, ouvert, mode, corps.nom.strip(), tel,
            adresse, position, distance, pret_pour, corps.notes.strip(), items)
    except stockage._Refus as e:
        raise HTTPException(409 if e.ruptures else 422,
                            {"message": e.message, "ruptures": e.ruptures})

    # Paiement. Échec → on rend le stock et on annule (rien n'est parti en cuisine).
    moyen = "retrait" if pay == "retrait" else "mock"
    if pay == "rail":
        try:
            paiement = await asyncio.to_thread(
                rail.encaisser, stockage.rail_compte_de(restaurant_id), vente["total_cents"],
                f"Commande #{vente['numero']} ({mode})")
            moyen = "rail"
        except (httpx.HTTPError, ValueError):
            if not _mock_autorise():
                await asyncio.to_thread(stockage.abandonner_vente, vente["id"])
                raise HTTPException(502, "Le paiement a échoué. Vous n'avez pas été débité ; réessayez.")
        else:
            if not rail.est_paye(paiement):
                # Rail RÉEL (Stripe) : le paiement est seulement OUVERT. Rien ne part en cuisine et
                # la vente n'est pas « payée » tant que la carte n'est pas confirmée ET relue côté
                # rail (confirmation du client, ou réconciliateur s'il a fermé la page).
                if not paiement.get("client_secret") or not paiement.get("cle_publique"):
                    await asyncio.to_thread(rail.annuler_paiement, paiement["id"])
                    await asyncio.to_thread(stockage.abandonner_vente, vente["id"])
                    raise HTTPException(502, "Le paiement par carte n'est pas disponible pour le moment. "
                                             "Vous n'avez pas été débité.")
                await asyncio.to_thread(stockage.lier_paiement_vente, vente["id"], paiement["id"])
                if vente["ruptures"]:
                    await _diffuser_carte_modifiee(restaurant_id, {"type": "rupture", "plats": vente["ruptures"]})
                return {"code_suivi": vente["code_suivi"], "numero": vente["numero"], "mode": mode,
                        "total_cents": vente["total_cents"], "frais_cents": vente["frais_cents"],
                        "pret_pour": pret_pour, "demo": False, "a_payer": True,
                        "paiement": {"client_secret": paiement["client_secret"],
                                     "cle_publique": paiement["cle_publique"]}}
    confirme = await asyncio.to_thread(stockage.confirmer_paiement_vente, vente["id"], moyen)
    if not confirme:
        # Réservation expirée pendant le paiement : à rembourser par le restaurateur (le rail
        # n'expose pas de remboursement) — on le dit au lieu de prétendre que tout va bien.
        raise HTTPException(409, "Votre réservation a expiré pendant le paiement. "
                                 "Contactez le restaurant pour un remboursement.")
    await diffuseur.diffuser(diffuseur.canal_cuisine(restaurant_id),
                             {"type": "vente", "vente": {"id": vente["id"], "numero": vente["numero"],
                                                         "mode": mode}})
    if vente["ruptures"]:
        await _diffuser_carte_modifiee(restaurant_id, {"type": "rupture", "plats": vente["ruptures"]})
    return {"code_suivi": vente["code_suivi"], "numero": vente["numero"], "mode": mode,
            "total_cents": vente["total_cents"], "frais_cents": vente["frais_cents"],
            "pret_pour": pret_pour, "demo": moyen == "mock", "a_payer_au_retrait": moyen == "retrait"}


async def _finaliser_vente(v: dict) -> str:
    """Rapproche UNE vente à paiement carte ouvert de l'état réel du rail. Renvoie
    'payee' | 'attente' | 'annulee'. Seul un paiement relu `paye` côté rail met la commande en
    cuisine ; rail injoignable = on attend (jamais un faux « payé »). Idempotent."""
    if v["statut"] == "annulee":
        return "annulee"
    if v["statut"] != "attente_paiement":
        return "payee"
    if not v.get("rail_paiement_id"):
        return "attente"
    p = await asyncio.to_thread(rail.lire_paiement, v["rail_paiement_id"])
    if p is None:
        return "attente"
    if p.get("statut") == "cree" and stockage.vente_expiree(v["cree_le"]):
        # Trop tard : on ferme le paiement AVANT de rendre le stock, pour qu'il ne puisse plus
        # être confirmé. La réponse du rail tranche une éventuelle course (payé entre-temps).
        p = await asyncio.to_thread(rail.annuler_paiement, v["rail_paiement_id"])
        if p is None:
            return "attente"
    if p.get("statut") == "paye":
        confirme = await asyncio.to_thread(stockage.confirmer_paiement_vente, v["id"], "rail")
        if not confirme:       # annulée entre-temps alors que payée : à rembourser
            await asyncio.to_thread(rail.rembourser, v["rail_paiement_id"])
            return "annulee"
        await diffuseur.diffuser(diffuseur.canal_cuisine(v["restaurant_id"]),
                                 {"type": "vente", "vente": {"id": confirme["id"],
                                                             "numero": confirme["numero"],
                                                             "mode": confirme["mode"]}})
        return "payee"
    if p.get("statut") in ("echoue", "rembourse"):
        await asyncio.to_thread(stockage.abandonner_vente, v["id"])
        await _diffuser_carte_modifiee(v["restaurant_id"], {"type": "carte_modifiee"})
        return "annulee"
    return "attente"


@app.post("/r/{restaurant_id}/vente/suivi/{code}/confirmer")
async def vente_confirmer(request: Request, restaurant_id: str, code: str):
    """Appelé par la page après la confirmation de la carte (Stripe.js). Le navigateur n'est
    PAS cru : on relit le paiement côté rail avant de lancer la commande en cuisine."""
    _limiter_vente(request, "confirmer", 60)
    v = stockage.vente_rail_par_code(restaurant_id, code)
    if not v:
        raise HTTPException(404, "Commande introuvable.")
    etat = await _finaliser_vente(v)
    return {"etat": etat}


@app.post("/r/{restaurant_id}/vente/suivi/{code}/abandonner")
async def vente_abandonner(request: Request, restaurant_id: str, code: str):
    """Le client ferme la fenêtre de carte (S277) : on annule le paiement ouvert au rail et on
    rend le stock tout de suite, sans attendre l'expiration. Si la carte est déjà passée (course),
    la commande est confirmée normalement : l'argent a bougé."""
    _limiter_vente(request, "abandonner", 60)
    v = stockage.vente_rail_par_code(restaurant_id, code)
    if not v:
        raise HTTPException(404, "Commande introuvable.")
    if v["statut"] == "attente_paiement" and v.get("rail_paiement_id"):
        p = await asyncio.to_thread(rail.annuler_paiement, v["rail_paiement_id"])
        if p is not None and p.get("statut") != "paye":
            await asyncio.to_thread(stockage.abandonner_vente, v["id"])
            await _diffuser_carte_modifiee(restaurant_id, {"type": "carte_modifiee"})
        else:
            await _finaliser_vente(v)        # payée entre-temps, ou rail injoignable → on attend
    v2 = stockage.vente_rail_par_code(restaurant_id, code) or v
    return {"etat": "annulee" if v2["statut"] == "annulee" else
            ("attente" if v2["statut"] == "attente_paiement" else "payee")}


@app.get("/restaurants/{restaurant_id}/paiements/en-attente")
def paiements_en_attente(restaurant_id: str, minutes: int = 5,
                         compte_id: str = Depends(compte_actuel)):
    """Paiements carte bloqués en « attente » depuis plus de `minutes` (défaut 5) — pour le
    back-office du restaurateur (client parti sans payer, rail en panne)."""
    _exige_resto(compte_id, restaurant_id)
    return {"bloques": stockage.paiements_bloques(restaurant_id, max(1, min(minutes, 1440)))}


def _frais_du_mois(restaurant_id: str, mois: str | None) -> tuple[str, list[dict]]:
    """Relevé des encaissements en ligne d'un mois LOCAL (« AAAA-MM », défaut : mois courant),
    chacun ventilé commission plateforme / frais carte estimés / net (S278)."""
    cfg = (stockage.config_vente_publique(restaurant_id) or {}).get("cfg") or {}
    tz = ZoneInfo(cfg.get("fuseau") or "Europe/Paris")
    if mois is None:
        mois = datetime.now(tz).strftime("%Y-%m")
    try:
        debut_local = datetime.strptime(mois, "%Y-%m").replace(tzinfo=tz)
    except ValueError:
        raise HTTPException(400, "Mois invalide (attendu AAAA-MM).")
    fin_local = (debut_local + timedelta(days=32)).replace(day=1)
    brut = stockage.encaissements_en_ligne(
        restaurant_id, debut_local.astimezone(timezone.utc).isoformat(),
        fin_local.astimezone(timezone.utc).isoformat())
    s_bps, s_fixe = rail.frais_stripe_estimes()
    lignes = []
    for b in brut:
        f = domaine.frais_paiement(b["brut_cents"], rail.commission_bps(), s_bps, s_fixe,
                                    rail.stripe_a_charge_restaurant())
        lignes.append({**b, **f, "date": datetime.fromisoformat(b["date"]).astimezone(tz)
                       .strftime("%Y-%m-%d %H:%M")})
    return mois, lignes


@app.get("/restaurants/{restaurant_id}/frais")
def frais(restaurant_id: str, mois: Optional[str] = None, compte_id: str = Depends(compte_actuel)):
    """« Mes frais » : ce que coûtent les encaissements en ligne, par paiement et au total du
    mois. Commission plateforme = réelle ; frais carte = estimation (le relevé Stripe fait foi).
    Les paiements en espèces/démo n'ont aucun frais et n'apparaissent pas."""
    _exige_resto(compte_id, restaurant_id)
    m, lignes = _frais_du_mois(restaurant_id, mois)
    s_bps, s_fixe = rail.frais_stripe_estimes()
    return {"mois": m, "lignes": lignes, "total": domaine.synthese_frais(lignes),
            "commission_bps": rail.commission_bps(),
            "stripe_estime": {"bps": s_bps, "fixe_cents": s_fixe,
                              "a_charge_restaurant": rail.stripe_a_charge_restaurant()},
            "client_paie_des_frais": False}


@app.get("/restaurants/{restaurant_id}/frais/export")
def frais_export(restaurant_id: str, mois: Optional[str] = None,
                 compte_id: str = Depends(compte_actuel)):
    """Export CSV des frais du mois (tableur, expert-comptable)."""
    _exige_resto(compte_id, restaurant_id)
    m, lignes = _frais_du_mois(restaurant_id, mois)
    return Response(domaine.csv_frais(lignes), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="frais-{m}.csv"'})


@app.get("/r/{restaurant_id}/vente/suivi/{code}")
def vente_suivi(restaurant_id: str, code: str):
    """Suivi d'UNE commande, par son code secret. Aucune autre vente n'est accessible."""
    v = stockage.vente_suivi(restaurant_id, code)
    if not v:
        raise HTTPException(404, "Commande introuvable.")
    return v


@app.get("/restaurants/{restaurant_id}/vente/config")
def lire_vente_cfg(restaurant_id: str, compte_id: str = Depends(compte_actuel)):
    _exige_resto(compte_id, restaurant_id)
    return {"config": stockage.config_vente(compte_id, restaurant_id),
            "paiement": _paiement_en_ligne(restaurant_id, stockage.config_vente(compte_id, restaurant_id))}


@app.patch("/restaurants/{restaurant_id}/vente/config")
async def maj_vente_cfg(restaurant_id: str, corps: MajVenteCfg,
                        compte_id: str = Depends(compte_actuel)):
    """Réglages emporter/livraison (PATRON). L'adresse du restaurant est géocodée à
    l'enregistrement : si elle est introuvable on refuse (sans position, pas de zone)."""
    _exige_resto(compte_id, restaurant_id)
    courant = stockage.config_vente(compte_id, restaurant_id)
    champs = corps.model_dump(exclude_unset=True)
    cfg = vd.normaliser_config(champs, courant)
    if "adresse" in champs and cfg["adresse"] != courant["adresse"]:
        cfg["lat"] = cfg["lon"] = None
        if cfg["adresse"]:
            try:
                pos = await asyncio.to_thread(geocodage.geocoder, cfg["adresse"])
            except geocodage.GeocodageIndisponible:
                raise HTTPException(503, "Service d'adresses injoignable : réessayez dans un instant.")
            if not pos:
                raise HTTPException(422, "Adresse du restaurant introuvable : précisez numéro, rue, "
                                         "code postal et ville.")
            cfg.update(adresse=pos["label"], lat=pos["lat"], lon=pos["lon"])
    if cfg["livraison_actif"] and (cfg["lat"] is None or cfg["rayon_km"] <= 0):
        raise HTTPException(422, "Pour livrer, renseignez l'adresse du restaurant et un rayon > 0.")
    return {"config": stockage.enregistrer_config_vente(compte_id, restaurant_id, cfg),
            "paiement": _paiement_en_ligne(restaurant_id, stockage.config_vente(compte_id, restaurant_id))}


@app.get("/restaurants/{restaurant_id}/ventes")
def lister_ventes(restaurant_id: str, toutes: bool = False, compte_id: str = Depends(compte_actuel)):
    _exige_resto(compte_id, restaurant_id)
    return {"ventes": stockage.lister_ventes(compte_id, restaurant_id, not toutes) or []}


@app.post("/restaurants/{restaurant_id}/ventes/{vente_id}/statut")
async def statut_vente(request: Request, restaurant_id: str, vente_id: str, corps: StatutVente,
                       compte_id: str = Depends(compte_actuel)):
    _exige_resto(compte_id, restaurant_id)
    if corps.statut == "annulee" and _role_equipe(request):
        raise HTTPException(403, "Seul le patron peut annuler une commande payée.")
    try:
        v = stockage.maj_statut_vente(compte_id, restaurant_id, vente_id, corps.statut)
    except ValueError as e:
        raise HTTPException(409, str(e))
    if not v:
        raise HTTPException(404, "Commande introuvable.")
    await diffuseur.diffuser(diffuseur.canal_cuisine(restaurant_id), {"type": "vente_statut"})
    return v


# ── Réservations (S279a) ─────────────────────────────────────────
class CorpsReservation(BaseModel):
    nom: str = Field(max_length=80)
    telephone: str = Field(max_length=30)
    email: str = Field("", max_length=120)
    date: str = Field(max_length=10)
    heure: str = Field(max_length=5)
    couverts: int = Field(ge=1, le=1000)
    note: str = Field("", max_length=300)
    accepte_penalite: bool = False       # consentement explicite à la pénalité de no-show (S279b)


class MajReservation(BaseModel):
    statut: str


class CorpsPenalite(BaseModel):
    renoncer: bool = False


def _resa_contexte(restaurant_id: str):
    c = stockage.config_resa_publique(restaurant_id)
    if not c:
        raise HTTPException(404, "Restaurant introuvable.")
    return c, _maintenant_local({"fuseau": c["fuseau"]})


@app.get("/r/{restaurant_id}/reservation")
def resa_publique(restaurant_id: str):
    """Ce que la page publique de réservation a besoin de savoir (aucune donnée client)."""
    c, _ = _resa_contexte(restaurant_id)
    cfg = c["cfg"]
    return {"nom": c["nom"], "actif": cfg["actif"], "couverts_max": cfg["couverts_max_resa"],
            "delai_annulation_h": cfg["delai_annulation_h"], "avance_max_jours": cfg["avance_max_jours"],
            "jours_fermes": cfg["jours_fermes"],
            # Conditions affichées AVANT de réserver (S279b) : le client sait ce qui peut être débité.
            "empreinte_exigee": cfg["empreinte_exigee"] and cfg["penalite_par_couvert_cents"] > 0,
            "empreinte_min_couverts": cfg["empreinte_min_couverts"],
            "penalite_par_couvert_cents": cfg["penalite_par_couvert_cents"],
            "penalite_max_cents": cfg["penalite_max_cents"]}


@app.get("/r/{restaurant_id}/reservation/creneaux")
def resa_creneaux(restaurant_id: str, date: str, couverts: int = 2):
    """Créneaux encore réservables ce jour-là pour `couverts` personnes."""
    c, maintenant = _resa_contexte(restaurant_id)
    cfg = c["cfg"]
    if not cfg["actif"]:
        return {"creneaux": []}
    resas = stockage.resas_du_jour(restaurant_id, date)
    return {"creneaux": [h for h in rd.creneaux_du_jour(cfg, date)
                         if rd.verifier(cfg, resas, date, h, couverts, maintenant) is None]}


async def _liberer_carte(resa: dict | None) -> None:
    """Détache la carte d'une réservation terminée (RGPD), au mieux, sans bloquer la réponse."""
    if resa and resa.get("empreinte_id") and rail.configure():
        await asyncio.to_thread(rail.liberer_empreinte, resa["empreinte_id"])


@app.post("/r/{restaurant_id}/reservation", status_code=201)
async def resa_creer(restaurant_id: str, corps: CorpsReservation, request: Request):
    """Réservation publique. Capacité revérifiée serveur dans une transaction verrouillée. Si une
    empreinte de carte est exigée (S279b) : AUCUN débit ; le client doit voir et accepter le
    montant maximal de la pénalité, puis enregistrer sa carte (SetupIntent) pour confirmer."""
    _limiter_vente(request, "resa", 10)
    c, maintenant = _resa_contexte(restaurant_id)
    cfg = c["cfg"]
    consentement = 0
    compte = stockage.rail_compte_de(restaurant_id)
    if rd.empreinte_requise(cfg, corps.couverts):
        if not corps.accepte_penalite:
            raise HTTPException(409, "Vous devez accepter les conditions d'annulation (pénalité en "
                                     "cas de non-présentation) pour réserver.")
        if not (compte and rail.configure()):
            raise HTTPException(503, "L'enregistrement de carte n'est pas disponible pour le moment.")
        consentement = rd.penalite(cfg, corps.couverts)
    try:
        r = await asyncio.to_thread(stockage.creer_reservation, restaurant_id, cfg, maintenant,
                                    corps.nom, corps.telephone, corps.email, corps.date, corps.heure,
                                    corps.couverts, corps.note, consentement)
    except ValueError as e:
        raise HTTPException(409, str(e))
    sortie = {**r, "annulation_gratuite_jusqu_a_h": cfg["delai_annulation_h"],
              "penalite_max_cents": consentement}
    if consentement:
        try:
            emp = await asyncio.to_thread(rail.creer_empreinte, compte,
                                          f"Réservation {corps.date} {corps.heure}")
        except (httpx.HTTPError, ValueError):
            await asyncio.to_thread(stockage.abandonner_resa_attente, r["id"])
            raise HTTPException(503, "L'enregistrement de carte n'est pas disponible pour le moment. "
                                     "Vous n'avez pas été débité.")
        await asyncio.to_thread(stockage.lier_empreinte_resa, r["id"], emp["id"])
        sortie["statut"] = "attente_carte"
        if emp.get("statut") == "enregistree":      # rail simulé (mock) : déjà enregistrée
            await asyncio.to_thread(stockage.confirmer_resa_carte, r["id"])
            sortie.update({"statut": "confirmee", "demo": True})
        else:
            sortie["empreinte"] = {"client_secret": emp.get("client_secret"),
                                   "cle_publique": emp.get("cle_publique")}
    return sortie


@app.post("/r/{restaurant_id}/reservation/{code}/empreinte/confirmer")
async def resa_empreinte_confirmer(restaurant_id: str, code: str):
    """Le navigateur dit « carte enregistrée » : on RELIT le rail, on ne le croit jamais sur parole.
    Idempotent. Réservation expirée entre-temps : 409 (la place a pu être reprise)."""
    r = await asyncio.to_thread(stockage.resa_par_code, restaurant_id, code, True)
    if not r:
        raise HTTPException(404, "Réservation introuvable.")
    if r["statut"] == "confirmee":
        return {"statut": "confirmee"}
    if r["statut"] != "attente_carte" or not r["empreinte_id"]:
        raise HTTPException(409, "Cette réservation a expiré : recommencez.")
    e = await asyncio.to_thread(rail.lire_empreinte, r["empreinte_id"])
    if not e or e.get("statut") != "enregistree":
        return {"statut": "attente_carte"}
    await asyncio.to_thread(stockage.confirmer_resa_carte, r["id"])
    return {"statut": "confirmee"}


@app.get("/r/{restaurant_id}/reservation/{code}")
def resa_lire(restaurant_id: str, code: str):
    r = stockage.resa_par_code(restaurant_id, code)
    if not r:
        raise HTTPException(404, "Réservation introuvable.")
    c, maintenant = _resa_contexte(restaurant_id)
    r["annulation_gratuite"] = (r["statut"] in ("confirmee", "attente_carte") and
                                rd.annulation_gratuite(c["cfg"], r["date"], r["heure"], maintenant))
    return r


@app.post("/r/{restaurant_id}/reservation/{code}/annuler")
async def resa_annuler(restaurant_id: str, code: str):
    """Annulation en un lien. Dans le délai : gratuite. Hors délai : annulée quand même (la table
    se libère) mais signalée `tardive` — la pénalité éventuelle relève de S279b (empreinte carte)."""
    r = stockage.resa_par_code(restaurant_id, code)
    if not r:
        raise HTTPException(404, "Réservation introuvable.")
    c, maintenant = _resa_contexte(restaurant_id)
    gratuite = rd.annulation_gratuite(c["cfg"], r["date"], r["heure"], maintenant)
    complet = stockage.resa_par_code(restaurant_id, code, True)
    if not stockage.annuler_resa_par_code(restaurant_id, code):
        raise HTTPException(409, "Cette réservation ne peut plus être annulée.")
    await _liberer_carte(complet)          # annulée → on ne garde pas la carte
    return {"statut": "annulee", "tardive": not gratuite}


@app.get("/reserver/{restaurant_id}", response_class=HTMLResponse)
def front_reserver(restaurant_id: str):
    """Page publique de réservation (id lu côté JS depuis l'URL)."""
    return _page("reserver.html")


@app.get("/restaurants/{restaurant_id}/reservations/config")
def resa_cfg_lire(restaurant_id: str, compte_id: str = Depends(compte_actuel)):
    _exige_resto(compte_id, restaurant_id)
    return {"config": stockage.config_resa(compte_id, restaurant_id)}


@app.patch("/restaurants/{restaurant_id}/reservations/config")
def resa_cfg_maj(restaurant_id: str, corps: dict, compte_id: str = Depends(compte_actuel)):
    _exige_resto(compte_id, restaurant_id)
    return {"config": stockage.enregistrer_config_resa(compte_id, restaurant_id, corps)}


@app.get("/restaurants/{restaurant_id}/reservations")
def resa_liste(restaurant_id: str, date: Optional[str] = None, compte_id: str = Depends(compte_actuel)):
    """Réservations d'un jour (défaut : aujourd'hui, heure locale) + couverts engagés."""
    _exige_resto(compte_id, restaurant_id)
    c, maintenant = _resa_contexte(restaurant_id)
    jour = date or maintenant.strftime("%Y-%m-%d")
    try:
        datetime.strptime(jour, "%Y-%m-%d")
    except ValueError:
        raise HTTPException(400, "Date invalide (AAAA-MM-JJ).")
    resas = stockage.resas_du_jour(restaurant_id, jour)
    return {"date": jour, "reservations": resas,
            "couverts": sum(r["couverts"] for r in resas if r["statut"] in ("confirmee", "arrivee"))}


@app.patch("/restaurants/{restaurant_id}/reservations/{resa_id}")
async def resa_statut(restaurant_id: str, resa_id: str, corps: MajReservation,
                      compte_id: str = Depends(compte_actuel)):
    """Le restaurateur marque une réservation arrivée / no-show / annulée. « Non venu » n'est
    possible qu'à partir de l'heure réservée. À l'arrivée : une table libre adaptée est proposée."""
    _exige_resto(compte_id, restaurant_id)
    if corps.statut not in ("arrivee", "no_show", "annulee"):
        raise HTTPException(400, "Statut invalide.")
    avant = stockage.resa_par_id(restaurant_id, resa_id)
    if not avant:
        raise HTTPException(409, "Réservation introuvable ou déjà clôturée.")
    c, maintenant = _resa_contexte(restaurant_id)
    if corps.statut == "no_show" and not rd.no_show_possible(avant["date"], avant["heure"], maintenant):
        raise HTTPException(409, "Trop tôt : la réservation n'a pas encore commencé.")
    if avant["statut"] == "attente_carte":
        raise HTTPException(409, "Carte pas encore enregistrée : réservation non confirmée.")
    r = stockage.changer_statut_resa(restaurant_id, resa_id, corps.statut)
    if not r:
        raise HTTPException(409, "Réservation introuvable ou déjà clôturée.")
    if corps.statut in ("arrivee", "annulee"):
        await _liberer_carte(avant)        # la carte n'a plus d'objet
    if corps.statut == "arrivee":
        plan = await asyncio.to_thread(stockage.plan_de_salle, compte_id, restaurant_id) or []
        t = rd.proposer_table(plan, r["couverts"])
        r["table_proposee"] = {"id": t["id"], "numero": t["numero"], "places": t["places"]} if t else None
    return r


@app.post("/restaurants/{restaurant_id}/reservations/{resa_id}/penalite")
async def resa_penalite(restaurant_id: str, resa_id: str, corps: CorpsPenalite,
                        compte_id: str = Depends(compte_actuel)):
    """Débite la pénalité de no-show (action EXPLICITE du restaurateur, jamais automatique) du
    montant que le client a accepté à la réservation — jamais plus. Une seule fois ; la carte est
    libérée ensuite. `renoncer` : pas de débit, carte libérée."""
    _exige_resto(compte_id, restaurant_id)
    r = await asyncio.to_thread(stockage.reserver_penalite, restaurant_id, resa_id)
    if not r:
        raise HTTPException(409, "Pénalité impossible : réservation non « non venue », sans carte, "
                                 "ou déjà traitée.")
    if corps.renoncer:
        stockage.finir_penalite(resa_id, "abandonnee", 0)
        await _liberer_carte(r)
        return {"penalite_statut": "abandonnee", "penalite_cents": 0}
    montant = r["consentement_cents"]
    paiement = await asyncio.to_thread(rail.debiter_empreinte, r["empreinte_id"], montant,
                                       f"Pénalité no-show {r['date']} {r['heure']}")
    if not paiement or paiement.get("statut") != "paye":
        stockage.finir_penalite(resa_id, "echouee")
        raise HTTPException(402, "Le débit a été refusé ou le rail est injoignable : rien n'a été prélevé.")
    stockage.finir_penalite(resa_id, "debitee", montant)
    await _liberer_carte(r)
    return {"penalite_statut": "debitee", "penalite_cents": montant}


@app.get("/commander/{restaurant_id}", response_class=HTMLResponse)
def front_commander(restaurant_id: str):
    """Page publique de commande à emporter / livraison (id lu côté JS depuis l'URL)."""
    return _page("commander.html")


@app.get("/cuisine", response_class=HTMLResponse)
def front_cuisine():
    """Écran cuisine plein écran (file des commandes en direct)."""
    return _page("cuisine.html")


@app.get("/salle", response_class=HTMLResponse)
def front_salle():
    """Plan de salle plein écran (statuts en direct ; édition pour le patron)."""
    return _page("salle.html")


@app.get("/soirees", response_class=HTMLResponse)
def front_soirees():
    """Préparation et animation des soirées à thème (patron ; serveur pour animer)."""
    return _page("soiree.html")


@app.get("/t/{code}/ecran", response_class=HTMLResponse)
def front_soiree_ecran(code: str):
    """Grand écran d'une soirée (télé) : le code de table fait capability, côté JS."""
    return _page("soiree_ecran.html")


@app.get("/t/{code}/soiree.js")
def front_soiree_joueur(code: str):
    """Écran de jeu chargé par client.html ; sous /t/ pour rester ouvert par le tunnel public."""
    return Response(_page("soiree_joueur.js"), media_type="application/javascript")


@app.get("/bar", response_class=HTMLResponse)
def front_bar():
    """Écran bar plein écran : même page que la cuisine, filtrée sur la station « bar »."""
    return _page("cuisine.html")


@app.get("/carte/{code}", response_class=HTMLResponse)
def front_client(code: str):
    """App client ouverte par le QR de la table (le code est lu côté JS depuis l'URL)."""
    return _page("client.html")


# ── Fidélité (S280) ──────────────────────────────────────────────
class CorpsFidInscription(BaseModel):
    canal: str = Field(max_length=5)
    identifiant: str = Field(max_length=120)
    nom: str = Field("", max_length=60)
    accepte_donnees: bool = False        # consentement RGPD explicite, jamais présupposé


class CorpsFidVerif(BaseModel):
    canal: str = Field(max_length=5)
    identifiant: str = Field(max_length=120)
    code: str = Field(max_length=10)


class CorpsFidTable(BaseModel):
    code: str = Field(max_length=40)
    convive: str = Field(max_length=60)


class CorpsFidVente(BaseModel):
    code_suivi: str = Field(max_length=60)


def _limiter_cle(cle: str, maxi: int, fenetre: int = 600):
    """Anti-abus par CLÉ (ici l'identifiant ciblé) : empêche de spammer ou de brute-forcer un
    même e-mail/téléphone en changeant d'IP."""
    maintenant = _time.time()
    d = _LIMITES_VENTE.setdefault(cle, deque())
    while d and d[0] < maintenant - fenetre:
        d.popleft()
    if len(d) >= maxi:
        raise HTTPException(429, "Trop de demandes. Réessayez dans quelques minutes.")
    d.append(maintenant)


def _fid_contexte(restaurant_id: str) -> dict:
    c = stockage.config_fidelite_publique(restaurant_id)
    if not c:
        raise HTTPException(404, "Restaurant introuvable.")
    return c


def _fid_client(restaurant_id: str, jeton: Optional[str]) -> dict:
    cid = auth.lire_jeton_fidelite(jeton)
    cl = stockage.fid_client(restaurant_id, cid, False) if cid else None
    if not cl:
        raise HTTPException(401, "Connectez-vous à votre compte fidélité.")
    return cl


def _fid_vue(c: dict, cfg: dict) -> dict:
    return {**c, "seuil_recompense": cfg["seuil_recompense"], "recompense": cfg["recompense"],
            "recompense_disponible": fd.recompense_possible(c["points"], cfg),
            "historique": stockage.fid_historique(c["id"])}


@app.get("/r/{restaurant_id}/fidelite")
def fid_publique(restaurant_id: str):
    """Ce que la page publique doit savoir : programme actif ? canaux de vérification réellement
    disponibles (le SMS n'est proposé que s'il peut partir) ?"""
    c = _fid_contexte(restaurant_id)
    cfg = c["cfg"]
    return {"nom": c["nom"], "actif": cfg["actif"], "points_par_euro": cfg["points_par_euro"],
            "seuil_recompense": cfg["seuil_recompense"], "recompense": cfg["recompense"],
            "canaux": {"email": rappels.mail_configure(), "tel": rappels.sms_configure()}}


@app.post("/r/{restaurant_id}/fidelite/inscription", status_code=202)
async def fid_inscription(restaurant_id: str, corps: CorpsFidInscription, request: Request):
    """Envoie un code à 6 chiffres. Le consentement explicite est OBLIGATOIRE. Si le code ne peut
    pas réellement partir (canal non configuré/échec), on le dit et on ne garde rien."""
    _limiter_vente(request, "fid", 8)
    c = _fid_contexte(restaurant_id)
    if not c["cfg"]["actif"]:
        raise HTTPException(409, "Le programme de fidélité n'est pas ouvert.")
    if corps.canal not in fd.CANAUX:
        raise HTTPException(422, "Canal inconnu.")
    if not corps.accepte_donnees:
        raise HTTPException(409, "Vous devez accepter que le restaurant conserve ces coordonnées "
                                 "pour gérer vos points.")
    ident = fd.normaliser_identifiant(corps.canal, corps.identifiant)
    if not ident:
        raise HTTPException(422, "E-mail ou téléphone invalide.")
    _limiter_cle(f"fidcode:{restaurant_id}:{ident}", 3)
    cid, code = await asyncio.to_thread(stockage.fid_preparer_code, restaurant_id, corps.canal, ident,
                                        corps.nom, auth._SECRET)
    texte = f"{c['nom']} : votre code fidélité est {code} (valable {fd.CODE_VALIDITE_MIN} min)."
    if corps.canal == "email":
        res = await asyncio.to_thread(rappels.envoyer_mail, ident, f"{c['nom']} — votre code fidélité", texte)
    else:
        res = await asyncio.to_thread(rappels.envoyer_sms, ident, texte)
    if res != rappels.ENVOYE:
        await asyncio.to_thread(stockage.fid_annuler_inscription, cid)
        raise HTTPException(503, "Impossible d'envoyer le code par ce canal pour le moment.")
    return {"envoye": True, "canal": corps.canal}


@app.post("/r/{restaurant_id}/fidelite/verifier")
async def fid_verifier(restaurant_id: str, corps: CorpsFidVerif, request: Request):
    _limiter_vente(request, "fidv", 20)
    c = _fid_contexte(restaurant_id)
    ident = fd.normaliser_identifiant(corps.canal, corps.identifiant)
    if not ident:
        raise HTTPException(422, "E-mail ou téléphone invalide.")
    _limiter_cle(f"fidverif:{restaurant_id}:{ident}", 10)
    cid = await asyncio.to_thread(stockage.fid_verifier_code, restaurant_id, corps.canal, ident,
                                  corps.code, auth._SECRET)
    if not cid:
        raise HTTPException(403, "Code incorrect ou expiré.")
    cl = await asyncio.to_thread(stockage.fid_client, restaurant_id, cid, False)
    return {"jeton": auth.creer_jeton_fidelite(cid), "client": _fid_vue(cl, c["cfg"])}


@app.get("/r/{restaurant_id}/fidelite/moi")
def fid_moi(restaurant_id: str, x_fidelite: Optional[str] = Header(None)):
    c = _fid_contexte(restaurant_id)
    return _fid_vue(_fid_client(restaurant_id, x_fidelite), c["cfg"])


@app.post("/r/{restaurant_id}/fidelite/crediter/vente")
def fid_crediter_vente(restaurant_id: str, corps: CorpsFidVente, x_fidelite: Optional[str] = Header(None)):
    """Crédite une vente à emporter/livrée PAYÉE par carte (relue au rail). Idempotent."""
    c = _fid_contexte(restaurant_id)
    cl = _fid_client(restaurant_id, x_fidelite)
    v = stockage.fid_vente_creditable(restaurant_id, corps.code_suivi)
    if not v:
        raise HTTPException(409, "Cette commande n'est pas (encore) payée par carte.")
    gagne = stockage.fid_crediter(restaurant_id, cl["id"], f"vente:{v['id']}",
                                  fd.points_pour(v["sous_total_cents"], c["cfg"]["points_par_euro"]))
    return {"gagnes": gagne, "client": _fid_vue(stockage.fid_client(restaurant_id, cl["id"]), c["cfg"])}


@app.post("/r/{restaurant_id}/fidelite/crediter/table")
def fid_crediter_table(restaurant_id: str, corps: CorpsFidTable, x_fidelite: Optional[str] = Header(None),
                       x_table_session: Optional[str] = Header(None)):
    """Crédite les paiements CARTE récents (3 h) du convive à cette table. Même confiance que le
    paiement lui-même (code de table + éventuel jeton de session). Idempotent par paiement."""
    c = _fid_contexte(restaurant_id)
    cl = _fid_client(restaurant_id, x_fidelite)
    t = _table_par_code(corps.code)
    if t["restaurant_id"] != restaurant_id:
        raise HTTPException(404, "Table inconnue (QR invalide).")
    _exige_adhesion(t, x_table_session)
    depuis = (datetime.now(timezone.utc) - timedelta(hours=3)).isoformat()
    gagne = sum(stockage.fid_crediter(restaurant_id, cl["id"], f"paiement:{p['id']}",
                                      fd.points_pour(p["montant_cents"], c["cfg"]["points_par_euro"]))
                for p in stockage.fid_paiements_creditables(restaurant_id, t["id"], corps.convive.strip(), depuis))
    return {"gagnes": gagne, "client": _fid_vue(stockage.fid_client(restaurant_id, cl["id"]), c["cfg"])}


@app.delete("/r/{restaurant_id}/fidelite/moi")
def fid_effacer_moi(restaurant_id: str, x_fidelite: Optional[str] = Header(None)):
    """Droit à l'effacement, à la demande du client lui-même."""
    cl = _fid_client(restaurant_id, x_fidelite)
    stockage.fid_effacer(restaurant_id, cl["id"])
    return {"efface": True}


@app.get("/fidelite/{restaurant_id}", response_class=HTMLResponse)
def front_fidelite(restaurant_id: str):
    return _page("fidelite.html")


@app.get("/restaurants/{restaurant_id}/fidelite/config")
def fid_cfg_lire(restaurant_id: str, compte_id: str = Depends(compte_actuel)):
    _exige_resto(compte_id, restaurant_id)
    return {"config": stockage.config_fidelite(compte_id, restaurant_id)}


@app.patch("/restaurants/{restaurant_id}/fidelite/config")
def fid_cfg_maj(restaurant_id: str, corps: dict, compte_id: str = Depends(compte_actuel)):
    _exige_resto(compte_id, restaurant_id)
    return {"config": stockage.enregistrer_config_fidelite(compte_id, restaurant_id, corps)}


@app.get("/restaurants/{restaurant_id}/fidelite/clients")
def fid_clients_liste(restaurant_id: str, compte_id: str = Depends(compte_actuel)):
    _exige_resto(compte_id, restaurant_id)
    return {"clients": stockage.fid_clients(compte_id, restaurant_id) or []}


@app.get("/restaurants/{restaurant_id}/fidelite/export")
def fid_export(restaurant_id: str, compte_id: str = Depends(compte_actuel)):
    """Fichier client rendu au restaurateur (CSV) : ses données sont à lui."""
    _exige_resto(compte_id, restaurant_id)
    import csv
    sortie = io.StringIO()
    w = csv.writer(sortie)
    w.writerow(["nom", "canal", "identifiant", "points", "visites", "consentement_le"])
    for cl in stockage.fid_clients(compte_id, restaurant_id) or []:
        # Neutralise l'injection de formule tableur (=, +, -, @) dans les champs libres.
        def sur(v):
            v = str(v)
            return "'" + v if v[:1] in ("=", "+", "-", "@") else v
        w.writerow([sur(cl["nom"]), cl["canal"], sur(cl["identifiant"]), cl["points"], cl["visites"],
                    cl["consentement_le"]])
    return Response(sortie.getvalue(), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": 'attachment; filename="clients-fidelite.csv"'})


@app.post("/restaurants/{restaurant_id}/fidelite/clients/{client_id}/recompense")
def fid_recompense(restaurant_id: str, client_id: str, compte_id: str = Depends(compte_actuel)):
    _exige_resto(compte_id, restaurant_id)
    r = stockage.fid_utiliser_recompense(compte_id, restaurant_id, client_id)
    if not r:
        raise HTTPException(409, "Récompense impossible (pas assez de points ou non configurée).")
    return r


@app.delete("/restaurants/{restaurant_id}/fidelite/clients/{client_id}")
def fid_client_effacer(restaurant_id: str, client_id: str, compte_id: str = Depends(compte_actuel)):
    _exige_resto(compte_id, restaurant_id)
    if not stockage.fid_effacer(restaurant_id, client_id, compte_id):
        raise HTTPException(404, "Client introuvable.")
    return {"efface": True}


# ── Intégration caisse (S281) ────────────────────────────────────
from fastapi import Body

WEBHOOKS_PERIODE_S = 15


def _webhook_prive_autorise() -> bool:
    return os.getenv("RESTAURANT_WEBHOOK_PRIVE", "") == "1"      # labo / réseau local uniquement


async def livrer_webhooks() -> int:
    """Un tour : envoie les événements dus, signés. 2xx = livré ; sinon reprise avec délai croissant.
    L'URL est re-vérifiée (SSRF) à CHAQUE envoi, redirections refusées. Renvoie le nombre traité."""
    n = 0
    for ev in await asyncio.to_thread(stockage.caisse_evenements_dus, stockage._maintenant()):
        cfg = ev["config"]
        url, secret = cfg.get("webhook_url") or "", cfg.get("webhook_secret") or ""
        raison = cs.url_webhook_valide(url, _webhook_prive_autorise()) if url else "Webhook désactivé."
        if raison:
            await asyncio.to_thread(stockage.caisse_resultat_envoi, ev["id"], False, raison)
            n += 1
            continue
        try:
            async with httpx.AsyncClient(timeout=8.0, follow_redirects=False) as cl:
                r = await cl.post(url, content=ev["corps"].encode(), headers={
                    "Content-Type": "application/json", "X-Resto-Event-Id": ev["id"],
                    "X-Resto-Event-Type": ev["type"], "X-Resto-Signature": cs.signer(secret, ev["corps"])})
            ok, err = 200 <= r.status_code < 300, f"HTTP {r.status_code}"
        except httpx.HTTPError as e:
            ok, err = False, type(e).__name__
        await asyncio.to_thread(stockage.caisse_resultat_envoi, ev["id"], ok, "" if ok else err)
        n += 1
    return n


async def _boucle_webhooks():
    while True:
        await asyncio.sleep(WEBHOOKS_PERIODE_S)
        try:
            await livrer_webhooks()
        except Exception as e:                        # noqa: BLE001
            _LOG.warning(f"[S281] webhooks : {type(e).__name__}")


class LigneCaisse(BaseModel):
    nom: str = Field(description="Libellé de la ligne (120 car. max).")
    prix_cents: int = Field(description="Prix unitaire en centimes (≥ 0).")
    quantite: int = Field(1, description="Quantité (1 à 999).")


class AdditionCaisse(BaseModel):
    ref: str = Field(description="Identifiant de l'addition DANS LA CAISSE. Sert d'idempotence : "
                                 "renvoyer la même ref ne crée jamais de doublon.")
    table: str = Field(description="Numéro de la table, tel que configuré dans le back-office.")
    convive: str = Field("", description="Nom affiché pour cette addition (défaut « Addition caisse »).")
    lignes: list[LigneCaisse]


def caisse_garde(request: Request, authorization: Optional[str] = Header(None),
                 x_api_key: Optional[str] = Header(None)) -> dict:
    """Clé API de caisse (Bearer ou X-API-Key). 401 si absente/fausse/révoquée ; 429 au-delà de
    120 appels/min par clé. Le restaurant est DÉDUIT de la clé : une caisse ne voit que le sien."""
    cle = x_api_key or (authorization or "").removeprefix("Bearer ").strip()
    ident = cs.identifiant_de(cle)
    if ident:
        _limiter_cle(f"caisse:{ident}", 120, 60)
    ctx = stockage.caisse_authentifier(cle)
    if not ctx:
        raise HTTPException(401, "Clé API de caisse invalide ou révoquée.")
    return ctx


def _journal(ctx: dict, request: Request, http: int, ref: str = "", detail: str = ""):
    stockage.caisse_journaliser(ctx["restaurant_id"], ctx["cle_id"], request.method, request.url.path, http, ref, detail)


@app.post("/api/caisse/v1/additions", tags=["caisse"], summary="Pousser une addition vers le QR de table")
def caisse_pousser(corps: AdditionCaisse, request: Request, ctx: dict = Depends(caisse_garde)):
    """Crée l'addition sur la table : le client la voit et la paie par carte via le QR. **Idempotent
    par `ref`** : même contenu → 200 sans doublon ; contenu modifié → mise à jour tant que rien n'est
    payé, sinon 409. Réponse : `url_paiement` (page de la table). Statut payé : webhook `addition.payee`."""
    add, raison = cs.valider_addition(corps.model_dump())
    if raison:
        _journal(ctx, request, 422, corps.ref, raison)
        raise HTTPException(422, raison)
    code, res = stockage.caisse_pousser(ctx["restaurant_id"], add)
    http = {"cree": 201, "identique": 200, "mise_a_jour": 200, "table_inconnue": 404, "conflit": 409}[code]
    _journal(ctx, request, http, add["ref"], code)
    if code == "table_inconnue":
        raise HTTPException(404, f"Table « {add['table']} » inconnue.")
    if code == "conflit":
        raise HTTPException(409, "Addition déjà payée, annulée, clôturée ou partiellement payée : "
                                 "elle ne peut plus être modifiée. Utilisez une nouvelle ref.")
    tcode = stockage.table_code_par_numero(ctx["restaurant_id"], add["table"])
    base = os.getenv("RESTAURANT_PUBLIC_URL", "").strip().rstrip("/") or str(request.base_url).rstrip("/")
    from fastapi.responses import JSONResponse
    return JSONResponse({**res, "table": add["table"], "url_paiement": f"{base}/carte/{tcode}", "rejeu": code == "identique"},
                        status_code=http)


@app.get("/api/caisse/v1/additions/{ref}", tags=["caisse"], summary="Statut d'une addition")
def caisse_statut(ref: str, request: Request, ctx: dict = Depends(caisse_garde)):
    """`statut` : `ouverte` | `payee` | `annulee` | `cloturee` (table clôturée sans paiement complet).
    Sert de repli si le webhook n'est pas joignable."""
    a = stockage.caisse_lire(ctx["restaurant_id"], ref)
    _journal(ctx, request, 200 if a else 404, ref)
    if not a:
        raise HTTPException(404, "Addition inconnue.")
    return a


@app.delete("/api/caisse/v1/additions/{ref}", tags=["caisse"], summary="Annuler une addition non payée")
def caisse_annuler(ref: str, request: Request, ctx: dict = Depends(caisse_garde)):
    r = stockage.caisse_annuler(ctx["restaurant_id"], ref)
    _journal(ctx, request, {"annulee": 200, "inconnue": 404, "conflit": 409}[r], ref, r)
    if r == "inconnue":
        raise HTTPException(404, "Addition inconnue.")
    if r == "conflit":
        raise HTTPException(409, "Addition déjà payée (même partiellement) ou clôturée : non annulable.")
    return {"ref": ref, "statut": "annulee"}


@app.get("/api/caisse/v1/openapi.json", include_in_schema=False)
def caisse_openapi():
    """Spécification OpenAPI de l'API caisse seule (à importer dans l'outil de l'éditeur de caisse)."""
    from fastapi.openapi.utils import get_openapi
    routes = [r for r in app.routes if getattr(r, "path", "").startswith("/api/caisse/v1/")
              and getattr(r, "include_in_schema", True)]
    return get_openapi(title="API caisse — restaurant", version=VERSION, routes=routes,
                       description="Poussez l'addition de la caisse vers le QR de table et recevez le statut payé "
                                   "(webhook signé). Voir /api/caisse/v1/docs.")


@app.get("/api/caisse/v1/docs", response_class=HTMLResponse, include_in_schema=False)
def caisse_docs():
    return _page("caisse_doc.html")


@app.get("/restaurants/{restaurant_id}/caisse")
def caisse_vue(restaurant_id: str, compte_id: str = Depends(compte_actuel)):
    _exige_resto(compte_id, restaurant_id)
    return {"cles": stockage.caisse_lister_cles(compte_id, restaurant_id),
            "config": stockage.caisse_config(compte_id, restaurant_id),
            "evenements": stockage.caisse_lister_evenements(compte_id, restaurant_id),
            "journal": stockage.caisse_lire_journal(compte_id, restaurant_id)}


class CorpsCleCaisse(BaseModel):
    nom: str = Field("Caisse", max_length=60)


@app.post("/restaurants/{restaurant_id}/caisse/cles", status_code=201)
def caisse_cle_creer(restaurant_id: str, corps: CorpsCleCaisse, compte_id: str = Depends(compte_actuel)):
    """La clé complète n'est montrée QU'UNE fois (seule son empreinte est conservée)."""
    _exige_resto(compte_id, restaurant_id)
    return stockage.caisse_creer_cle(compte_id, restaurant_id, corps.nom)


@app.delete("/restaurants/{restaurant_id}/caisse/cles/{cle_id}")
def caisse_cle_revoquer(restaurant_id: str, cle_id: str, compte_id: str = Depends(compte_actuel)):
    _exige_resto(compte_id, restaurant_id)
    if not stockage.caisse_revoquer_cle(compte_id, restaurant_id, cle_id):
        raise HTTPException(404, "Clé introuvable ou déjà révoquée.")
    return {"revoquee": True}


class CorpsWebhookCaisse(BaseModel):
    url: str = Field("", max_length=500)
    regenerer_secret: bool = False


@app.put("/restaurants/{restaurant_id}/caisse/webhook")
def caisse_webhook_maj(restaurant_id: str, corps: CorpsWebhookCaisse, compte_id: str = Depends(compte_actuel)):
    _exige_resto(compte_id, restaurant_id)
    url = corps.url.strip()
    if url:
        raison = cs.url_webhook_valide(url, _webhook_prive_autorise())
        if raison:
            raise HTTPException(422, raison)
    return stockage.caisse_enregistrer_webhook(compte_id, restaurant_id, url, corps.regenerer_secret)


@app.post("/restaurants/{restaurant_id}/caisse/webhook/test")
def caisse_webhook_test(restaurant_id: str, compte_id: str = Depends(compte_actuel)):
    _exige_resto(compte_id, restaurant_id)
    if not stockage.caisse_ping(compte_id, restaurant_id):
        raise HTTPException(409, "Configurez d'abord l'URL du webhook.")
    return {"en_file": True}
