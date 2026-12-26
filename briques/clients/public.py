"""La page des clients (port 6340) : la SEULE application exposée sur internet.

Aucune route de gestion ici. L'accès tient au jeton du lien (30 jours, révocable).
"""
from __future__ import annotations

import json
import logging
import os

from fastapi import Depends, FastAPI, Form, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from starlette.exceptions import HTTPException as ErreurHttp

import carte
import etapes
import forge
import pages
import stockage

log = logging.getLogger("clients")
app = FastAPI(title="Clients — page publique", docs_url=None, redoc_url=None, openapi_url=None)


@app.middleware("http")
async def discretion(request: Request, call_next):
    r = await call_next(request)
    r.headers["Cache-Control"] = "no-store"
    r.headers["Referrer-Policy"] = "no-referrer"
    r.headers["X-Robots-Tag"] = "noindex"
    r.headers["X-Content-Type-Options"] = "nosniff"
    r.headers["X-Frame-Options"] = "DENY"
    return r


@app.exception_handler(404)
async def introuvable(request: Request, exc):
    return HTMLResponse(pages.INTROUVABLE, status_code=404)


@app.exception_handler(ErreurHttp)
async def erreur(request: Request, exc):
    return HTMLResponse(pages.erreur(str(exc.detail), request.path_params.get("jeton")),
                        status_code=exc.status_code)


@app.exception_handler(RequestValidationError)
async def requete_illisible(request: Request, exc):
    return HTMLResponse(pages.erreur("Cette demande n'est pas comprise.", request.path_params.get("jeton")),
                        status_code=422)


def projet_du_lien(jeton: str) -> dict:
    p = stockage.par_jeton(jeton)
    if p is None:
        raise HTTPException(404)
    return p


def retour(jeton: str) -> RedirectResponse:
    return RedirectResponse(f"/c/{jeton}", status_code=303)


@app.get("/sante")
def sante():
    return {"ok": True}


@app.get("/c/{jeton}", response_class=HTMLResponse)
async def voir(jeton: str, retour: str = "", p: dict = Depends(projet_du_lien)):
    p = await etapes.actualiser(p)
    return pages.page_projet(p, jeton, p["devis"].get("emetteur") or {}, retour == "paiement")


@app.post("/c/{jeton}/decision")
def decision(jeton: str, request: Request, decision: str = Form(""), nom: str = Form(""),
             p: dict = Depends(projet_du_lien)):
    nom = nom.strip()
    if decision not in ("accepte", "refuse") or not 2 <= len(nom) <= 100:
        raise HTTPException(422, "Indiquez votre nom et votre décision.")
    ip = request.headers.get("CF-Connecting-IP") or (request.client.host if request.client else "")
    if not stockage.decider(p["id"], decision, nom, ip) \
            and stockage.lire_projet(p["id"], None)["statut"] != decision:  # double clic : rien à dire
        raise HTTPException(409, "La décision sur ce devis est déjà enregistrée.")
    mot = "accepté" if decision == "accepte" else "refusé"
    stockage.evenement(p, f"decision:{p['id']}", f"{nom} a {mot} le devis.")
    return retour(jeton)


@app.post("/c/{jeton}/etapes/{rang}/valider")
def valider(jeton: str, rang: int, p: dict = Depends(projet_du_lien)):
    e = etapes.trouver(p, rang)
    deja = e["condition"] == "validation" and e["etat"] not in ("a_venir", "livree")
    if not deja and (p["statut"] != "accepte"
                     or not stockage.maj_etape(p["id"], rang, ("livree",), etat="validee")):
        raise HTTPException(409, "Il n'y a rien à valider sur cette étape.")
    if e["condition"] == "validation":  # la clé unique évite le doublon
        stockage.evenement(p, f"valide:{p['id']}:{rang}", f"le client a validé l'étape {rang} ({e['libelle']}).")
    return retour(jeton)


@app.get("/c/{jeton}/factures/{rang}.pdf")
async def facture(jeton: str, rang: int, p: dict = Depends(projet_du_lien)):
    e = etapes.trouver(p, rang)
    if e["etat"] not in ("facturee", "payee") or not e["facture_id"]:
        raise HTTPException(404)
    try:
        data = await forge.pdf(e["facture_id"])
    except HTTPException:  # le détail interne ne regarde pas le client
        raise HTTPException(502, "La facture est momentanément indisponible.")
    return Response(data, media_type="application/pdf",
                    headers={"Content-Disposition": f'attachment; filename="facture-{rang}.pdf"'})


async def _ouvrir_stripe(jeton: str, rang: int, moyen: str, request: Request, p: dict):
    e = await etapes.rafraichir(p, etapes.trouver(p, rang))  # jamais de paiement sur une facture soldée
    if e["etat"] != "facturee" or etapes.en_cours(e):
        raise HTTPException(409, "Cette étape n'attend pas de paiement.")
    base = (os.environ.get("CLIENTS_PUBLIC_URL") or str(request.base_url)).rstrip("/")
    ici = f"{base}/c/{jeton}"
    import stripe

    try:
        if e["session_id"]:
            s = carte.lire(e["session_id"])
            if s.status == "complete":  # paiement fait, confirmation en route
                return retour(jeton)
            if s.status == "open":
                if s.success_url == f"{ici}?retour=paiement" and s.payment_method_types == [moyen]:
                    return RedirectResponse(s.url, status_code=303)
                carte.expirer(e["session_id"])
        s = carte.session(p, e, ici, moyen)
    except stripe.StripeError as ex:
        log.warning("Stripe Checkout : %s", ex)
        raise HTTPException(502, "Le paiement en ligne est momentanément indisponible.")
    stockage.maj_etape(p["id"], rang, ("facturee",), session_id=s.id)
    return RedirectResponse(s.url, status_code=303)


@app.post("/c/{jeton}/etapes/{rang}/carte")
async def payer_par_carte(jeton: str, rang: int, request: Request, p: dict = Depends(projet_du_lien)):
    if not carte.configuree():
        raise HTTPException(404)
    return await _ouvrir_stripe(jeton, rang, "card", request, p)


@app.post("/c/{jeton}/etapes/{rang}/sepa")
async def payer_par_prelevement(jeton: str, rang: int, request: Request,
                                p: dict = Depends(projet_du_lien)):
    if not carte.sepa():
        raise HTTPException(404)
    return await _ouvrir_stripe(jeton, rang, "sepa_debit", request, p)


@app.post("/c/{jeton}/mandat/revoquer")
def revoquer_mandat(jeton: str, p: dict = Depends(projet_du_lien)):
    if p["mandat"]:
        import stripe

        try:
            carte.detacher(p["mandat"]["moyen"])
        except stripe.StripeError as ex:
            log.warning("Mandat non détaché : %s", ex)
            raise HTTPException(502, "Impossible de retirer l'autorisation pour le moment.")
        stockage.definir_mandat(p["id"], None)
    return retour(jeton)


def _etape_de(meta: dict) -> tuple[dict | None, dict | None]:
    p = stockage.lire_projet(str(meta.get("projet_id")), None)
    e = next((x for x in p["etapes"] if str(x["rang"]) == meta.get("rang")), None) if p else None
    return p, e


def _signaler_paiement(p: dict, e: dict) -> None:
    stockage.evenement(p, f"paye:{p['id']}:{e['rang']}",
                       f"💶 étape {e['rang']} payée en ligne : {pages.euros(e['montant_cents'])}.")


async def _recevoir(p: dict, e: dict, ref: str, devise, montant) -> None:
    """Un paiement confirmé par Stripe : encaissé une fois, ou signalé."""
    e = await etapes.rafraichir(p, e)
    if ref == e["paiement_ref"] and e["etat"] == "payee":
        _signaler_paiement(p, e)  # rejeu : l'événement a pu manquer (réponse de Forge perdue)
        return
    if (e["etat"] != "facturee" or e["paiement_ref"] not in (None, ref) or devise != "eur"
            or montant != e["montant_cents"]):
        log.error("Paiement Stripe %s en trop ou non rapproché (projet %s, étape %s).",
                  ref, p["id"], e["rang"])
        stockage.noter(p["id"], e["rang"],
                       alerte=f"paiement en trop ou d'un autre montant ({ref}) : à rembourser dans Stripe")
        stockage.evenement(p, f"trop:{ref}", f"⚠️ paiement en trop sur l'étape {e['rang']} : à vérifier dans Stripe.")
        return
    stockage.maj_etape(p["id"], e["rang"], ("facturee",), paiement_ref=ref)
    await etapes.encaisser(p, e["rang"])
    stockage.noter(p["id"], e["rang"], prelevement=None)
    _signaler_paiement(p, e)


async def _prelevement(type_: str, pi: dict, p: dict, e: dict) -> None:
    ref, refus = str(pi.get("id")), f"refuse:{pi.get('id')}"
    if type_ == "payment_intent.payment_failed":
        if e["etat"] == "facturee":
            stockage.noter(p["id"], e["rang"], prelevement=refus, session_id=None,
                           alerte=f"prélèvement refusé par la banque ({ref})")
            stockage.evenement(p, f"refus:{ref}", f"⚠️ prélèvement refusé par la banque (étape {e['rang']}).")
        return
    if e["prelevement"] == refus:
        return  # arrivé après le refus
    if pi.get("setup_future_usage") == "off_session" and pi.get("customer") and pi.get("payment_method"):
        stockage.definir_mandat(p["id"], {"client": pi["customer"], "moyen": pi["payment_method"]})
    if type_ == "payment_intent.succeeded":
        await _recevoir(p, e, ref, pi.get("currency"), pi.get("amount_received"))
    elif e["etat"] == "facturee":
        stockage.noter(p["id"], e["rang"], prelevement=ref)


@app.post("/stripe/webhook")
async def webhook(request: Request):
    if not carte.configuree():
        raise HTTPException(404)
    import stripe

    corps = await request.body()
    try:
        stripe.Webhook.construct_event(corps, request.headers.get("Stripe-Signature"), carte.secret_webhook())
    except (ValueError, stripe.SignatureVerificationError):
        raise HTTPException(400, "Signature invalide.")
    evenement = json.loads(corps)
    type_ = str(evenement.get("type"))
    s = (evenement.get("data") or {}).get("object") or {}
    meta = s.get("metadata") or {}
    try:
        if type_ == "charge.dispute.created":
            trouve = stockage.par_paiement(str(s.get("payment_intent")))
            if trouve:
                stockage.noter(*trouve, alerte=f"prélèvement contesté ({s.get('payment_intent')}) : "
                                               "la banque du client a repris la somme")
                stockage.evenement(stockage.lire_projet(trouve[0], None), f"litige:{s.get('payment_intent')}",
                                   f"⚠️ prélèvement contesté (étape {trouve[1]}) : la somme a été reprise.")
        elif type_ == "checkout.session.completed":
            p, e = _etape_de(meta)
            # Le prélèvement se suit par son PaymentIntent ; pas à nous ou pas payé : rien.
            if e and meta.get("moyen") != "sepa" and s.get("payment_status") == "paid":
                await _recevoir(p, e, str(s.get("id")), s.get("currency"), s.get("amount_total"))
        elif type_.startswith("payment_intent.") and meta.get("moyen") == "sepa":
            p, e = _etape_de(meta)
            if e and type_ in ("payment_intent.processing", "payment_intent.succeeded",
                               "payment_intent.payment_failed"):
                await _prelevement(type_, s, p, e)
    except HTTPException as ex:
        log.error("Encaissement non enregistré, Stripe réessaiera : %s", ex.detail)
        raise HTTPException(500, "Enregistrement impossible.")
    return {"ok": True}
