"""S286 — constats de la relecture finale."""
from datetime import date

from sqlalchemy import text

from tests.s241_outils import base, integration  # noqa: F401
from tests.test_tva_validation import L0, MENTION, api  # noqa: F401
from tests.tva_outils import SIRET, facture, lire, reglage, structure, tva  # noqa: F401

pytestmark = integration


async def _migrer():
    from app.db import engine
    from scripts.init_db import appliquer_schema

    async with engine.begin() as conn:
        await appliquer_schema(conn)


async def test_identite_incomplete_completee_apres_coup(api):
    from app import facture_pdf
    from app.db import SessionLocal
    from app.emetteur import emetteur_de_document
    from app.models import FacturesDocs, Ventures

    v, p = await structure(siret="")
    await facture(p, date_emission="2027-01-05")
    await _migrer()
    async with SessionLocal() as s:
        venture = await s.get(Ventures, v.id)
        venture.profil_entreprise = {"emetteur": {"raison_sociale": "Autre nom", "siret": SIRET,
                                                  "adresse": "1 rue X", "tva_intracom": "FR12133837922"}}
        await s.commit()
    d = (await lire(FacturesDocs))[0]
    em = await emetteur_de_document(d)
    assert facture_pdf.manquants(d, em) == []
    assert em["raison_sociale"] == "YOP" and not em.get("tva_intracom")


async def test_facture_ancienne_annulee_reste_verrouillee(api):
    _, p = await structure()
    a = await facture(p)
    await _migrer()
    await reglage()
    url = f"/api/facturation/{a.id}"
    assert (await api.patch(url, json={"statut": "annulée"})).status_code == 200
    assert (await api.patch(url, json={"lignes": []})).status_code == 409
    assert (await api.delete(url)).status_code == 409


async def test_vente_ancienne_sans_nature_suit_la_societe(api):
    from app.tva import service

    v, p = await structure()
    await facture(p, ht="50000.00", statut="payée", date_paiement="2027-05-01")
    await _migrer()
    reg = await reglage(nature="ventes")
    s = await service.suivi(reg, date(2027, 6, 1), "u")
    assert s["cumul_services"] == 0 and s["etat"] == "FRANCHISE_BASE"
    await api.post("/api/tva/encaissements", json={"ventureId": str(v.id), "jour": "2027-05-02", "montantTtc": 10})
    assert (await service.suivi(reg, date(2027, 6, 1), "u"))["cumul_services"] == 0


async def test_alerte_au_paiement_sans_ouvrir_l_ecran(api):
    from app.models import TvaJournal

    _, p = await structure()
    await reglage()
    a = await facture(p, ht="26000.00")
    await api.patch(f"/api/facturation/{a.id}", json={"statut": "payée", "datePaiement": "2027-06-01"})
    assert any(j.cle == "2027:base_80" for j in await lire(TvaJournal))


async def test_date_de_paiement_impossible_ne_bloque_pas_la_migration(api):
    from app.db import engine
    from app.models import Encaissements
    from app.tva.migration import reprendre_encaissements

    _, p = await structure()
    a = await facture(p, statut="payée", date_paiement="2027-02-30")
    await _migrer()
    async with engine.begin() as conn:
        assert await reprendre_encaissements(conn) == ["F1"]
    assert await lire(Encaissements) == []
    r = await api.patch(f"/api/facturation/{a.id}", json={"datePaiement": "2027-02-30"})
    assert r.status_code == 422


async def test_devis_transforme_garde_nature_et_date(api):
    _, p = await structure()
    d = await facture(p, type="devis", statut="accepté", numero="D1", nature_operation="ventes",
                      date_prestation="2027-07-01")
    f = (await api.post(f"/api/facturation/{d.id}/transformer")).json()
    assert (f["natureOperation"], f["datePrestation"]) == ("ventes", "2027-07-01")


async def test_mention_des_devis_selon_le_statut_courant(api):
    from app.emetteur import emetteur_de_document
    from app.models import FacturesDocs

    _, p = await structure(mention_tva="TVA non applicable (texte libre)")
    await facture(p, type="devis", statut="brouillon", numero="D1", lignes=L0)
    d = (await lire(FacturesDocs))[0]
    assert (await emetteur_de_document(d))["mention_tva"] == "TVA non applicable (texte libre)"
    await reglage()
    assert (await emetteur_de_document(d))["mention_tva"] == MENTION
    from app.db import SessionLocal
    from app.models import TvaReglages
    from tests.tva_outils import SIREN
    async with SessionLocal() as s:
        (await s.get(TvaReglages, (SIREN, "u"))).statut = "assujetti"
        await s.commit()
    assert (await emetteur_de_document(d))["mention_tva"] == ""


async def test_factures_anciennes_a_rectifier(api):
    from app.tva import service

    _, p = await structure()
    await facture(p, numero="VIEILLE", date_emission="2027-06-05")
    await facture(p, numero="AVANT", date_emission="2027-04-01")
    await _migrer()
    reg = await reglage()
    await service.solder(await facture(p, ht="35000.00", numero="G", date_emission="2027-05-01"), date(2027, 6, 1), "u")
    s = await service.suivi(reg, date(2027, 6, 10), "u")
    assert [f["numero"] for f in s["factures_a_rectifier"]] == ["VIEILLE"]
