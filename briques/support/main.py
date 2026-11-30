"""Brique « support » — file d'incidents dédoublonnée, lecture seule pour l'assistant (S249a)."""
import logging
import os
import re
import secrets
import sqlite3
import threading
from typing import Literal, Optional

from fastapi import Depends, FastAPI, Header, HTTPException, Path, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse, Response
from fastapi.middleware.cors import CORSMiddleware

import diagnostic
from pydantic import BaseModel, ConfigDict, Field
import signalement
from masque import masquer
from glitchtip import ErreurGlitchTip, GlitchTip
from tickets import Tickets

log = logging.getLogger("support")

app = FastAPI(title="Support — incidents", version="0.3.1", docs_url=None, redoc_url=None, openapi_url=None)


@app.exception_handler(RequestValidationError)
async def _validation_sans_echo(_: Request, __: RequestValidationError):
    """422 fixe : jamais d'écho de la valeur fautive ni du détail de validation."""
    return JSONResponse({"detail": "Paramètre invalide."}, status_code=422)

_cors = [o.strip() for o in os.getenv("CORS_ORIGINS", "").split(",") if o.strip()]
app.add_middleware(CORSMiddleware, allow_origins=_cors, allow_methods=["GET", "POST", "OPTIONS"], allow_headers=["*"])

_SLUG = re.compile(r"[a-z0-9][a-z0-9_-]{0,59}")


def _cles() -> list[str]:
    return [k.strip() for k in os.getenv("SUPPORT_API_KEYS", "").split(",") if k.strip()]


def cle_api_fermee(x_api_key: Optional[str] = Header(None), authorization: Optional[str] = Header(None)) -> str:
    """FAIL CLOSED : la brique recevra du contenu public (S249b) ; sans SUPPORT_API_KEYS, tout est refusé.
    Comparaison en temps constant contre CHAQUE clé candidate (pas de court-circuit)."""
    cles = _cles()
    if not cles:
        raise HTTPException(403, "Route désactivée : configure SUPPORT_API_KEYS.")
    schema, _, jeton = (authorization or "").partition(" ")
    bearer = jeton.strip() if schema.lower() == "bearer" else ""
    presentee = x_api_key or bearer or ""
    p = presentee.encode("utf-8")
    ok = False
    for k in cles:
        ok |= secrets.compare_digest(p, k.encode("utf-8"))
    if ok:
        return presentee
    raise HTTPException(401, "Clé API manquante ou invalide (header X-API-Key).")


def _apps() -> list[str]:
    """Périmètre relu à chaque appel ; un nom invalide est ignoré silencieusement."""
    return [a for a in (x.strip() for x in os.getenv("SUPPORT_APPS", "").split(",")) if _SLUG.fullmatch(a)]


_tickets: Optional[Tickets] = None
_gt: Optional[GlitchTip] = None
_verrou_init = threading.Lock()


def obtenir_tickets() -> Tickets:
    global _tickets
    if _tickets is None:
        with _verrou_init:
            if _tickets is None:
                dossier = os.getenv("SUPPORT_DATA", "/data")
                os.makedirs(dossier, exist_ok=True)
                _tickets = Tickets(os.path.join(dossier, "support.db"))
    return _tickets


def obtenir_glitchtip() -> Optional[GlitchTip]:
    """None si GlitchTip n'est pas configuré (le diagnostic se dégrade, la synchro répond 503)."""
    global _gt
    if _gt is None:
        url, jeton = os.getenv("GLITCHTIP_URL", ""), os.getenv("GLITCHTIP_TOKEN", "")
        if not url or not jeton:
            return None
        with _verrou_init:
            if _gt is None:
                try:
                    _gt = GlitchTip(url, jeton)
                except ErreurGlitchTip as exc:  # ex. GLITCHTIP_ORG invalide : comme « non configuré »
                    log.error("GlitchTip inutilisable : %s", exc)
                    return None
    return _gt


@app.get("/sante")
def sante():
    return {"ok": True, "brique": "support",
            "glitchtip_configure": bool(os.getenv("GLITCHTIP_URL") and os.getenv("GLITCHTIP_TOKEN"))}


@app.get("/tickets")
def lister_tickets(statut: Optional[Literal["ouvert", "clos"]] = None,
                   app_nom: Optional[str] = Query(None, alias="app"),
                   limite: int = Query(50, ge=1, le=200),
                   _: str = Depends(cle_api_fermee), tickets: Tickets = Depends(obtenir_tickets)):
    if app_nom is not None and not _SLUG.fullmatch(app_nom):
        raise HTTPException(422, "Nom d'application invalide.")
    return {"tickets": [diagnostic.vue_ticket(t) for t in tickets.lister(statut, app_nom, limite)]}


@app.get("/tickets/{ticket_id}/diagnostic")
def diagnostic_ticket(ticket_id: int = Path(..., ge=1, le=2**63 - 1), _: str = Depends(cle_api_fermee),
                      tickets: Tickets = Depends(obtenir_tickets),
                      gt: Optional[GlitchTip] = Depends(obtenir_glitchtip)):
    t = tickets.lire(ticket_id)
    if t is None:
        raise HTTPException(404, "Ticket introuvable.")
    evenement, raison = None, "absent"
    if t["source"] == "glitchtip":
        if gt is None:
            raison = "non_configure"
        else:
            try:
                evenement = gt.dernier_evenement(t["source_id"])
            except ErreurGlitchTip:
                raison = "indisponible"
    return diagnostic.fiche(t, evenement, tickets.historique(ticket_id), raison,
                            tickets.signalements(ticket_id), tickets.dernier_triage(ticket_id))


@app.post("/synchroniser")
def synchroniser(_: str = Depends(cle_api_fermee), tickets: Tickets = Depends(obtenir_tickets),
                 gt: Optional[GlitchTip] = Depends(obtenir_glitchtip)):
    if gt is None:
        raise HTTPException(503, "GlitchTip non configuré (GLITCHTIP_URL, GLITCHTIP_TOKEN).")
    bilan, erreurs = {}, []
    for nom in _apps():
        creees = majs = 0
        try:
            issues = gt.issues(nom)
        except ErreurGlitchTip as exc:  # messages fixes de notre client, sans secret
            erreurs.append(f"{nom} : {exc}")
            bilan[nom] = {"creees": 0, "mises_a_jour": 0}
            continue
        for i in issues:
            try:
                _, cree = tickets.enregistrer(app=nom, source="glitchtip", **i)
            except (ValueError, TypeError):  # message fixe : jamais d'écho de donnée externe
                log.warning("issue invalide ignorée pour %s", nom)
                erreurs.append(f"{nom} : issue invalide ignorée")
                continue
            except sqlite3.OperationalError:  # base verrouillée : message fixe, pas de 500
                log.warning("base de tickets indisponible pour %s", nom)
                erreurs.append(f"{nom} : base de tickets indisponible")
                continue
            creees += cree
            majs += not cree
        bilan[nom] = {"creees": creees, "mises_a_jour": majs}
    return {"apps": bilan, "erreurs": erreurs}


# --- S249b : signalement public (sans clé d'API, protégé par clé publique d'app + limites) -----------
_par_ip = signalement.LimiteDebit(15, 600)  # essais comptés (clés fausses comprises)
_par_app = signalement.LimiteDebit(60, 3600)
_par_ip_lecture = signalement.LimiteDebit(30, 600)
_STATIC = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")


with open(os.path.join(_STATIC, "signaler.js"), "rb") as _f:
    _SNIPPET = _f.read()  # lu une fois (pas d'E/S disque par page vue)


def _ip_client(request: Request) -> str:
    """IP du client. Derrière NOTRE reverse proxy (SUPPORT_PROXY_CONFIANT=1), on lit la DERNIÈRE entrée
    de X-Forwarded-For (celle ajoutée par le proxy ; les précédentes sont forgeables)."""
    if os.getenv("SUPPORT_PROXY_CONFIANT") == "1":
        xff = request.headers.get("x-forwarded-for", "").split(",")[-1].strip()
        if xff:
            return xff[:64]
    return request.client.host if request.client else "?"


@app.get("/signaler.js")
def snippet_signaler():
    if True:
        return Response(_SNIPPET, media_type="application/javascript",
                        headers={"Cache-Control": "public, max-age=300", "X-Content-Type-Options": "nosniff"})


@app.post("/signaler", status_code=201)
async def signaler(request: Request, tickets: Tickets = Depends(obtenir_tickets)):
    taille = request.headers.get("content-length", "")
    if not (taille.isascii() and taille.isdigit()) or len(taille) > 6 or int(taille) > signalement.TAILLE_CORPS_MAX:
        raise HTTPException(413, "Signalement trop volumineux.")
    corps = b""
    async for morceau in request.stream():  # borne aussi un Content-Length mensonger
        corps += morceau
        if len(corps) > signalement.TAILLE_CORPS_MAX:
            raise HTTPException(413, "Signalement trop volumineux.")
    if not _par_ip.autoriser(f"{_ip_client(request)}"):  # AVANT la clé : les essais de clés comptent
        raise HTTPException(429, "Trop de signalements, réessaie plus tard.")
    try:
        s = signalement.Signalement.model_validate_json(corps)
    except ValueError:
        raise HTTPException(422, "Signalement invalide.")
    if not signalement.cle_valide(s.app, s.cle, signalement.cles_publiques(os.getenv("SUPPORT_SIGNAL_KEYS", ""))) \
            or s.app not in _apps():
        raise HTTPException(403, "Signalement refusé.")  # même réponse : pas d'oracle sur les apps
    if not s.consentement:
        raise HTTPException(422, "Consentement requis.")
    if not _par_app.autoriser(s.app):
        raise HTTPException(429, "Trop de signalements, réessaie plus tard.")
    try:
        await run_in_threadpool(tickets.signaler, s.app, signalement.nettoyer(s))  # SQLite bloquant : hors boucle
    except sqlite3.OperationalError:
        raise HTTPException(503, "Service momentanément indisponible.")
    return {"ok": True}


# --- S249c : triage (autonome), réponse et clôture (soumises à approbation côté Cœur) ----------------
_ID = Path(..., ge=1, le=2**63 - 1)


class Triage(BaseModel):
    model_config = ConfigDict(extra="forbid")
    nature: Literal["code", "config", "donnees", "inconnu"]
    hypothese: str = Field("", max_length=1000)
    action_proposee: str = Field("", max_length=1000)


class Reponse(BaseModel):
    model_config = ConfigDict(extra="forbid")
    texte: str = Field(..., min_length=1, max_length=300)


def _ticket_ou_404(resultat):
    if resultat is None:
        raise HTTPException(404, "Ticket introuvable.")


@app.post("/tickets/{ticket_id}/triage")
def triage_ticket(corps: Triage, ticket_id: int = _ID, _: str = Depends(cle_api_fermee),
                  tickets: Tickets = Depends(obtenir_tickets)):
    _ticket_ou_404(tickets.triager(ticket_id, corps.nature, masquer(corps.hypothese),
                                   masquer(corps.action_proposee)))
    return {"ok": True}


@app.post("/tickets/{ticket_id}/repondre")
def repondre_ticket(corps: Reponse, ticket_id: int = _ID, _: str = Depends(cle_api_fermee),
                    tickets: Tickets = Depends(obtenir_tickets)):
    ok = tickets.repondre(ticket_id, corps.texte)  # texte EXACT validé par l'humain : pas de réécriture
    _ticket_ou_404(ok)
    if ok is False:
        raise HTTPException(409, "Aucun signalement sur ce ticket : personne à qui répondre.")
    return {"ok": True}


@app.post("/tickets/{ticket_id}/clore")
def clore_ticket(ticket_id: int = _ID, _: str = Depends(cle_api_fermee),
                 tickets: Tickets = Depends(obtenir_tickets)):
    t = tickets.changer_statut(ticket_id, "clos")
    _ticket_ou_404(t)
    return {"ok": True, "statut": t["statut"]}


@app.post("/tickets/{ticket_id}/rouvrir")
def rouvrir_ticket(ticket_id: int = _ID, _: str = Depends(cle_api_fermee),
                   tickets: Tickets = Depends(obtenir_tickets)):
    t = tickets.changer_statut(ticket_id, "ouvert")
    _ticket_ou_404(t)
    return {"ok": True, "statut": t["statut"]}


@app.get("/reponses")
def reponses_publiques(request: Request, app_nom: str = Query(..., alias="app", max_length=60),
                       cle: str = Query(..., max_length=128), utilisateur: str = Query(..., max_length=64),
                       tickets: Tickets = Depends(obtenir_tickets)):
    """Réponses du support destinées à l'auteur d'un signalement (clé publique d'app + id opaque).
    L'identifiant doit être NON DEVINABLE (>= 16 caractères) : sinon l'énumération lirait les réponses d'autrui."""
    if not _par_ip_lecture.autoriser(_ip_client(request)):
        raise HTTPException(429, "Trop de requêtes.")
    if not signalement.cle_valide(app_nom, cle, signalement.cles_publiques(os.getenv("SUPPORT_SIGNAL_KEYS", ""))) \
            or app_nom not in _apps():
        raise HTTPException(403, "Refusé.")
    if len(utilisateur) < signalement.UTILISATEUR_MIN:
        return {"reponses": []}
    return {"reponses": tickets.reponses_pour(app_nom, utilisateur)}
