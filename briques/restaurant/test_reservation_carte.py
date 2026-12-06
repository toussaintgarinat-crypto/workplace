"""S279b — empreinte de carte anti no-show : consentement explicite, aucun débit à la réservation,
confirmation seulement après relecture du rail, pénalité plafonnée/une seule fois/explicite,
libération de la carte. Rail simulé : on prouve la logique du restaurant, pas Stripe."""
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

import main
import reservation_domaine as rd
import stockage
from test_rail import _resto_avec_table_commandee
from test_reservation import _actif, _jour, _resa

client = TestClient(main.app)


class RailEmpreinte:
    def __init__(self):
        self.statut = "cree"
        self.debits, self.liberes, self.n = [], [], 0
        self.debit_ok, self.indisponible = True, False

    def creer(self, compte, description=""):
        self.n += 1
        return {"id": f"emp_{self.n}", "statut": self.statut if self.statut != "mock" else "enregistree",
                "client_secret": f"seti_{self.n}_secret", "cle_publique": "pk_test_x"}

    def lire(self, eid):
        return None if self.indisponible else {"id": eid, "statut": self.statut}

    def debiter(self, eid, montant, description=""):
        self.debits.append((eid, montant))
        return {"statut": "paye", "montant_cents": montant} if self.debit_ok else None

    def liberer(self, eid):
        self.liberes.append(eid)
        return True


@pytest.fixture(autouse=True)
def rail(monkeypatch):
    main._LIMITES_VENTE.clear()
    r = RailEmpreinte()
    monkeypatch.setattr(main.rail, "configure", lambda: True)
    monkeypatch.setattr(stockage, "rail_compte_de", lambda rid: "cpt")
    monkeypatch.setattr(main.rail, "creer_empreinte", r.creer)
    monkeypatch.setattr(main.rail, "lire_empreinte", r.lire)
    monkeypatch.setattr(main.rail, "debiter_empreinte", r.debiter)
    monkeypatch.setattr(main.rail, "liberer_empreinte", r.liberer)
    return r


def _avec_carte(h, rid, **kw):
    return _actif(h, rid, **{"empreinte_exigee": True, "penalite_par_couvert_cents": 2000,
                             "penalite_max_cents": 5000, **kw})


def _resa_c(rid, jour, n=2, accepte=True, heure="19:00"):
    return client.post(f"/r/{rid}/reservation", json={
        "nom": "Léa", "telephone": "0612345678", "date": jour, "heure": heure, "couverts": n,
        "accepte_penalite": accepte})


# ── Domaine ──────────────────────────────────────────────────────────────────────
def test_penalite_par_couvert_plafonnee_et_seuil_de_groupe():
    cfg = rd.normaliser_config({"empreinte_exigee": True, "penalite_par_couvert_cents": 2000,
                                "penalite_max_cents": 5000, "empreinte_min_couverts": 4})
    assert rd.penalite(cfg, 2) == 4000 and rd.penalite(cfg, 10) == 5000      # plafond dur
    assert not rd.empreinte_requise(cfg, 3) and rd.empreinte_requise(cfg, 4)
    assert not rd.empreinte_requise({**cfg, "penalite_par_couvert_cents": 0}, 9)   # rien à garantir


def test_proposer_table_libre_la_plus_petite_adaptee():
    plan = [{"statut": "libre", "places": 6, "numero": "A"}, {"statut": "libre", "places": 4, "numero": "B"},
            {"statut": "en_repas", "places": 2, "numero": "C"}, {"statut": "libre", "places": 2, "numero": "D"}]
    assert rd.proposer_table(plan, 3)["numero"] == "B"
    assert rd.proposer_table(plan, 2)["numero"] == "D"
    assert rd.proposer_table(plan, 8) is None


# ── Consentement & confirmation par relecture du rail ────────────────────────────
def test_sans_consentement_pas_de_reservation_et_aucun_appel_rail(rail):
    h, _, rid = _resto_avec_table_commandee()
    _avec_carte(h, rid)
    r = _resa_c(rid, _jour(), accepte=False)
    assert r.status_code == 409 and "conditions" in r.json()["detail"] and rail.n == 0


def test_reservation_en_attente_de_carte_puis_confirmee_apres_relecture(rail):
    h, _, rid = _resto_avec_table_commandee()
    _avec_carte(h, rid)
    j = _jour()
    r = _resa_c(rid, j, n=2).json()
    assert r["statut"] == "attente_carte" and r["penalite_max_cents"] == 4000      # montrée au client
    assert r["empreinte"] == {"client_secret": "seti_1_secret", "cle_publique": "pk_test_x"}
    assert rail.debits == []                                                      # AUCUN débit
    code = r["code"]
    # Le navigateur dit « c'est fait » alors que le rail ne l'a pas enregistrée : on ne le croit pas.
    assert client.post(f"/r/{rid}/reservation/{code}/empreinte/confirmer").json()["statut"] == "attente_carte"
    rail.indisponible = True
    assert client.post(f"/r/{rid}/reservation/{code}/empreinte/confirmer").json()["statut"] == "attente_carte"
    rail.indisponible, rail.statut = False, "enregistree"
    assert client.post(f"/r/{rid}/reservation/{code}/empreinte/confirmer").json()["statut"] == "confirmee"
    assert client.post(f"/r/{rid}/reservation/{code}/empreinte/confirmer").json()["statut"] == "confirmee"
    assert client.get(f"/r/{rid}/reservation/{code}").json()["statut"] == "confirmee"


def test_attente_carte_retient_la_place_puis_la_rend_a_l_expiration(rail):
    h, _, rid = _resto_avec_table_commandee()
    _avec_carte(h, rid, capacite_couverts=2)
    j = _jour()
    code = _resa_c(rid, j, n=2).json()["code"]
    assert _resa_c(rid, j, n=2).status_code == 409                    # place retenue pendant l'attente
    with stockage._conn() as c:                                       # vieillit la réservation
        c.execute("UPDATE reservations SET cree_le=? WHERE code=?",
                  ((datetime.now(timezone.utc) - timedelta(minutes=30)).isoformat(), code))
    assert _resa_c(rid, j, n=2).status_code == 201                    # la place est revenue
    assert client.post(f"/r/{rid}/reservation/{code}/empreinte/confirmer").status_code == 409


def test_rail_en_panne_refuse_sans_garder_la_place(rail, monkeypatch):
    h, _, rid = _resto_avec_table_commandee()
    _avec_carte(h, rid, capacite_couverts=2)
    def casse(*a, **k):
        raise main.httpx.ConnectError("x")
    monkeypatch.setattr(main.rail, "creer_empreinte", casse)
    assert _resa_c(rid, _jour(), n=2).status_code == 503
    monkeypatch.setattr(main.rail, "creer_empreinte", rail.creer)
    assert _resa_c(rid, _jour(), n=2).status_code == 201              # la place n'est pas restée bloquée
    monkeypatch.setattr(main.rail, "configure", lambda: False)
    assert _resa_c(rid, _jour(), n=1).status_code == 503              # pas de rail : pas de fausse garantie


def test_rail_simule_mock_confirme_d_emblee(rail):
    h, _, rid = _resto_avec_table_commandee()
    _avec_carte(h, rid)
    rail.statut = "mock"
    r = _resa_c(rid, _jour()).json()
    assert r["statut"] == "confirmee" and r["demo"] is True


# ── Annulation / arrivée : la carte est libérée ──────────────────────────────────
def test_annulation_libere_la_carte_sans_aucun_debit(rail):
    h, _, rid = _resto_avec_table_commandee()
    _avec_carte(h, rid)
    rail.statut = "enregistree"
    code = _resa_c(rid, _jour()).json()["code"]
    client.post(f"/r/{rid}/reservation/{code}/empreinte/confirmer")
    assert client.post(f"/r/{rid}/reservation/{code}/annuler").json() == {"statut": "annulee", "tardive": False}
    assert rail.liberes == ["emp_1"] and rail.debits == []


def _resa_passee_avec_carte(h, rid, rail, n=2):
    """Réservation d'hier, carte enregistrée, prête à être marquée « non venue »."""
    hier = (datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d")
    cfg = stockage.config_resa_publique(rid)["cfg"]
    r = stockage.creer_reservation(rid, cfg, datetime.now() - timedelta(days=5), "Paul", "0612345678",
                                   "", hier, "19:00", n, "", consentement_cents=rd.penalite(cfg, n))
    stockage.lier_empreinte_resa(r["id"], "emp_9")
    assert stockage.confirmer_resa_carte(r["id"])
    return r["id"]


# ── Pénalité de no-show ──────────────────────────────────────────────────────────
def test_penalite_debite_le_montant_consenti_une_seule_fois_puis_libere(rail):
    h, _, rid = _resto_avec_table_commandee()
    _avec_carte(h, rid)
    rid_r = _resa_passee_avec_carte(h, rid, rail, n=2)
    # Pas « non venu » : pas de pénalité possible.
    assert client.post(f"/restaurants/{rid}/reservations/{rid_r}/penalite", headers=h, json={}).status_code == 409
    client.patch(f"/restaurants/{rid}/reservations/{rid_r}", headers=h, json={"statut": "no_show"})
    r = client.post(f"/restaurants/{rid}/reservations/{rid_r}/penalite", headers=h, json={})
    assert r.status_code == 200 and r.json() == {"penalite_statut": "debitee", "penalite_cents": 4000}
    assert rail.debits == [("emp_9", 4000)] and rail.liberes == ["emp_9"]
    assert client.post(f"/restaurants/{rid}/reservations/{rid_r}/penalite", headers=h, json={}).status_code == 409
    assert len(rail.debits) == 1


def test_penalite_ne_depasse_jamais_le_consentement_meme_si_la_config_change(rail):
    h, _, rid = _resto_avec_table_commandee()
    _avec_carte(h, rid)
    rid_r = _resa_passee_avec_carte(h, rid, rail, n=2)            # consenti : 40 €
    _avec_carte(h, rid, penalite_par_couvert_cents=50000, penalite_max_cents=1000000)
    client.patch(f"/restaurants/{rid}/reservations/{rid_r}", headers=h, json={"statut": "no_show"})
    client.post(f"/restaurants/{rid}/reservations/{rid_r}/penalite", headers=h, json={})
    assert rail.debits == [("emp_9", 4000)]


def test_penalite_refusee_par_la_banque_rien_ecrit_et_redebitable(rail):
    h, _, rid = _resto_avec_table_commandee()
    _avec_carte(h, rid)
    rid_r = _resa_passee_avec_carte(h, rid, rail)
    client.patch(f"/restaurants/{rid}/reservations/{rid_r}", headers=h, json={"statut": "no_show"})
    rail.debit_ok = False
    assert client.post(f"/restaurants/{rid}/reservations/{rid_r}/penalite", headers=h, json={}).status_code == 402
    assert rail.liberes == []                                    # carte conservée pour un nouvel essai
    rail.debit_ok = True
    assert client.post(f"/restaurants/{rid}/reservations/{rid_r}/penalite", headers=h, json={}).status_code == 200


def test_renoncer_libere_la_carte_sans_debit(rail):
    h, _, rid = _resto_avec_table_commandee()
    _avec_carte(h, rid)
    rid_r = _resa_passee_avec_carte(h, rid, rail)
    client.patch(f"/restaurants/{rid}/reservations/{rid_r}", headers=h, json={"statut": "no_show"})
    r = client.post(f"/restaurants/{rid}/reservations/{rid_r}/penalite", headers=h, json={"renoncer": True})
    assert r.json()["penalite_statut"] == "abandonnee" and rail.debits == [] and rail.liberes == ["emp_9"]


def test_penalite_authentifiee_et_cloisonnee(rail):
    h, _, rid = _resto_avec_table_commandee()
    h2, _, _ = _resto_avec_table_commandee()
    _avec_carte(h, rid)
    rid_r = _resa_passee_avec_carte(h, rid, rail)
    client.patch(f"/restaurants/{rid}/reservations/{rid_r}", headers=h, json={"statut": "no_show"})
    assert client.post(f"/restaurants/{rid}/reservations/{rid_r}/penalite", json={}).status_code in (401, 403)
    assert client.post(f"/restaurants/{rid}/reservations/{rid_r}/penalite", headers=h2, json={}).status_code == 404
    assert rail.debits == []


# ── Arrivée : table proposée ; frais : la pénalité y figure ──────────────────────
def test_arrivee_propose_une_table_libre(rail):
    h, _, rid = _resto_avec_table_commandee()
    _actif(h, rid)
    client.post(f"/restaurants/{rid}/tables", headers=h, json={"numero": "9", "places": 4})
    code = _resa(rid, _jour(), n=3).json()
    liste = client.get(f"/restaurants/{rid}/reservations?date={_jour()}", headers=h).json()["reservations"]
    r = client.patch(f"/restaurants/{rid}/reservations/{liste[0]['id']}", headers=h, json={"statut": "arrivee"}).json()
    assert r["table_proposee"] and r["table_proposee"]["places"] >= 3


def test_penalite_apparait_dans_mes_frais(rail, monkeypatch):
    monkeypatch.setenv("RESTAURANT_COMMISSION_BPS", "100")
    h, _, rid = _resto_avec_table_commandee()
    _avec_carte(h, rid)
    rid_r = _resa_passee_avec_carte(h, rid, rail)
    client.patch(f"/restaurants/{rid}/reservations/{rid_r}", headers=h, json={"statut": "no_show"})
    client.post(f"/restaurants/{rid}/reservations/{rid_r}/penalite", headers=h, json={})
    j = client.get(f"/restaurants/{rid}/frais", headers=h).json()
    assert [l["origine"] for l in j["lignes"]] == ["penalite"] and j["lignes"][0]["brut_cents"] == 4000
    assert j["lignes"][0]["commission_cents"] == 40


def test_page_publique_expose_les_conditions_avant_de_reserver(rail):
    h, _, rid = _resto_avec_table_commandee()
    _avec_carte(h, rid, empreinte_min_couverts=4)
    j = client.get(f"/r/{rid}/reservation").json()
    assert j["empreinte_exigee"] is True and j["empreinte_min_couverts"] == 4
    assert j["penalite_par_couvert_cents"] == 2000 and j["penalite_max_cents"] == 5000
    # Sous le seuil de groupe : pas de carte, pas de consentement requis, réservation directe.
    r = _resa_c(rid, _jour(), n=2, accepte=False)
    assert r.status_code == 201 and r.json()["statut"] == "confirmee" and rail.n == 0
