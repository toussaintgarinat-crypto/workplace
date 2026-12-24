"""Router facturation. Portage de routes/facturation.ts (S131). Monté /api, protégé.

Factures & devis : numérotation auto (FACT/DEVIS-AAAA-NNNN), calcul des totaux
HT/TVA/TTC, transformation devis→facture. Les lignes sont stockées en JSON-string
(parité Drizzle) ; la création renvoie les lignes désérialisées comme le Bun.
"""

from __future__ import annotations

import datetime
import json
import logging
import uuid as uuidlib

from fastapi import APIRouter, Body, Depends, HTTPException, Request
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field
from sqlalchemy import and_, desc, func, select, update

from app.auth import UserContext, get_current_user
from app.db import SessionLocal
from app.delegation import groupe, ids_visibles
from app.models import FacturesDocs, Poles, Ventures
from app.serde import facture_doc
from app.tva import argent, service, validation

router = APIRouter()
log = logging.getLogger("forge.facturation")


def _uuid(v: str | None):
    try:
        return uuidlib.UUID(v)
    except (ValueError, TypeError):
        return None


async def _next_numero(s, type_: str, user_id: str, prefixe: str | None = None) -> str:
    """Délègue à `app.emetteur.prochain_numero` : MAX+1 par suite (type, structure)."""
    from app.emetteur import prochain_numero
    return await prochain_numero(s, type_, user_id, prefixe)


async def _pole_de_structure(venture_id: str, ids: list[str]) -> tuple[str, str]:
    """(pôle commercial, à défaut le premier ; propriétaire) d'une structure accessible à l'appelant."""
    vu = _uuid(venture_id)
    async with SessionLocal() as s:
        v = (await s.execute(select(Ventures).where(
            and_(Ventures.id == vu, Ventures.owner_id.in_(ids))))).scalars().all() if vu else []
        if not v:
            raise HTTPException(status_code=404, detail="Structure introuvable")
        poles = (await s.execute(select(Poles).where(Poles.venture_id == str(vu)))).scalars().all()
    pole = next((p for p in poles if p.type == "sales"), None) or (poles[0] if poles else None)
    if pole is None:
        raise HTTPException(status_code=409, detail="Cette structure n'a aucun pôle")
    return str(pole.id), v[0].owner_id


class Ligne(BaseModel):
    description: str
    quantite: float = 1
    prixUnitaire: float = 0
    tva: float | None = None  # None = taux par défaut du document


class DocBody(BaseModel):
    type: str = "facture"
    clientNom: str = Field(min_length=1)
    clientEmail: str | None = None
    clientAdresse: str | None = None
    lignes: list[Ligne] = Field(default_factory=list)
    tvaTaux: float | None = None  # None = 0 en franchise suivie, sinon 20
    notes: str | None = None
    conditions: str | None = None
    dateEmission: str | None = None
    dateEcheance: str | None = None
    poleId: str | None = None
    ventureId: str | None = None
    datePrestation: str | None = None
    natureOperation: str | None = None


@router.get("/facturation", dependencies=[Depends(get_current_user)])
async def list_docs(type: str | None = None, user: UserContext = Depends(get_current_user)):
    conds = [FacturesDocs.user_id.in_(ids_visibles(user))]
    if type:
        conds.append(FacturesDocs.type == type)
    async with SessionLocal() as s:
        docs = (await s.execute(
            select(FacturesDocs).where(and_(*conds)).order_by(desc(FacturesDocs.created_at))
        )).scalars().all()
        encaisse = await service.encaisse_par_facture(s, [d.id for d in docs])
    stats = {"caTotal": argent.dec(0), "caEnAttente": argent.dec(0), "nbFactures": 0, "nbDevis": 0}
    for d in docs:
        ttc = argent.dec(d.total_ttc)
        recu = encaisse.get(d.id, ttc if d.statut == "payée" else argent.dec(0))
        stats["caTotal"] += recu
        if d.statut in ("envoyée", "envoyé"):
            stats["caEnAttente"] += ttc - recu
        if d.type == "facture":
            stats["nbFactures"] += 1
        if d.type == "devis":
            stats["nbDevis"] += 1
    stats["caTotal"], stats["caEnAttente"] = float(stats["caTotal"]), float(stats["caEnAttente"])
    return {"items": [facture_doc(d) for d in docs], "stats": stats}


@router.get("/facturation/{did}", dependencies=[Depends(get_current_user)])
async def get_doc(did: str, user: UserContext = Depends(get_current_user)):
    duid = _uuid(did)
    async with SessionLocal() as s:
        doc = (await s.execute(
            select(FacturesDocs).where(and_(FacturesDocs.id == duid, FacturesDocs.user_id.in_(ids_visibles(user))))
        )).scalar_one_or_none() if duid else None
    if doc is None:
        raise HTTPException(status_code=404, detail="Not found")
    return facture_doc(doc)


@router.post("/facturation", dependencies=[Depends(get_current_user)])
async def create_doc(body: DocBody, user: UserContext = Depends(get_current_user)):
    proprietaire = user.sub
    if body.ventureId:
        body.poleId, proprietaire = await _pole_de_structure(body.ventureId, ids_visibles(user))
    if body.tvaTaux is None:
        reg = await service.reglage(await service.siren_de_pole(body.poleId), groupe(proprietaire))
        body.tvaTaux = 0 if reg and reg.statut != "assujetti" else 20
    lignes_arr = [{**l.model_dump(), "tva": body.tvaTaux if l.tva is None else l.tva} for l in body.lignes]
    total_ht, total_tva, total_ttc = argent.totaux(lignes_arr, body.tvaTaux)
    # S266 — rattaché à une structure (poleId → venture) : suite de numéros propre à la structure.
    from app.emetteur import emetteur_de_pole, prefixe_numerotation
    prefixe = prefixe_numerotation(await emetteur_de_pole(body.poleId)) if body.poleId else None
    async with SessionLocal() as s:
        numero = await _next_numero(s, body.type, proprietaire, prefixe)
        doc = FacturesDocs(
            user_id=proprietaire, pole_id=_uuid(body.poleId), numero=numero, type=body.type,
            client_nom=body.clientNom, client_email=body.clientEmail or "",
            client_adresse=body.clientAdresse or "", lignes=json.dumps(lignes_arr),
            total_ht=total_ht, total_tva=total_tva, total_ttc=total_ttc, tva_taux=body.tvaTaux,
            notes=body.notes or "", conditions=body.conditions or "Paiement à 30 jours",
            date_emission=body.dateEmission or "", date_echeance=body.dateEcheance or "",
            statut="brouillon",
            date_prestation=body.datePrestation or "", nature_operation=body.natureOperation or None,
        )
        s.add(doc)
        await s.commit()
        await s.refresh(doc)
    return JSONResponse(status_code=201, content={**facture_doc(doc), "lignes": lignes_arr})


@router.get("/facturation/{did}/pdf", dependencies=[Depends(get_current_user)])
async def pdf_doc(did: str, user: UserContext = Depends(get_current_user)):
    from app import facture_pdf
    from app.emetteur import emetteur_de_document
    duid = _uuid(did)
    async with SessionLocal() as s:
        doc = (await s.execute(
            select(FacturesDocs).where(and_(FacturesDocs.id == duid, FacturesDocs.user_id.in_(ids_visibles(user))))
        )).scalar_one_or_none() if duid else None
    if doc is None:
        raise HTTPException(status_code=404, detail="Not found")
    em = await emetteur_de_document(doc)
    absents = facture_pdf.manquants(doc, em)
    if absents:
        raise HTTPException(status_code=409, detail="PDF impossible, il manque : " + ", ".join(absents))
    try:
        data = await facture_pdf.rendre(doc.numero, facture_pdf.contenu_html(doc, em))
    except Exception as e:  # noqa: BLE001
        log.warning("Rendu PDF impossible (%s) : %s", doc.numero, e)
        raise HTTPException(status_code=502, detail="Service PDF (export) indisponible.")
    return Response(data, media_type="application/pdf",
                    headers={"Content-Disposition": f'attachment; filename="{doc.numero}.pdf"'})


# Mapping champ Drizzle (camelCase) → colonne SQL pour le PATCH "libre". Les totaux n'y sont
# pas : ils sont toujours recalculés ici depuis les lignes (S286).
_PATCH_COLMAP = {
    "type": "type", "clientNom": "client_nom", "clientEmail": "client_email",
    "clientAdresse": "client_adresse", "tvaRaux": "tva_taux", "tvaTaux": "tva_taux",  # tvaRaux = typo historique (parité Drizzle/front), tvaTaux accepté aussi
    "notes": "notes", "conditions": "conditions",
    "dateEmission": "date_emission", "dateEcheance": "date_echeance",
    "datePaiement": "date_paiement", "datePrestation": "date_prestation",
    "natureOperation": "nature_operation",
}
_VERROUILLES = ("lignes", "type", "tvaTaux", "tvaRaux", "datePrestation", "natureOperation")


async def _document(s, did: str, user: UserContext) -> FacturesDocs | None:
    duid = _uuid(did)
    if not duid:
        return None
    return (await s.execute(select(FacturesDocs).where(and_(
        FacturesDocs.id == duid, FacturesDocs.user_id.in_(ids_visibles(user)))))).scalar_one_or_none()


@router.patch("/facturation/{did}", dependencies=[Depends(get_current_user)])
async def update_doc(did: str, body: dict = Body(default={}), user: UserContext = Depends(get_current_user)):
    lignes = body.get("lignes")
    if lignes is not None and not (isinstance(lignes, list) and all(isinstance(l, dict) for l in lignes)):
        raise HTTPException(status_code=422, detail="'lignes' doit être une liste.")
    statut = body.get("statut")
    for cle in ("datePaiement", "datePrestation", "dateEmission"):
        if body.get(cle) and service._jour(str(body[cle])) is None:
            raise HTTPException(status_code=422, detail=f"'{cle}' : date invalide (AAAA-MM-JJ attendu).")
    async with SessionLocal() as s:
        doc = await _document(s, did, user)
        if doc is None:
            return None
        verrou = await validation.verrouillee(doc)
        if verrou and (any(k in body for k in _VERROUILLES) or statut == "brouillon"):
            raise HTTPException(status_code=409, detail="Facture émise : ses lignes, montants et dates de prestation sont définitifs.")
        encaissee = doc.type == "facture" and await service.a_des_encaissements(s, doc.id)
        defaire = encaissee and doc.statut == "payée" and statut not in (None, "payée")
        if verrou and encaissee and (defaire or statut not in (None, "payée", "envoyée")):
            raise HTTPException(status_code=409, detail="Facture encaissée : supprime d'abord l'encaissement.")
        if "type" in body and body["type"] != doc.type and await service.reglage_de_document(doc):
            raise HTTPException(status_code=409, detail="Le type d'un document ne se change pas : transforme le devis.")

        for cle, colonne in _PATCH_COLMAP.items():
            if cle in body:
                setattr(doc, colonne, body[cle])
        if lignes is not None or "tvaTaux" in body or "tvaRaux" in body:
            actuelles = lignes if lignes is not None else json.loads(doc.lignes or "[]")
            defaut = 20 if doc.tva_taux is None else doc.tva_taux
            doc.total_ht, doc.total_tva, doc.total_ttc = argent.totaux(actuelles, defaut)
            doc.lignes = json.dumps(actuelles)
        if statut is not None:
            await validation.appliquer(doc, statut)
            doc.statut = statut
        doc.updated_at = datetime.datetime.utcnow()
        if defaire:  # module inactif : « dépayer » reste possible, comme avant
            await service.effacer_encaissements(s, doc.id)
        await s.commit()
    if statut == "payée" and doc.type == "facture":
        jour = service._jour(doc.date_paiement) or datetime.date.today()
        await service.solder(doc, jour, user.sub)
    if statut is not None:
        await validation.signaler_livraison(doc, user.sub)
    async with SessionLocal() as s:
        doc = await _document(s, did, user)
    return facture_doc(doc)


@router.delete("/facturation/{did}", dependencies=[Depends(get_current_user)])
async def delete_doc(did: str, user: UserContext = Depends(get_current_user)):
    async with SessionLocal() as s:
        doc = await _document(s, did, user)
        if doc is not None:
            if await validation.verrouillee(doc):
                raise HTTPException(status_code=409, detail="Une facture émise ne se supprime pas.")
            await service.effacer_encaissements(s, doc.id)
            await s.delete(doc)
            await s.commit()
    return {"ok": True}


@router.post("/facturation/{did}/transformer", dependencies=[Depends(get_current_user)])
async def transformer(did: str, user: UserContext = Depends(get_current_user)):
    duid = _uuid(did)
    async with SessionLocal() as s:
        devis = (await s.execute(
            select(FacturesDocs).where(and_(FacturesDocs.id == duid, FacturesDocs.user_id.in_(ids_visibles(user))))
        )).scalar_one_or_none() if duid else None
        if devis is None or devis.type != "devis":
            raise HTTPException(status_code=400, detail="Not a devis")
        lignes = json.loads(devis.lignes or "[]")
        total_ht, total_tva, total_ttc = argent.totaux(lignes, 20 if devis.tva_taux is None else devis.tva_taux)
        from app.emetteur import emetteur_de_pole, prefixe_numerotation
        prefixe = prefixe_numerotation(await emetteur_de_pole(devis.pole_id)) if devis.pole_id else None
        numero = await _next_numero(s, "facture", devis.user_id, prefixe)
        facture = FacturesDocs(
            user_id=devis.user_id, pole_id=devis.pole_id, numero=numero, type="facture",
            client_nom=devis.client_nom, client_email=devis.client_email,
            client_adresse=devis.client_adresse, lignes=devis.lignes,
            total_ht=total_ht, total_tva=total_tva, total_ttc=total_ttc, tva_taux=devis.tva_taux,
            statut="brouillon", notes=devis.notes, conditions=devis.conditions,
            date_prestation=devis.date_prestation, nature_operation=devis.nature_operation,
            date_emission=devis.date_emission, date_echeance=devis.date_echeance,
        )
        s.add(facture)
        await s.execute(
            update(FacturesDocs).where(FacturesDocs.id == duid)
            .values(statut="transformé", updated_at=datetime.datetime.utcnow())
        )
        await s.commit()
        await s.refresh(facture)
    return JSONResponse(status_code=201, content=facture_doc(facture))
