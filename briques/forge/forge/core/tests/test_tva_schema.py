"""S286 — migration des montants et reprise, sur base réelle."""
from decimal import Decimal as D

from sqlalchemy import text

from tests.s241_outils import base, integration  # noqa: F401

pytestmark = integration

_INSERT = ("INSERT INTO factures_docs (user_id, numero, client_nom, type, statut, lignes, total_ttc, tva_taux) "
           "VALUES ('u', :n, 'C', 'facture', :s, :l, :t, 20)")


async def test_montants_migres_sans_reecrire_une_facture_emise(base):
    from app.db import engine
    from scripts.init_db import appliquer_schema

    ligne = '[{"quantite":1,"prixUnitaire":100,"tva":20}]'
    async with engine.begin() as conn:
        await conn.execute(text("TRUNCATE factures_docs CASCADE"))
        for col in ("total_ht", "total_tva", "total_ttc", "tva_taux"):
            await conn.execute(text(f"ALTER TABLE factures_docs ALTER COLUMN {col} TYPE real"))
        for n, s, l, t in (("B", "brouillon", ligne, 99), ("E", "envoyée", ligne, 99), ("X", "envoyée", "pas du json", 5)):
            await conn.execute(text(_INSERT), {"n": n, "s": s, "l": l, "t": t})
    async with engine.begin() as conn:
        await appliquer_schema(conn)
    async with engine.begin() as conn:
        await appliquer_schema(conn)
        totaux = dict((await conn.execute(text("SELECT numero, total_ttc FROM factures_docs"))).all())
    assert totaux == {"B": D("120.00"), "E": D("99.00"), "X": D("5.00")}
