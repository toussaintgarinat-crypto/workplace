"""S286 — validation d'une facture, verrou, mentions et identité figées."""
import types
from datetime import date
from decimal import Decimal as D

import pytest
import pytest_asyncio
from fastapi import HTTPException
from httpx import ASGITransport, AsyncClient

from app.tva import validation
from tests.s241_outils import base, integration  # noqa: F401
from tests.tva_outils import SIREN, SIRET, ajouter, facture, lire, reglage, structure, tva  # noqa: F401

J = date(2027, 6, 1)
MENTION = "TVA non applicable, article 293 B du CGI"
NUMERO = "FR12" + SIREN
L0 = '[{"description":"A","quantite":1,"prixUnitaire":100,"tva":0}]'
L20 = '[{"description":"A","quantite":1,"prixUnitaire":100,"tva":20}]'


def _doc(**kw):
    base_ = dict(type="facture", lignes=L0, tva_taux=D("0"), date_prestation="", date_emission="",
                 nature_operation=None, regime_tva=None, mention_tva=None, total_ht=D("100"))
    return types.SimpleNamespace(**{**base_, **kw})


def _reg(**kw):
    base_ = dict(siren=SIREN, statut="franchise", date_effet=None, numero_tva="", nature="services")
    return types.SimpleNamespace(**{**base_, **kw})


def test_franchise_porte_la_mention_et_les_dates():
    d = _doc()
    validation.valider(d, _reg(), J)
    assert (d.regime_tva, d.mention_tva, d.date_prestation, d.date_emission, d.nature_operation) == \
        ("franchise", MENTION, "2027-06-01", "2027-06-01", "services")


@pytest.mark.parametrize("doc,reg,due", [
    (_doc(), _reg(), date(2027, 5, 1)),                                              # TVA due, non confirmée
    (_doc(lignes=L20), _reg(), None),                                                # franchise avec TVA
    (_doc(lignes=L20), _reg(statut="assujetti", date_effet=J, numero_tva=""), None),  # sans numéro
    (_doc(), _reg(statut="assujetti", date_effet=J, numero_tva=NUMERO), None),        # TVA oubliée
])
def test_les_quatre_refus(doc, reg, due):
    with pytest.raises(HTTPException) as e:
        validation.valider(doc, reg, J, due)
    assert e.value.status_code == 409


@pytest_asyncio.fixture
async def api(tva):  # noqa: F811
    from app.auth import get_current_user
    from app.main import app

    app.dependency_overrides[get_current_user] = lambda: types.SimpleNamespace(sub="u", email="moi@x.fr")
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        yield c
    app.dependency_overrides.clear()


async def _depasse(p):
    from app.tva import service
    await service.solder(await facture(p, ht="35000.00", numero="GROS"), date(2027, 5, 1), "u")


@integration
async def test_bloque_sur_tous_les_chemins(api):
    _, p = await structure()
    await reglage()
    await _depasse(p)
    a = await facture(p, statut="brouillon", numero="B1", client_email="c@x.fr", date_emission="2027-06-01")
    devis = await facture(p, statut="accepté", numero="D1", type="devis", client_email="c@x.fr",
                          date_emission="2027-06-01")
    assert (await api.patch(f"/api/facturation/{a.id}", json={"statut": "envoyée"})).status_code == 409
    assert (await api.patch(f"/api/facturation/{a.id}", json={"statut": "payée"})).status_code == 409
    assert (await api.post(f"/api/facturation/{a.id}/envoyer")).status_code == 409
    t = (await api.post(f"/api/facturation/{devis.id}/transformer")).json()
    assert (await api.post(f"/api/facturation/{t['id']}/envoyer")).status_code == 409


@integration
async def test_payee_depuis_brouillon_valide_et_encaisse_une_fois(api):
    from app.models import Encaissements
    _, p = await structure()
    await reglage()
    a = await facture(p, statut="brouillon")
    for _ in range(2):
        r = await api.patch(f"/api/facturation/{a.id}", json={"statut": "payée", "datePaiement": "2027-06-02"})
        assert r.status_code == 200
    assert r.json()["regimeTva"] == "franchise" and r.json()["mentionTva"] == MENTION
    assert [str(e.jour) for e in await lire(Encaissements)] == ["2027-06-02"]


@integration
async def test_facture_validee_verrouillee(api):
    _, p = await structure()
    await reglage()
    a = await facture(p, statut="brouillon")
    await api.patch(f"/api/facturation/{a.id}", json={"statut": "envoyée"})
    url = f"/api/facturation/{a.id}"
    for corps in ({"lignes": []}, {"type": "devis"}, {"tvaTaux": 10}, {"datePrestation": "2027-01-01"},
                  {"statut": "brouillon"}):
        assert (await api.patch(url, json=corps)).status_code == 409, corps
    r = await api.patch(url, json={"totalTtc": 1, "notes": "ok"})
    assert r.json()["totalTtc"] == 100.0 and r.json()["notes"] == "ok"
    assert (await api.delete(url)).status_code == 409
    await api.patch(url, json={"statut": "payée"})
    assert (await api.patch(url, json={"statut": "annulée"})).status_code == 409


@integration
async def test_module_inactif_comportement_actuel(api):
    from app.models import Encaissements, FacturesDocs
    _, p = await structure()
    a = await facture(p, statut="brouillon")
    url = f"/api/facturation/{a.id}"
    for corps in ({"statut": "envoyée"}, {"tvaTaux": 10}, {"statut": "payée"}, {"statut": "envoyée"}):
        assert (await api.patch(url, json=corps)).status_code == 200, corps
    assert await lire(Encaissements) == []
    await api.patch(url, json={"statut": "payée"})
    assert (await api.delete(url)).status_code == 200
    assert await lire(FacturesDocs) == []


@integration
@pytest.mark.parametrize("module_actif", [True, False])
async def test_identite_et_mention_figees(api, module_actif):
    from app import facture_pdf
    from app.db import SessionLocal
    from app.emetteur import emetteur_de_document
    from app.models import FacturesDocs, TvaReglages, Ventures

    v, p = await structure(mention_tva="vieille mention")
    if module_actif:
        await reglage()
    a = await facture(p, statut="brouillon", numero="A")
    b = await facture(p, statut="brouillon", numero="B")
    assert (await api.patch(f"/api/facturation/{a.id}", json={"statut": "envoyée"})).status_code == 200
    async with SessionLocal() as s:
        venture = await s.get(Ventures, v.id)
        venture.profil_entreprise = {"emetteur": {"raison_sociale": "NOUVELLE SASU", "siret": "99999999900011",
                                                  "adresse": "9 rue Z"}}
        if module_actif:
            (await s.get(TvaReglages, (SIREN, "u"))).statut = "assujetti"
        await s.commit()
    docs = {d.numero: d for d in await lire(FacturesDocs)}
    ancienne = facture_pdf.contenu_html(docs["A"], await emetteur_de_document(docs["A"]))
    assert SIRET in ancienne and "NOUVELLE SASU" not in ancienne
    assert (MENTION in ancienne) is module_actif
    assert "NOUVELLE SASU" in facture_pdf.contenu_html(docs["B"], await emetteur_de_document(docs["B"]))


@integration
async def test_facture_en_tva_fige_le_numero_sans_mention_libre(api):
    from app import facture_pdf
    from app.emetteur import emetteur_de_document
    from app.models import FacturesDocs

    _, p = await structure(mention_tva="vieille mention")
    await reglage(statut="assujetti", date_effet=date(2027, 5, 1), numero_tva=NUMERO)
    a = await facture(p, statut="brouillon", ht="100.00", ttc="120.00", lignes=L20, date_prestation="2027-06-01")
    assert (await api.patch(f"/api/facturation/{a.id}", json={"statut": "envoyée"})).status_code == 200
    d = (await lire(FacturesDocs))[0]
    h = facture_pdf.contenu_html(d, await emetteur_de_document(d))
    assert NUMERO in h and "vieille mention" not in h and "293 B" not in h
