"""Défauts mineurs de la relecture."""
import asyncio
import json
from datetime import date, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import domaine
import forge
import main
import public
import stockage
from test_gestion import CLE, creer
from test_relecture import accepte, demander, etape, monde  # noqa: F401

ICI = Path(__file__).parent


@pytest.fixture
def g(monde):  # noqa: F811
    return TestClient(main.app)


@pytest.fixture
def c():
    return TestClient(public.app, follow_redirects=False)


def test_bases_a_fractions_de_centime_retombent_sur_le_total():
    lignes = [{"quantite": 1.5, "prixUnitaire": 33.33, "tva": 20},
              {"quantite": 0.5, "prixUnitaire": 33.33, "tva": 5.5}]
    bases = domaine.bases_devis(lignes, 0)
    assert sum(bases.values()) == 6666 and set(bases) == {"20", "5.5"}


def a_faire(g, p):
    return g.get(f"/projets/{p['id']}", headers=CLE).json()["a_faire"]


def test_date_future_pas_encore_a_demander(g):
    demain = (date.today() + timedelta(days=40)).isoformat()
    etapes = [{"libelle": "a", "ht_cents": 100000, "condition": "date", "date_due": demain}]
    p = creer(g, modele="etale", etapes=etapes).json()
    stockage.decider(p["id"], "accepte", "Léa", "1.1.1.1")
    assert a_faire(g, p).startswith("prochain paiement le ")


def test_lien_expire_signale(g):
    p = creer(g).json()
    stockage.creer_lien(p["id"], jours=-1)
    assert a_faire(g, p) == "lien expiré : génère-en un nouveau"


def test_message_au_retour_du_paiement(c, g):
    p = accepte(g)
    assert "en cours de confirmation" in c.get(f"/c/{p['jeton']}?retour=paiement").text
    assert "en cours de confirmation" not in c.get(f"/c/{p['jeton']}").text


def test_renvoyer_l_email(g, monde, monkeypatch):  # noqa: F811
    p = accepte(g)
    url = f"/projets/{p['id']}/etapes/1/renvoyer"
    assert g.post(url, headers=CLE).status_code == 409
    demander(g, p)
    envois = []

    async def envoyer(fid):
        envois.append(fid)
        return "lea@example.org"

    monkeypatch.setattr(forge, "envoyer", envoyer)
    assert "lea@example.org" in g.post(url, headers=CLE).json()["message"] and envois == ["f1"]


def test_iban_change_apres_la_demande(g, c, monde):  # noqa: F811
    p = accepte(g)
    demander(g, p)
    monde["emetteur"]["iban"] = "FR76 PRO"
    assert "FR76 PRO" in c.get(f"/c/{p['jeton']}").text


def test_brouillon_orphelin_reutilise(g, monde, monkeypatch):  # noqa: F811
    p = accepte(g)
    monde["factures"]["f7"] = {"statut": "brouillon", "montant_ttc": 400.0}

    async def brouillon(vid, client, ttc_cents, libelle):
        assert (vid, ttc_cents) == ("vA", 40000) and libelle.startswith("Acompte")
        return {"id": "f7", "numero": "FACT-7", "ttc_cents": 40000}

    monkeypatch.setattr(forge, "brouillon", brouillon)
    assert demander(g, p).json()["facture_numero"] == "FACT-7" and monde["creees"] == 0


def test_recherche_du_brouillon_par_son_libelle(monkeypatch):
    docs = [{"id": "a", "numero": "F-A", "client": "Léa", "montant_ttc": 400.0},
            {"id": "b", "numero": "F-B", "client": "Léa", "montant_ttc": 400.0},
            {"id": "x", "numero": "F-X", "client": "Zoé", "montant_ttc": 400.0}]
    lignes = {"a": [{"description": "autre chose"}], "b": [{"description": "Acompte — devis D1 (TVA 20 %)"}]}

    async def appel(methode, chemin, **kw):
        class R:
            def json(self):
                if chemin == "/facturation":
                    assert kw["params"] == {"type": "facture", "statut": "brouillon", "venture_id": "vA"}
                    return {"documents": docs}
                return {"lignes": json.dumps(lignes[chemin.rsplit("/", 1)[1]])}
        return R()

    monkeypatch.setattr(forge, "_appel", appel)
    trouve = asyncio.run(forge.brouillon("vA", "Léa", 40000, "Acompte — devis D1"))
    assert trouve == {"id": "b", "numero": "F-B", "ttc_cents": 40000}
    assert asyncio.run(forge.brouillon("vA", "Léa", 40000, "Solde — devis D1")) is None


def test_la_page_publique_ne_recoit_pas_les_secrets_communs():
    texte = (ICI / "docker-compose.yml").read_text()
    public_ = texte[texte.index("  clients-public:"):texte.index("\nvolumes:")]
    assert "public.env" in public_ and "../../.env" not in public_
    assert '"127.0.0.1:6340:6340"' in public_


def test_page_de_gestion_ouverte_en_direct():
    from page_gestion import PAGE

    assert "onglet « Clients »" in PAGE
