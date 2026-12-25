"""Constats de la relecture finale S288."""
import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

import forge
import main
import public
import stockage
from test_carte import SECRET, signaler
from test_gestion import CLE, creer, devis

EMETTEUR = {"raison_sociale": "YOP", "siret": "123", "adresse": "2 rue B", "iban": "FR76 NEUF"}


@pytest.fixture
def monde(monkeypatch):
    """Un Forge factice cohérent : le devis, les factures créées, l'émetteur et le régime."""
    monkeypatch.setenv("CLIENTS_KEY", "k")
    m = {"devis": devis(), "factures": {}, "emetteur": dict(EMETTEUR), "manquants": [],
         "tva": {"actif": False}, "creees": 0, "payes": []}

    async def lire(did):
        return m["devis"]

    async def document(fid):
        if fid not in m["factures"]:
            raise HTTPException(404, "Facture introuvable.")
        return m["factures"][fid]

    async def emetteur(vid):
        return {"emetteur": m["emetteur"], "manquants": m["manquants"]}

    async def tva(vid):
        return m["tva"]

    async def creer_facture(vid, client, email, adresse, libelle, parts):
        m["creees"] += 1
        fid = f"f{m['creees']}"
        m["factures"][fid] = {"statut": "brouillon", "montant_ttc": sum(parts.values()) / 100}
        return {"id": fid, "numero": f"FACT-{m['creees']}", "ttc_cents": sum(parts.values())}

    async def emettre(fid):
        m["factures"][fid]["statut"] = "envoyée"

    async def envoyer(fid):
        return "lea@example.org"

    async def payer(fid, jour):
        m["payes"].append(fid)
        m["factures"][fid]["statut"] = "payée"

    async def brouillon(vid, client, ttc_cents, libelle):
        return None

    monkeypatch.setattr(forge, "brouillon", brouillon, raising=False)
    for nom, f in (("devis", lire), ("document", document), ("emetteur", emetteur), ("tva", tva),
                   ("creer_facture", creer_facture), ("emettre", emettre), ("envoyer", envoyer),
                   ("payer", payer)):
        monkeypatch.setattr(forge, nom, f)
    return m


@pytest.fixture
def g(monde):
    return TestClient(main.app)


@pytest.fixture
def c():
    return TestClient(public.app, follow_redirects=False)


def accepte(g):
    p = creer(g).json()
    stockage.decider(p["id"], "accepte", "Léa", "1.1.1.1")
    p["jeton"] = stockage.creer_lien(p["id"])
    return p


def etape(p, rang=1):
    return stockage.lire_projet(p["id"], None)["etapes"][rang - 1]


def demander(g, p):
    return g.post(f"/projets/{p['id']}/etapes/1/paiement", headers=CLE)


# 1 — un devis, un projet
def test_un_devis_ne_donne_qu_un_projet(g):
    p = creer(g).json()
    assert creer(g).status_code == 409
    assert g.delete(f"/projets/{p['id']}", headers=CLE).status_code == 200
    assert creer(g).status_code == 201


def test_un_projet_accepte_ne_se_supprime_pas(g):
    p = accepte(g)
    assert g.delete(f"/projets/{p['id']}", headers=CLE).status_code == 409


@pytest.mark.parametrize("statut", ["transformé", "annulée"])
def test_devis_deja_consomme_refuse(g, monde, statut):
    monde["devis"] = devis(statut=statut)
    assert creer(g).status_code == 422


# 2 — infacturable : refus AVANT que le client accepte
def _taxe():
    return devis(tva_taux=20, montant_ttc=1200.0, lignes=[{"description": "S", "prixUnitaire": 1000, "tva": 20}])


def test_emetteur_incomplet_refuse(g, monde):
    monde["devis"] = devis(emetteur_manquant=["siret"])
    r = creer(g)
    assert r.status_code == 422 and "siret" in r.json()["detail"]


@pytest.mark.parametrize("tva,taxe,code", [
    ({"actif": True, "reglage": {"statut": "franchise"}}, True, 422),
    ({"actif": True, "reglage": {"statut": "franchise"}}, False, 201),
    ({"actif": True, "reglage": {"statut": "assujetti", "dateEffet": "2020-01-01", "numeroTva": "FR1"}}, False, 422),
    ({"actif": True, "reglage": {"statut": "assujetti", "dateEffet": "2020-01-01", "numeroTva": "FR1"}}, True, 201),
    ({"actif": True, "reglage": {"statut": "assujetti", "dateEffet": "2020-01-01"}}, True, 422),
    ({"actif": True, "reglage": {"statut": "franchise"}, "date_tva_due": "2020-01-01"}, False, 422),
    ({"actif": False}, True, 201),
])
def test_regime_de_tva_verifie_a_la_creation(g, monde, tva, taxe, code):
    monde["tva"] = tva
    if taxe:
        monde["devis"] = _taxe()
    assert creer(g).status_code == code


# 3 — IBAN du jour de la demande, et jamais « à payer » sans moyen de payer
def test_iban_lu_a_la_demande_de_paiement(g, c, monde):
    p = accepte(g)
    monde["emetteur"]["iban"] = "FR76 CHANGE"
    assert demander(g, p).status_code == 200
    assert "FR76 CHANGE" in c.get(f"/c/{p['jeton']}").text


def test_sans_iban_ni_carte_pas_de_facture(g, monde, monkeypatch):
    monkeypatch.delenv("STRIPE_SECRET_KEY", raising=False)
    p = accepte(g)
    monde["emetteur"]["iban"] = ""
    r = demander(g, p)
    assert r.status_code == 409 and "IBAN" in r.json()["detail"] and monde["creees"] == 0


def test_emetteur_devenu_incomplet_pas_de_facture(g, monde):
    p = accepte(g)
    monde["manquants"] = ["adresse"]
    assert demander(g, p).status_code == 409 and monde["creees"] == 0


# 4 — un second paiement laisse une trace
def test_second_paiement_signale(g, c, monde, monkeypatch):
    monkeypatch.setenv("STRIPE_SECRET_KEY", "sk_test_x")
    monkeypatch.setenv("CLIENTS_STRIPE_WEBHOOK_SECRET", SECRET)
    p = accepte(g)
    demander(g, p)
    signaler(c, p, id="cs_1")
    signaler(c, p, id="cs_1")
    assert etape(p)["alerte"] is None
    signaler(c, p, id="cs_2")
    assert "cs_2" in etape(p)["alerte"] and monde["payes"] == ["f1"]
    assert "rembourser" in g.get(f"/projets/{p['id']}", headers=CLE).json()["a_faire"]
    assert g.delete(f"/projets/{p['id']}/etapes/1/alerte", headers=CLE).status_code == 200
    assert etape(p)["alerte"] is None


def test_carte_apres_virement_signale(g, c, monde, monkeypatch):
    monkeypatch.setenv("STRIPE_SECRET_KEY", "sk_test_x")
    monkeypatch.setenv("CLIENTS_STRIPE_WEBHOOK_SECRET", SECRET)
    p = accepte(g)
    demander(g, p)
    g.post(f"/projets/{p['id']}/etapes/1/paye", headers=CLE)
    signaler(c, p, id="cs_9")
    assert "cs_9" in etape(p)["alerte"]


def test_session_stripe_reutilisee_puis_expiree(g, c, monde, monkeypatch):
    stripe = pytest.importorskip("stripe")
    monkeypatch.setenv("STRIPE_SECRET_KEY", "sk_test_x")
    monkeypatch.setenv("CLIENTS_STRIPE_WEBHOOK_SECRET", SECRET)
    monkeypatch.setenv("CLIENTS_PUBLIC_URL", "https://c.example.org")
    creees, expirees, sessions = [], [], {}

    def creer_s(**kw):
        sid = f"cs_{len(creees) + 1}"
        creees.append(kw)
        sessions[sid] = type("S", (), {"id": sid, "status": "open", "url": f"https://pay/{sid}",
                                       "success_url": kw["success_url"],
                                       "payment_method_types": kw["payment_method_types"]})()
        return sessions[sid]

    monkeypatch.setattr(stripe.checkout.Session, "create", creer_s)
    monkeypatch.setattr(stripe.checkout.Session, "retrieve", lambda sid, **kw: sessions[sid])
    monkeypatch.setattr(stripe.checkout.Session, "expire", lambda sid, **kw: expirees.append(sid))
    p = accepte(g)
    demander(g, p)
    url = f"/c/{p['jeton']}/etapes/1/carte"
    assert c.post(url).headers["location"] == c.post(url).headers["location"] == "https://pay/cs_1"
    jeton = stockage.creer_lien(p["id"])
    assert c.post(f"/c/{jeton}/etapes/1/carte").headers["location"] == "https://pay/cs_2"
    assert expirees == ["cs_1"] and creees[0]["idempotency_key"] != creees[1]["idempotency_key"]
    g.post(f"/projets/{p['id']}/etapes/1/paye", headers=CLE)
    assert expirees == ["cs_1", "cs_2"]


# 5 — la page suit la facture
def test_facture_soldee_dans_forge(g, c, monde):
    p = accepte(g)
    demander(g, p)
    monde["factures"]["f1"]["statut"] = "payée"
    assert "payée" in c.get(f"/c/{p['jeton']}").text and etape(p)["etat"] == "payee"


def test_facture_annulee_se_redemande(g, c, monde):
    p = accepte(g)
    demander(g, p)
    monde["factures"]["f1"]["statut"] = "annulée"
    assert "FACT-1" not in c.get(f"/c/{p['jeton']}").text
    assert demander(g, p).json()["facture_numero"] == "FACT-2"


def test_brouillon_supprime_dans_forge_recree(g, monde):
    p = accepte(g)
    stockage.maj_etape(p["id"], 1, ("a_venir",), facture_id="disparu", facture_numero="FACT-0")
    assert demander(g, p).json()["facture_numero"] == "FACT-1"


def test_brouillon_modifie_dans_forge_pas_emis(g, monde):
    p = accepte(g)
    monde["factures"]["f0"] = {"statut": "brouillon", "montant_ttc": 999.0}
    stockage.maj_etape(p["id"], 1, ("a_venir",), facture_id="f0", facture_numero="FACT-0")
    assert demander(g, p).status_code == 409 and monde["factures"]["f0"]["statut"] == "brouillon"


def test_forge_en_panne_la_liste_reste_lisible(g, c, monde, monkeypatch):
    p = accepte(g)
    demander(g, p)

    async def panne(fid):
        raise HTTPException(502, "panne")

    monkeypatch.setattr(forge, "document", panne)
    assert g.get("/projets", headers=CLE).status_code == 200
    assert c.get(f"/c/{p['jeton']}").status_code == 200


# 6 — le client accepte les conditions et sait à qui il a affaire
def test_conditions_et_emetteur_affiches_et_prouves(g, c, monde):
    monde["devis"] = _taxe() | {"conditions": "Paiement à 15 jours", "notes": "Hors hébergement",
                                "emetteur": {**EMETTEUR, "tva_intracom": "FR99"}}
    p = creer(g).json()
    j = stockage.creer_lien(p["id"])
    page = c.get(f"/c/{j}").text
    for attendu in ("Paiement à 15 jours", "Hors hébergement", "SIRET 123", "2 rue B", "FR99", "20 %"):
        assert attendu in page
    c.post(f"/c/{j}/decision", data={"decision": "accepte", "nom": "Léa"})
    fige = stockage.lire_projet(p["id"], None)["preuve"]["instantane"]["devis"]
    assert fige["conditions"] == "Paiement à 15 jours" and fige["notes"] == "Hors hébergement"


# 7 — jamais de JSON brut devant le client
def test_erreurs_en_html_et_double_clic_sans_erreur(g, c, monde):
    p = creer(g).json()
    j = stockage.creer_lien(p["id"])
    oui = {"decision": "accepte", "nom": "Léa"}
    assert c.post(f"/c/{j}/decision", data=oui).status_code == 303
    assert c.post(f"/c/{j}/decision", data=oui).status_code == 303
    for r in (c.post(f"/c/{j}/decision", data={"decision": "refuse", "nom": "Léa"}),
              c.post(f"/c/{j}/etapes/1/valider"), c.post(f"/c/{j}/etapes/abc/valider")):
        assert r.status_code in (409, 422) and r.headers["content-type"].startswith("text/html")
        assert f'href="/c/{j}"' in r.text
