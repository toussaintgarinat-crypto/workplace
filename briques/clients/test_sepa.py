"""Prélèvement SEPA : mandat signé au premier paiement, étapes suivantes prélevées."""
import pytest
from fastapi.testclient import TestClient

import forge
import main
import public
import stockage
from test_carte import SECRET, signaler
from test_gestion import CLE
from test_relecture import accepte, demander, etape, monde  # noqa: F401

stripe = pytest.importorskip("stripe")


@pytest.fixture
def env(monkeypatch):
    monkeypatch.setenv("STRIPE_SECRET_KEY", "sk_test_x")
    monkeypatch.setenv("CLIENTS_STRIPE_WEBHOOK_SECRET", SECRET)
    monkeypatch.setenv("CLIENTS_PUBLIC_URL", "https://c.example.org")
    monkeypatch.setenv("CLIENTS_SEPA", "1")


@pytest.fixture
def faux_stripe(monkeypatch):
    vu = {"sessions": [], "prelevements": [], "detaches": []}

    def creer_s(**kw):
        vu["sessions"].append(kw)
        return type("S", (), {"id": f"cs_{len(vu['sessions'])}", "url": "https://pay/s"})()

    def creer_pi(**kw):
        vu["prelevements"].append(kw)
        return type("P", (), {"id": f"pi_{len(vu['prelevements']) + 1}", "status": "processing"})()

    monkeypatch.setattr(stripe.checkout.Session, "create", creer_s)
    monkeypatch.setattr(stripe.PaymentIntent, "create", creer_pi)
    monkeypatch.setattr(stripe.PaymentMethod, "detach", lambda pm, **kw: vu["detaches"].append(pm))
    return vu


@pytest.fixture
def g(monde):  # noqa: F811
    return TestClient(main.app)


@pytest.fixture
def c():
    return TestClient(public.app, follow_redirects=False)


@pytest.fixture
def p(env, g):
    p = accepte(g)
    demander(g, p)
    return p


def evenement(c, p, type_, pi="pi_1", rang="1", montant=40000, **plus):
    meta = {"projet_id": p["id"], "rang": rang, "moyen": "sepa"}
    return signaler(c, p, type_=type_, id=pi, metadata=meta, amount=montant, amount_received=montant,
                    customer="cus_1", payment_method="pm_1", **plus)


def mandat(p):
    return stockage.lire_projet(p["id"], None)["mandat"]


def signer(c, p):
    """Premier paiement par prélèvement, confirmé par la banque."""
    evenement(c, p, "payment_intent.processing", setup_future_usage="off_session")
    evenement(c, p, "payment_intent.succeeded", setup_future_usage="off_session")


def etape2(g, c, p):
    g.post(f"/projets/{p['id']}/etapes/2/livrable", headers=CLE, json={"url": "https://d.example.org"})
    c.post(f"/c/{p['jeton']}/etapes/2/valider")
    g.post(f"/projets/{p['id']}/etapes/2/paiement", headers=CLE)


def prelever(g, p, rang=2):
    return g.post(f"/projets/{p['id']}/etapes/{rang}/prelever", headers=CLE)


def test_sepa_eteint_sans_reglage(c, p, monkeypatch):
    monkeypatch.delenv("CLIENTS_SEPA")
    assert "prélèvement" not in c.get(f"/c/{p['jeton']}").text
    assert c.post(f"/c/{p['jeton']}/etapes/1/sepa").status_code == 404


def test_premier_paiement_demande_le_mandat(c, p, faux_stripe):
    assert "autorisez YOP" in c.get(f"/c/{p['jeton']}").text
    assert c.post(f"/c/{p['jeton']}/etapes/1/sepa").status_code == 303
    s = faux_stripe["sessions"][0]
    assert s["payment_method_types"] == ["sepa_debit"] and s["customer_creation"] == "always"
    assert s["payment_intent_data"]["setup_future_usage"] == "off_session"
    assert s["payment_intent_data"]["metadata"] == {"projet_id": p["id"], "rang": "1", "moyen": "sepa"}


def test_en_cours_puis_encaisse_et_mandat_garde(c, g, p, monde):  # noqa: F811
    evenement(c, p, "payment_intent.processing", setup_future_usage="off_session")
    page = c.get(f"/c/{p['jeton']}").text
    assert "Prélèvement en cours" in page and "/carte" not in page and "/sepa" not in page
    assert c.post(f"/c/{p['jeton']}/etapes/1/carte").status_code == 409
    assert g.post(f"/projets/{p['id']}/etapes/1/paye", headers=CLE).status_code == 409
    assert monde["payes"] == [] and mandat(p) == {"client": "cus_1", "moyen": "pm_1"}
    evenement(c, p, "payment_intent.succeeded", setup_future_usage="off_session")
    evenement(c, p, "payment_intent.succeeded", setup_future_usage="off_session")
    assert etape(p)["etat"] == "payee" and monde["payes"] == ["f1"] and etape(p)["alerte"] is None


def test_session_sepa_terminee_ne_compte_pas_comme_carte(c, p, monde):  # noqa: F811
    signaler(c, p, id="cs_1", metadata={"projet_id": p["id"], "rang": "1", "moyen": "sepa"})
    assert monde["payes"] == [] and etape(p)["alerte"] is None


def test_etape_suivante_prelevee_une_seule_fois(c, g, p, faux_stripe, monde):  # noqa: F811
    assert prelever(g, p, 1).status_code == 409  # pas encore de mandat
    signer(c, p)
    etape2(g, c, p)
    assert "Sera prélevé" in c.get(f"/c/{p['jeton']}").text
    assert prelever(g, p).status_code == 200
    assert prelever(g, p).status_code == 409 and len(faux_stripe["prelevements"]) == 1
    pi = faux_stripe["prelevements"][0]
    assert (pi["amount"], pi["customer"], pi["payment_method"]) == (60000, "cus_1", "pm_1")
    assert pi["off_session"] is True and pi["confirm"] is True and pi["idempotency_key"]
    evenement(c, p, "payment_intent.succeeded", pi="pi_2", rang="2", montant=60000)
    assert etape(p, 2)["etat"] == "payee" and monde["payes"] == ["f1", "f2"]


def test_prelevement_refuse_par_la_banque(c, g, p, faux_stripe):
    signer(c, p)
    etape2(g, c, p)
    prelever(g, p)
    evenement(c, p, "payment_intent.payment_failed", pi="pi_2", rang="2", montant=60000)
    assert etape(p, 2)["etat"] == "facturee"
    assert "refusé" in g.get(f"/projets/{p['id']}", headers=CLE).json()["a_faire"]
    page = c.get(f"/c/{p['jeton']}").text
    assert "FR76 NEUF" in page and "etapes/2/sepa" in page  # il peut payer autrement
    evenement(c, p, "payment_intent.processing", pi="pi_2", rang="2", montant=60000)  # en retard
    assert etape(p, 2)["prelevement"] == "refuse:pi_2"
    assert prelever(g, p).status_code == 200
    assert faux_stripe["prelevements"][0]["idempotency_key"] != faux_stripe["prelevements"][1]["idempotency_key"]


def test_stripe_refuse_la_demande(c, g, p, monkeypatch):
    signer(c, p)
    etape2(g, c, p)

    def panne(**kw):
        raise stripe.APIConnectionError("coupé")

    monkeypatch.setattr(stripe.PaymentIntent, "create", panne)
    assert prelever(g, p).status_code == 502 and etape(p, 2)["prelevement"] is None


def test_contestation_apres_coup(c, g, p):
    signer(c, p)
    signaler(c, p, type_="charge.dispute.created", id="dp_1", payment_intent="pi_1")
    assert "contesté" in g.get(f"/projets/{p['id']}", headers=CLE).json()["a_faire"]


def test_le_client_retire_son_autorisation(c, p, faux_stripe):
    signer(c, p)
    assert "Retirer l'autorisation" in c.get(f"/c/{p['jeton']}").text
    assert c.post(f"/c/{p['jeton']}/mandat/revoquer").status_code == 303
    assert mandat(p) is None and faux_stripe["detaches"] == ["pm_1"]


def test_a_faire_rappelle_de_lancer_le_prelevement(c, g, p):
    signer(c, p)
    etape2(g, c, p)
    assert g.get(f"/projets/{p['id']}", headers=CLE).json()["a_faire"] == "lancer le prélèvement de l'étape 2"
