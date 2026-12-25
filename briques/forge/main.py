"""Brique « forge » — adaptateur entre Workplace et le core Forge.

Le core Forge (FastAPI, ~28 000 lignes : agents IA, RAG, CRM, ventures…) est
riche mais monte ses routes fonctionnelles derrière `get_current_user` (Keycloak).
Cette brique l'enveloppe derrière un **contrat Workplace en français** que le Cœur
et son assistant peuvent consommer sans rien connaître de l'API interne.

Auth (S17, voie 2 tranchée en S16). L'adaptateur obtient un **token de service**
(`client_credentials`, client `forge-service`) auprès du **Keycloak d'Oria** et le
présente en `Bearer` sur chaque route protégée qu'il proxifie. Le core ne vérifie
ni l'issuer ni l'audience (multi-tenant) ⇒ tout JWT signé par le realm `oria` est
accepté. Le token est mis en cache et rafraîchi avant expiration.

Contrat exposé :
    GET  /sante        → santé agrégée (core + DB)                    [public]
    GET  /capacites    → ce que Forge sait faire                      [public]
    GET  /agents       → liste des agents Forge (preuve schéma+auth)  [auth service]

Le reste du cycle fonctionnel (lancer un agent, ingérer/chercher en RAG) s'ajoute
ici aux Chantiers 2-3 de S17, en réutilisant le même helper d'appel authentifié.

Tolérant aux pannes : `/sante` dégrade en 503 si le core est down ; les routes
authentifiées renvoient un message clair (502/503) si Keycloak ou le core manquent,
plutôt qu'une stacktrace — le Cœur doit pouvoir afficher un état honnête.
"""

import asyncio
import contextvars
import json
import os
import re
import time

import httpx
from fastapi import Body, Depends, FastAPI, HTTPException, Response

import portee

# URL du core Forge. En conteneur, on l'atteint par le DNS de compose (`forge`).
FORGE_CORE_URL = os.environ.get("FORGE_CORE_URL", "http://forge:8600").rstrip("/")

# ── Auth de service (Keycloak d'Oria) ─────────────────────────────────────────
KEYCLOAK_URL = os.environ.get("KEYCLOAK_URL", "http://host.docker.internal:8081").rstrip("/")
KEYCLOAK_REALM = os.environ.get("KEYCLOAK_REALM", "oria")
SERVICE_CLIENT_ID = os.environ.get("FORGE_SERVICE_CLIENT_ID", "forge-service")
SERVICE_SECRET = os.environ.get("FORGE_SERVICE_SECRET", "")
_TOKEN_URL = f"{KEYCLOAK_URL}/realms/{KEYCLOAK_REALM}/protocol/openid-connect/token"

CAPACITES = {
    "agents_ia": {
        "famille": "agents_ia",
        "titre": "Agents IA",
        "description": "Lancer des agents IA (raisonnement + outils) sur des tâches.",
        "disponible_sans_auth": False,
    },
    "rag": {
        "famille": "rag",
        "titre": "RAG (questions sur documents)",
        "description": "Ingérer des documents et répondre par recherche augmentée.",
        "disponible_sans_auth": False,
    },
    "vectorisation": {
        "famille": "vectorisation",
        "titre": "Vectorisation",
        "description": "Indexer des contenus en base vectorielle pour la recherche sémantique.",
        "disponible_sans_auth": False,
    },
    "facturation": {
        "famille": "facturation",
        "titre": "Facturation (devis & factures)",
        "description": "Lister, créer des devis/factures, transformer un devis en facture "
                       "et suivre l'encaissement (chiffre d'affaires, impayés).",
        "disponible_sans_auth": False,
    },
    "crm": {
        "famille": "crm",
        "titre": "CRM (prospects & pipeline commercial)",
        "description": "Suivre les prospects/clients : lister, ajouter, faire avancer dans "
                       "le pipeline (statut, valeur estimée) pour piloter la vente.",
        "disponible_sans_auth": False,
    },
    "paiement": {
        "famille": "paiement",
        "titre": "Paiement en ligne (Stripe)",
        "description": "Encaisser en ligne via Stripe : créer un lien de paiement pour un "
                       "plan, consulter l'abonnement et l'historique des paiements. La "
                       "configuration de la clé se fait hors assistant (coffre chiffré).",
        "disponible_sans_auth": False,
    },
    "relances": {
        "famille": "relances",
        "titre": "Emails & relances d'impayés",
        "description": "Envoyer une facture par email et relancer automatiquement les "
                       "factures impayées (J+7/J+15/J+30, anti-doublon). Aperçu avant envoi, "
                       "exécution et journal des relances.",
        "disponible_sans_auth": False,
    },
}

app = FastAPI(title="Forge Workplace", version="0.2.0",
              dependencies=[Depends(portee.verrou)])  # S287 : porte fermée par entreprise


# ── Propagation d'identité utilisateur (dette S20) ───────────────────────────────
# L'adaptateur s'authentifie au core avec un **token de service** (choix S16/S17). Mais
# pour les opérations scopées par utilisateur/organisation, l'identité réelle doit
# pouvoir traverser. Si l'appelant (le Cœur) fournit le JWT de l'utilisateur dans
# l'en-tête `X-Forge-User-Token`, on le **propage** au core (qui provisionne/scope par cet
# utilisateur) ; sinon on retombe sur le token de service (rétrocompatible, flux S17/S24
# inchangés). Le token voyage par requête via un ContextVar → aucune signature de route à
# modifier, et `_resoudre_pole_crm` (qui rappelle `_appel_protege`) en bénéficie aussi.
_JETON_UTILISATEUR: "contextvars.ContextVar[str | None]" = contextvars.ContextVar(
    "forge_user_token", default=None
)


@app.middleware("http")
async def _capter_jeton_utilisateur(request, call_next):
    brut = request.headers.get("X-Forge-User-Token")
    token = brut.split(" ", 1)[1] if brut and brut.lower().startswith("bearer ") else brut
    jeton = _JETON_UTILISATEUR.set(token or None)
    try:
        return await call_next(request)
    finally:
        _JETON_UTILISATEUR.reset(jeton)


async def _client(timeout: float = 15) -> httpx.AsyncClient:
    return httpx.AsyncClient(timeout=timeout)


# ── Jeton de service Keycloak (cache + refresh) ────────────────────────────────

class _ServiceAuth:
    """Obtient et met en cache un token `client_credentials`, rafraîchi avant péremption.

    Thread-safe (lock asyncio) : un seul refresh concurrent. On garde une marge de
    30 s avant l'expiration annoncée par Keycloak (`expires_in`, ~300 s).
    """

    def __init__(self) -> None:
        self._token: str | None = None
        self._exp_monotonic: float = 0.0
        self._lock = asyncio.Lock()

    @property
    def configure(self) -> bool:
        return bool(SERVICE_SECRET)

    async def token(self, client: httpx.AsyncClient) -> str:
        async with self._lock:
            if self._token and time.monotonic() < self._exp_monotonic - 30:
                return self._token
            r = await client.post(
                _TOKEN_URL,
                data={
                    "grant_type": "client_credentials",
                    "client_id": SERVICE_CLIENT_ID,
                    "client_secret": SERVICE_SECRET,
                },
            )
            r.raise_for_status()
            d = r.json()
            self._token = d["access_token"]
            self._exp_monotonic = time.monotonic() + float(d.get("expires_in", 300))
            return self._token

    def invalider(self) -> None:
        """Force un renouvellement au prochain appel : le jeton mémoïsé peut avoir été
        révoqué côté Keycloak avant sa péremption annoncée (secret changé, client
        désactivé) — `token()` ne vérifie que l'horloge, jamais l'acceptation réelle par
        le core (même trou que celui corrigé dans briques/memoire, constaté 2026-07-23)."""
        self._token = None
        self._exp_monotonic = 0.0


_auth = _ServiceAuth()


async def _appel_protege(
    client: httpx.AsyncClient, methode: str, chemin: str, **kw
) -> httpx.Response:
    """Appelle une route protégée du core en Bearer.

    Identité (dette S20) : si l'appelant a fourni le JWT de l'utilisateur
    (`X-Forge-User-Token`, capté dans le ContextVar), on le **propage** — le core scope
    alors par l'utilisateur réel. Sinon, repli sur le **token de service** (comportement
    historique S17, flux service/S24 inchangés).

    Mappe les pannes en HTTPException claires (jamais de stacktrace au Cœur) :
    - secret absent (et pas de token utilisateur) → 503 ;
    - Keycloak injoignable / refus → 502 ;
    - core injoignable → 503.
    """
    jeton_utilisateur = _JETON_UTILISATEUR.get()
    entetes_supp = kw.pop("headers", {})
    if jeton_utilisateur:
        token = jeton_utilisateur
    else:
        if not _auth.configure:
            raise HTTPException(503, "Auth de service non configurée (FORGE_SERVICE_SECRET absent).")
        try:
            token = await _auth.token(client)
        except httpx.HTTPError as e:
            raise HTTPException(502, f"Jeton de service Keycloak indisponible : {e}")
    headers = {**entetes_supp, "Authorization": f"Bearer {token}"}
    try:
        r = await client.request(methode, f"{FORGE_CORE_URL}{chemin}", headers=headers, **kw)
    except httpx.HTTPError as e:
        raise HTTPException(503, f"Core Forge injoignable : {e}")
    # Filet de retry (même motif que briques/memoire, bug constaté 2026-07-23) : un 401
    # sur le jeton de SERVICE mémoïsé peut signifier qu'il a été révoqué avant sa
    # péremption annoncée — on invalide le cache et on réessaie UNE fois avec un jeton
    # frais. Un 401 sur un jeton UTILISATEUR n'est PAS retenté : Forge n'a aucun moyen
    # d'obtenir un meilleur jeton utilisateur, seul l'appelant original peut en fournir un.
    if r.status_code == 401 and not jeton_utilisateur:
        _auth.invalider()
        try:
            token = await _auth.token(client)
        except httpx.HTTPError as e:
            raise HTTPException(502, f"Jeton de service Keycloak indisponible : {e}")
        headers = {**entetes_supp, "Authorization": f"Bearer {token}"}
        try:
            r = await client.request(methode, f"{FORGE_CORE_URL}{chemin}", headers=headers, **kw)
        except httpx.HTTPError as e:
            raise HTTPException(503, f"Core Forge injoignable : {e}")
    return r


# ── Contrat ────────────────────────────────────────────────────────────────────

@app.get("/sante", summary="Santé agrégée de Forge (core + base de données)")
async def sante():
    """OK seulement si le core Forge répond ET que sa base est saine."""
    try:
        async with await _client() as client:
            pub = await client.get(f"{FORGE_CORE_URL}/api/health")
            db = await client.get(f"{FORGE_CORE_URL}/health")
    except httpx.HTTPError as e:
        raise HTTPException(503, f"Core Forge injoignable : {e}")

    if pub.status_code >= 400:
        raise HTTPException(503, f"Core Forge en erreur (HTTP {pub.status_code})")

    db_corps = db.json() if db.status_code < 400 else {}
    degrade = bool(db_corps.get("degraded")) or db.status_code >= 400

    return {
        "statut": "degrade" if degrade else "ok",
        "service": "forge",
        "version": "0.2.0",
        "auth_service": "configurée" if _auth.configure else "absente",
        "core": {
            "version": db_corps.get("version"),
            "uptime_s": db_corps.get("uptime_seconds"),
            "dependances": db_corps.get("dependencies", []),
        },
    }


@app.get("/capacites", summary="Ce que Forge sait faire")
async def capacites():
    """Familles d'offres déclarées par Forge, avec leur disponibilité."""
    core_ok = False
    try:
        async with await _client() as client:
            r = await client.get(f"{FORGE_CORE_URL}/api/health")
            core_ok = r.status_code < 400
    except httpx.HTTPError:
        core_ok = False

    capas = list(CAPACITES.values())
    return {
        "service": "forge",
        "core_en_ligne": core_ok,
        "auth_service": "configurée" if _auth.configure else "absente",
        "total": len(capas),
        "capacites": capas,
        "note": "Le fonctionnel (agents, RAG) requiert l'auth de service — activée en S17.",
    }


@app.get("/agents", summary="Liste des agents Forge (preuve schéma + auth de service)")
async def agents():
    """Proxy authentifié de `GET /api/agents`. Preuve du Chantier 0 :

    un 200 ici signifie que le schéma DB est migré (provisioning user réussi) ET
    que le token de service est accepté par le core.
    """
    async with await _client() as client:
        r = await _appel_protege(client, "GET", "/api/agents")
    return _json_ou_erreur(r)


# ── Fonctionnel RAG + agents (S17 C2) ──────────────────────────────────────────

def _json_ou_erreur(r: httpx.Response):
    """Renvoie le JSON du core, ou mappe l'erreur en message clair (jamais brut)."""
    if r.status_code == 401:
        raise HTTPException(502, "Core Forge a refusé le token de service (401).")
    if r.status_code == 404:
        raise HTTPException(502, "Route Forge introuvable (404) — schéma/route absente ?")
    if r.status_code >= 400:
        raise HTTPException(502, f"Core Forge en erreur (HTTP {r.status_code}) : {r.text[:200]}")
    return r.json()


@app.post("/rag/ingerer", summary="Ingérer un document dans le RAG de Forge (vectorisation)")
async def rag_ingerer(corps: dict = Body(...)):
    """Proxy authentifié → `POST /api/documents/upload`. ACTION (écrit dans Forge + Qdrant).

    Entrée : ``{nom, contenu, type?}``. Le core analyse (LLM), persiste le document
    et ingère ses chunks dans Qdrant (embeddings all-minilm via la Gateway).
    """
    nom = (corps.get("nom") or "").strip()
    contenu = (corps.get("contenu") or "").strip()
    if not nom or not contenu:
        raise HTTPException(422, "Champs requis : 'nom' et 'contenu'.")
    charge = {"nom": nom, "contenu": contenu, "type": corps.get("type") or "txt"}
    async with await _client(timeout=60) as client:
        r = await _appel_protege(client, "POST", "/api/documents/upload", json=charge)
    doc = _json_ou_erreur(r)
    return {
        "ok": True,
        "id": doc.get("id"),
        "nom": doc.get("nom"),
        "taille": doc.get("taille"),
        "message": f"Document « {doc.get('nom')} » ingéré dans le RAG de Forge.",
    }


@app.get("/rag/chercher", summary="Recherche sémantique dans les documents ingérés (RAG)")
async def rag_chercher(q: str = "", seuil: float | None = None, limite: int | None = None):
    """Proxy authentifié → `GET /api/rag/search`. Lecture seule (pas de LLM, pas d'écriture)."""
    q = (q or "").strip()
    if not q:
        raise HTTPException(422, "Paramètre requis : 'q' (la question).")
    params: dict = {"q": q}
    if seuil is not None:
        params["seuil"] = seuil
    if limite is not None:
        params["limite"] = limite
    async with await _client(timeout=30) as client:
        r = await _appel_protege(client, "GET", "/api/rag/search", params=params)
    data = _json_ou_erreur(r)
    return {
        "question": data.get("query", q),
        "trouve": data.get("found", False),
        "passages": data.get("passages", ""),
    }


@app.get("/documents/chercher", summary="Recherche hybride dans les documents et la base de connaissances (S241)")
async def documents_chercher(q: str = "", limite: int = 10, sources: str | None = None):
    """Proxy authentifié → `GET /api/recherche/hybride`. Lecture seule.

    Volontairement ABSENT du manifeste : l'assistant a déjà `forge_rag_chercher` (Forge seule)
    et `chercher_documents` (toutes sources, via le Cœur) — une troisième capacité jumelle
    brouillerait son choix. `identite` dit au Cœur si la Forge a cherché pour l'utilisateur
    réel (jeton propagé) ou sous l'identité de service unique (résultats partagés)."""
    q = (q or "").strip()
    if not q:
        raise HTTPException(422, "Paramètre requis : 'q' (les termes recherchés).")
    params: dict = {"q": q, "limite": min(max(limite, 1), 50)}
    if sources:
        params["sources"] = sources
    async with await _client(timeout=20) as client:
        r = await _appel_protege(client, "GET", "/api/recherche/hybride", params=params)
    data = _json_ou_erreur(r)
    return {
        "mode": data.get("mode", "hybride"),
        "resultats": data.get("resultats", []),
        "identite": "utilisateur" if _JETON_UTILISATEUR.get() else "service",
    }


@app.post("/agent/lancer", summary="Lancer un agent IA Forge sur une tâche")
async def agent_lancer(corps: dict = Body(...)):
    """Proxy authentifié → `POST /api/agents/run`. ACTION (l'agent raisonne via la Gateway 4001).

    Entrée : ``{objectif}`` (+ ``contexte`` optionnel, concaténé à l'objectif).
    """
    objectif = (corps.get("objectif") or corps.get("task") or "").strip()
    if not objectif:
        raise HTTPException(422, "Champ requis : 'objectif'.")
    contexte = (corps.get("contexte") or "").strip()
    tache = f"{objectif}\n\nContexte :\n{contexte}" if contexte else objectif
    async with await _client(timeout=180) as client:
        r = await _appel_protege(client, "POST", "/api/agents/run", json={"task": tache})
    data = _json_ou_erreur(r)
    return {"ok": True, "reponse": data.get("result", "")}


# ── Facturation : devis, factures, encaissement (S20 C1) ────────────────────────
#
# Proxy authentifié du router `facturation` du core (numérotation auto, calcul
# HT/TVA/TTC, transformation devis→facture). Le core scope par `user_id` ; via le
# token de service, tout vit sous l'identité unique de Workplace (cf. S20 — modèle
# mono-propriétaire : pas de fuite inter-tenant car une seule identité traverse
# l'adaptateur). Contrat exposé en français, montants prêts pour l'affichage.

# Statuts de facture autorisés à l'écriture depuis Workplace (parité core Bun).
_STATUTS_FACTURE = {"brouillon", "envoyée", "payée", "annulée"}


def _relayer_refus(r: httpx.Response) -> None:
    """S288 — un refus métier du core (409/422) remonte avec sa phrase, pas enrobé en 502."""
    if r.status_code in (409, 422):
        try:
            detail = r.json().get("detail")
        except (ValueError, AttributeError):
            detail = None
        if detail:
            raise HTTPException(r.status_code, detail)


def _resume_facture(d: dict) -> dict:
    """Réduit un document core (camelCase, lignes JSON brut) à un résumé français."""
    return {
        "id": d.get("id"),
        "numero": d.get("numero"),
        "type": d.get("type"),
        "client": d.get("clientNom"),
        "statut": d.get("statut"),
        "montant_ttc": d.get("totalTtc"),
        "montant_ht": d.get("totalHt"),
        "date_emission": d.get("dateEmission") or None,
        "date_echeance": d.get("dateEcheance") or None,
        "date_paiement": d.get("datePaiement") or None,
        "pole_id": d.get("poleId") or None,
    }


@app.get("/facturation", summary="Lister les devis/factures + chiffre d'affaires (lecture)")
async def facturation_lister(type: str | None = None, statut: str | None = None,
                             venture_id: str | None = None):
    """Proxy authentifié → `GET /api/facturation`. Lecture seule.

    `type` filtre (`facture`/`devis`) ; `statut` filtre côté adaptateur (ex.
    « impayés » = factures `envoyée`). `venture_id` (S266) ne garde que les documents d'UNE
    structure et recalcule le chiffre d'affaires sur ce périmètre ; chaque document porte son
    `venture_id` (None = non rattaché à une structure). Renvoie les résumés + le CA.
    """
    params = {"type": type} if type in ("facture", "devis") else {}
    if venture_id and not _RE_ID.match(str(venture_id)):
        raise HTTPException(422, "'venture_id' invalide.")
    async with await _client(timeout=30) as client:
        r = await _appel_protege(client, "GET", "/api/facturation", params=params)
        data = _json_ou_erreur(r)
        poles = await _carte_poles(client, venture_id) if (venture_id or any(
            d.get("poleId") for d in data.get("items", []))) else {}
    docs = data.get("items", [])
    for d in docs:
        d["_venture_id"] = poles.get(d.get("poleId"))
    if venture_id:
        docs = [d for d in docs if d["_venture_id"] == venture_id]
        stats = {"caTotal": sum((d.get("totalTtc") or 0) for d in docs if d.get("statut") == "payée"),
                 "caEnAttente": sum((d.get("totalTtc") or 0) for d in docs if d.get("statut") in ("envoyée", "envoyé")),
                 "nbFactures": sum(1 for d in docs if d.get("type") == "facture"),
                 "nbDevis": sum(1 for d in docs if d.get("type") == "devis")}
    else:
        stats = data.get("stats", {})
    items = []
    for d in docs:
        resume = _resume_facture(d)
        resume["venture_id"] = d["_venture_id"]
        items.append(resume)
    if statut:
        items = [i for i in items if i["statut"] == statut]
    return {
        "total": len(items),
        "documents": items,
        "ca": {
            "encaisse": stats.get("caTotal", 0.0),
            "en_attente": stats.get("caEnAttente", 0.0),
            "nb_factures": stats.get("nbFactures", 0),
            "nb_devis": stats.get("nbDevis", 0),
        },
    }


@app.post("/facturation", summary="Créer un devis ou une facture (action)")
async def facturation_creer(corps: dict = Body(...)):
    """Proxy authentifié → `POST /api/facturation`. ACTION (écrit dans Forge).

    Entrée française : ``{client, type?, lignes:[{description, quantite?,
    prix_unitaire, tva?}], email?, tva_taux?, notes?, echeance?}``. Le core
    numérote (FACT/DEVIS-AAAA-NNNN) et calcule HT/TVA/TTC.
    """
    client_nom = (corps.get("client") or "").strip()
    lignes = corps.get("lignes") or []
    if not client_nom:
        raise HTTPException(422, "Champ requis : 'client'.")
    if not lignes:
        raise HTTPException(422, "Champ requis : 'lignes' (au moins une ligne).")
    type_ = corps.get("type") or "facture"
    if type_ not in ("facture", "devis"):
        raise HTTPException(422, "'type' doit être 'facture' ou 'devis'.")
    lignes_core = []
    for l in lignes:
        desc = (l.get("description") or "").strip()
        if not desc:
            raise HTTPException(422, "Chaque ligne doit avoir une 'description'.")
        lignes_core.append({
            "description": desc,
            "quantite": l.get("quantite", 1),
            "prixUnitaire": l.get("prix_unitaire", l.get("prixUnitaire", 0)),
            "tva": l.get("tva", corps.get("tva_taux")),
        })
    charge = {
        "type": type_,
        "clientNom": client_nom,
        "clientEmail": corps.get("email") or None,
        "clientAdresse": corps.get("adresse_client") or None,
        "lignes": lignes_core,
        "tvaTaux": corps.get("tva_taux"),  # absent : le core choisit selon la franchise
        "notes": corps.get("notes") or None,
        "dateEcheance": corps.get("echeance") or None,
    }
    async with await _client(timeout=30) as client:
        pole_id = await _structure_cible(client, corps.get("venture_id"))
        if pole_id:
            charge["poleId"] = pole_id  # le core numérote alors dans la suite de la structure
        r = await _appel_protege(client, "POST", "/api/facturation", json=charge)
    doc = _json_ou_erreur(r)
    resume = _resume_facture(doc)
    libelle = "Devis" if type_ == "devis" else "Facture"
    return {
        "ok": True,
        **resume,
        "message": f"{libelle} {doc.get('numero')} créé(e) pour {client_nom} "
                   f"({resume['montant_ttc']} € TTC).",
    }


@app.post("/facturation/{did}/statut", summary="Changer le statut d'une facture (action)")
async def facturation_statut(did: str, corps: dict = Body(...)):
    """Proxy authentifié → `PATCH /api/facturation/{id}`. ACTION (écrit dans Forge).

    Sert l'encaissement : passer une facture à `payée` (avec date de paiement)
    la fait basculer dans le CA encaissé. Statuts : brouillon, envoyée, payée, annulée.
    """
    statut = (corps.get("statut") or "").strip()
    if statut not in _STATUTS_FACTURE:
        raise HTTPException(422, f"'statut' doit être l'un de : {', '.join(sorted(_STATUTS_FACTURE))}.")
    charge: dict = {"statut": statut}
    if statut == "payée":
        charge["datePaiement"] = corps.get("date_paiement") or time.strftime("%Y-%m-%d")
    async with await _client(timeout=30) as client:
        r = await _appel_protege(client, "PATCH", f"/api/facturation/{did}", json=charge)
    _relayer_refus(r)
    doc = _json_ou_erreur(r)
    if not doc:
        raise HTTPException(404, "Facture introuvable.")
    return {"ok": True, **_resume_facture(doc),
            "message": f"Document {doc.get('numero')} passé au statut « {statut} »."}


@app.post("/facturation/{did}/transformer", summary="Transformer un devis en facture (action)")
async def facturation_transformer(did: str):
    """Proxy authentifié → `POST /api/facturation/{id}/transformer`. ACTION.

    Crée une facture (brouillon) à partir d'un devis et marque le devis comme transformé.
    """
    async with await _client(timeout=30) as client:
        r = await _appel_protege(client, "POST", f"/api/facturation/{did}/transformer")
    doc = _json_ou_erreur(r)
    return {"ok": True, **_resume_facture(doc),
            "message": f"Devis transformé en facture {doc.get('numero')}."}


# ── CRM : prospects & pipeline commercial (S20 C2) ──────────────────────────────
#
# Le router CRM du core scope les leads par `pole_id` **et** `user_id`. Workplace
# étant mono-entreprise, on masque le cérémonial venture→pôle : l'adaptateur résout
# (et amorce paresseusement, une seule fois) un pôle commercial par défaut, puis
# expose un contrat simple « prospects ». Même modèle d'identité que la facturation
# (token de service unique ⇒ une seule identité Forge — cf. S20, dette d'identité).

# Pôle commercial résolu une fois puis mémorisé (durée de vie du process adaptateur).
_pole_crm_cache: str | None = None


async def _resoudre_pole_crm(client: httpx.AsyncClient, venture_id: str | None = None) -> str:
    """Renvoie l'id d'un pôle commercial.

    Deux modes (S230) :
    - `venture_id` fourni : résout le pôle de CETTE venture précisément
      (`/api/ventures/{id}/poles`, préfère *sales* sinon le 1er). JAMAIS mis en cache
      globalement — deux ventures ne doivent pas se partager une réponse mémoïsée.
    - `venture_id` absent : comportement S169 inchangé — mono-entreprise, un seul pôle
      commercial par défaut, amorcé si besoin, mémorisé pour la durée de vie du process.
    """
    if venture_id:
        poles = _json_ou_erreur(
            await _appel_protege(client, "GET", f"/api/ventures/{venture_id}/poles"))
        pole = next((p for p in (poles or []) if p.get("type") == "sales"), None) \
            or ((poles or [])[0] if poles else None)
        if not pole or not pole.get("id"):
            raise HTTPException(502, f"Impossible de résoudre un pôle commercial pour "
                                     f"la venture {venture_id}.")
        return pole["id"]

    global _pole_crm_cache
    if _pole_crm_cache:
        return _pole_crm_cache
    ventures = _json_ou_erreur(await _appel_protege(client, "GET", "/api/ventures"))
    if not ventures:
        _json_ou_erreur(await _appel_protege(
            client, "POST", "/api/ventures",
            json={"nom": "Workplace", "type": "own", "description": "Espace commercial Workplace"}))
        ventures = _json_ou_erreur(await _appel_protege(client, "GET", "/api/ventures"))
    vid = ventures[0].get("id") if ventures else None
    if not vid:
        raise HTTPException(502, "Impossible de résoudre une venture commerciale dans Forge.")
    poles = _json_ou_erreur(await _appel_protege(client, "GET", f"/api/ventures/{vid}/poles"))
    pole = next((p for p in poles if p.get("type") == "sales"), None) or (poles[0] if poles else None)
    if not pole or not pole.get("id"):
        raise HTTPException(502, "Impossible de résoudre un pôle commercial dans Forge.")
    _pole_crm_cache = pole["id"]
    return _pole_crm_cache


async def _carte_poles(client: httpx.AsyncClient, venture_id: str | None = None) -> dict:
    """{id de pôle: id de venture}, bâtie par `GET /api/ventures/{id}/poles` pour chaque structure.

    `GET /api/poles` NE convient PAS : il est filtré par propriétaire/organisation de
    l'identité appelante, donc vide (ou partiel) avec le jeton de service — constaté LIVE
    (S266) : la liste des factures d'une structure ressortait vide."""
    try:
        ventures = _json_ou_erreur(await _appel_protege(client, "GET", "/api/ventures"))
    except HTTPException:
        return {}
    carte: dict = {}
    for v in ventures if isinstance(ventures, list) else []:
        if venture_id and v.get("id") != venture_id:
            continue
        try:
            poles = _json_ou_erreur(await _appel_protege(client, "GET", f"/api/ventures/{v['id']}/poles"))
        except (HTTPException, KeyError):
            continue
        for p in poles if isinstance(poles, list) else []:
            carte[p.get("id")] = v["id"]
    return carte


_RE_ID = re.compile(r"^[\w-]{1,64}$")


async def _structure_cible(client: httpx.AsyncClient, venture_id: str | None) -> str | None:
    """S266 — plusieurs structures. Renvoie l'id du pôle commercial de la structure visée.

    • `venture_id` fourni → son pôle (créances et prospects rangés dans SA structure) ;
    • absent et UNE seule structure (ou liste illisible) → None : comportement historique ;
    • absent et PLUSIEURS structures → 422. On refuse de deviner : une facture ou un prospect
      rangé dans la mauvaise entité, c'est une numérotation et une comptabilité faussées."""
    if venture_id:
        if not _RE_ID.match(str(venture_id)):
            raise HTTPException(422, "'venture_id' invalide.")
        return await _resoudre_pole_crm(client, venture_id)
    try:
        ventures = _json_ou_erreur(await _appel_protege(client, "GET", "/api/ventures"))
    except HTTPException:
        return None
    if isinstance(ventures, list) and len(ventures) > 1:
        noms = ", ".join(f"« {v.get('nom')} »" for v in ventures[:6])
        raise HTTPException(422, f"Tu gères plusieurs structures ({noms}) : précise `venture_id` "
                                 "(liste : forge_ventures_lister).")
    return None


_CHAMPS_LEAD = ("nom", "email", "telephone", "entreprise", "statut", "valeur", "notes")


_PREFIXE_NOM_LOGEMENT = "Occupant — "


def _adresse_depuis_nom(nom: str | None) -> str | None:
    """L'adresse encodée dans le `nom` d'un lead logement, ou None si ce n'en est pas un.

    `adresse` n'existe pas en colonne dédiée côté core (schéma du monolithe `forge/`,
    hors périmètre) : un lead logement encode toujours son adresse dans `nom`, au format
    fixe `_PREFIXE_NOM_LOGEMENT + adresse` (voir `_prospect_vers_lead`). C'est donc la
    SEULE façon de relire l'adresse d'un lead déjà en base — d'où les deux appelants :
    `_resume_lead` (l'exposer à `forge_crm_lister`) et `_signatures` (dé-doublonner).
    """
    if nom and nom.startswith(_PREFIXE_NOM_LOGEMENT):
        return nom[len(_PREFIXE_NOM_LOGEMENT):]
    return None


def _resume_lead(d: dict) -> dict:
    """Réduit un lead core (camelCase) à un résumé français. `adresse` est ré-extraite du
    `nom` pour un lead logement (cf. `_adresse_depuis_nom`), pour que `forge_crm_lister`
    puisse alimenter le démarchage postal (route `mail` `preparer`, qui en a besoin)."""
    nom = d.get("nom")
    adresse = _adresse_depuis_nom(nom)
    return {
        "id": d.get("id"),
        "nom": nom,
        "entreprise": d.get("entreprise") or None,
        "email": d.get("email") or None,
        "telephone": d.get("telephone") or None,
        "statut": d.get("statut"),
        "valeur": d.get("valeur"),
        "notes": d.get("notes") or None,
        "adresse": adresse,
    }


@app.get("/crm", summary="Lister les prospects + pipeline commercial (lecture)")
async def crm_lister(statut: str | None = None, venture_id: str | None = None):
    """Proxy authentifié → `GET /api/poles/{pole}/crm`. Lecture seule.

    Renvoie les prospects (filtrés par `statut` si fourni) et un récapitulatif de
    pipeline : valeur totale estimée + ventilation par statut (nombre et valeur).
    """
    async with await _client(timeout=30) as client:
        pole_id = await _structure_cible(client, venture_id) or await _resoudre_pole_crm(client)
        params = {"statut": statut} if statut else {}
        r = await _appel_protege(client, "GET", f"/api/poles/{pole_id}/crm", params=params)
    leads = _json_ou_erreur(r)
    items = [_resume_lead(l) for l in leads]
    par_statut: dict = {}
    for l in items:
        cell = par_statut.setdefault(l["statut"], {"nombre": 0, "valeur": 0})
        cell["nombre"] += 1
        cell["valeur"] += l["valeur"] or 0
    return {
        "total": len(items),
        "prospects": items,
        "pipeline": {
            "valeur_totale": sum((l["valeur"] or 0) for l in items),
            "par_statut": par_statut,
        },
    }


@app.post("/crm", summary="Ajouter un prospect (action)")
async def crm_creer(corps: dict = Body(...)):
    """Proxy authentifié → `POST /api/poles/{pole}/crm`. ACTION (écrit dans Forge).

    Entrée : ``{nom, entreprise?, email?, telephone?, statut?, valeur?, notes?}``.
    `statut` libre (défaut « prospect ») ; `valeur` = montant estimé de l'affaire (€).
    """
    nom = (corps.get("nom") or "").strip()
    if not nom:
        raise HTTPException(422, "Champ requis : 'nom'.")
    charge = {k: corps[k] for k in _CHAMPS_LEAD if corps.get(k) is not None}
    charge["nom"] = nom
    async with await _client(timeout=30) as client:
        pole_id = await _structure_cible(client, corps.get("venture_id")) or await _resoudre_pole_crm(client)
        r = await _appel_protege(client, "POST", f"/api/poles/{pole_id}/crm", json=charge)
    lead = _json_ou_erreur(r)
    return {"ok": True, **_resume_lead(lead),
            "message": f"Prospect « {nom} » ajouté (statut : {lead.get('statut')})."}


# ── Import en lot depuis la prospection geo (S169) ──────────────────────────────
# NB : cette route STATIQUE doit être déclarée AVANT « /crm/{lead_id} » — sinon FastAPI
# (qui matche par ordre de déclaration) capterait « /crm/import-lot » comme un lead_id.
def _norm(s: str | None) -> str:
    return (s or "").strip().lower()


def _signatures(lead: dict) -> set[str]:
    """Empreintes de dé-doublonnage d'un prospect : l'email (fort), le nom d'entreprise
    (repli B2B), ou l'adresse (repli B2C — un logement n'a ni email ni entreprise).
    Deux prospects qui partagent l'une de ces empreintes sont considérés identiques —
    l'import est ainsi ré-exécutable sans empiler des doublons.

    Appelée sur les DEUX formes : le prospect entrant (qui porte `adresse` en clair) ET
    le lead DÉJÀ en base (qui ne l'a que dans son `nom`, faute de colonne dédiée côté
    core). Sans le repli `_adresse_depuis_nom`, ces deux formes n'ont aucune empreinte
    commune (`adr:…` d'un côté, `ent:occupant — …` de l'autre) : un lot ré-importé ne
    croiserait jamais les leads logement déjà créés, et l'orchestration horaire de
    `veille-prospection` recréerait tout le lot à chaque passage."""
    sigs: set[str] = set()
    if lead.get("email"):
        sigs.add("email:" + _norm(lead["email"]))
    ent = lead.get("entreprise") or lead.get("nom")
    if ent:
        sigs.add("ent:" + _norm(ent))
    adresse = lead.get("adresse") or _adresse_depuis_nom(lead.get("nom"))
    if adresse:
        sigs.add("adr:" + _norm(adresse))
    return sigs


def _prospect_vers_lead(p: dict, statut: str) -> dict:
    """Traduit un prospect enrichi (geo_prospecter_lot) en lead CRM. Deux formes : un
    prospect ENTREPRISE (nom/entreprise, infos site/NAF/SIREN dans les notes) ou un
    prospect LOGEMENT (adresse, jamais de nom de personne — contrainte légale, fichiers
    fonciers inaccessibles à une entreprise commerciale). Le nom d'un lead logement est
    TOUJOURS « Occupant — {adresse} », jamais un nom trouvé ailleurs."""
    adresse = (p.get("adresse") or "").strip()
    if adresse and not p.get("entreprise"):
        notes = [f"Adresse : {adresse}"]
        if p.get("commune"):
            notes.append(f"Commune : {p['commune']}")
        if p.get("code_postal"):
            notes.append(f"Code postal : {p['code_postal']}")
        if p.get("grade_dpe"):
            notes.append(f"Grade DPE : {p['grade_dpe']}")
        if p.get("surface_m2") is not None:
            notes.append(f"Surface : {p['surface_m2']} m²")
        if p.get("periode_construction"):
            notes.append(f"Période de construction : {p['periode_construction']}")
        if p.get("ref_externe"):
            notes.append(f"DPE : {p['ref_externe']}")
        notes.append("Importé depuis la veille geo (logement)")
        if p.get("zone_nom"):
            notes.append(f"Zone : {p['zone_nom']}")
        # La constante, pas le littéral : `_adresse_depuis_nom` la relit pour ré-extraire
        # l'adresse — un préfixe écrit en dur ici casserait silencieusement les DEUX
        # lecteurs (exposition à `forge_crm_lister` et dé-doublonnage au ré-import).
        return {"nom": f"{_PREFIXE_NOM_LOGEMENT}{adresse}", "statut": statut,
                "notes": " · ".join(notes)}
    ent = (p.get("entreprise") or p.get("nom") or "").strip()
    notes = []
    if p.get("site"):
        notes.append(f"Site : {p['site']}")
    if p.get("naf"):
        notes.append(f"NAF : {p['naf']}")
    if p.get("commune"):
        notes.append(f"Commune : {p['commune']}")
    if p.get("ref_externe"):
        notes.append(f"SIREN : {p['ref_externe']}")
    notes.append("Importé depuis la veille geo")
    if (p.get("notes") or "").strip():
        notes.append(p["notes"].strip())
    if p.get("zone_nom"):
        notes.append(f"Zone : {p['zone_nom']}")
    charge = {"nom": (p.get("nom") or ent), "entreprise": ent,
              "email": p.get("email"), "telephone": p.get("telephone"),
              "statut": statut, "notes": " · ".join(notes)}
    return {k: v for k, v in charge.items() if v is not None}


@app.post("/crm/import-lot", summary="Importer une liste de prospects dans le CRM (action)")
async def crm_importer_lot(corps: dict = Body(...)):
    """Verse EN LOT des prospects (issus de la veille geo, `geo_prospecter_lot`) dans le
    CRM. ACTION (écrit dans Forge). Dé-doublonne contre les prospects DÉJÀ présents et à
    l'intérieur du lot lui-même (par email, sinon par nom d'entreprise) ⇒ ré-exécutable
    sans créer de doublons. `statut` par défaut « à contacter » (première étape du
    pipeline de démarchage).

    Entrée : ``{prospects: [{nom|entreprise, email?, telephone?, site?, naf?, commune?,
    ref_externe?, notes?}], statut?}``.
    """
    prospects = corps.get("prospects")
    if not isinstance(prospects, list) or not prospects:
        raise HTTPException(422, "Champ requis : 'prospects' (liste non vide).")
    statut = (corps.get("statut") or "à contacter").strip() or "à contacter"
    venture_id = corps.get("venture_id")
    async with await _client(timeout=60) as client:
        pole_id = await _resoudre_pole_crm(client, venture_id)
        existants = _json_ou_erreur(
            await _appel_protege(client, "GET", f"/api/poles/{pole_id}/crm")) or []
        vus: set[str] = set()
        for lead in existants:
            vus |= _signatures(lead)
        crees, doublons, ignores = [], 0, 0
        for p in prospects:
            if not isinstance(p, dict):
                ignores += 1
                continue
            if not (p.get("nom") or p.get("entreprise") or (p.get("adresse") or "").strip()):
                ignores += 1                       # rien pour nommer le prospect
                continue
            sigs = _signatures(p)
            if sigs & vus:
                doublons += 1                      # déjà au CRM ou déjà vu dans ce lot
                continue
            lead = _json_ou_erreur(await _appel_protege(
                client, "POST", f"/api/poles/{pole_id}/crm",
                json=_prospect_vers_lead(p, statut)))
            crees.append(_resume_lead(lead))
            vus |= sigs
    return {"ok": True, "crees": len(crees), "doublons": doublons, "ignores": ignores,
            "statut": statut, "prospects": crees,
            "message": f"{len(crees)} prospect(s) ajouté(s) au CRM (statut « {statut} »), "
                       f"{doublons} doublon(s) ignoré(s)."}


@app.post("/crm/{lead_id}", summary="Mettre à jour un prospect / le faire avancer (action)")
async def crm_modifier(lead_id: str, corps: dict = Body(...)):
    """Proxy authentifié → `PATCH /api/crm/{id}`. ACTION (écrit dans Forge).

    Sert à faire avancer une affaire dans le pipeline (changer `statut`, ajuster
    `valeur`) ou corriger les coordonnées. Ne passe que les champs à changer.
    """
    champs = {k: corps[k] for k in _CHAMPS_LEAD if corps.get(k) is not None}
    if not champs:
        raise HTTPException(422, f"Au moins un champ à modifier parmi : {', '.join(_CHAMPS_LEAD)}.")
    async with await _client(timeout=30) as client:
        r = await _appel_protege(client, "PATCH", f"/api/crm/{lead_id}", json=champs)
    lead = _json_ou_erreur(r)
    if not lead:
        raise HTTPException(404, "Prospect introuvable.")
    return {"ok": True, **_resume_lead(lead),
            "message": f"Prospect « {lead.get('nom')} » mis à jour (statut : {lead.get('statut')})."}


@app.delete("/crm/{lead_id}", summary="Supprimer un prospect (action)")
async def crm_supprimer(lead_id: str):
    """Proxy authentifié → `DELETE /api/crm/{id}`. ACTION (écrit dans Forge).

    Sert notamment à la **révocation/purge** d'un partage consenti (pont app→CRM,
    S24) : on retire du CRM du cabinet un prospect remonté depuis une app livrée.
    """
    async with await _client(timeout=30) as client:
        r = await _appel_protege(client, "DELETE", f"/api/crm/{lead_id}")
    _json_ou_erreur(r)
    return {"ok": True, "message": "Prospect supprimé du CRM."}


# ── Paiement : encaissement en ligne via Stripe (S21) ───────────────────────────
#
# Proxy authentifié du router `stripe` du core (checkout RÉEL via SDK, webhook signé).
# La clé secrète vit dans le coffre chiffré de Forge (jamais via l'assistant). Contrat
# exposé en français : constater l'état (réel/mock), créer un lien de paiement, lire
# l'abonnement et l'historique. Même identité de service unique que facturation/crm.

# Plans payants exposés au lien de paiement (parité core).
_PLANS_PAIEMENT = {"starter", "pro", "enterprise"}


@app.get("/paiement/etat", summary="Stripe est-il réellement configuré ? (lecture)")
async def paiement_etat():
    """Proxy authentifié → `GET /api/stripe/etat`. Lecture seule.

    Dit honnêtement si l'encaissement est **réel** (clé test/live) ou **simulé**
    (mode mock). Ne renvoie jamais la clé, seulement un indice masqué.
    """
    async with await _client(timeout=15) as client:
        r = await _appel_protege(client, "GET", "/api/stripe/etat")
    return _json_ou_erreur(r)


@app.get("/paiement/plans", summary="Plans d'abonnement et tarifs (lecture)")
async def paiement_plans():
    """Proxy authentifié → `GET /api/stripe/plans`. Lecture seule."""
    async with await _client(timeout=15) as client:
        r = await _appel_protege(client, "GET", "/api/stripe/plans")
    return _json_ou_erreur(r)


@app.get("/paiement/abonnement", summary="Abonnement courant (lecture)")
async def paiement_abonnement():
    """Proxy authentifié → `GET /api/stripe/abonnement`. Lecture seule."""
    async with await _client(timeout=15) as client:
        r = await _appel_protege(client, "GET", "/api/stripe/abonnement")
    return _json_ou_erreur(r)


@app.get("/paiement/paiements", summary="Historique des paiements (lecture)")
async def paiement_historique():
    """Proxy authentifié → `GET /api/stripe/payments`. Lecture seule."""
    async with await _client(timeout=15) as client:
        r = await _appel_protege(client, "GET", "/api/stripe/payments")
    paiements = _json_ou_erreur(r)
    return {"total": len(paiements) if isinstance(paiements, list) else 0, "paiements": paiements}


@app.post("/paiement/lien", summary="Créer un lien de paiement Stripe pour un plan (action)")
async def paiement_lien(corps: dict = Body(...)):
    """Proxy authentifié → `POST /api/stripe/checkout`. ACTION (crée une session Stripe).

    Entrée : ``{plan: 'starter'|'pro'|'enterprise'}``. Renvoie le lien de paiement
    (réel si Stripe est configuré, sinon un lien simulé clairement marqué `mock`).
    """
    plan = (corps.get("plan") or "").strip()
    if plan not in _PLANS_PAIEMENT:
        raise HTTPException(422, f"'plan' doit être l'un de : {', '.join(sorted(_PLANS_PAIEMENT))}.")
    async with await _client(timeout=30) as client:
        r = await _appel_protege(client, "POST", "/api/stripe/checkout", json={"plan": plan})
    data = _json_ou_erreur(r)
    mode = data.get("mode", "inconnu")
    lien = data.get("checkoutUrl")
    suffixe = " (simulé — Stripe non configuré)" if mode == "mock" else ""
    return {
        "ok": True,
        "mode": mode,
        "plan": plan,
        "lien_paiement": lien,
        "session_id": data.get("sessionId"),
        "message": f"Lien de paiement pour le plan « {plan} »{suffixe} : {lien}",
    }


# ── Relances : emails de recouvrement des impayés (S22) ─────────────────────────
#
# Proxy authentifié du router `relances` du core (envoi de facture par email + moteur
# de relances J+7/15/30, anti-doublon). Même identité de service que facturation/crm.


def _params_structure(venture_id: str | None) -> dict:
    """`?ventureId=` vers le core quand les relances sont limitées à une structure (S287)."""
    if not venture_id:
        return {}
    if not _RE_ID.match(str(venture_id)):
        raise HTTPException(422, "'venture_id' invalide.")
    return {"params": {"ventureId": venture_id}}


@app.get("/relances/apercu", summary="Aperçu des relances dues (dry-run, lecture)")
async def relances_apercu(venture_id: str | None = None):
    """Proxy authentifié → `GET /api/relances/impayes/apercu`. N'envoie rien."""
    async with await _client(timeout=30) as client:
        r = await _appel_protege(client, "GET", "/api/relances/impayes/apercu",
                                 **_params_structure(venture_id))
    return _json_ou_erreur(r)


@app.post("/relances/executer", summary="Lancer les relances d'impayés dues (action)")
async def relances_executer(venture_id: str | None = None):
    """Proxy authentifié → `POST /api/relances/impayes/executer`. ACTION (envoie des emails)."""
    async with await _client(timeout=60) as client:
        r = await _appel_protege(client, "POST", "/api/relances/impayes/executer",
                                 **_params_structure(venture_id))
    data = _json_ou_erreur(r)
    nb = data.get("nb_envoyees", 0)
    return {"ok": True, **data,
            "message": f"{nb} relance(s) envoyée(s) pour {data.get('montant_relance', 0)} € d'impayés."}


@app.get("/relances/journal", summary="Historique des relances envoyées (lecture)")
async def relances_journal(venture_id: str | None = None):
    """Proxy authentifié → `GET /api/relances/journal`. Lecture seule."""
    async with await _client(timeout=30) as client:
        r = await _appel_protege(client, "GET", "/api/relances/journal",
                                 **_params_structure(venture_id))
    return _json_ou_erreur(r)


# ── Entretien guidé d'audit d'entreprise (S228) ─────────────────────────────────
#
# Les capacités `forge_entretien_demarrer` / `forge_entretien_repondre` du manifeste
# sont routées par le dispatch DYNAMIQUE du Cœur, qui appelle
# `{base_brique_forge}{chemin}` — c'est-à-dire CET adaptateur (port 5700), pas le core.
# Sans ces deux routes, les deux capacités sont mortes (404 systématique) : c'est
# exactement ce que la revue finale S228 a constaté (Finding C1a), et ce que le filet
# repo-wide `tests/test_contrat_capacites.py` interdit depuis S210.
#
# Proxys volontairement fins : le core expose déjà le même contrat de champs que le
# manifeste déclare (`id` en chemin, `message` dans le corps) — aucun reshaping
# français n'est nécessaire ici, contrairement à /facturation ou /crm.
#
# L'identité réelle du dirigeant traverse via `_appel_protege` (en-tête
# `X-Forge-User-Token` capté par le middleware) : indispensable, car le core scope
# l'entretien sur `Ventures.owner_id == user.sub`.

@app.post("/ventures/{vid}/entretien/demarrer",
          summary="Démarre ou reprend l'entretien guidé d'audit d'une venture (action)")
async def entretien_demarrer(vid: str):
    """Proxy authentifié → `POST /api/ventures/{id}/entretien/demarrer`. ACTION."""
    async with await _client(timeout=30) as client:
        r = await _appel_protege(client, "POST", f"/api/ventures/{vid}/entretien/demarrer")
    return _json_ou_erreur(r)


@app.post("/ventures/{vid}/entretien/repondre",
          summary="Fait avancer l'entretien guidé d'une venture d'un tour (action)")
async def entretien_repondre(vid: str, corps: dict = Body(...)):
    """Proxy authentifié → `POST /api/ventures/{id}/entretien/repondre`. ACTION.

    Entrée : ``{message}`` — la réponse du dirigeant à traiter, transmise telle quelle.
    """
    async with await _client(timeout=30) as client:
        r = await _appel_protege(client, "POST", f"/api/ventures/{vid}/entretien/repondre",
                                 json=corps)
    return _json_ou_erreur(r)


# ── Lecture/écriture directe d'une venture (S230) ────────────────────────────────
#
# Internes : appelées par le mappeur best-effort de la brique `connecteurs` après une
# sync réussie (résoudre l'audit_id d'un dossier client, patcher profil_entreprise.clients
# avec les prospects importés). PAS de capacité manifeste — comme `POST /sources` côté
# connecteurs, lire/écrire une venture arbitraire par id n'est pas une action assistant.
#
# Aucune identité utilisateur à propager ici (le mappeur tourne en tâche de fond, sans
# session Cœur) : `_appel_protege` retombe sur le jeton de service, que le core reconnaît
# désormais pour ces deux routes (S230, cf. forge/core/app/routers/ventures.py).

@app.get("/ventures/{vid}", summary="Lire une venture par id (interne, hors assistant)")
async def venture_lire(vid: str):
    """Proxy service → `GET /api/ventures/{id}`."""
    async with await _client(timeout=15) as client:
        r = await _appel_protege(client, "GET", f"/api/ventures/{vid}")
    return _json_ou_erreur(r)


@app.patch("/ventures/{vid}", summary="Patcher une venture par id (interne, hors assistant)")
async def venture_patcher(vid: str, corps: dict = Body(...)):
    """Proxy service → `PATCH /api/ventures/{id}`. Corps transmis tel quel (mêmes noms
    de champs que le core, cf. `UpdateVenture`)."""
    async with await _client(timeout=15) as client:
        r = await _appel_protege(client, "PATCH", f"/api/ventures/{vid}", json=corps)
    return _json_ou_erreur(r)


@app.post("/facturation/{did}/envoyer", summary="Envoyer une facture au client par email (action)")
async def facturation_envoyer(did: str):
    """Proxy authentifié → `POST /api/facturation/{id}/envoyer`. ACTION (email + statut envoyée)."""
    async with await _client(timeout=30) as client:
        r = await _appel_protege(client, "POST", f"/api/facturation/{did}/envoyer")
    doc = _json_ou_erreur(r)
    return {"ok": True, "message": f"Facture envoyée à {doc.get('envoye_a')}.", **doc}


# ── S265 — l'assistant gère Forge de A à Z : agents, documents, factures (gestion) ──
#
# Complète les capacités existantes avec ce qui manquait pour une gestion complète :
# cycle de vie des agents (définitions), bibliothèque de documents (lister/lire/supprimer),
# détail/modification/suppression d'une facture. Mêmes conventions que plus haut : proxy
# fin vers le core, identité réelle propagée si fournie, erreurs claires. Les suppressions
# sont déclarées `sensibilite: destructif` dans le manifeste (approbation Telegram, S245).

_CHAMPS_AGENT = ("nom", "description", "instructions", "niveau", "statut")
_NIVEAUX_AGENT = {"local", "medium", "api"}
_STATUTS_AGENT = {"draft", "active", "archived"}


def _resume_agent(a: dict) -> dict:
    return {
        "id": a.get("id"),
        "nom": a.get("nom"),
        "description": a.get("description"),
        "niveau": a.get("niveau"),
        "statut": a.get("statut"),
        "instructions": a.get("instructions"),
    }


@app.get("/agents/modeles", summary="Modèles d'agents prêts à l'emploi (lecture)")
async def agents_modeles():
    """Proxy authentifié → `GET /api/agent-factory/templates`. Lecture seule."""
    async with await _client(timeout=15) as client:
        r = await _appel_protege(client, "GET", "/api/agent-factory/templates")
    data = _json_ou_erreur(r)
    return {"total": len(data), "modeles": data}


@app.get("/agents/definitions", summary="Lister les définitions d'agents (lecture)")
async def agents_definitions_lister(statut: str | None = None, niveau: str | None = None):
    """Proxy authentifié → `GET /api/agent-factory`. Lecture seule."""
    params = {k: v for k, v in (("statut", statut), ("niveau", niveau)) if v}
    async with await _client(timeout=15) as client:
        r = await _appel_protege(client, "GET", "/api/agent-factory", params=params)
    data = _json_ou_erreur(r)
    items = [_resume_agent(a) for a in data.get("items", [])]
    return {"total": len(items), "agents": items, "stats": data.get("stats", {})}


@app.get("/agents/definitions/{agent_id}", summary="Détail d'une définition d'agent (lecture)")
async def agents_definitions_lire(agent_id: str):
    async with await _client(timeout=15) as client:
        r = await _appel_protege(client, "GET", f"/api/agent-factory/{agent_id}")
    if r.status_code == 404:
        raise HTTPException(404, "Agent introuvable.")
    return _resume_agent(_json_ou_erreur(r))


def _valider_agent(corps: dict) -> None:
    if corps.get("niveau") is not None and corps["niveau"] not in _NIVEAUX_AGENT:
        raise HTTPException(422, f"'niveau' doit être l'un de : {', '.join(sorted(_NIVEAUX_AGENT))}.")
    if corps.get("statut") is not None and corps["statut"] not in _STATUTS_AGENT:
        raise HTTPException(422, f"'statut' doit être l'un de : {', '.join(sorted(_STATUTS_AGENT))}.")


@app.post("/agents/definitions", summary="Créer un agent (action)")
async def agents_definitions_creer(corps: dict = Body(...)):
    """Proxy authentifié → `POST /api/agent-factory`. ACTION. L'agent naît en `draft`."""
    nom = (corps.get("nom") or "").strip()
    if not nom:
        raise HTTPException(422, "Champ requis : 'nom'.")
    _valider_agent(corps)
    charge = {"nom": nom}
    for k in ("description", "instructions", "niveau"):
        if corps.get(k) is not None:
            charge[k] = corps[k]
    async with await _client(timeout=15) as client:
        r = await _appel_protege(client, "POST", "/api/agent-factory", json=charge)
        a = _json_ou_erreur(r)
        # Statut demandé à la création (ex. « crée-le directement actif ») : le core crée
        # toujours en draft, on enchaîne donc un patch.
        if corps.get("statut") and corps["statut"] != "draft":
            r2 = await _appel_protege(client, "PATCH", f"/api/agent-factory/{a['id']}",
                                      json={"statut": corps["statut"]})
            a = _json_ou_erreur(r2) or a
    return {"ok": True, **_resume_agent(a), "message": f"Agent « {a.get('nom')} » créé ({a.get('statut')})."}


@app.post("/agents/definitions/{agent_id}", summary="Modifier un agent (action)")
async def agents_definitions_modifier(agent_id: str, corps: dict = Body(...)):
    """Proxy authentifié → `PATCH /api/agent-factory/{id}`. ACTION. Ne passe que les champs à changer."""
    _valider_agent(corps)
    champs = {k: corps[k] for k in _CHAMPS_AGENT if corps.get(k) is not None}
    if not champs:
        raise HTTPException(422, f"Au moins un champ à modifier parmi : {', '.join(_CHAMPS_AGENT)}.")
    async with await _client(timeout=15) as client:
        r = await _appel_protege(client, "PATCH", f"/api/agent-factory/{agent_id}", json=champs)
    a = _json_ou_erreur(r)
    if not a:
        raise HTTPException(404, "Agent introuvable.")
    return {"ok": True, **_resume_agent(a), "message": f"Agent « {a.get('nom')} » mis à jour."}


@app.delete("/agents/definitions/{agent_id}", summary="Supprimer un agent (action destructive)")
async def agents_definitions_supprimer(agent_id: str):
    """Proxy authentifié → `DELETE /api/agent-factory/{id}`. ACTION destructive (irréversible)."""
    async with await _client(timeout=15) as client:
        r = await _appel_protege(client, "DELETE", f"/api/agent-factory/{agent_id}")
    _json_ou_erreur(r)
    return {"ok": True, "message": "Agent supprimé."}


# ── Documents (bibliothèque RAG) ─────────────────────────────────────────────────

@app.get("/documents", summary="Lister les documents ingérés (lecture)")
async def documents_lister():
    """Proxy authentifié → `GET /api/documents`. Lecture seule."""
    async with await _client(timeout=20) as client:
        r = await _appel_protege(client, "GET", "/api/documents")
    docs = _json_ou_erreur(r)
    return {"total": len(docs) if isinstance(docs, list) else 0, "documents": docs}


@app.get("/documents/{doc_id}", summary="Lire un document ingéré (lecture)")
async def documents_lire(doc_id: str):
    """Proxy authentifié → `GET /api/documents/{id}`. Lecture seule."""
    async with await _client(timeout=20) as client:
        r = await _appel_protege(client, "GET", f"/api/documents/{doc_id}")
    if r.status_code == 404:
        raise HTTPException(404, "Document introuvable.")
    return _json_ou_erreur(r)


@app.delete("/documents/{doc_id}", summary="Supprimer un document ingéré (action destructive)")
async def documents_supprimer(doc_id: str):
    """Proxy authentifié → `DELETE /api/documents/{id}`. ACTION destructive : retire aussi
    ses passages de la base vectorielle."""
    async with await _client(timeout=20) as client:
        r = await _appel_protege(client, "DELETE", f"/api/documents/{doc_id}")
    _json_ou_erreur(r)
    return {"ok": True, "message": "Document supprimé de Forge."}


# ── Facturation : gestion fine d'un document ─────────────────────────────────────

@app.get("/facturation/{did}", summary="Détail d'un devis/facture (lecture)")
async def facturation_lire(did: str):
    """Proxy authentifié → `GET /api/facturation/{id}`. Lecture seule (lignes comprises).
    Pour un document rattaché à une structure : son `venture_id` et son identité d'émetteur."""
    async with await _client(timeout=20) as client:
        r = await _appel_protege(client, "GET", f"/api/facturation/{did}")
        if r.status_code == 404:
            raise HTTPException(404, "Document introuvable.")
        d = _json_ou_erreur(r)
        structure = None
        if d.get("poleId"):
            vid = (await _carte_poles(client)).get(d["poleId"])
            if vid:
                try:
                    structure = await _identite_structure(client, vid)
                except HTTPException:
                    structure = None
    return {**_resume_facture(d), "email": d.get("clientEmail"), "notes": d.get("notes"),
            "client_adresse": d.get("clientAdresse"), "tva_taux": d.get("tvaRaux"),
            "conditions": d.get("conditions"), "lignes": d.get("lignes"),
            "venture_id": structure["venture_id"] if structure else None,
            "emetteur": structure["emetteur"] if structure else None,
            "emetteur_manquant": structure["manquants"] if structure else []}


@app.get("/facturation/{did}/pdf", summary="PDF d'un devis/facture (lecture)")
async def facturation_pdf(did: str) -> Response:
    """Proxy authentifié → `GET /api/facturation/{id}/pdf`."""
    async with await _client(timeout=60) as client:
        r = await _appel_protege(client, "GET", f"/api/facturation/{did}/pdf")
    if r.status_code == 404:
        raise HTTPException(404, "Document introuvable.")
    _relayer_refus(r)
    if r.status_code >= 400:
        _json_ou_erreur(r)
    return Response(r.content, media_type="application/pdf", headers={
        "Content-Disposition": r.headers.get("content-disposition", "attachment")})


@app.post("/facturation/{did}/modifier", summary="Modifier un devis/facture (action)")
async def facturation_modifier(did: str, corps: dict = Body(...)):
    """Proxy authentifié → `PATCH /api/facturation/{id}`. ACTION.

    Garde-fou comptable : une FACTURE déjà émise (statut ≠ brouillon) n'est plus modifiable
    sur le fond (client, lignes, taux) — on l'annule et on en recrée une. Restent permis
    sur tout document : notes, conditions, email, échéance. Un devis reste libre."""
    mapping = {"client": "clientNom", "email": "clientEmail", "notes": "notes",
               "adresse_client": "clientAdresse",
               "conditions": "conditions", "echeance": "dateEcheance"}
    charge = {mapping[k]: corps[k] for k in mapping if corps.get(k) is not None}
    taux = corps.get("tva_taux")
    if taux is not None:
        try:
            taux = float(taux)
        except (TypeError, ValueError):
            raise HTTPException(422, "'tva_taux' doit être un nombre (ex. 20 ou 5.5).")
        if not 0 <= taux <= 100:
            raise HTTPException(422, "'tva_taux' doit être compris entre 0 et 100.")
    if not charge and not corps.get("lignes") and taux is None:
        raise HTTPException(422, "Au moins un champ à modifier : client, adresse_client, email, lignes, "
                                 "notes, conditions, echeance, tva_taux.")
    async with await _client(timeout=30) as client:
        r0 = await _appel_protege(client, "GET", f"/api/facturation/{did}")
        if r0.status_code == 404:
            raise HTTPException(404, "Document introuvable.")
        actuel = _json_ou_erreur(r0)
        # La TVA est portée PAR LIGNE : le core calcule les totaux à partir du `tva` de chaque
        # ligne, et la colonne `tva_taux` n'est que le défaut du document. Changer seulement
        # ce défaut ne recalculerait donc rien : changer le taux = réappliquer le nouveau taux
        # à toutes les lignes (et laisser le core recalculer HT/TVA/TTC). Sans nouveau taux,
        # une ligne sans `tva` reprend le taux ACTUEL du document (et non 20 en dur).
        taux_doc = actuel.get("tvaRaux")
        taux_defaut = taux if taux is not None else (taux_doc if taux_doc is not None else 20)
        if corps.get("lignes"):
            lignes_core = []
            for l in corps["lignes"]:
                desc = (l.get("description") or "").strip()
                if not desc:
                    raise HTTPException(422, "Chaque ligne doit avoir une 'description'.")
                lignes_core.append({
                    "description": desc,
                    "quantite": l.get("quantite", 1),
                    "prixUnitaire": l.get("prix_unitaire", l.get("prixUnitaire", 0)),
                    "tva": taux if taux is not None else l.get("tva", taux_defaut),
                })
            charge["lignes"] = lignes_core
        elif taux is not None:
            brut = actuel.get("lignes")
            try:
                existantes = json.loads(brut) if isinstance(brut, str) else (brut or [])
            except ValueError:
                existantes = []
            if not existantes:
                raise HTTPException(422, "Ce document n'a aucune ligne : ajoute des lignes avant de fixer la TVA.")
            charge["lignes"] = [{**l, "tva": taux} for l in existantes]
        if taux is not None or "lignes" in charge:
            # `tvaRaux` (typo historique du core) est accepté par TOUTES les versions du core ;
            # `tvaTaux` l'est depuis le correctif S265 (inoffensif avant : champ ignoré).
            charge["tvaRaux"] = charge["tvaTaux"] = taux_defaut
        fond = {"clientNom", "clientAdresse", "lignes", "tvaRaux"} & set(charge)
        if actuel.get("type") == "facture" and actuel.get("statut") != "brouillon" and fond:
            raise HTTPException(
                409, f"La facture {actuel.get('numero')} est déjà émise ({actuel.get('statut')}) : "
                     "son fond (client, adresse, lignes, TVA) ne se modifie plus. Annule-la (statut « annulée ») "
                     "puis recrée-en une.")
        r = await _appel_protege(client, "PATCH", f"/api/facturation/{did}", json=charge)
    doc = _json_ou_erreur(r)
    if not doc:
        raise HTTPException(404, "Document introuvable.")
    return {"ok": True, **_resume_facture(doc), "message": f"Document {doc.get('numero')} mis à jour."}


@app.delete("/facturation/{did}", summary="Supprimer un devis/facture brouillon (action destructive)")
async def facturation_supprimer(did: str):
    """Proxy authentifié → `DELETE /api/facturation/{id}`. ACTION destructive.

    Garde-fou comptable : seule une FACTURE en `brouillon` (jamais émise) ou un devis peut
    être supprimée ; une facture émise s'annule (statut « annulée »), elle ne s'efface pas."""
    async with await _client(timeout=20) as client:
        r0 = await _appel_protege(client, "GET", f"/api/facturation/{did}")
        if r0.status_code == 404:
            raise HTTPException(404, "Document introuvable.")
        d = _json_ou_erreur(r0)
        if d.get("type") == "facture" and d.get("statut") != "brouillon":
            raise HTTPException(
                409, f"La facture {d.get('numero')} est déjà émise ({d.get('statut')}) : on ne la "
                     "supprime pas (trace comptable). Passe-la au statut « annulée ».")
        r = await _appel_protege(client, "DELETE", f"/api/facturation/{did}")
    _json_ou_erreur(r)
    return {"ok": True, "message": f"Document {d.get('numero')} supprimé."}


# ── S265 lot 2 — poles, base de connaissances, contrats, OKR ─────────────────────
#
# Proxys fins vers les routeurs du core. `_passer` factorise : appel authentifié, 404 clair,
# erreurs mappées. Les corps sont filtrés sur une liste blanche de champs (un champ inconnu
# est ignoré, jamais transmis tel quel au core).

def _filtrer(corps: dict, champs: tuple) -> dict:
    return {k: corps[k] for k in champs if corps.get(k) is not None}


async def _passer(methode: str, chemin: str, *, json=None, params=None, timeout: float = 20,
                  introuvable: str = "Élément introuvable."):
    async with await _client(timeout=timeout) as client:
        kw = {}
        if json is not None:
            kw["json"] = json
        if params:
            kw["params"] = params
        r = await _appel_protege(client, methode, chemin, **kw)
    if r.status_code == 404:
        raise HTTPException(404, introuvable)
    return _json_ou_erreur(r)


@app.get("/poles", summary="Lister les pôles (lecture)")
async def poles_lister(venture_id: str | None = None):
    """Pôles de toutes les structures (ou d'UNE avec `venture_id`). Leur `id` est le `pole_id` à
    passer aux capacités contrats/OKR/budget/…

    Bâtie par structure (`GET /api/ventures/{id}/poles`) et non par `GET /api/poles`, qui est
    filtré par propriétaire/organisation de l'identité appelante : vide avec le jeton de service
    (constaté LIVE, S266)."""
    if venture_id and not _RE_ID.match(str(venture_id)):
        raise HTTPException(422, "'venture_id' invalide.")
    out = []
    async with await _client(timeout=20) as client:
        ventures = _json_ou_erreur(await _appel_protege(client, "GET", "/api/ventures"))
        for v in ventures if isinstance(ventures, list) else []:
            if venture_id and v.get("id") != venture_id:
                continue
            poles = _json_ou_erreur(await _appel_protege(client, "GET", f"/api/ventures/{v['id']}/poles"))
            for p in poles if isinstance(poles, list) else []:
                out.append({"id": p.get("id"), "nom": p.get("nom"), "description": p.get("description"),
                            "type": p.get("type"), "venture_id": v.get("id"), "venture_nom": v.get("nom")})
    return {"total": len(out), "poles": out}


# ── Base de connaissances ─────────────────────────────────────────────────────────

_CHAMPS_KB = ("titre", "contenu", "tags", "isPinned", "isPublic")


def _resume_article(a: dict) -> dict:
    return {"id": a.get("id"), "titre": a.get("titre"), "tags": a.get("tags"),
            "epingle": a.get("isPinned"), "public": a.get("isPublic"),
            "contenu": a.get("contenu")}


@app.get("/kb", summary="Lister / chercher les articles de la base de connaissances (lecture)")
async def kb_lister(q: str | None = None):
    data = await _passer("GET", "/api/kb/articles", params={"q": q} if q else None)
    items = (data.get("articles") or data.get("items") or []) if isinstance(data, dict) else data
    return {"total": len(items), "articles": [_resume_article(a) for a in items],
            "stats": data.get("stats") if isinstance(data, dict) else None}


@app.get("/kb/{aid}", summary="Lire un article de la base de connaissances (lecture)")
async def kb_lire(aid: str):
    return _resume_article(await _passer("GET", f"/api/kb/articles/{aid}", introuvable="Article introuvable."))


@app.post("/kb", summary="Créer un article de la base de connaissances (action)")
async def kb_creer(corps: dict = Body(...)):
    if not (corps.get("titre") or "").strip():
        raise HTTPException(422, "Champ requis : 'titre'.")
    a = await _passer("POST", "/api/kb/articles", json=_filtrer(corps, _CHAMPS_KB), timeout=30)
    return {"ok": True, **_resume_article(a), "message": f"Article « {a.get('titre')} » créé."}


@app.post("/kb/{aid}/modifier", summary="Modifier un article (action)")
async def kb_modifier(aid: str, corps: dict = Body(...)):
    champs = _filtrer(corps, _CHAMPS_KB)
    if not champs:
        raise HTTPException(422, f"Au moins un champ à modifier parmi : {', '.join(_CHAMPS_KB)}.")
    a = await _passer("PATCH", f"/api/kb/articles/{aid}", json=champs, timeout=30,
                      introuvable="Article introuvable.")
    if not a:
        raise HTTPException(404, "Article introuvable.")
    return {"ok": True, **_resume_article(a), "message": f"Article « {a.get('titre')} » mis à jour."}


@app.delete("/kb/{aid}", summary="Supprimer un article (action destructive)")
async def kb_supprimer(aid: str):
    await _passer("DELETE", f"/api/kb/articles/{aid}")
    return {"ok": True, "message": "Article supprimé de la base de connaissances."}


# ── Contrats (par pôle) ───────────────────────────────────────────────────────────

_CHAMPS_CONTRAT = ("titre", "type", "statut", "parties", "contenu", "valeur", "dateDebut", "dateFin", "notes")


@app.get("/poles/{pole_id}/contrats", summary="Lister les contrats d'un pôle (lecture)")
async def contrats_lister(pole_id: str):
    data = await _passer("GET", f"/api/poles/{pole_id}/contrats")
    return {"total": len(data), "contrats": data}


@app.post("/poles/{pole_id}/contrats", summary="Créer un contrat dans un pôle (action)")
async def contrats_creer(pole_id: str, corps: dict = Body(...)):
    if not (corps.get("titre") or "").strip():
        raise HTTPException(422, "Champ requis : 'titre'.")
    charge = _filtrer(corps, tuple(c for c in _CHAMPS_CONTRAT if c != "statut"))
    c = await _passer("POST", f"/api/poles/{pole_id}/contrats", json=charge)
    return {"ok": True, **c, "message": f"Contrat « {c.get('titre')} » créé."}


@app.post("/contrats/{cid}/modifier", summary="Modifier un contrat (action)")
async def contrats_modifier(cid: str, corps: dict = Body(...)):
    champs = _filtrer(corps, _CHAMPS_CONTRAT)
    if not champs:
        raise HTTPException(422, f"Au moins un champ à modifier parmi : {', '.join(_CHAMPS_CONTRAT)}.")
    if champs.get("statut") == "signe":
        raise HTTPException(422, "Pour passer un contrat à « signé », utilise la capacité de signature "
                                 "(elle enregistre qui signe et exige une approbation).")
    c = await _passer("PATCH", f"/api/contrats/{cid}", json=champs, introuvable="Contrat introuvable.")
    return {"ok": True, **c, "message": f"Contrat « {c.get('titre')} » mis à jour."}


@app.post("/contrats/{cid}/signer", summary="Marquer un contrat comme signé (action engageante)")
async def contrats_signer(cid: str, corps: dict = Body(...)):
    par = (corps.get("signe_par") or "").strip()
    if not par:
        raise HTTPException(422, "Champ requis : 'signe_par' (nom du signataire).")
    c = await _passer("POST", f"/api/contrats/{cid}/signer", json={"signePar": par},
                      introuvable="Contrat introuvable.")
    return {"ok": True, **c, "message": f"Contrat « {c.get('titre')} » enregistré comme signé par {par}."}


@app.delete("/contrats/{cid}", summary="Supprimer un contrat (action destructive)")
async def contrats_supprimer(cid: str):
    await _passer("DELETE", f"/api/contrats/{cid}")
    return {"ok": True, "message": "Contrat supprimé."}


# ── OKR (par pôle) ────────────────────────────────────────────────────────────────

@app.get("/poles/{pole_id}/okrs", summary="Lister les OKR d'un pôle avec progression (lecture)")
async def okr_lister(pole_id: str):
    data = await _passer("GET", f"/api/poles/{pole_id}/okrs")
    return {"total": len(data), "okrs": data}


@app.post("/poles/{pole_id}/okrs", summary="Créer un OKR dans un pôle (action)")
async def okr_creer(pole_id: str, corps: dict = Body(...)):
    if not (corps.get("titre") or "").strip():
        raise HTTPException(422, "Champ requis : 'titre'.")
    o = await _passer("POST", f"/api/poles/{pole_id}/okrs",
                      json=_filtrer(corps, ("titre", "description", "periode")))
    return {"ok": True, **o, "message": f"OKR « {o.get('titre')} » créé."}


@app.post("/okrs/{oid}/modifier", summary="Modifier un OKR (action)")
async def okr_modifier(oid: str, corps: dict = Body(...)):
    champs = _filtrer(corps, ("titre", "description", "statut", "periode"))
    if not champs:
        raise HTTPException(422, "Au moins un champ à modifier : titre, description, statut, periode.")
    o = await _passer("PATCH", f"/api/okrs/{oid}", json=champs)
    if not o:
        raise HTTPException(404, "OKR introuvable.")
    return {"ok": True, **o, "message": f"OKR « {o.get('titre')} » mis à jour."}


@app.delete("/okrs/{oid}", summary="Supprimer un OKR (action destructive)")
async def okr_supprimer(oid: str):
    await _passer("DELETE", f"/api/okrs/{oid}")
    return {"ok": True, "message": "OKR supprimé."}


@app.post("/okrs/{oid}/resultats-cles", summary="Ajouter un résultat clé à un OKR (action)")
async def okr_resultat_cle_ajouter(oid: str, corps: dict = Body(...)):
    if not (corps.get("titre") or "").strip():
        raise HTTPException(422, "Champ requis : 'titre'.")
    k = await _passer("POST", f"/api/okrs/{oid}/kr",
                      json=_filtrer(corps, ("titre", "valeurCible", "valeurActuelle", "unite")))
    return {"ok": True, **k, "message": f"Résultat clé « {k.get('titre')} » ajouté."}


@app.post("/resultats-cles/{kid}/modifier", summary="Mettre à jour un résultat clé (action)")
async def okr_resultat_cle_modifier(kid: str, corps: dict = Body(...)):
    champs = _filtrer(corps, ("valeurActuelle", "titre", "valeurCible"))
    if not champs:
        raise HTTPException(422, "Au moins un champ à modifier : valeurActuelle, titre, valeurCible.")
    k = await _passer("PATCH", f"/api/kr/{kid}", json=champs)
    if not k:
        raise HTTPException(404, "Résultat clé introuvable.")
    return {"ok": True, **k, "message": "Résultat clé mis à jour."}


# ── S265 lot 3 — calendrier, sprints & tâches, veille, webhooks, automatisations ─

import ipaddress
import socket
from urllib.parse import urlsplit


async def _exiger_url_publique(url: str, *, https: bool = False) -> None:
    """Refuse toute URL qui vise le réseau interne (SSRF) : le core ira chercher (veille) ou
    POSTer (webhook) cette adresse depuis le réseau Docker, où `gateway`, `127.0.0.1` ou le
    HP sont joignables. Toutes les adresses résolues doivent être publiques (même règle que
    `briques/ingestion/reseau.py`, S211 — recopiée : l'adaptateur est une image minimale)."""
    morceaux = urlsplit(url or "")
    if morceaux.scheme not in (("https",) if https else ("http", "https")) or not morceaux.hostname:
        raise HTTPException(422, "URL invalide : " + ("https" if https else "http(s)") + " requis.")
    try:
        infos = await asyncio.get_running_loop().getaddrinfo(
            morceaux.hostname, morceaux.port or (443 if morceaux.scheme == "https" else 80),
            type=socket.SOCK_STREAM)
    except OSError:
        raise HTTPException(422, "URL invalide : nom d'hôte introuvable.")
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
            ip = ip.ipv4_mapped
        if (ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_multicast
                or ip.is_reserved or ip.is_unspecified):
            raise HTTPException(422, "URL refusée : elle vise une adresse non publique.")


# ── Calendrier ────────────────────────────────────────────────────────────────────

_CHAMPS_EVT = ("titre", "description", "dateDebut", "dateFin", "pole")


@app.get("/calendrier", summary="Lister les événements du calendrier Forge (lecture)")
async def calendrier_lister(debut: str | None = None, fin: str | None = None):
    params = {k: v for k, v in (("debut", debut), ("fin", fin)) if v}
    data = await _passer("GET", "/api/calendar/events", params=params)
    return {"total": len(data), "evenements": data}


@app.post("/calendrier", summary="Créer un événement du calendrier Forge (action)")
async def calendrier_creer(corps: dict = Body(...)):
    if not (corps.get("titre") or "").strip() or not corps.get("dateDebut"):
        raise HTTPException(422, "Champs requis : 'titre' et 'dateDebut' (ISO 8601).")
    e = await _passer("POST", "/api/calendar/events", json=_filtrer(corps, _CHAMPS_EVT))
    return {"ok": True, **e, "message": f"Événement « {e.get('titre')} » créé."}


@app.post("/calendrier/{eid}/modifier", summary="Modifier un événement (action)")
async def calendrier_modifier(eid: str, corps: dict = Body(...)):
    champs = _filtrer(corps, _CHAMPS_EVT)
    if not champs:
        raise HTTPException(422, f"Au moins un champ à modifier parmi : {', '.join(_CHAMPS_EVT)}.")
    e = await _passer("PATCH", f"/api/calendar/events/{eid}", json=champs)
    if not e:
        raise HTTPException(404, "Événement introuvable.")
    return {"ok": True, **e, "message": f"Événement « {e.get('titre')} » mis à jour."}


@app.delete("/calendrier/{eid}", summary="Supprimer un événement (action destructive)")
async def calendrier_supprimer(eid: str):
    await _passer("DELETE", f"/api/calendar/events/{eid}")
    return {"ok": True, "message": "Événement supprimé."}


# ── Sprints & tâches (par pôle) ───────────────────────────────────────────────────

@app.get("/poles/{pole_id}/sprints", summary="Lister les sprints d'un pôle (lecture)")
async def sprints_lister(pole_id: str):
    data = await _passer("GET", f"/api/poles/{pole_id}/sprints")
    return {"total": len(data), "sprints": data}


@app.post("/poles/{pole_id}/sprints", summary="Créer un sprint (action)")
async def sprints_creer(pole_id: str, corps: dict = Body(...)):
    if not (corps.get("nom") or "").strip():
        raise HTTPException(422, "Champ requis : 'nom'.")
    s = await _passer("POST", f"/api/poles/{pole_id}/sprints", json=_filtrer(corps, ("nom", "objectif", "dateFin")))
    return {"ok": True, **s, "message": f"Sprint « {s.get('nom')} » créé."}


@app.post("/sprints/{sid}/modifier", summary="Modifier un sprint (action)")
async def sprints_modifier(sid: str, corps: dict = Body(...)):
    champs = _filtrer(corps, ("nom", "objectif", "statut", "dateFin"))
    if not champs:
        raise HTTPException(422, "Au moins un champ à modifier : nom, objectif, statut, dateFin.")
    s = await _passer("PATCH", f"/api/sprints/{sid}", json=champs)
    if not s:
        raise HTTPException(404, "Sprint introuvable.")
    return {"ok": True, **s, "message": f"Sprint « {s.get('nom')} » mis à jour."}


@app.delete("/sprints/{sid}", summary="Supprimer un sprint (action destructive)")
async def sprints_supprimer(sid: str):
    await _passer("DELETE", f"/api/sprints/{sid}")
    return {"ok": True, "message": "Sprint supprimé."}


@app.get("/poles/{pole_id}/taches", summary="Lister les tâches d'un pôle (lecture)")
async def taches_lister(pole_id: str, sprint_id: str | None = None):
    data = await _passer("GET", f"/api/poles/{pole_id}/tasks",
                         params={"sprintId": sprint_id} if sprint_id else None)
    return {"total": len(data), "taches": data}


@app.post("/poles/{pole_id}/taches", summary="Créer une tâche (action)")
async def taches_creer(pole_id: str, corps: dict = Body(...)):
    if not (corps.get("titre") or "").strip():
        raise HTTPException(422, "Champ requis : 'titre'.")
    charge = _filtrer(corps, ("titre", "description", "priorite"))
    if corps.get("sprint_id"):
        charge["sprintId"] = corps["sprint_id"]
    if corps.get("assigne_a"):
        charge["assigneA"] = corps["assigne_a"]
    t = await _passer("POST", f"/api/poles/{pole_id}/tasks", json=charge)
    return {"ok": True, **t, "message": f"Tâche « {t.get('titre')} » créée."}


@app.post("/taches/{tid}/modifier", summary="Modifier une tâche / la faire avancer (action)")
async def taches_modifier(tid: str, corps: dict = Body(...)):
    charge = _filtrer(corps, ("titre", "description", "statut", "priorite"))
    if corps.get("sprint_id"):
        charge["sprintId"] = corps["sprint_id"]
    if corps.get("assigne_a"):
        charge["assigneA"] = corps["assigne_a"]
    if not charge:
        raise HTTPException(422, "Au moins un champ à modifier : titre, description, statut, "
                                 "priorite, assigne_a, sprint_id.")
    t = await _passer("PATCH", f"/api/tasks/{tid}", json=charge)
    if not t:
        raise HTTPException(404, "Tâche introuvable.")
    return {"ok": True, **t, "message": f"Tâche « {t.get('titre')} » mise à jour."}


@app.delete("/taches/{tid}", summary="Supprimer une tâche (action destructive)")
async def taches_supprimer(tid: str):
    await _passer("DELETE", f"/api/tasks/{tid}")
    return {"ok": True, "message": "Tâche supprimée."}


# ── Veille (sources RSS/web + articles) ───────────────────────────────────────────

@app.get("/veille/sources", summary="Lister les sources de veille (lecture)")
async def veille_sources_lister():
    data = await _passer("GET", "/api/veille/sources")
    return {"total": len(data), "sources": data}


@app.post("/veille/sources", summary="Ajouter une source de veille (action)")
async def veille_source_ajouter(corps: dict = Body(...)):
    nom = (corps.get("nom") or "").strip()
    if not nom or not corps.get("url"):
        raise HTTPException(422, "Champs requis : 'nom' et 'url'.")
    if corps.get("type") not in (None, "rss", "web"):
        raise HTTPException(422, "'type' doit être 'rss' ou 'web'.")
    await _exiger_url_publique(corps["url"])
    s = await _passer("POST", "/api/veille/sources", json=_filtrer(corps, ("nom", "url", "type")))
    return {"ok": True, **s, "message": f"Source « {s.get('nom')} » ajoutée."}


@app.post("/veille/sources/{sid}/modifier", summary="Modifier une source de veille (action)")
async def veille_source_modifier(sid: str, corps: dict = Body(...)):
    champs = _filtrer(corps, ("nom", "url", "type", "enabled"))
    if not champs:
        raise HTTPException(422, "Au moins un champ à modifier : nom, url, type, enabled.")
    if champs.get("type") not in (None, "rss", "web"):
        raise HTTPException(422, "'type' doit être 'rss' ou 'web'.")
    if "url" in champs:
        await _exiger_url_publique(champs["url"])
    s = await _passer("PATCH", f"/api/veille/sources/{sid}", json=champs)
    if not s:
        raise HTTPException(404, "Source introuvable.")
    return {"ok": True, **s, "message": f"Source « {s.get('nom')} » mise à jour."}


@app.delete("/veille/sources/{sid}", summary="Supprimer une source de veille (action destructive)")
async def veille_source_supprimer(sid: str):
    await _passer("DELETE", f"/api/veille/sources/{sid}")
    return {"ok": True, "message": "Source supprimée."}


@app.post("/veille/sources/{sid}/relever", summary="Relever une source maintenant (action)")
async def veille_source_relever(sid: str):
    """Proxy → `POST /api/veille/fetch/{id}` : le core va chercher le flux et range les
    nouveaux articles. L'URL de la source a été contrôlée à son ajout."""
    d = await _passer("POST", f"/api/veille/fetch/{sid}", timeout=40, introuvable="Source introuvable.")
    return {"ok": True, **(d if isinstance(d, dict) else {"resultat": d})}


@app.get("/veille/articles", summary="Lister les derniers articles de veille (lecture)")
async def veille_articles_lister(source_id: str | None = None):
    data = await _passer("GET", "/api/veille/articles",
                         params={"sourceId": source_id} if source_id else None)
    return {"total": len(data), "articles": data}


# ── Webhooks sortants ─────────────────────────────────────────────────────────────

@app.get("/webhooks", summary="Lister les webhooks (lecture, secret masqué)")
async def webhooks_lister():
    data = await _passer("GET", "/api/webhooks")
    return {"total": len(data), "webhooks": [{k: v for k, v in w.items() if k != "secret"} for w in data]}


@app.post("/webhooks", summary="Créer un webhook sortant (action)")
async def webhooks_creer(corps: dict = Body(...)):
    nom = (corps.get("nom") or "").strip()
    if not nom or not corps.get("url"):
        raise HTTPException(422, "Champs requis : 'nom' et 'url'.")
    await _exiger_url_publique(corps["url"], https=True)
    w = await _passer("POST", "/api/webhooks", json=_filtrer(corps, ("nom", "url", "events")))
    w.pop("secret", None)
    return {"ok": True, **w, "message": f"Webhook « {nom} » créé."}


@app.post("/webhooks/{wid}/modifier", summary="Modifier / activer / désactiver un webhook (action)")
async def webhooks_modifier(wid: str, corps: dict = Body(...)):
    champs = _filtrer(corps, ("nom", "url", "events", "enabled"))
    if not champs:
        raise HTTPException(422, "Au moins un champ à modifier : nom, url, events, enabled.")
    if "url" in champs:
        await _exiger_url_publique(champs["url"], https=True)
    w = await _passer("PATCH", f"/api/webhooks/{wid}", json=champs)
    if not w:
        raise HTTPException(404, "Webhook introuvable.")
    w.pop("secret", None)
    return {"ok": True, **w, "message": "Webhook mis à jour."}


@app.delete("/webhooks/{wid}", summary="Supprimer un webhook (action destructive)")
async def webhooks_supprimer(wid: str):
    await _passer("DELETE", f"/api/webhooks/{wid}")
    return {"ok": True, "message": "Webhook supprimé."}


# ── Automatisations ───────────────────────────────────────────────────────────────

_CHAMPS_AUTO = ("nom", "description", "trigger", "conditions", "actions", "actif")


@app.get("/automatisations", summary="Lister les règles d'automatisation (lecture)")
async def automatisations_lister():
    data = await _passer("GET", "/api/automation")
    return {"total": len(data), "regles": data}


@app.post("/automatisations", summary="Créer une règle d'automatisation (action)")
async def automatisations_creer(corps: dict = Body(...)):
    if not (corps.get("nom") or "").strip() or not (corps.get("trigger") or "").strip():
        raise HTTPException(422, "Champs requis : 'nom' et 'trigger'.")
    r = await _passer("POST", "/api/automation", json=_filtrer(corps, _CHAMPS_AUTO))
    return {"ok": True, **r, "message": f"Règle « {r.get('nom')} » créée."}


@app.post("/automatisations/{aid}/modifier", summary="Modifier / activer / désactiver une règle (action)")
async def automatisations_modifier(aid: str, corps: dict = Body(...)):
    champs = _filtrer(corps, tuple(c for c in _CHAMPS_AUTO if c != "description"))
    if not champs:
        raise HTTPException(422, "Au moins un champ à modifier : nom, trigger, conditions, actions, actif.")
    r = await _passer("PATCH", f"/api/automation/{aid}", json=champs)
    if not r:
        raise HTTPException(404, "Règle introuvable.")
    return {"ok": True, **r, "message": f"Règle « {r.get('nom')} » mise à jour."}


@app.delete("/automatisations/{aid}", summary="Supprimer une règle (action destructive)")
async def automatisations_supprimer(aid: str):
    await _passer("DELETE", f"/api/automation/{aid}")
    return {"ok": True, "message": "Règle supprimée."}


# ── S266 — plusieurs structures : identité d'émetteur d'une venture ──────────────────
#
# Les mentions légales d'une structure vivent dans `profilEntreprise.emetteur` de sa venture
# (JSONB, aucune migration). Le core PATCH remplace `profilEntreprise` EN ENTIER : on lit,
# on fusionne le seul sous-objet `emetteur`, on réécrit — le reste du profil (entretien
# d'audit, clients…) n'est jamais touché.

_CHAMPS_EMETTEUR = ("raison_sociale", "forme_juridique", "siret", "tva_intracom", "adresse", "code_postal",
                    "ville", "capital", "rcs", "email", "telephone", "iban", "bic", "mention_tva",
                    "prefixe_facture")
_OBLIGATOIRES_EMETTEUR = ("raison_sociale", "siret", "adresse")


def _valider_emetteur(champs: dict) -> dict:
    """Normalise et contrôle les mentions (une chaîne vide = retirer le champ)."""
    out = {}
    for k, v in champs.items():
        v = "" if v is None else str(v).strip()
        if len(v) > 300:
            raise HTTPException(422, f"'{k}' est trop long (300 caractères max).")
        if v and k == "siret":
            v = re.sub(r"\s", "", v)
            if not re.fullmatch(r"\d{14}", v):
                raise HTTPException(422, "'siret' doit comporter 14 chiffres.")
        elif v and k == "tva_intracom":
            v = re.sub(r"\s", "", v).upper()
            if not re.fullmatch(r"[A-Z]{2}[0-9A-Z]{2,12}", v):
                raise HTTPException(422, "'tva_intracom' invalide (ex. FR12345678901).")
        elif v and k == "iban":
            v = re.sub(r"\s", "", v).upper()
            if not re.fullmatch(r"[A-Z]{2}\d{2}[0-9A-Z]{10,30}", v):
                raise HTTPException(422, "'iban' invalide.")
        elif v and k == "prefixe_facture":
            v = re.sub(r"[^A-Za-z0-9]", "", v).upper()
            if not re.fullmatch(r"[A-Z0-9]{1,6}", v):
                raise HTTPException(422, "'prefixe_facture' : 1 à 6 lettres/chiffres.")
        out[k] = v
    return out


async def _identite_structure(client: httpx.AsyncClient, venture_id: str) -> dict:
    v = _json_ou_erreur(await _appel_protege(client, "GET", f"/api/ventures/{venture_id}"))
    em = dict((v.get("profilEntreprise") or {}).get("emetteur") or {})
    em.setdefault("raison_sociale", v.get("nom"))
    manquants = [k for k in _OBLIGATOIRES_EMETTEUR if not str(em.get(k) or "").strip()]
    return {"venture_id": v.get("id"), "venture_nom": v.get("nom"), "emetteur": em,
            "manquants": manquants, "pret_a_facturer": not manquants,
            "profil": v.get("profilEntreprise") or {}}


@app.get("/gestion/ventures/{vid}/emetteur", summary="Identité d'émetteur d'une structure (lecture)")
async def venture_emetteur_lire(vid: str):
    if not _RE_ID.match(vid):
        raise HTTPException(422, "Identifiant invalide.")
    async with await _client(timeout=20) as client:
        ident = await _identite_structure(client, vid)
    ident.pop("profil", None)
    return ident


@app.post("/gestion/ventures/{vid}/emetteur", summary="Définir l'identité d'émetteur d'une structure (action)")
async def venture_emetteur_definir(vid: str, corps: dict = Body(...)):
    if not _RE_ID.match(vid):
        raise HTTPException(422, "Identifiant invalide.")
    champs = _valider_emetteur({k: corps[k] for k in _CHAMPS_EMETTEUR if k in corps})
    if not champs:
        raise HTTPException(422, f"Au moins un champ parmi : {', '.join(_CHAMPS_EMETTEUR)}.")
    async with await _client(timeout=20) as client:
        ident = await _identite_structure(client, vid)
        profil = dict(ident["profil"])
        em = dict(profil.get("emetteur") or {})
        for k, v in champs.items():
            if v == "":
                em.pop(k, None)
            else:
                em[k] = v
        profil["emetteur"] = em
        _json_ou_erreur(await _appel_protege(client, "PATCH", f"/api/ventures/{vid}",
                                             json={"profilEntreprise": profil}))
        ident = await _identite_structure(client, vid)
    ident.pop("profil", None)
    return {"ok": True, **ident,
            "message": ("Identité d'émetteur à jour : la structure peut facturer." if ident["pret_a_facturer"]
                        else f"Identité enregistrée, mais il manque encore : {', '.join(ident['manquants'])}.")}


# ── S265 lot 4 — ventures, pôles, agents (côté fin), orchestration, audit, suivi de pôle,
# équipe, IMAP, agents spécialisés, mémoire : routes générées depuis la table de gestion.py ──
import gestion  # noqa: E402

gestion.enregistrer(app, _passer)
