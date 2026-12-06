"""S279a — réservations : capacité, créneaux, annulation par lien, isolation, concurrence."""
import threading

import pytest
from datetime import datetime, timedelta

from fastapi.testclient import TestClient

import main
import reservation_domaine as rd
from test_rail import _resto_avec_table_commandee

client = TestClient(main.app)


@pytest.fixture(autouse=True)
def _sans_limite_ip():
    main._LIMITES_VENTE.clear()
    yield


def _jour(delta=3):
    return (datetime.now() + timedelta(days=delta)).strftime("%Y-%m-%d")


def _actif(h, rid, **cfg):
    base = {"actif": True, "capacite_couverts": 6, "services": [{"debut": "19:00", "fin": "21:00"}],
            "jours_fermes": [], "delai_annulation_h": 24, "delai_min_h": 1, "duree_min": 90, "pas_min": 30}
    return client.patch(f"/restaurants/{rid}/reservations/config", headers=h, json={**base, **cfg})


def _resa(rid, jour, heure="19:00", n=2, nom="Léa", tel="0612345678"):
    return client.post(f"/r/{rid}/reservation", json={
        "nom": nom, "telephone": tel, "date": jour, "heure": heure, "couverts": n})


# ── Domaine pur ──────────────────────────────────────────────────────────────────
def test_creneaux_suivent_services_et_jours_fermes():
    cfg = rd.normaliser_config({"services": [{"debut": "19:00", "fin": "20:00"}], "pas_min": 30})
    assert rd.creneaux_du_jour(cfg, "2026-12-14") == ["19:00", "19:30", "20:00"]
    ferme = rd.normaliser_config({"jours_fermes": [0]}, cfg)          # lundi
    assert rd.creneaux_du_jour(ferme, "2026-12-14") == []             # 14/12/2026 = lundi
    assert rd.creneaux_du_jour(cfg, "n'importe quoi") == []


def test_config_bornee_et_sans_exception():
    cfg = rd.normaliser_config({"capacite_couverts": -5, "pas_min": "x", "services": [
        {"debut": "25:00", "fin": "26:00"}, {"debut": "20:00", "fin": "19:00"}, {"debut": "12:00", "fin": "14:00"}]})
    assert cfg["capacite_couverts"] == 1 and cfg["pas_min"] == rd.CFG_DEFAUT["pas_min"]
    assert cfg["services"] == [{"debut": "12:00", "fin": "14:00"}]


def test_chevauchement_et_annulation_gratuite():
    r = [{"statut": "confirmee", "date": "2026-12-14", "heure": "19:00", "couverts": 4},
         {"statut": "annulee", "date": "2026-12-14", "heure": "19:00", "couverts": 9}]
    assert rd.couverts_occupes(r, "2026-12-14", "20:00", 90) == 4     # 19:00-20:30 chevauche 20:00
    assert rd.couverts_occupes(r, "2026-12-14", "20:30", 90) == 0     # fin exacte : libre
    cfg = rd.normaliser_config({"delai_annulation_h": 24})
    t = datetime(2026, 12, 14, 19, 0)
    assert rd.annulation_gratuite(cfg, "2026-12-14", "19:00", t - timedelta(hours=25))
    assert not rd.annulation_gratuite(cfg, "2026-12-14", "19:00", t - timedelta(hours=23))


# ── Parcours public ──────────────────────────────────────────────────────────────
def test_reservation_ferme_par_defaut():
    h, _, rid = _resto_avec_table_commandee()
    r = _resa(rid, _jour())
    assert r.status_code == 409 and "pas ouvertes" in r.json()["detail"]
    assert client.get(f"/r/{rid}/reservation/creneaux?date={_jour()}").json()["creneaux"] == []


def test_reservation_complet_puis_annulation_libere_la_place():
    h, _, rid = _resto_avec_table_commandee()
    _actif(h, rid)
    j = _jour()
    a = _resa(rid, j, n=4)
    assert a.status_code == 201
    assert "19:00" in client.get(f"/r/{rid}/reservation/creneaux?date={j}&couverts=2").json()["creneaux"]
    assert "19:00" not in client.get(f"/r/{rid}/reservation/creneaux?date={j}&couverts=3").json()["creneaux"]
    complet = _resa(rid, j, n=3)
    assert complet.status_code == 409 and "Complet" in complet.json()["detail"]
    # Annulation par le lien du client : gratuite (J+3 > 24 h), la place revient.
    code = a.json()["code"]
    assert client.get(f"/r/{rid}/reservation/{code}").json()["annulation_gratuite"] is True
    ann = client.post(f"/r/{rid}/reservation/{code}/annuler").json()
    assert ann == {"statut": "annulee", "tardive": False}
    assert _resa(rid, j, n=3).status_code == 201
    assert client.post(f"/r/{rid}/reservation/{code}/annuler").status_code == 409   # déjà annulée


def test_annulation_tardive_signalee_mais_libere_la_table():
    h, _, rid = _resto_avec_table_commandee()
    _actif(h, rid, delai_annulation_h=720, avance_max_jours=60)     # 30 jours de délai
    j = _jour(3)
    code = _resa(rid, j).json()["code"]
    assert client.get(f"/r/{rid}/reservation/{code}").json()["annulation_gratuite"] is False
    assert client.post(f"/r/{rid}/reservation/{code}/annuler").json() == {"statut": "annulee", "tardive": True}


def test_refus_groupe_trop_grand_creneau_inconnu_passe_et_donnees_invalides():
    h, _, rid = _resto_avec_table_commandee()
    _actif(h, rid, couverts_max_resa=4)
    j = _jour()
    assert _resa(rid, j, n=5).status_code == 409
    assert _resa(rid, j, heure="03:00").status_code == 409
    assert _resa(rid, "2020-01-01").status_code == 409
    assert _resa(rid, j, tel="12").status_code == 409
    assert _resa(rid, j, nom="  ").status_code == 409


def test_dernier_creneau_deux_clients_en_meme_temps_un_seul_passe():
    h, _, rid = _resto_avec_table_commandee()
    _actif(h, rid, capacite_couverts=2)
    j, codes = _jour(), []
    def go():
        codes.append(_resa(rid, j, n=2).status_code)
    ts = [threading.Thread(target=go) for _ in range(6)]
    [t.start() for t in ts]; [t.join() for t in ts]
    assert sorted(codes).count(201) == 1


# ── Restaurateur ─────────────────────────────────────────────────────────────────
def test_liste_et_statuts_cote_restaurateur():
    h, _, rid = _resto_avec_table_commandee()
    _actif(h, rid)
    j = _jour()
    _resa(rid, j, n=2); _resa(rid, j, heure="20:00", n=3, nom="Marc")
    liste = client.get(f"/restaurants/{rid}/reservations?date={j}", headers=h).json()
    assert liste["couverts"] == 5 and [r["heure"] for r in liste["reservations"]] == ["19:00", "20:00"]
    assert liste["reservations"][0]["telephone"] == "0612345678"       # visible du restaurateur seul
    rid_resa = liste["reservations"][0]["id"]
    # « Non venu » avant l'heure de la réservation : refusé.
    assert client.patch(f"/restaurants/{rid}/reservations/{rid_resa}", headers=h,
                        json={"statut": "no_show"}).status_code == 409
    assert client.patch(f"/restaurants/{rid}/reservations/{rid_resa}", headers=h,
                        json={"statut": "confirmee"}).status_code == 400
    # Arrivée : état final ensuite (plus modifiable).
    assert client.patch(f"/restaurants/{rid}/reservations/{rid_resa}", headers=h,
                        json={"statut": "arrivee"}).json()["statut"] == "arrivee"
    assert client.patch(f"/restaurants/{rid}/reservations/{rid_resa}", headers=h,
                        json={"statut": "annulee"}).status_code == 200      # arrivée → annulée permis
    assert client.patch(f"/restaurants/{rid}/reservations/{rid_resa}", headers=h,
                        json={"statut": "arrivee"}).status_code == 409      # annulée : final


def test_no_show_libere_la_capacite_une_fois_l_heure_passee():
    h, _, rid = _resto_avec_table_commandee()
    _actif(h, rid)
    hier = (datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d")
    cfg = main.stockage.config_resa_publique(rid)["cfg"]
    r = main.stockage.creer_reservation(rid, cfg, datetime.now() - timedelta(days=5), "Paul", "0612345678",
                                        "", hier, "19:00", 4, "")
    assert client.get(f"/restaurants/{rid}/reservations?date={hier}", headers=h).json()["couverts"] == 4
    assert client.patch(f"/restaurants/{rid}/reservations/{r['id']}", headers=h,
                        json={"statut": "no_show"}).json()["statut"] == "no_show"
    assert client.get(f"/restaurants/{rid}/reservations?date={hier}", headers=h).json()["couverts"] == 0


def test_publique_ne_fuit_aucune_donnee_client_et_isolation():
    h, _, rid = _resto_avec_table_commandee()
    h2, _, rid2 = _resto_avec_table_commandee()
    _actif(h, rid)
    code = _resa(rid, _jour()).json()["code"]
    vue = client.get(f"/r/{rid}/reservation/{code}").json()
    assert "telephone" not in vue and "email" not in vue
    assert client.get(f"/r/{rid2}/reservation/{code}").status_code == 404      # code d'un autre resto
    assert client.get(f"/restaurants/{rid}/reservations", headers=h2).status_code == 404
    assert client.get(f"/restaurants/{rid}/reservations").status_code in (401, 403)
    assert client.patch(f"/restaurants/{rid}/reservations/config", json={"actif": False}).status_code in (401, 403)


def test_limite_par_ip_sur_la_creation_publique():
    h, _, rid = _resto_avec_table_commandee()
    _actif(h, rid, capacite_couverts=1000)
    codes = [_resa(rid, _jour(), n=1).status_code for _ in range(12)]
    assert codes.count(201) == 10 and codes[-1] == 429
