import asyncio
from decimal import ROUND_HALF_UP, Decimal

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

import forge
import main
import public
import stockage
from domaine import echeancier

CLE = {"X-API-Key": "k"}
DEVIS = {"numero": "DEVIS-1", "client": "Léa", "email": "lea@example.org", "client_adresse": "1 rue A",
         "montant_ttc": 1000, "emetteur": {"raison_sociale": "YOP", "iban": "FR76 1234"},
         "lignes": [{"description": "Site", "quantite": 1, "prixUnitaire": 1000, "tva": 0}]}


class FauxForge:
    def __init__(self):
        self.appels, self.pannes, self.montants = [], {}, {"f9": 40000}

    def _noter(self, nom, *a):
        self.appels.append((nom, *a))
        panne = self.pannes.pop(nom, None)
        if panne:
            raise panne

    def combien(self, nom):
        return sum(1 for x in self.appels if x[0] == nom)

    async def brouillon(self, venture_id, client, ttc_cents, libelle):
        return None

    async def emetteur(self, venture_id):
        return {"emetteur": DEVIS["emetteur"], "manquants": []}

    async def document(self, fid):
        emis = any(x[0] == "emettre" and x[1] == fid for x in self.appels)
        return {"statut": "envoyée" if emis else "brouillon", "montant_ttc": self.montants[fid] / 100}

    async def creer_facture(self, venture_id, client, email, adresse, libelle, parts):
        self._noter("creer_facture", venture_id, libelle, parts)
        n = self.combien("creer_facture")
        self.montants[f"f{n}"] = sum(parts.values())
        return {"id": f"f{n}", "numero": f"FACT-{n}", "ttc_cents": sum(parts.values())}

    async def emettre(self, fid):
        self._noter("emettre", fid)

    async def envoyer(self, fid):
        self._noter("envoyer", fid)
        return "lea@example.org"

    async def payer(self, fid, jour):
        self._noter("payer", fid, jour)

    async def pdf(self, fid):
        self._noter("pdf", fid)
        return b"%PDF-x"


@pytest.fixture
def faux(monkeypatch):
    monkeypatch.setenv("CLIENTS_KEY", "k")
    f = FauxForge()
    for nom in ("creer_facture", "emettre", "envoyer", "payer", "pdf", "emetteur", "document", "brouillon"):
        monkeypatch.setattr(forge, nom, getattr(f, nom), raising=False)
    for nom in ():
        monkeypatch.setattr(forge, nom, getattr(f, nom))
    return f


@pytest.fixture
def g(faux):
    return TestClient(main.app, raise_server_exceptions=False)


@pytest.fixture
def c():
    return TestClient(public.app, follow_redirects=False)


@pytest.fixture
def p():
    p = stockage.creer_projet("vA", "Site", DEVIS, echeancier("site", {"0": 100000}))
    stockage.decider(p["id"], "accepte", "Léa", "1.1.1.1")
    p["jeton"] = stockage.creer_lien(p["id"])
    return p


def etape(p, rang):
    return stockage.lire_projet(p["id"], None)["etapes"][rang - 1]


def demander(g, p, rang=1):
    return g.post(f"/projets/{p['id']}/etapes/{rang}/paiement", headers=CLE)


def recu(g, p, rang=1):
    return g.post(f"/projets/{p['id']}/etapes/{rang}/paye", headers=CLE)


def livrer(g, p, rang=2, url="https://demo.example.org"):
    return g.post(f"/projets/{p['id']}/etapes/{rang}/livrable", headers=CLE, json={"url": url, "note": "v1"})


def test_paiement_avant_accord(g, faux):
    q = stockage.creer_projet("vA", "Site", DEVIS, echeancier("site", {"0": 100000}))
    assert demander(g, q).status_code == 409 and livrer(g, q).status_code == 409
    assert not faux.appels


def test_validation_requise(g, c, p, faux):
    assert demander(g, p, 2).status_code == 409
    assert livrer(g, p).status_code == 200 and etape(p, 2)["etat"] == "livree"
    assert demander(g, p, 2).status_code == 409
    assert c.post(f"/c/{p['jeton']}/etapes/2/valider").status_code == 303
    assert c.post(f"/c/{p['jeton']}/etapes/2/valider").status_code == 303  # double clic
    assert c.post(f"/c/{p['jeton']}/etapes/1/valider").status_code == 409
    assert demander(g, p, 2).status_code == 200


def test_double_demande_une_seule_facture(g, p, faux):
    r = demander(g, p)
    assert r.status_code == 200 and r.json()["envoye"] is True and etape(p, 1)["etat"] == "facturee"
    assert demander(g, p).status_code == 409
    assert faux.combien("creer_facture") == 1
    assert faux.appels[0][1:] == ("vA", "Acompte à la commande — devis DEVIS-1", {"0": 40000})


def test_derniere_etape_cite_les_factures(g, c, p, faux):
    demander(g, p)
    livrer(g, p)
    c.post(f"/c/{p['jeton']}/etapes/2/valider")
    demander(g, p, 2)
    assert faux.appels[-3][2] == "Solde à la livraison — devis DEVIS-1, après les factures FACT-1"


def test_emission_en_panne_rejouable_sans_doublon(g, p, faux):
    faux.pannes["emettre"] = HTTPException(502, "Forge en panne")
    assert demander(g, p).status_code == 502
    assert etape(p, 1)["etat"] == "a_venir" and etape(p, 1)["facture_id"] == "f1"
    assert demander(g, p).status_code == 200
    assert faux.combien("creer_facture") == 1


def test_panne_inattendue_libere_l_etape(g, p, faux):
    faux.pannes["creer_facture"] = RuntimeError("boum")
    assert demander(g, p).status_code == 500 and etape(p, 1)["etat"] == "a_venir"


def test_etape_coincee_liberee_au_demarrage(p, faux):
    stockage.maj_etape(p["id"], 1, ("a_venir",), etat="emission")
    with TestClient(main.app) as g2:
        assert etape(p, 1)["etat"] == "a_venir" and demander(g2, p).status_code == 200


def test_envoi_du_mail_en_panne(g, p, faux):
    faux.pannes["envoyer"] = HTTPException(422, "Identité d'émetteur incomplète")
    r = demander(g, p)
    assert r.status_code == 200 and r.json()["envoye"] is False and etape(p, 1)["etat"] == "facturee"
    assert "Identité" in r.json()["message"]


def test_refus_d_emission_affiche_tel_quel(g, p, faux):
    faux.pannes["emettre"] = HTTPException(409, "Franchise : pas de TVA.")
    r = demander(g, p)
    assert r.status_code == 409 and r.json()["detail"] == "Franchise : pas de TVA."
    assert etape(p, 1)["etat"] == "a_venir"


def test_pdf_reserve_aux_factures_emises(g, c, p, faux):
    url = f"/c/{p['jeton']}/factures/1.pdf"
    assert c.get(url).status_code == 404
    stockage.maj_etape(p["id"], 1, ("a_venir",), facture_id="f9")  # brouillon
    assert c.get(url).status_code == 404 and not faux.appels
    demander(g, p)
    r = c.get(url)
    assert r.status_code == 200 and r.headers["content-type"] == "application/pdf"
    assert c.get(f"/c/{p['jeton']}/factures/9.pdf").status_code == 404


def test_page_iban_et_reference(g, c, p, faux):
    assert "FR76" not in c.get(f"/c/{p['jeton']}").text
    demander(g, p)
    page = c.get(f"/c/{p['jeton']}").text
    assert "FR76 1234" in page and "FACT-1" in page and "factures/1.pdf" in page


@pytest.mark.parametrize("url", ["javascript:alert(1)", "data:text/html,x", "https://", "  ", "//x.example"])
def test_livrable_hostile_refuse(g, p, url):
    assert livrer(g, p, url=url).status_code == 422
    assert etape(p, 2)["livrables"] == []


def test_livraison_finale_apres_tout_paye(g, c, p, faux):
    g.post(f"/projets/{p['id']}/livraison", headers=CLE, json={"url": "https://final.example.org"})
    demander(g, p)
    recu(g, p)
    assert "final.example.org" not in c.get(f"/c/{p['jeton']}").text
    livrer(g, p)
    c.post(f"/c/{p['jeton']}/etapes/2/valider")
    demander(g, p, 2)
    recu(g, p, 2)
    assert "final.example.org" in c.get(f"/c/{p['jeton']}").text


def test_paye_deux_fois(g, p, faux):
    assert recu(g, p).status_code == 409
    demander(g, p)
    assert recu(g, p).status_code == 200 and etape(p, 1)["etat"] == "payee"
    assert recu(g, p).status_code == 409
    assert faux.combien("payer") == 1


def test_encaissement_en_panne_reste_a_payer(g, p, faux):
    demander(g, p)
    faux.pannes["payer"] = HTTPException(502, "panne")
    assert recu(g, p).status_code == 502 and etape(p, 1)["etat"] == "facturee"


def test_lignes_de_facture_une_par_taux(monkeypatch):
    envoye = {}

    async def appel(methode, chemin, **kw):
        envoye.update(kw["json"])
        def centime(x):  # comme Forge : la TVA arrondie une fois par taux
            return x.quantize(Decimal("0.01"), ROUND_HALF_UP)
        ttc = sum(Decimal(str(l["prix_unitaire"])) + centime(Decimal(str(l["prix_unitaire"])) * Decimal(str(l["tva"])) / 100)
                  for l in envoye["lignes"])

        class R:
            def json(self):
                return {"id": "f1", "numero": "FACT-1", "montant_ttc": float(ttc)}
        return R()

    monkeypatch.setattr(forge, "_appel", appel)
    e = echeancier("site", {"20": 100001, "5.5": 3333})[0]
    f = asyncio.run(forge.creer_facture("vA", "Léa", "l@example.org", "1 rue A", "Acompte", e["parts"]))
    assert len(envoye["lignes"]) == 2 and envoye["type"] == "facture" and envoye["venture_id"] == "vA"
    assert f["ttc_cents"] == e["montant_cents"]
