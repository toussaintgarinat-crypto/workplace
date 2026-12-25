import hashlib
import hmac
import json
import time

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

import forge
import public
import stockage
from domaine import echeancier

stripe = pytest.importorskip("stripe")
SECRET = "whsec_test"
DEVIS = {"numero": "DEVIS-1", "email": "lea@example.org", "emetteur": {}, "lignes": []}


@pytest.fixture
def cles(monkeypatch):
    monkeypatch.setenv("STRIPE_SECRET_KEY", "sk_test_x")
    monkeypatch.setenv("CLIENTS_STRIPE_WEBHOOK_SECRET", SECRET)
    monkeypatch.setenv("CLIENTS_PUBLIC_URL", "https://clients.example.org")


@pytest.fixture
def payes(monkeypatch):
    appels = []

    async def payer(fid, jour):
        appels.append(fid)

    monkeypatch.setattr(forge, "payer", payer)
    return appels


@pytest.fixture(autouse=True)
def facture(monkeypatch):
    async def document(fid):
        return {"statut": "envoyée", "montant_ttc": 400.0}

    monkeypatch.setattr(forge, "document", document)


@pytest.fixture
def c():
    return TestClient(public.app, follow_redirects=False)


@pytest.fixture
def p():
    p = stockage.creer_projet("vA", "Site", DEVIS, echeancier("site", {"0": 100000}))
    stockage.decider(p["id"], "accepte", "Léa", "1.1.1.1")
    stockage.maj_etape(p["id"], 1, ("a_venir",), etat="facturee", facture_id="f1", facture_numero="FACT-1")
    p["jeton"] = stockage.creer_lien(p["id"])
    return p


def etat(p):
    return stockage.lire_projet(p["id"], None)["etapes"][0]["etat"]


def signaler(c, p, secret=SECRET, type_="checkout.session.completed", **session):
    objet = {"payment_status": "paid", "amount_total": 40000, "currency": "eur",
             "metadata": {"projet_id": p["id"], "rang": "1"}, **session}
    corps = json.dumps({"id": "evt_1", "object": "event", "type": type_, "data": {"object": objet}})
    t = int(time.time())
    sig = hmac.new(secret.encode(), f"{t}.{corps}".encode(), hashlib.sha256).hexdigest()
    return c.post("/stripe/webhook", content=corps, headers={"Stripe-Signature": f"t={t},v1={sig}"})


def test_sans_cles(c, p, monkeypatch):
    monkeypatch.delenv("STRIPE_SECRET_KEY", raising=False)
    assert "Payer par carte" not in c.get(f"/c/{p['jeton']}").text
    assert c.post(f"/c/{p['jeton']}/etapes/1/carte").status_code == 404


def test_secret_d_une_autre_brique_ne_suffit_pas(c, p, monkeypatch):
    monkeypatch.setenv("STRIPE_SECRET_KEY", "sk_test_x")
    monkeypatch.setenv("STRIPE_WEBHOOK_SECRET", "whsec_paiements")
    assert "Payer par carte" not in c.get(f"/c/{p['jeton']}").text


def test_bouton_ouvre_stripe_au_bon_montant(c, p, cles, monkeypatch):
    vu = {}

    def creer(**kw):
        vu.update(kw)
        return type("S", (), {"id": "cs_1", "url": "https://checkout.stripe.test/s"})()

    monkeypatch.setattr(stripe.checkout.Session, "create", creer)
    assert "Payer par carte" in c.get(f"/c/{p['jeton']}").text
    r = c.post(f"/c/{p['jeton']}/etapes/1/carte")
    assert r.status_code == 303 and r.headers["location"] == "https://checkout.stripe.test/s"
    assert vu["line_items"][0]["price_data"]["unit_amount"] == 40000
    assert vu["metadata"] == {"projet_id": p["id"], "rang": "1", "moyen": "carte"}
    assert vu["success_url"] == f"https://clients.example.org/c/{p['jeton']}?retour=paiement"
    assert vu["idempotency_key"]
    assert c.post(f"/c/{p['jeton']}/etapes/2/carte").status_code == 409


def test_stripe_en_panne(c, p, cles, monkeypatch):
    def creer(**kw):
        raise stripe.APIConnectionError("coupé")

    monkeypatch.setattr(stripe.checkout.Session, "create", creer)
    assert c.post(f"/c/{p['jeton']}/etapes/1/carte").status_code == 502


def test_signature_fausse(c, p, cles, payes):
    assert signaler(c, p, secret="autre").status_code == 400
    assert etat(p) == "facturee" and not payes


def test_paiement_confirme_une_seule_fois(c, p, cles, payes):
    assert signaler(c, p).status_code == 200
    assert etat(p) == "payee"
    assert signaler(c, p).status_code == 200
    assert payes == ["f1"]


@pytest.mark.parametrize("cas", [{"amount_total": 39999}, {"payment_status": "unpaid"}, {"currency": "usd"},
                                 {"metadata": {}}, {"type_": "payment_intent.succeeded"},
                                 {"metadata": {"projet_id": "x", "rang": "abc"}}])
def test_evenement_ignore(c, p, cles, payes, cas):
    assert signaler(c, p, **cas).status_code == 200
    assert etat(p) == "facturee" and not payes


def test_forge_en_panne_500(c, p, cles, monkeypatch):
    async def payer(fid, jour):
        raise HTTPException(502, "panne")

    monkeypatch.setattr(forge, "payer", payer)
    assert signaler(c, p).status_code == 500
    assert etat(p) == "facturee"
