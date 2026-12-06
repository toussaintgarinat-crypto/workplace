"""S275 — paiement par carte de bout en bout : rien ne part en cuisine et aucune addition n'est
soldée tant que le rail n'a pas relu le paiement `paye`. Le rail Stripe est simulé (états
scriptés) : on prouve la LOGIQUE du restaurant, pas Stripe."""
import asyncio

import pytest
from fastapi.testclient import TestClient

import main
import stockage
from test_livraison import _commander, _config, _geocodage, _monde  # noqa: F401  (fixture autouse)
import vente_distance as vd
from test_rail import _resto_avec_table_commandee

client = TestClient(main.app)


class RailStripe:
    """Rail réel simulé : un paiement est OUVERT (`cree`) jusqu'à ce que le test le « paye »."""
    def __init__(self):
        self.paiements = {}
        self.n = 0
        self.indisponible = False
        self.rembourses = []

    def encaisser(self, compte, montant, description=""):
        self.n += 1
        pid = f"pay_{self.n}"
        self.paiements[pid] = {"id": pid, "montant_cents": montant, "statut": "cree"}
        return {"id": pid, "statut": "cree", "montant_cents": montant,
                "client_secret": f"{pid}_secret", "cle_publique": "pk_test_x", "mode": "stripe"}

    def lire_paiement(self, pid):
        return None if self.indisponible else dict(self.paiements[pid])

    def annuler_paiement(self, pid):
        if self.indisponible:
            return None
        if self.paiements[pid]["statut"] == "cree":
            self.paiements[pid]["statut"] = "echoue"
        return dict(self.paiements[pid])

    def rembourser(self, pid, montant_cents=None):
        self.rembourses.append(pid)
        self.partiels = getattr(self, "partiels", []) + ([montant_cents] if montant_cents else [])
        if not montant_cents:
            self.paiements[pid]["statut"] = "rembourse"
        return True

    def payer(self, pid):
        self.paiements[pid]["statut"] = "paye"


@pytest.fixture
def rail(monkeypatch):
    r = RailStripe()
    monkeypatch.setattr(main.rail, "configure", lambda: True)
    monkeypatch.setattr(stockage, "rail_compte_de", lambda rid: "cpt")
    monkeypatch.setattr(main.rail, "encaisser", r.encaisser)
    monkeypatch.setattr(main.rail, "lire_paiement", r.lire_paiement)
    monkeypatch.setattr(main.rail, "annuler_paiement", r.annuler_paiement)
    monkeypatch.setattr(main.rail, "rembourser", r.rembourser)
    return r


def _reste(code):
    return stockage.etat_table(*(lambda t: (t["restaurant_id"], t["id"]))(stockage.table_par_code(code)))["reste_cents"]


def _cuisine(h, resto):
    f = client.get(f"/restaurants/{resto}/cuisine", headers=h).json()
    return f["commandes"] if isinstance(f, dict) else f


# ── Vente à emporter / livraison ─────────────────────────────────────────────────
def test_vente_carte_n_envoie_rien_en_cuisine_avant_la_confirmation(rail):
    h, resto, burger, _ = _monde()
    r = _commander(resto, [(burger["id"], 1)], mode="livraison", adresse="proche")
    j = r.json()
    assert r.status_code == 200 and j["a_payer"] is True and j["demo"] is False
    assert j["paiement"] == {"client_secret": "pay_1_secret", "cle_publique": "pk_test_x"}
    assert not _cuisine(h, resto)                       # PAS de commande en cuisine
    # Le navigateur dit « j'ai payé » alors que le rail ne l'a pas encaissé : on ne le croit pas.
    c = client.post(f"/r/{resto}/vente/suivi/{j['code_suivi']}/confirmer").json()
    assert c["etat"] == "attente" and not _cuisine(h, resto)


def test_vente_carte_confirmee_apres_lecture_du_rail(rail):
    h, resto, burger, _ = _monde()
    j = _commander(resto, [(burger["id"], 1)], mode="livraison", adresse="proche").json()
    rail.payer("pay_1")
    c = client.post(f"/r/{resto}/vente/suivi/{j['code_suivi']}/confirmer").json()
    assert c["etat"] == "payee" and len(_cuisine(h, resto)) == 1
    # Idempotent : un second appel (ou le réconciliateur) ne duplique rien.
    assert client.post(f"/r/{resto}/vente/suivi/{j['code_suivi']}/confirmer").json()["etat"] == "payee"
    assert len(_cuisine(h, resto)) == 1


def test_reconciliateur_rattrape_le_client_qui_a_ferme_la_page(rail):
    h, resto, burger, _ = _monde()
    _commander(resto, [(burger["id"], 1)], mode="livraison", adresse="proche")
    rail.payer("pay_1")                                  # payé, mais personne n'appelle /confirmer
    assert asyncio.run(main.reconcilier_paiements()) >= 1
    assert len(_cuisine(h, resto)) == 1


def test_rail_injoignable_ne_donne_jamais_un_faux_paye(rail):
    h, resto, burger, _ = _monde()
    j = _commander(resto, [(burger["id"], 1)], mode="livraison", adresse="proche").json()
    rail.indisponible = True
    assert client.post(f"/r/{resto}/vente/suivi/{j['code_suivi']}/confirmer").json()["etat"] == "attente"
    assert not _cuisine(h, resto)


def test_paiement_echoue_rend_le_stock(rail):
    h, resto, burger, _ = _monde()
    j = _commander(resto, [(burger["id"], 2)], mode="livraison", adresse="proche").json()
    assert client.get(f"/restaurants/{resto}/plats", headers=h).json() is not None
    rail.paiements["pay_1"]["statut"] = "echoue"
    assert client.post(f"/r/{resto}/vente/suivi/{j['code_suivi']}/confirmer").json()["etat"] == "annulee"
    assert not _cuisine(h, resto)


def test_vente_expiree_annule_le_paiement_avant_de_rendre_le_stock(rail, monkeypatch):
    h, resto, burger, _ = _monde()
    j = _commander(resto, [(burger["id"], 1)], mode="livraison", adresse="proche").json()
    monkeypatch.setattr(stockage, "vente_expiree", lambda cree_le: True)
    assert client.post(f"/r/{resto}/vente/suivi/{j['code_suivi']}/confirmer").json()["etat"] == "annulee"
    assert rail.paiements["pay_1"]["statut"] == "echoue"   # ne pourra plus être confirmé
    assert not _cuisine(h, resto)


def test_course_paye_au_dernier_moment_malgre_expiration_est_honore(rail, monkeypatch):
    h, resto, burger, _ = _monde()
    j = _commander(resto, [(burger["id"], 1)], mode="livraison", adresse="proche").json()
    monkeypatch.setattr(stockage, "vente_expiree", lambda cree_le: True)
    rail.annuler_paiement = lambda pid: (rail.payer(pid) or dict(rail.paiements[pid]))  # payé juste avant l'annulation
    monkeypatch.setattr(main.rail, "annuler_paiement", rail.annuler_paiement)
    assert client.post(f"/r/{resto}/vente/suivi/{j['code_suivi']}/confirmer").json()["etat"] == "payee"
    assert len(_cuisine(h, resto)) == 1


def test_rail_sans_client_secret_refuse_et_rend_le_stock(rail, monkeypatch):
    h, resto, burger, _ = _monde()
    monkeypatch.setattr(main.rail, "encaisser", lambda c, m, d="": {"id": "p", "statut": "cree"})
    monkeypatch.setattr(main.rail, "annuler_paiement", lambda pid: {"statut": "echoue"})
    r = _commander(resto, [(burger["id"], 1)], mode="livraison", adresse="proche")
    assert r.status_code == 502 and not _cuisine(h, resto)


# ── Paiement à la table ──────────────────────────────────────────────────────────
def test_table_carte_ne_solde_pas_avant_confirmation(rail):
    h, code, rid = _resto_avec_table_commandee()
    r = client.post(f"/t/{code}/payer", json={"convive": "Marc", "pourboire_cents": 200}).json()
    assert r["a_payer"] is True and r["montant_cents"] == 2000
    assert rail.paiements["pay_1"]["montant_cents"] == 2200        # le pourboire est débité aussi
    etat = client.post(f"/t/{code}/payer/{r['attente_id']}/confirmer").json()
    assert etat["etat"] == "attente" and etat["table"]["reste_cents"] == 2000
    rail.payer("pay_1")
    etat = client.post(f"/t/{code}/payer/{r['attente_id']}/confirmer").json()
    assert etat["etat"] == "regle" and etat["table"]["reste_cents"] == 0
    # Une 2e confirmation ne solde pas deux fois.
    etat = client.post(f"/t/{code}/payer/{r['attente_id']}/confirmer").json()
    assert etat["table"]["paye_cents"] == 2000


def test_table_reconciliateur_solde_apres_fermeture_de_page(rail):
    h, code, rid = _resto_avec_table_commandee()
    client.post(f"/t/{code}/payer", json={"convive": "Marc"})
    rail.payer("pay_1")
    asyncio.run(main.reconcilier_paiements())
    assert _reste(code) == 0


def test_table_abandon_annule_le_paiement_ouvert(rail):
    h, code, rid = _resto_avec_table_commandee()
    a = client.post(f"/t/{code}/payer", json={"convive": "Marc"}).json()["attente_id"]
    assert client.post(f"/t/{code}/payer/{a}/abandonner").json()["etat"] == "annule"
    assert rail.paiements["pay_1"]["statut"] == "echoue"
    assert _reste(code) == 2000


def test_table_deja_soldee_entre_temps_la_carte_est_remboursee(rail):
    h, code, rid = _resto_avec_table_commandee()
    a = client.post(f"/t/{code}/payer", json={"convive": "Marc"}).json()["attente_id"]
    stockage.enregistrer_paiement(rid, stockage.table_par_code(code)["id"], "Marc", "especes")
    rail.payer("pay_1")
    client.post(f"/t/{code}/payer/{a}/confirmer")
    assert rail.rembourses == ["pay_1"]


def test_table_confirmer_exige_la_bonne_table(rail):
    h, code, rid = _resto_avec_table_commandee()
    h2, code2, _ = _resto_avec_table_commandee()
    a = client.post(f"/t/{code}/payer", json={"convive": "Marc"}).json()["attente_id"]
    assert client.post(f"/t/{code2}/payer/{a}/confirmer").status_code == 404


# ── S277 : abandon de vente, remboursement partiel, alerte ───────────────────────
def test_vente_abandon_annule_le_paiement_et_rend_le_stock_tout_de_suite(rail):
    h, resto, burger, _ = _monde()
    j = _commander(resto, [(burger["id"], 1)], mode="livraison", adresse="proche").json()
    r = client.post(f"/r/{resto}/vente/suivi/{j['code_suivi']}/abandonner").json()
    assert r["etat"] == "annulee" and rail.paiements["pay_1"]["statut"] == "echoue"
    assert not _cuisine(h, resto)
    # Idempotent, et le client peut recommander (stock rendu).
    assert client.post(f"/r/{resto}/vente/suivi/{j['code_suivi']}/abandonner").json()["etat"] == "annulee"
    assert _commander(resto, [(burger["id"], 1)], mode="livraison", adresse="proche").status_code == 200


def test_vente_abandon_apres_paiement_est_honore(rail):
    h, resto, burger, _ = _monde()
    j = _commander(resto, [(burger["id"], 1)], mode="livraison", adresse="proche").json()
    rail.payer("pay_1")                                   # course : payé avant l'abandon
    assert client.post(f"/r/{resto}/vente/suivi/{j['code_suivi']}/abandonner").json()["etat"] == "payee"
    assert len(_cuisine(h, resto)) == 1


def test_vente_abandon_rail_injoignable_attend(rail):
    h, resto, burger, _ = _monde()
    j = _commander(resto, [(burger["id"], 1)], mode="livraison", adresse="proche").json()
    rail.indisponible = True
    assert client.post(f"/r/{resto}/vente/suivi/{j['code_suivi']}/abandonner").json()["etat"] == "attente"


def test_table_ecart_rembourse_en_partiel(rail, monkeypatch):
    h, code, rid = _resto_avec_table_commandee()
    a = client.post(f"/t/{code}/payer", json={"convive": "Marc", "pourboire_cents": 0}).json()["attente_id"]
    vrai = stockage.enregistrer_paiement
    monkeypatch.setattr(stockage, "enregistrer_paiement",
                        lambda *a_, **k: {**vrai(*a_, **k), "montant_cents": 1500})   # reste plus faible
    rail.payer("pay_1")
    client.post(f"/t/{code}/payer/{a}/confirmer")
    assert rail.partiels == [500]                          # 2000 débités - 1500 imputés


def test_paiements_bloques_listes_pour_le_restaurateur(rail, monkeypatch):
    h, resto, burger, _ = _monde()
    _commander(resto, [(burger["id"], 1)], mode="livraison", adresse="proche")
    assert client.get(f"/restaurants/{resto}/paiements/en-attente", headers=h).json()["bloques"] == []
    monkeypatch.setattr(stockage, "paiements_bloques", stockage.paiements_bloques)
    b = stockage.paiements_bloques(resto, 0)               # seuil nul : tout ce qui attend
    assert len(b) == 1 and b[0]["type"] == "vente"
    assert client.get(f"/restaurants/{resto}/paiements/en-attente?minutes=1", headers=h).status_code == 200
    assert client.get(f"/restaurants/{resto}/paiements/en-attente").status_code in (401, 403)


# ── S277b : le retrait à emporter tient compte de la charge (sur place compris) ──
def test_delai_cuisine_pur():
    import attente_domaine as at
    cfg = at.normaliser_config({"actif": True, "cuisiniers": 2})
    assert at.delai_min(cfg, {}) == 0
    assert at.delai_min(cfg, {"cuisine": 20}) == 10                           # 20 min de travail / 2
    assert at.delai_min(cfg, {"cuisine": 20, "bar": 8}) == 10                 # postes en parallèle
    assert at.delai_min(at.normaliser_config({"cuisiniers": 2}), {"cuisine": 99}) == 0   # option désactivée


def test_les_commandes_sur_place_decalent_les_creneaux_a_emporter():
    h, code, rid = _resto_avec_table_commandee()
    charge = stockage.charge_postes(rid)
    assert sum(charge.values()) >= 1                      # la table a des plats en préparation
    att = lambda **k: client.patch(f"/restaurants/{rid}/attente/config", headers=h, json=k)
    _config(h, rid, prep_min=20)
    att(actif=True, min_par_plat=3, cuisiniers=1)
    calme = client.get(f"/r/{rid}/vente").json()
    att(actif=True, min_par_plat=40, cuisiniers=1)        # cuisine lente → très chargée
    charge_resto = client.get(f"/r/{rid}/vente").json()
    assert charge_resto["delai_min"]["emporter"] >= 40 * max(charge.values()) > calme["delai_min"]["emporter"]
    assert charge_resto["creneaux"]["emporter"][0] > calme["creneaux"]["emporter"][0]
