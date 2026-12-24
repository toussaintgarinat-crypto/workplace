"""S286 — encaissements, cumul et journal, sur base réelle."""
from datetime import date
from decimal import Decimal as D

import pytest
from fastapi import HTTPException

from tests.s241_outils import base, integration  # noqa: F401
from tests.tva_outils import SIREN, ajouter, facture, lire, reglage, structure, tva  # noqa: F401

pytestmark = integration

J = date(2027, 6, 1)


async def test_partiels_et_solde(tva):
    from app.models import Encaissements, FacturesDocs
    from app.tva import service

    _, p = await structure()
    f = await facture(p, ht="83.33", ttc="100.00")
    for i, m in enumerate(("33.33", "33.33")):
        await service.encaisser(None, None, f.id, J, D(m), "services", "virement", "", "u")
        assert (await lire(FacturesDocs))[0].statut == "envoyée"
    await service.encaisser(None, None, f.id, J, D("33.34"), "services", "virement", "", "u")
    doc = (await lire(FacturesDocs))[0]
    assert doc.statut == "payée" and doc.date_paiement == "2027-06-01"
    lignes = await lire(Encaissements)
    assert sum(e.montant_ht for e in lignes) == D("83.33") and {e.siren for e in lignes} == {SIREN}


async def test_trop_percu_refuse_et_solder_idempotent(tva):
    from app.models import Encaissements
    from app.tva import service

    _, p = await structure()
    f = await facture(p)
    with pytest.raises(HTTPException) as e:
        await service.encaisser(None, None, f.id, J, D("100.01"), "services", "", "", "u")
    assert e.value.status_code == 422
    await service.solder(f, J, "u")
    await service.solder(f, J, "u")
    assert len(await lire(Encaissements)) == 1


async def test_brouillon_et_impaye_exclus(tva):
    from app.tva import service

    _, p = await structure()
    reg = await reglage()
    b = await facture(p, statut="brouillon")
    await facture(p, numero="F2")
    assert await service.recettes(reg) == []
    with pytest.raises(HTTPException) as e:
        await service.encaisser(None, None, b.id, J, D("10"), "services", "", "", "u")
    assert e.value.status_code == 409


async def test_vente_comptee_a_la_livraison(tva):
    from app.tva import service

    _, p = await structure()
    reg = await reglage(nature="ventes")
    f = await facture(p, ht="1000.00", nature_operation="ventes", date_prestation="2027-07-10")
    await service.encaisser(None, None, f.id, date(2027, 5, 2), D("300"), "ventes", "", "acompte", "u")
    rs = await service.recettes(reg)
    assert sorted((r.jour, r.montant) for r in rs) == [(date(2027, 5, 2), D("300.00")), (date(2027, 7, 10), D("700.00"))]
    await service.encaisser(None, None, f.id, date(2027, 8, 1), D("700"), "ventes", "", "", "u")
    assert sum(r.montant for r in await service.recettes(reg)) == D("1000.00")
    assert {r.jour for r in await service.recettes(reg)} == {date(2027, 5, 2), date(2027, 7, 10)}


async def test_deux_structures_meme_siren_additionnees(tva):
    from app.tva import service

    _, p1 = await structure()
    _, p2 = await structure(nom="Autre")
    _, sans = await structure(siret="", nom="Sans")
    reg = await reglage()
    for i, p in enumerate((p1, p2, sans)):
        f = await facture(p, numero=f"F{i}")
        await service.solder(f, J, "u")
    assert (await service.suivi(reg, J, "u"))["cumul"] == 200.0
    assert await service.siren_de_pole(sans.id) is None
    assert await service.siren_de_pole(p1.id) == SIREN


async def test_alerte_journalisee_et_mail_une_seule_fois(tva, monkeypatch):
    from app import email
    from app.models import TvaJournal
    from app.tva import service

    envois = []

    async def envoyer(*a):
        envois.append(a)
        if len(envois) == 1:
            raise OSError("SMTP en panne")

    monkeypatch.setattr(email, "send", envoyer)
    _, p = await structure()
    reg = await reglage()
    await service.solder(await facture(p, ht="26000.00"), J, "u")  # 1er envoi, en échec
    await facture(p, ht="9000.00", numero="F2", statut="brouillon")
    s = await service.suivi(reg, J, "u")
    await service.suivi(reg, J, "u")
    assert s["etat"] == "ALERTE_SEUIL" and s["alertes"] == ["base_80"] and s["seuils"]["base_services"] == 31232.88
    assert [f["numero"] for f in s["factures_a_risque"]] == ["F2"]
    assert len([j for j in await lire(TvaJournal) if j.cle == "2027:base_80"]) == 1
    assert len(envois) == 2 and envois[1][0] == "moi@exemple.fr"  # renvoyée, puis plus jamais


async def test_depassement_liste_les_factures_a_rectifier(tva):
    from app.tva import service

    _, p = await structure()
    reg = await reglage()
    await service.solder(await facture(p, ht="35000.00"), J, "u")
    await facture(p, numero="F2", regime_tva="franchise", date_prestation="2027-06-05")
    await facture(p, numero="F3", regime_tva="franchise", date_prestation="2027-05-01")
    s = await service.suivi(reg, date(2027, 6, 10), "u")
    assert s["etat"] == "TRANSITION_MANUELLE" and s["date_tva_due"] == "2027-06-01"
    assert [f["numero"] for f in s["factures_a_rectifier"]] == ["F2"]


async def test_suppression_journalisee(tva):
    from app.models import Encaissements, FacturesDocs, TvaJournal
    from app.tva import service

    _, p = await structure()
    await reglage()
    await service.solder(await facture(p), J, "u")
    await service.supprimer_encaissement((await lire(Encaissements))[0].id, "u")
    assert (await lire(FacturesDocs))[0].statut == "envoyée" and await lire(Encaissements) == []
    assert [j.evenement for j in await lire(TvaJournal)] == ["encaissement_supprime"]


def test_groupe_de_comptes(monkeypatch):
    from app import delegation

    monkeypatch.setenv("FORGE_DELEGATIONS", "moi:assistant")
    assert delegation.groupe("assistant") == delegation.groupe("moi") == {"moi", "assistant"}
