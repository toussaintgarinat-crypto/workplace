"""S286 — routes TVA : réglage, simulation, bascule, encaissements, journal."""
from datetime import date

from tests.s241_outils import base, integration  # noqa: F401
from tests.test_tva_validation import L20, NUMERO, api  # noqa: F401
from tests.tva_outils import SIREN, facture, lire, reglage, structure, tva  # noqa: F401

pytestmark = integration

CASES = {"demande_sie": True, "numero_recu": True, "date_verifiee": True, "rectifications_relues": True}


def _bascule(v, **kw):
    return {"ventureId": str(v.id), "numeroTva": NUMERO, "dateEffet": "2027-06-01", "checklist": CASES,
            "confirmation": True, **kw}


async def test_activation_et_suivi(api):
    from app.models import TvaJournal, TvaReglages

    v, p = await structure()
    q = {"ventureId": str(v.id)}
    assert (await api.get("/api/tva/suivi", params=q)).json() == {"actif": False}
    await facture(p, ht="200.00", statut="payée", date_paiement="2027-05-01")
    corps = {**q, "forme": "micro", "debutActivite": "2027-03-03", "nature": "services",
             "rattachement": "BNC", "optionDemandee": False, "statut": "assujetti"}
    assert (await api.put("/api/tva/reglage", json=corps)).status_code == 200
    r = (await lire(TvaReglages))[0]
    assert (r.statut, r.email_alerte, r.proprietaire) == ("franchise", "moi@x.fr", "u")
    s = (await api.get("/api/tva/suivi", params=q)).json()
    assert s["actif"] and s["etat"] == "FRANCHISE_BASE" and s["reglage"]["forme"] == "micro"
    await api.put("/api/tva/reglage", json={**corps, "forme": "ei_reel", "formeDepuis": "2028-01-01"})
    assert any(j.evenement == "reglage" and "ei_reel" in j.nouveau for j in await lire(TvaJournal))


async def test_bascule_refusee_sans_rien_changer(api):
    from app.models import TvaReglages

    v, _ = await structure()
    await reglage()
    for corps in (_bascule(v, checklist={**CASES, "numero_recu": False}), _bascule(v, confirmation=False),
                  _bascule(v, numeroTva="FR12999999999")):
        assert (await api.post("/api/tva/bascule", json=corps)).status_code == 422
    assert (await lire(TvaReglages))[0].statut == "franchise"


async def test_date_d_effet_posterieure_a_la_date_due_refusee(api):
    from app.tva import service

    v, p = await structure()
    await reglage()
    await service.solder(await facture(p, ht="35000.00"), date(2027, 5, 1), "u")
    assert (await api.post("/api/tva/bascule", json=_bascule(v))).status_code == 422
    assert (await api.post("/api/tva/bascule", json=_bascule(v, dateEffet="2027-05-01"))).status_code == 200


async def test_bascule_journal_puis_retour(api):
    from app.models import TvaJournal, Ventures

    v, p = await structure()
    await reglage()
    assert (await api.post("/api/tva/bascule", json=_bascule(v))).status_code == 200
    assert (await lire(Ventures))[0].profil_entreprise["emetteur"]["tva_intracom"] == NUMERO
    j = next(j for j in await lire(TvaJournal) if j.evenement == "bascule")
    assert j.ancien == "FRANCHISE_BASE" and j.nouveau.startswith("ASSUJETTI_TVA") and j.cumul == 0
    retour = {"ventureId": str(v.id), "confirmation": True}
    assert (await api.post("/api/tva/retour-franchise", json=retour)).status_code == 200
    await api.post("/api/tva/bascule", json=_bascule(v))
    a = await facture(p, statut="brouillon", ht="100.00", ttc="120.00", lignes=L20, date_prestation="2027-06-02")
    assert (await api.patch(f"/api/facturation/{a.id}", json={"statut": "envoyée"})).status_code == 200
    assert (await api.post("/api/tva/retour-franchise", json=retour)).status_code == 409


async def test_simulation_sans_ecriture(api):
    from app.models import Encaissements, FacturesDocs, TvaJournal

    v, _ = await structure()
    await reglage()
    r = (await api.post("/api/tva/simuler", json={"ventureId": str(v.id), "montantHt": 35000, "jour": "2027-06-01"})).json()
    assert r["etat"] == "TRANSITION_MANUELLE" and r["cumul"] == 35000.0 and "majore" in r["alertes"]
    assert r["franchise"] == {"ht": 35000.0, "tva": 0.0, "ttc": 35000.0, "mention": "TVA non applicable, article 293 B du CGI"}
    assert r["tva"] == {"ht": 35000.0, "tva": 7000.0, "ttc": 42000.0}
    assert await lire(Encaissements) == await lire(FacturesDocs) == await lire(TvaJournal) == []


async def test_encaissements(api):
    v, p = await structure()
    await reglage()
    a = await facture(p)
    r = await api.post("/api/tva/encaissements", json={"factureId": str(a.id), "jour": "2027-06-01", "montantTtc": 40})
    assert r.status_code == 201
    await api.post("/api/tva/encaissements", json={"ventureId": str(v.id), "jour": "2027-06-02", "montantTtc": 10})
    liste = (await api.get("/api/tva/encaissements", params={"factureId": str(a.id)})).json()
    assert liste["resteDu"] == 60.0 and [e["montantTtc"] for e in liste["items"]] == [40.0]
    assert len((await api.get("/api/tva/encaissements", params={"ventureId": str(v.id)})).json()["items"]) == 2
    assert (await api.delete(f"/api/tva/encaissements/{liste['items'][0]['id']}")).status_code == 200


async def test_journal_en_lecture_seule_et_cloisonnement(api):
    v, _ = await structure()
    await reglage()
    autre, p = await structure(proprietaire="etranger", nom="X")
    a = await facture(p, user="etranger")
    q = {"ventureId": str(v.id)}
    assert (await api.get("/api/tva/journal", params=q)).status_code == 200
    assert (await api.delete("/api/tva/journal", params=q)).status_code == 405
    assert (await api.patch("/api/tva/journal", params=q)).status_code == 405
    assert (await api.get("/api/tva/suivi", params={"ventureId": str(autre.id)})).status_code == 404
    assert (await api.get("/api/tva/encaissements", params={"factureId": str(a.id)})).status_code == 404
    sans, _ = await structure(siret="", nom="S")
    assert (await api.get("/api/tva/suivi", params={"ventureId": str(sans.id)})).status_code == 409


async def test_ca_encaisse_compte_les_paiements_partiels(api):
    _, p = await structure()
    a = await facture(p, ht="100.00")
    await api.post("/api/tva/encaissements", json={"factureId": str(a.id), "jour": "2027-06-01", "montantTtc": 40})
    await facture(p, ht="50.00", statut="payée", numero="ANCIENNE")  # payée sans encaissement enregistré
    stats = (await api.get("/api/facturation")).json()["stats"]
    assert (stats["caTotal"], stats["caEnAttente"]) == (90.0, 60.0)


async def test_journal_lisible(api):
    from app.models import TvaJournal

    v, _ = await structure()
    corps = {"ventureId": str(v.id), "debutActivite": "2027-03-03"}
    await api.put("/api/tva/reglage", json=corps)
    j = next(j for j in await lire(TvaJournal) if j.evenement == "reglage")
    assert j.nouveau == "micro, services, BNC, début 03/03/2027" and "{" not in j.nouveau


async def test_tva_par_defaut_selon_le_statut(api):
    v, _ = await structure()
    corps = {"clientNom": "C", "ventureId": str(v.id), "lignes": [{"description": "A", "prixUnitaire": 100}]}
    avant = (await api.post("/api/facturation", json=corps)).json()
    assert (avant["totalTva"], avant["tvaRaux"]) == (20.0, 20.0)
    await reglage()
    apres = (await api.post("/api/facturation", json=corps)).json()
    assert (apres["totalTva"], apres["totalTtc"], apres["tvaRaux"]) == (0.0, 100.0, 0.0)
