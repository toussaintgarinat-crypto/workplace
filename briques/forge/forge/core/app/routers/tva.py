"""Franchise en base de TVA (S286) : réglage, suivi, simulation, bascule, encaissements.

Monté /api, protégé. Le journal n'a qu'une route de lecture.
"""
from __future__ import annotations

import datetime
import uuid as uuidlib
from decimal import Decimal
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import and_, desc, select

from app.auth import UserContext, get_current_user
from app.db import SessionLocal, engine
from app.delegation import groupe, ids_visibles
from app.models import Encaissements, FacturesDocs, TvaJournal, TvaReglages, Ventures
from app.tva import argent, calcul, migration, service, validation

router = APIRouter()


async def _structure(venture_id: uuidlib.UUID | None, user: UserContext) -> tuple[Ventures, str]:
    async with SessionLocal() as s:
        v = await s.get(Ventures, venture_id) if venture_id else None
    if v is None or v.owner_id not in ids_visibles(user):
        raise HTTPException(404, "Structure introuvable.")
    siren = service.siren_de((v.profil_entreprise or {}).get("emetteur"))
    if not siren:
        raise HTTPException(409, "Renseigne le SIRET de cette structure.")
    return v, siren


async def _reglage_actif(venture_id, user) -> TvaReglages:
    v, siren = await _structure(venture_id, user)
    reg = await service.reglage(siren, groupe(v.owner_id))
    if reg is None:
        raise HTTPException(409, "Active d'abord le suivi TVA de cette structure.")
    return reg


def _vue_reglage(r) -> dict:
    iso = lambda d: d.isoformat() if d else None  # noqa: E731
    return {"siren": r.siren, "forme": r.forme, "formeDepuis": iso(r.forme_depuis),
            "debutActivite": iso(r.debut_activite), "nature": r.nature, "rattachement": r.rattachement,
            "statut": r.statut, "optionDemandee": r.option_demandee, "dateEffet": iso(r.date_effet),
            "numeroTva": r.numero_tva}


@router.get("/tva/suivi")
async def suivi(ventureId: uuidlib.UUID, user: UserContext = Depends(get_current_user)):
    v, siren = await _structure(ventureId, user)
    reg = await service.reglage(siren, groupe(v.owner_id))
    if reg is None:
        return {"actif": False}
    return {"actif": True, "reglage": _vue_reglage(reg),
            **await service.suivi(reg, datetime.date.today(), user.sub)}


class Reglage(BaseModel):
    ventureId: uuidlib.UUID
    forme: Literal["micro", "ei_reel", "societe"] = "micro"
    formeDepuis: datetime.date | None = None
    debutActivite: datetime.date
    nature: Literal["services", "ventes", "mixte"] = "services"
    rattachement: Literal["BIC", "BNC", "mixte"] = "BNC"
    optionDemandee: bool = False


def _phrase(r) -> str:
    """Réglage en clair pour le journal."""
    parts = [r.forme + (f" depuis le {r.forme_depuis:%d/%m/%Y}" if r.forme_depuis else ""), r.nature,
             r.rattachement, f"début {r.debut_activite:%d/%m/%Y}"]
    return ", ".join(parts + (["option TVA demandée"] if r.option_demandee else []))


@router.put("/tva/reglage")
async def regler(body: Reglage, user: UserContext = Depends(get_current_user)):
    v, siren = await _structure(body.ventureId, user)
    existant = await service.reglage(siren, groupe(v.owner_id))
    proprietaire = existant.proprietaire if existant else v.owner_id
    ancien = _phrase(existant) if existant else ""
    async with SessionLocal() as s:
        reg = await s.get(TvaReglages, (siren, proprietaire)) \
            or TvaReglages(siren=siren, proprietaire=proprietaire, statut="franchise", numero_tva="")
        reg.forme, reg.forme_depuis, reg.debut_activite = body.forme, body.formeDepuis, body.debutActivite
        reg.nature, reg.rattachement, reg.option_demandee = body.nature, body.rattachement, body.optionDemandee
        reg.email_alerte = getattr(user, "email", "") or ""
        s.add(reg)
        await s.commit()
        await s.refresh(reg)
    vue = _vue_reglage(reg)
    if _phrase(reg) != ancien:
        await service.journaliser(reg, "reglage", ancien, _phrase(reg), 0, user.sub)
    async with engine.begin() as conn:
        await migration.rattacher_siren(conn)
    return vue


class Simulation(BaseModel):
    ventureId: uuidlib.UUID
    montantHt: Decimal | None = None
    jour: datetime.date
    factureId: uuidlib.UUID | None = None
    tauxTva: Decimal = Decimal(20)


@router.post("/tva/simuler")
async def simuler(body: Simulation, user: UserContext = Depends(get_current_user)):
    reg = await _reglage_actif(body.ventureId, user)
    montant, nature = body.montantHt, service._nature_defaut(reg)
    if body.factureId:
        doc = await _facture(body.factureId, user)
        montant, nature = argent.dec(doc.total_ht), doc.nature_operation or nature
    if montant is None:
        raise HTTPException(422, "Donne 'montantHt' ou 'factureId'.")
    ht = argent.au_centime(montant)
    rs = [*await service.recettes(reg), calcul.Recette(body.jour, ht, nature)]
    due = calcul.date_tva_due(rs, reg.debut_activite)
    tva = argent.au_centime(ht * body.tauxTva / 100)
    return {
        "etat": calcul.etat(reg.statut, reg.date_effet, reg.option_demandee, rs, reg.debut_activite, body.jour),
        "cumul": float(calcul.cumul(rs, body.jour.year)[0]),
        "alertes": calcul.alertes(rs, body.jour.year, reg.debut_activite),
        "date_tva_due": due.isoformat() if due else None,
        "franchise": {"ht": float(ht), "tva": 0.0, "ttc": float(ht), "mention": validation.MENTION},
        "tva": {"ht": float(ht), "tva": float(tva), "ttc": float(ht + tva)},
    }


class Checklist(BaseModel):
    demande_sie: bool = False
    numero_recu: bool = False
    date_verifiee: bool = False
    rectifications_relues: bool = False


class Bascule(BaseModel):
    ventureId: uuidlib.UUID
    numeroTva: str
    dateEffet: datetime.date
    checklist: Checklist
    confirmation: bool = False


async def _poser_numero(reg, numero: str) -> None:
    """Le numéro de TVA rejoint la fiche émetteur de chaque structure de ce SIREN."""
    async with SessionLocal() as s:
        for v in (await s.execute(select(Ventures).where(
                Ventures.owner_id.in_(list(groupe(reg.proprietaire)))))).scalars().all():
            profil = dict(v.profil_entreprise or {})
            if service.siren_de(profil.get("emetteur")) == reg.siren:
                v.profil_entreprise = {**profil, "emetteur": {**profil["emetteur"], "tva_intracom": numero}}
        await s.commit()


@router.post("/tva/bascule")
async def bascule(body: Bascule, user: UserContext = Depends(get_current_user)):
    reg = await _reglage_actif(body.ventureId, user)
    if reg.statut == "assujetti":
        raise HTTPException(409, "Cette entreprise est déjà passée à la TVA.")
    if not body.confirmation or not all(body.checklist.model_dump().values()):
        raise HTTPException(422, "Coche toute la checklist et confirme.")
    numero = body.numeroTva.replace(" ", "").upper()
    if not validation.numero_valide(numero, reg.siren):
        raise HTTPException(422, f"Numéro de TVA attendu : FR + 2 caractères + {reg.siren}.")
    avant = await service.suivi(reg, datetime.date.today(), user.sub)
    due = avant["date_tva_due"]
    if due and body.dateEffet.isoformat() > due:
        raise HTTPException(422, f"La TVA est due depuis le {due} : la date d'effet ne peut pas être postérieure.")
    async with SessionLocal() as s:
        r = await s.get(TvaReglages, (reg.siren, reg.proprietaire))
        r.statut, r.date_effet, r.numero_tva = "assujetti", body.dateEffet, numero
        await s.commit()
    await _poser_numero(reg, numero)
    await service.journaliser(reg, "bascule", avant["etat"], f"ASSUJETTI_TVA (effet {body.dateEffet}, {numero})",
                              avant["cumul"], user.sub)
    return _vue_reglage(r)


class Retour(BaseModel):
    ventureId: uuidlib.UUID
    confirmation: bool = False


@router.post("/tva/retour-franchise")
async def retour_franchise(body: Retour, user: UserContext = Depends(get_current_user)):
    reg = await _reglage_actif(body.ventureId, user)
    if not body.confirmation:
        raise HTTPException(422, "Confirmation requise.")
    if reg.statut != "assujetti":
        raise HTTPException(409, "Cette entreprise est déjà en franchise.")
    if any(d.regime_tva == "tva" for d in await service.factures(reg)):
        raise HTTPException(409, "Des factures avec TVA ont été émises : le retour se demande au SIE.")
    async with SessionLocal() as s:
        r = await s.get(TvaReglages, (reg.siren, reg.proprietaire))
        r.statut, r.date_effet, r.option_demandee = "franchise", None, False
        await s.commit()
    cumul = (await service.suivi(r, datetime.date.today(), user.sub))["cumul"]
    await service.journaliser(reg, "retour_franchise", "ASSUJETTI_TVA", "FRANCHISE_BASE", cumul, user.sub)
    return _vue_reglage(r)


async def _facture(facture_id, user) -> FacturesDocs:
    async with SessionLocal() as s:
        doc = (await s.execute(select(FacturesDocs).where(and_(
            FacturesDocs.id == facture_id, FacturesDocs.user_id.in_(ids_visibles(user)))))).scalar_one_or_none()
    if doc is None:
        raise HTTPException(404, "Facture introuvable.")
    return doc


def _vue_encaissement(e) -> dict:
    return {"id": str(e.id), "factureId": str(e.facture_id) if e.facture_id else None, "jour": e.jour.isoformat(),
            "montantTtc": float(e.montant_ttc), "montantHt": float(e.montant_ht), "nature": e.nature,
            "moyen": e.moyen, "note": e.note}


@router.get("/tva/encaissements")
async def encaissements(ventureId: uuidlib.UUID | None = None, factureId: uuidlib.UUID | None = None,
                        user: UserContext = Depends(get_current_user)):
    reste = None
    if factureId:
        doc = await _facture(factureId, user)
        cond = Encaissements.facture_id == doc.id
        async with SessionLocal() as s:
            reste = float(await service.reste_du(s, doc))
    else:
        v, siren = await _structure(ventureId, user)
        cond = and_(Encaissements.siren == siren, Encaissements.user_id.in_(list(groupe(v.owner_id))))
    async with SessionLocal() as s:
        lignes = (await s.execute(select(Encaissements).where(cond).order_by(desc(Encaissements.jour)))).scalars().all()
    return {"items": [_vue_encaissement(e) for e in lignes], "resteDu": reste}


class Encaissement(BaseModel):
    factureId: uuidlib.UUID | None = None
    ventureId: uuidlib.UUID | None = None
    jour: datetime.date
    montantTtc: Decimal
    nature: Literal["services", "ventes"] | None = None  # None = activité de la société
    moyen: str = ""
    note: str = ""


@router.post("/tva/encaissements", status_code=201)
async def ajouter(body: Encaissement, user: UserContext = Depends(get_current_user)):
    siren = proprietaire = None
    if body.factureId:
        await _facture(body.factureId, user)
    else:
        v, siren = await _structure(body.ventureId, user)
        proprietaire = v.owner_id
    e = await service.encaisser(siren, proprietaire, body.factureId, body.jour, body.montantTtc,
                                body.nature or "", body.moyen, body.note, user.sub)
    return _vue_encaissement(e)


@router.delete("/tva/encaissements/{ident}")
async def supprimer(ident: uuidlib.UUID, user: UserContext = Depends(get_current_user)):
    async with SessionLocal() as s:
        e = await s.get(Encaissements, ident)
    if e is None or e.user_id not in ids_visibles(user):
        raise HTTPException(404, "Encaissement introuvable.")
    await service.supprimer_encaissement(ident, user.sub)
    return {"ok": True}


@router.get("/tva/journal")
async def journal(ventureId: uuidlib.UUID, user: UserContext = Depends(get_current_user)):
    reg = await _reglage_actif(ventureId, user)
    async with SessionLocal() as s:
        lignes = (await s.execute(select(TvaJournal).where(
            TvaJournal.siren == reg.siren, TvaJournal.proprietaire == reg.proprietaire
        ).order_by(desc(TvaJournal.jour)))).scalars().all()
    return {"items": [{"jour": j.jour.isoformat(), "auteur": j.auteur, "evenement": j.evenement,
                       "ancien": j.ancien, "nouveau": j.nouveau, "cumul": float(j.cumul)} for j in lignes]}
