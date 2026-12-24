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


async def test_reprise_des_factures_payees_une_seule_fois(base):
    from sqlalchemy.exc import IntegrityError
    import pytest
    from app.db import engine
    from scripts.init_db import appliquer_schema

    async with engine.begin() as conn:
        await appliquer_schema(conn)
        await conn.execute(text("TRUNCATE factures_docs, ventures, poles, encaissements CASCADE"))
        v = (await conn.execute(text(
            "INSERT INTO ventures (nom, owner_id, profil_entreprise) VALUES ('V', 'u', "
            "'{\"emetteur\": {\"siret\": \"133 837 922 00011\"}}') RETURNING id"))).scalar_one()
        p = (await conn.execute(text(
            "INSERT INTO poles (venture_id, nom, type, owner_id) VALUES (:v, 'P', 'sales', 'u') RETURNING id"),
            {"v": str(v)})).scalar_one()
        for n, date_p in (("P1", "2027-04-02"), ("P2", "")):
            await conn.execute(text(
                "INSERT INTO factures_docs (user_id, pole_id, numero, client_nom, type, statut, total_ht, "
                "total_ttc, date_paiement) VALUES ('u', :p, :n, 'C', 'facture', 'payée', 100, 120, :d)"),
                {"p": p, "n": n, "d": date_p})
    async with engine.begin() as conn:
        from app.tva.migration import reprendre_encaissements
        await appliquer_schema(conn)
        assert await reprendre_encaissements(conn) == ["P2"]
        lignes = (await conn.execute(text("SELECT siren, montant_ttc, montant_ht, jour::text FROM encaissements"))).all()
    assert [tuple(x) for x in lignes] == [("133837922", D("120.00"), D("100.00"), "2027-04-02")]
    with pytest.raises(IntegrityError):
        async with engine.begin() as conn:
            await conn.execute(text("DELETE FROM factures_docs WHERE numero = 'P1'"))


async def test_reprise_fige_l_identite_des_factures_deja_emises(base):
    from app.db import engine
    from scripts.init_db import appliquer_schema

    async with engine.begin() as conn:
        await appliquer_schema(conn)
        await conn.execute(text("TRUNCATE factures_docs, ventures, poles, encaissements CASCADE"))
        v = (await conn.execute(text(
            "INSERT INTO ventures (nom, owner_id, profil_entreprise) VALUES ('V', 'u', "
            "'{\"emetteur\": {\"siret\": \"13383792200011\"}}') RETURNING id"))).scalar_one()
        p = (await conn.execute(text(
            "INSERT INTO poles (venture_id, nom, type, owner_id) VALUES (:v, 'P', 'sales', 'u') RETURNING id"),
            {"v": str(v)})).scalar_one()
        for n, s in (("E", "envoyée"), ("B", "brouillon")):
            await conn.execute(text(
                "INSERT INTO factures_docs (user_id, pole_id, numero, client_nom, type, statut) "
                "VALUES ('u', :p, :n, 'C', 'facture', :s)"), {"p": p, "n": n, "s": s})
    async with engine.begin() as conn:
        await appliquer_schema(conn)
        figes = dict((await conn.execute(text(
            "SELECT numero, emetteur_fige->>'raison_sociale' FROM factures_docs"))).all())
    assert figes == {"E": "V", "B": None}
