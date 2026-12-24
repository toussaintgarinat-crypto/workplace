"""Données de test S286 : une structure avec SIRET, son pôle, ses factures."""
import datetime
from decimal import Decimal as D

import pytest_asyncio
from sqlalchemy import text

from tests.s241_outils import base  # noqa: F401

SIRET = "13383792200011"
SIREN = "133837922"
DEBUT = datetime.date(2027, 3, 3)


@pytest_asyncio.fixture
async def tva(base, monkeypatch):  # noqa: F811
    from app import db, email

    async def muet(*a):  # aucun test ne doit joindre un vrai serveur SMTP
        return None

    monkeypatch.setattr(email, "send", muet)

    async with db.engine.begin() as conn:
        await conn.execute(text(
            "TRUNCATE encaissements, tva_reglages, tva_journal, factures_docs, poles, ventures CASCADE"))
    yield


async def ajouter(obj):
    from app.db import SessionLocal

    async with SessionLocal() as s:
        s.add(obj)
        await s.commit()
        await s.refresh(obj)
    return obj


async def structure(siret=SIRET, proprietaire="u", nom="YOP", **emetteur):
    """Renvoie (venture, pôle)."""
    from app.models import Poles, Ventures

    em = {"raison_sociale": nom, "siret": siret, "adresse": "1 rue X", **emetteur}
    v = await ajouter(Ventures(nom=nom, owner_id=proprietaire, profil_entreprise={"emetteur": em}))
    p = await ajouter(Poles(venture_id=str(v.id), nom="Ventes", type="sales", owner_id=proprietaire))
    return v, p


async def facture(pole, ht="100.00", ttc=None, statut="envoyée", numero="F1", user="u", **kw):
    from app.models import FacturesDocs

    champs = dict(user_id=user, pole_id=pole.id, numero=numero, type="facture", client_nom="C",
                  client_adresse="2 rue Y", statut=statut, total_ht=D(ht), total_ttc=D(ttc or ht),
                  total_tva=D(ttc or ht) - D(ht),
                  lignes='[{"description":"A","quantite":1,"prixUnitaire":%s,"tva":0}]' % ht)
    return await ajouter(FacturesDocs(**{**champs, **kw}))


async def reglage(siren=SIREN, proprietaire="u", **kw):
    from app.models import TvaReglages

    champs = dict(siren=siren, proprietaire=proprietaire, debut_activite=DEBUT, nature="services",
                  email_alerte="moi@exemple.fr")
    return await ajouter(TvaReglages(**{**champs, **kw}))


async def lire(modele, *cond):
    from sqlalchemy import select
    from app.db import SessionLocal

    async with SessionLocal() as s:
        return list((await s.execute(select(modele).where(*cond))).scalars().all())
