"""S289 — ce que fait le client est signalé au propriétaire, une fois."""
import asyncio
import json

from fastapi.testclient import TestClient

import carte
import etapes
import main
import public
import stockage
from test_public import projet

CLE = {"X-API-Key": "k"}


def lus(**entetes):
    return TestClient(main.app).get("/evenements", headers={**CLE, **entetes}).json()


def client():
    return TestClient(public.app, follow_redirects=False)


def accepter(p, decision="accepte"):
    j = stockage.creer_lien(p["id"])
    client().post(f"/c/{j}/decision", data={"decision": decision, "nom": "Léa\nMartin"})
    return j


def test_accepter_puis_double_clic(monkeypatch):
    monkeypatch.setenv("CLIENTS_KEY", "k")
    p = projet()
    j = accepter(p)
    client().post(f"/c/{j}/decision", data={"decision": "accepte", "nom": "Léa"})
    (e,) = lus()
    assert e["venture_id"] == "vA" and "accepté" in e["texte"] and "Refonte" in e["texte"]
    assert j not in e["texte"] and "FR76" not in e["texte"] and "\n" not in e["texte"]


def test_refus_et_validation(monkeypatch):
    monkeypatch.setenv("CLIENTS_KEY", "k")
    accepter(projet(), "refuse")
    p = projet("Deux", {"numero": "D2", "client": "B", "emetteur": {}, "lignes": []})
    j = accepter(p)
    rang = p["etapes"][-1]["rang"]
    with stockage._db() as c:
        c.execute("UPDATE etapes SET condition='validation', etat='livree' WHERE projet_id=? AND rang=?",
                  (p["id"], rang))
    client().post(f"/c/{j}/etapes/{rang}/valider")
    client().post(f"/c/{j}/etapes/{rang}/valider")
    textes = [e["texte"] for e in lus()]
    assert len(textes) == 3 and "refusé" in textes[0] and "validé" in textes[2]


def stripe_dit(monkeypatch, type_, objet):
    import stripe

    monkeypatch.setattr(carte, "configuree", lambda: True)
    monkeypatch.setattr(carte, "secret_webhook", lambda: "s")
    monkeypatch.setattr(stripe.Webhook, "construct_event", lambda *a: None)
    corps = json.dumps({"type": type_, "data": {"object": objet}})
    assert client().post("/stripe/webhook", content=corps).status_code == 200


def facturee(monkeypatch):
    p = projet()
    stockage.maj_etape(p["id"], 1, ("a_venir",), etat="facturee", facture_id="f1")

    async def pareil(_p, e):
        return stockage.lire_projet(_p["id"], None)["etapes"][e["rang"] - 1]

    async def encaisser(_p, rang):
        stockage.maj_etape(_p["id"], rang, ("facturee",), etat="payee")

    monkeypatch.setattr(etapes, "rafraichir", pareil)
    monkeypatch.setattr(etapes, "encaisser", encaisser)
    return p


def test_paiement_par_carte_rejoue(monkeypatch):
    monkeypatch.setenv("CLIENTS_KEY", "k")
    p = facturee(monkeypatch)
    montant = p["etapes"][0]["montant_cents"]
    for _ in range(2):
        stripe_dit(monkeypatch, "checkout.session.completed",
                   {"id": "cs1", "payment_status": "paid", "currency": "eur", "amount_total": montant,
                    "metadata": {"projet_id": p["id"], "rang": "1"}})
    (e,) = lus()
    assert "payé" in e["texte"] and "400,00" in e["texte"]


def test_prelevement_refuse_et_conteste(monkeypatch):
    monkeypatch.setenv("CLIENTS_KEY", "k")
    p = facturee(monkeypatch)
    meta = {"projet_id": p["id"], "rang": "1", "moyen": "sepa"}
    for _ in range(2):
        stripe_dit(monkeypatch, "payment_intent.payment_failed", {"id": "pi1", "metadata": meta})
    stockage.maj_etape(p["id"], 1, ("facturee",), paiement_ref="pi2")
    stripe_dit(monkeypatch, "charge.dispute.created", {"payment_intent": "pi2"})
    textes = [e["texte"] for e in lus()]
    assert len(textes) == 2 and "refusé" in textes[0] and "contesté" in textes[1]


def test_marquer_envoye_et_cloisonner(monkeypatch):
    monkeypatch.setenv("CLIENTS_KEY", "k")
    accepter(projet())
    assert lus(**{"X-Entreprise": "vB"}) == []
    (e,) = lus()
    http = TestClient(main.app)
    assert http.get("/evenements").status_code == 401
    assert http.post(f"/evenements/{e['id']}/envoye").status_code == 401
    http.post(f"/evenements/{e['id']}/envoye", headers=CLE)
    assert lus() == []
    assert TestClient(public.app).get("/evenements").status_code == 404


def test_paiement_dont_la_reponse_s_est_perdue(monkeypatch):
    """Forge encaisse mais répond trop tard : au rejeu, la notification part quand même."""
    monkeypatch.setenv("CLIENTS_KEY", "k")
    p = facturee(monkeypatch)
    stockage.maj_etape(p["id"], 1, ("facturee",), paiement_ref="cs1", etat="payee")
    stripe_dit(monkeypatch, "checkout.session.completed",
               {"id": "cs1", "payment_status": "paid", "currency": "eur",
                "amount_total": p["etapes"][0]["montant_cents"],
                "metadata": {"projet_id": p["id"], "rang": "1"}})
    (e,) = lus()
    assert "payé" in e["texte"]
