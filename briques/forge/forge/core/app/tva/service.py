"""Franchise TVA : lecture et écriture en base. Le calcul est dans `calcul.py`.

Les seuils sont ceux de l'entreprise : on additionne par SIREN toutes les structures du groupe
de comptes. Un réglage absent = module inactif pour ce SIREN.
"""
from __future__ import annotations

import datetime
import logging
import re
import uuid
from decimal import Decimal

from fastapi import HTTPException
from sqlalchemy import delete, desc, func, select
from sqlalchemy.dialects.postgresql import insert

from app import delegation, email
from app.db import SessionLocal
from app.emetteur import emetteur_de_pole
from app.models import Encaissements, FacturesDocs, Poles, TvaJournal, TvaReglages, Ventures
from app.tva import argent, calcul

log = logging.getLogger("forge.tva")

NON_VALIDES = ("brouillon", "annulée", None)


def siren_de(emetteur: dict | None) -> str | None:
    chiffres = re.sub(r"\D", "", str((emetteur or {}).get("siret") or ""))
    return chiffres[:9] if len(chiffres) >= 9 else None


async def siren_de_pole(pole_id) -> str | None:
    return siren_de(await emetteur_de_pole(pole_id)) if pole_id else None


async def siren_de_facture(doc) -> str | None:
    """SIREN d'origine : celui figé à la validation, sinon celui de la structure."""
    return siren_de(doc.emetteur_fige) or await siren_de_pole(doc.pole_id)


async def reglage(siren: str | None, proprietaires) -> TvaReglages | None:
    if not siren:
        return None
    async with SessionLocal() as s:
        return (await s.execute(select(TvaReglages).where(
            TvaReglages.siren == siren, TvaReglages.proprietaire.in_(list(proprietaires))
        ).order_by(TvaReglages.proprietaire))).scalars().first()


async def factures(reg) -> list[FacturesDocs]:
    """Factures (brouillons compris) émises sous ce SIREN."""
    comptes = list(delegation.groupe(reg.proprietaire))
    async with SessionLocal() as s:
        structures = (await s.execute(select(Ventures).where(Ventures.owner_id.in_(comptes)))).scalars().all()
        ids = {str(v.id) for v in structures
               if siren_de((v.profil_entreprise or {}).get("emetteur")) == reg.siren}
        poles = {p.id for p in (await s.execute(select(Poles))).scalars().all() if str(p.venture_id) in ids}
        docs = (await s.execute(select(FacturesDocs).where(
            FacturesDocs.user_id.in_(comptes), FacturesDocs.type == "facture"))).scalars().all()
    return [d for d in docs
            if (siren_de(d.emetteur_fige) == reg.siren if siren_de(d.emetteur_fige) else d.pole_id in poles)]


def _jour(texte: str | None) -> datetime.date | None:
    try:
        return datetime.date.fromisoformat((texte or "")[:10])
    except ValueError:
        return None


async def recettes(reg, docs: list[FacturesDocs] | None = None) -> list[calcul.Recette]:
    """Services : à l'encaissement. Ventes : à la livraison (les acomptes antérieurs à leur date)."""
    docs = await factures(reg) if docs is None else docs
    async with SessionLocal() as s:
        encs = (await s.execute(select(Encaissements).where(
            Encaissements.siren == reg.siren,
            Encaissements.user_id.in_(list(delegation.groupe(reg.proprietaire)))))).scalars().all()
    livrees = {d.id: (d, _jour(d.date_prestation)) for d in docs
               if d.nature_operation == "ventes" and d.statut not in NON_VALIDES and _jour(d.date_prestation)}
    par_id = {d.id: d for d in docs}
    out, acomptes = [], {}
    for e in encs:
        if e.facture_id not in livrees:
            d = par_id.get(e.facture_id)
            nature = (d.nature_operation if d else e.nature) or _nature_defaut(reg)
            out.append(calcul.Recette(e.jour, e.montant_ht, nature))
        elif e.jour < livrees[e.facture_id][1]:
            out.append(calcul.Recette(e.jour, e.montant_ht, "ventes"))
            acomptes[e.facture_id] = acomptes.get(e.facture_id, Decimal(0)) + e.montant_ht
    for fid, (d, livraison) in livrees.items():
        reste = d.total_ht - acomptes.get(fid, Decimal(0))
        if reste > 0:
            out.append(calcul.Recette(livraison, reste, "ventes"))
    return out


async def journaliser(reg, evenement: str, ancien: str, nouveau: str, cumul, auteur: str,
                      cle: str | None = None) -> bool:
    """Ajout seul. `False` si la clé existait déjà (alerte déjà signalée)."""
    async with SessionLocal() as s:
        cree = (await s.execute(insert(TvaJournal).values(
            siren=reg.siren, proprietaire=reg.proprietaire, evenement=evenement, ancien=ancien,
            nouveau=nouveau, cumul=argent.au_centime(argent.dec(cumul)), auteur=auteur, cle=cle,
        ).on_conflict_do_nothing().returning(TvaJournal.id))).first()
        await s.commit()
    return cree is not None


async def _dernier(reg, evenement: str) -> str:
    async with SessionLocal() as s:
        ligne = (await s.execute(select(TvaJournal).where(
            TvaJournal.siren == reg.siren, TvaJournal.proprietaire == reg.proprietaire,
            TvaJournal.evenement == evenement).order_by(desc(TvaJournal.jour)).limit(1))).scalar_one_or_none()
    return ligne.nouveau if ligne else ""


_LIBELLES = {"base_80": "80 % du seuil de base", "base_90": "90 % du seuil de base",
             "base_100": "seuil de base atteint", "majore": "seuil majoré dépassé : la TVA est due"}


async def _prevenir(reg, annee: int, alerte: str, total: Decimal, auteur: str) -> None:
    cle = f"{annee}:mail:{alerte}"
    if not reg.email_alerte or await _journalisee(reg, cle):
        return
    try:
        await email.send(reg.email_alerte, f"TVA {annee} : {_LIBELLES[alerte]}",
                         f"<p>Entreprise {reg.siren} : {_LIBELLES[alerte]}. Cumul {annee} : "
                         f"{total} € HT. Détail dans Forge, écran Facturation.</p>")
        await journaliser(reg, "alerte_envoyee", "", alerte, total, auteur, cle=cle)
    except Exception as e:  # noqa: BLE001 — le bandeau et le journal restent
        log.warning("Alerte TVA non envoyée : %s", e)


async def _journalisee(reg, cle: str) -> bool:
    async with SessionLocal() as s:
        return (await s.execute(select(TvaJournal.id).where(
            TvaJournal.siren == reg.siren, TvaJournal.proprietaire == reg.proprietaire,
            TvaJournal.cle == cle))).first() is not None


async def signaler(reg, annee: int, recettes_: list, auteur: str) -> None:
    """Journalise chaque alerte une fois par année et prévient par courriel."""
    total = calcul.cumul(recettes_, annee)[0]
    for a in calcul.alertes(recettes_, annee, reg.debut_activite):
        await journaliser(reg, "alerte", "", a, total, auteur, cle=f"{annee}:{a}")
        await _prevenir(reg, annee, a, total, auteur)


async def verifier(siren: str | None, proprietaire: str, annee: int, auteur: str) -> None:
    """Après un paiement ou une livraison : ne doit jamais faire échouer l'écriture."""
    try:
        reg = await reglage(siren, delegation.groupe(proprietaire))
        if reg:
            await signaler(reg, annee, await recettes(reg), auteur)
    except Exception as e:  # noqa: BLE001
        log.warning("Vérification des seuils TVA impossible : %s", e)


def _resume(d) -> dict:
    return {"id": str(d.id), "numero": d.numero, "client": d.client_nom, "montant_ht": float(d.total_ht or 0)}


async def suivi(reg, jour: datetime.date, auteur: str) -> dict:
    docs = await factures(reg)
    rs = await recettes(reg, docs)
    debut, annee = reg.debut_activite, jour.year
    total, services = calcul.cumul(rs, annee)
    seuils = calcul.seuils_applicables(annee, debut)
    _, verifies = calcul.seuils_annee(annee)
    due = calcul.date_tva_due(rs, debut)
    alertes = calcul.alertes(rs, annee, debut)
    etat = calcul.etat(reg.statut, reg.date_effet, reg.option_demandee, rs, debut, jour)

    valeurs = " / ".join(str(v) for v in (seuils.base_services, seuils.majore_services,
                                          seuils.base_ventes, seuils.majore_ventes))
    ancien = await _dernier(reg, "seuils")
    await journaliser(reg, "seuils", ancien, valeurs, total, auteur, cle=f"{annee}:seuils:{valeurs}")
    ancien = await _dernier(reg, "etat")
    if etat != ancien:
        await journaliser(reg, "etat", ancien, etat, total, auteur)
    await signaler(reg, annee, rs, auteur)

    a_risque = []
    for d in docs:
        if d.statut != "brouillon":
            continue
        ajout = calcul.Recette(jour, d.total_ht or Decimal(0), d.nature_operation or _nature_defaut(reg))
        if set(calcul.alertes([*rs, ajout], annee, debut)) - set(alertes):
            a_risque.append(_resume(d))
    a_rectifier = [_resume(d) for d in docs
                   if due and d.statut not in NON_VALIDES
                   and (d.regime_tva == "franchise" or (not d.regime_tva and not d.total_tva))
                   and (d.date_prestation or d.date_emission or "") >= due.isoformat()]
    return {
        "etat": etat, "annee": annee, "cumul": float(total), "cumul_services": float(services),
        "seuils": {k: float(v) for k, v in vars(seuils).items()}, "seuils_verifies": verifies,
        "ratio": float(calcul.ratio_base(rs, annee, debut)), "alertes": alertes,
        "date_tva_due": due.isoformat() if due else None,
        "factures_a_rectifier": a_rectifier, "factures_a_risque": a_risque,
    }


def _nature_defaut(reg) -> str:
    return "ventes" if reg.nature == "ventes" else "services"


async def reste_du(s, doc) -> Decimal:
    payes = (await s.execute(select(Encaissements.montant_ttc).where(
        Encaissements.facture_id == doc.id))).scalars().all()
    return argent.au_centime(argent.dec(doc.total_ttc)) - sum(payes, Decimal(0))


async def a_des_encaissements(s, facture_id) -> bool:
    return (await s.execute(select(Encaissements.id).where(
        Encaissements.facture_id == facture_id).limit(1))).first() is not None


async def encaisse_par_facture(s, ids: list) -> dict:
    lignes = (await s.execute(select(Encaissements.facture_id, func.sum(Encaissements.montant_ttc)).where(
        Encaissements.facture_id.in_(ids)).group_by(Encaissements.facture_id))).all()
    return {fid: total for fid, total in lignes}


async def effacer_encaissements(s, facture_id) -> None:
    await s.execute(delete(Encaissements).where(Encaissements.facture_id == facture_id))


async def reglage_de_document(doc) -> TvaReglages | None:
    return await reglage(await siren_de_facture(doc), delegation.groupe(doc.user_id))


async def encaisser(siren: str | None, proprietaire: str | None, facture_id, jour: datetime.date,
                    montant_ttc: Decimal, nature: str, moyen: str, note: str, auteur: str) -> Encaissements:
    """Avec `facture_id`, le SIREN, le compte et la nature viennent de la facture."""
    montant = argent.au_centime(argent.dec(montant_ttc))
    if montant <= 0:
        raise HTTPException(422, "Montant d'encaissement positif attendu.")
    async with SessionLocal() as s:
        doc = None
        if facture_id:
            doc = (await s.execute(select(FacturesDocs).where(FacturesDocs.id == facture_id)
                                   .with_for_update())).scalar_one_or_none()
            if doc is None or doc.type != "facture":
                raise HTTPException(404, "Facture introuvable.")
            if doc.statut in NON_VALIDES:
                raise HTTPException(409, "Valide la facture avant d'enregistrer un encaissement.")
            reste = await reste_du(s, doc)
            if montant > reste:
                raise HTTPException(422, f"Il reste {reste} € à encaisser sur cette facture.")
            deja = (await s.execute(select(Encaissements.montant_ht).where(
                Encaissements.facture_id == doc.id))).scalars().all()
            total_ht = argent.dec(doc.total_ht)
            ht = total_ht - sum(deja, Decimal(0)) if montant == reste \
                else argent.au_centime(montant * total_ht / argent.dec(doc.total_ttc))
            siren, proprietaire = await siren_de_facture(doc), doc.user_id
            nature = doc.nature_operation or nature
            if montant == reste:
                doc.statut, doc.date_paiement = "payée", jour.isoformat()
                doc.updated_at = datetime.datetime.utcnow()
        else:
            ht = montant
        enc = Encaissements(user_id=proprietaire, facture_id=doc.id if doc else None, siren=siren or "",
                            jour=jour, montant_ttc=montant, montant_ht=ht, nature=nature,
                            moyen=moyen or "", note=note or "")
        s.add(enc)
        await s.commit()
        await s.refresh(enc)
    await verifier(siren, proprietaire, jour.year, auteur)
    return enc


async def solder(doc, jour: datetime.date, auteur: str) -> Encaissements | None:
    """Encaisse le reste dû ; sans effet s'il n'y en a plus."""
    async with SessionLocal() as s:
        reste = await reste_du(s, doc)
    if reste <= 0:
        return None
    return await encaisser(None, None, doc.id, jour, reste, "services", "", "", auteur)


async def supprimer_encaissement(ident: uuid.UUID, auteur: str) -> None:
    async with SessionLocal() as s:
        enc = await s.get(Encaissements, ident)
        if enc is None:
            raise HTTPException(404, "Encaissement introuvable.")
        siren, proprietaire, montant, jour = enc.siren, enc.user_id, enc.montant_ttc, enc.jour
        if enc.facture_id:
            doc = await s.get(FacturesDocs, enc.facture_id)
            if doc.statut == "payée":
                doc.statut, doc.date_paiement = "envoyée", ""
        await s.delete(enc)
        await s.commit()
    reg = await reglage(siren, delegation.groupe(proprietaire))
    if reg:
        await journaliser(reg, "encaissement_supprime", f"{montant} € le {jour}", "", montant, auteur)
