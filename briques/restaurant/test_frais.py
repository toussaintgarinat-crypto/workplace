"""S278 — transparence des frais : le pourboire n'est jamais présélectionné, le client ne paie
aucun frais ajouté, le restaurateur voit commission + frais carte estimés par paiement/mois."""
import re
from pathlib import Path

from fastapi.testclient import TestClient

import domaine
import main
import stockage
from test_rail import _resto_avec_table_commandee

client = TestClient(main.app)
ICI = Path(__file__).parent


# ── Pourboire : jamais présélectionné ────────────────────────────────────────────
def test_page_client_pourboire_par_defaut_a_zero_et_sans_montant_precoche():
    html = (ICI / "client.html").read_text()
    assert re.search(r"pourboirePct\s*=\s*0\b", html)            # défaut = aucun pourboire
    assert "const opts = [0,5,10,15]" in html                   # « Sans » est le 1er choix
    # Seul le bouton égal à la sélection courante est « on » : à l'ouverture, c'est « Sans ».
    assert "pourboirePct===p?'on'" in html
    # Le pourboire est remis à 0 après chaque paiement : le suivant ne le reprend pas.
    assert "if(ok) pourboirePct = 0" in html


def test_serveur_pourboire_absent_ou_negatif_donne_zero():
    h, code, rid = _resto_avec_table_commandee()
    r = client.post(f"/t/{code}/payer", json={"convive": "Marc"})
    assert r.status_code == 200 and r.json()["paiement"]["pourboire_cents"] == 0
    assert client.get(f"/t/{code}/addition").json()["reste_cents"] == 0
    # Un pourboire négatif ne diminue jamais l'addition.
    h2, code2, _ = _resto_avec_table_commandee()
    r = client.post(f"/t/{code2}/payer", json={"convive": "Marc", "pourboire_cents": -500})
    assert r.json()["paiement"]["pourboire_cents"] == 0


def test_client_ne_paie_aucun_frais_ajoute():
    # Le total débité = reste + pourboire CHOISI, rien d'autre.
    h, code, rid = _resto_avec_table_commandee()
    assert client.get(f"/t/{code}/addition").json()["reste_cents"] == 2000
    r = client.post(f"/t/{code}/payer", json={"convive": "Marc", "pourboire_cents": 100}).json()
    assert r["paiement"]["montant_cents"] == 2000 and r["paiement"]["pourboire_cents"] == 100


# ── Domaine : ventilation ────────────────────────────────────────────────────────
def test_frais_paiement_ventile_commission_et_stripe():
    # Défaut : la plateforme supporte les frais Stripe → indicatifs, le net ne les déduit pas.
    f = domaine.frais_paiement(2000, commission_bps=100, stripe_bps=150, stripe_fixe_cents=25)
    assert (f["commission_cents"], f["frais_stripe_cents"], f["net_cents"]) == (20, 55, 1980)
    # Si le restaurateur les supporte, ils réduisent son net.
    g = domaine.frais_paiement(2000, 100, 150, 25, stripe_a_charge_restaurant=True)
    assert g["net_cents"] == 1925
    assert domaine.synthese_frais([f])["frais_total_cents"] == 20
    assert domaine.synthese_frais([g])["frais_total_cents"] == 75


def test_frais_ne_depassent_jamais_le_brut_ni_ne_sont_negatifs():
    f = domaine.frais_paiement(10, commission_bps=9000, stripe_bps=150, stripe_fixe_cents=25)
    assert f["net_cents"] >= 0 and f["commission_cents"] + f["frais_stripe_cents"] <= 10
    assert domaine.frais_paiement(0, 100)["frais_stripe_cents"] == 0
    assert domaine.frais_paiement(-5, -100, -1, -1)["brut_cents"] == 0


def test_csv_frais_total_et_format_francais():
    l = {"date": "2026-12-06 12:00", "origine": "table", "reference": "t1",
         **domaine.frais_paiement(2000, 100, 150, 25)}
    lignes = domaine.csv_frais([l]).strip().split("\r\n")
    assert lignes[0].startswith("date;origine;reference;encaisse")
    assert lignes[1] == "2026-12-06 12:00;table;t1;20,00;0,20;0,55;19,80"
    assert lignes[2] == "TOTAL;;;20,00;0,20;0,55;19,80"


# ── Endpoint « Mes frais » ───────────────────────────────────────────────────────
def test_mes_frais_compte_les_paiements_carte_et_pas_les_especes(monkeypatch):
    monkeypatch.setenv("RESTAURANT_COMMISSION_BPS", "100")
    h, code, rid = _resto_avec_table_commandee()
    t = stockage.table_par_code(code)
    assert stockage.enregistrer_paiement(rid, t["id"], "Marc", "rail", 200, "libre", 0, 1000)
    assert stockage.enregistrer_paiement(rid, t["id"], "Marc", "especes", 0, "libre", 0, 500)
    j = client.get(f"/restaurants/{rid}/frais", headers=h).json()
    assert j["client_paie_des_frais"] is False and j["commission_bps"] == 100
    assert len(j["lignes"]) == 1                       # seul le paiement carte (espèces exclu)
    l = j["lignes"][0]
    assert l["brut_cents"] == 1200                     # 1000 + 200 de pourboire
    assert l["commission_cents"] == 12 and l["frais_stripe_cents"] == 43
    assert j["total"]["net_cents"] == 1200 - 12            # frais Stripe à la charge de la plateforme
    assert j["total"]["taux_effectif_pct"] == round(100 * 12 / 1200, 2)
    assert j["stripe_estime"]["a_charge_restaurant"] is False
    monkeypatch.setenv("RESTAURANT_FRAIS_STRIPE_A_CHARGE", "restaurant")
    j2 = client.get(f"/restaurants/{rid}/frais", headers=h).json()
    assert j2["total"]["net_cents"] == 1200 - 12 - 43


def test_mes_frais_mois_et_export_csv():
    h, code, rid = _resto_avec_table_commandee()
    t = stockage.table_par_code(code)
    stockage.enregistrer_paiement(rid, t["id"], "Marc", "rail", 0, "libre", 0, 1000)
    mois = client.get(f"/restaurants/{rid}/frais", headers=h).json()["mois"]
    r = client.get(f"/restaurants/{rid}/frais/export?mois={mois}", headers=h)
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/csv")
    assert f"frais-{mois}.csv" in r.headers["content-disposition"]
    assert "TOTAL;;;10,00" in r.text
    # Un autre mois : vide, total à zéro.
    vide = client.get(f"/restaurants/{rid}/frais?mois=2001-01", headers=h).json()
    assert vide["lignes"] == [] and vide["total"]["brut_cents"] == 0
    assert client.get(f"/restaurants/{rid}/frais?mois=n-importe", headers=h).status_code == 400


def test_mes_frais_isole_et_authentifie():
    h, code, rid = _resto_avec_table_commandee()
    h2, _, rid2 = _resto_avec_table_commandee()
    assert client.get(f"/restaurants/{rid}/frais").status_code in (401, 403)
    assert client.get(f"/restaurants/{rid}/frais", headers=h2).status_code in (403, 404)
    assert client.get(f"/restaurants/{rid}/frais/export", headers=h2).status_code in (403, 404)
