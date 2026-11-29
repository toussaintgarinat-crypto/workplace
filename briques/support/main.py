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
from fastapi.responses import JSONResponse
from fastapi.middleware.cors import CORSMiddleware

import diagnostic
from glitchtip import ErreurGlitchTip, GlitchTip
from tickets import Tickets

log = logging.getLogger("support")

app = FastAPI(title="Support — incidents", version="0.1.0", docs_url=None, redoc_url=None, openapi_url=None)


@app.exception_handler(RequestValidationError)
async def _validation_sans_echo(_: Request, __: RequestValidationError):
    """422 fixe : jamais d'écho de la valeur fautive ni du détail de validation."""
    return JSONResponse({"detail": "Paramètre invalide."}, status_code=422)

_cors = [o.strip() for o in os.getenv("CORS_ORIGINS", "").split(",") if o.strip()]
app.add_middleware(CORSMiddleware, allow_origins=_cors, allow_methods=["GET", "POST"], allow_headers=["*"])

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
            "glitchtip_configure": bool(os.getenv("GLITCHTIP_URL") and os.getenv("GLITCHTIP_TOKEN")),
            "apps": _apps()}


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
    return diagnostic.fiche(t, evenement, tickets.historique(ticket_id), raison)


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
