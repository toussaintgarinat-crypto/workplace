"""Vente à emporter / en livraison (S270) : zone, stock, horaires, paiement, cloisonnement."""
import uuid
from datetime import datetime

import pytest
from fastapi.testclient import TestClient

import geocodage
import main
import stockage
import vente_distance as vd

client = TestClient(main.app)

RESTO_POS = {"lat": 48.8566, "lon": 2.3522, "label": "1 Rue de Rivoli 75001 Paris", "score": 0.9}
PROCHE = {"lat": 48.8606, "lon": 2.3376, "label": "Rue de Rivoli 75001 Paris", "score": 0.9}   # ~1,3 km
LOIN = {"lat": 45.7640, "lon": 4.8357, "label": "Place Bellecour 69002 Lyon", "score": 0.9}
TOUS_LES_JOURS = {j: [["00:00", "23:59"]] for j in vd.JOURS}


@pytest.fixture(autouse=True)
def _geocodage(monkeypatch):
    table = {"resto": RESTO_POS, "proche": PROCHE, "loin": LOIN}
    monkeypatch.setattr(geocodage, "geocoder", lambda a: table.get(str(a).strip().lower()))
    monkeypatch.setattr(main, "_maintenant_local", lambda cfg: datetime(2026, 12, 7, 12, 0))  # lundi midi
    monkeypatch.delenv("RESTAURANT_ENV", raising=False)
    main._LIMITES_VENTE.clear()


def _patron():
    r = client.post("/auth/inscription", json={
        "email": f"liv-{uuid.uuid4().hex[:8]}@exemple.fr", "mot_de_passe": "motdepasse1",
        "nom_restaurant": "Chez Livraison"}).json()
    return {"Authorization": f"Bearer {r['session']}"}, r["restaurant"]["id"]


def _config(h, resto, **champs):
    base = {"emporter_actif": True, "livraison_actif": True, "adresse": "resto", "rayon_km": 3,
            "frais_cents": 300, "franco_cents": 4000, "minimum_cents": 1500,
            "prep_min": 20, "trajet_min": 15, "horaires": TOUS_LES_JOURS}
    base.update(champs)
    r = client.patch(f"/restaurants/{resto}/vente/config", headers=h, json=base)
    assert r.status_code == 200, r.text
    return r.json()["config"]


def _plat(h, resto, **champs):
    return client.post(f"/restaurants/{resto}/plats", headers=h, json=champs).json()


def _stock(h, resto, plat_id):
    plats = client.get(f"/restaurants/{resto}/plats", headers=h).json()["plats"]
    return next(p for p in plats if p["id"] == plat_id)["stock"]


def _corps(plats, **champs):
    base = {"mode": "emporter", "nom": "Camille", "telephone": "06 12 34 56 78",
            "plats": [{"plat_id": p, "quantite": q} for p, q in plats]}
    base.update(champs)
    return base


def _commander(resto, plats, **champs):
    return client.post(f"/r/{resto}/vente/commander", json=_corps(plats, **champs))


def _monde():
    h, resto = _patron()
    _config(h, resto)
    burger = _plat(h, resto, nom="Burger", prix_cents=1800, stock=5, categorie="Plats")
    biere = _plat(h, resto, nom="Bière", prix_cents=500, stock=10, categorie="Boissons")
    return h, resto, burger, biere


# ── Domaine pur ──────────────────────────────────────────────────────────────────
def test_distance_et_zone_fail_closed():
    assert 390 < vd.distance_km(48.8566, 2.3522, 45.7640, 4.8357) < 395
    cfg = vd.normaliser_config({"rayon_km": 3, "adresse": "x"})
    assert vd.dans_la_zone(cfg, 48.86, 2.34) == (False, None)      # resto sans position
    cfg.update(lat=48.8566, lon=2.3522)
    assert vd.dans_la_zone(cfg, 48.8606, 2.3376)[0] is True
    assert vd.dans_la_zone(cfg, 45.76, 4.83)[0] is False
    assert vd.dans_la_zone(cfg, None, None) == (False, None)
    cfg["rayon_km"] = 0
    assert vd.dans_la_zone(cfg, 48.8566, 2.3522)[0] is False        # rayon nul = pas de zone


def test_horaires_creneaux_et_config_bornee():
    h = vd.normaliser_horaires({"lun": [["11:30", "14:00"], ["18:00", "17:00"], ["x", "y"]],
                                "xyz": [["10:00", "11:00"]]})
    assert h == {"lun": [["11:30", "14:00"]]}
    lundi = datetime(2026, 12, 7, 12, 0)
    assert vd.ouvert_a(h, lundi) and not vd.ouvert_a(h, datetime(2026, 12, 7, 14, 0))
    assert not vd.ouvert_a(h, datetime(2026, 12, 8, 12, 0))         # mardi fermé
    cr = vd.creneaux(h, lundi, 20, horizon_h=3)
    assert cr[0] == datetime(2026, 12, 7, 12, 30) and cr[-1] == datetime(2026, 12, 7, 13, 45)
    cfg = vd.normaliser_config({"rayon_km": 9999, "frais_cents": -5, "prep_min": "abc"})
    assert cfg["rayon_km"] == vd.RAYON_MAX_KM and cfg["frais_cents"] == 0 and cfg["prep_min"] == 20


def test_totaux_franco_minimum_telephone():
    cfg = vd.normaliser_config({"frais_cents": 300, "franco_cents": 4000, "minimum_cents": 1500,
                                "livraison_actif": True, "emporter_actif": True})
    assert vd.calculer_totaux(cfg, "livraison", 1800)["total_cents"] == 2100
    assert vd.calculer_totaux(cfg, "livraison", 4000)["frais_cents"] == 0
    assert vd.calculer_totaux(cfg, "emporter", 1800)["frais_cents"] == 0
    assert vd.verifier_vente(cfg, "livraison", 1000, True)            # sous le minimum
    assert vd.verifier_vente(cfg, "emporter", 1000, True) is None      # minimum = livraison seule
    assert vd.verifier_vente(cfg, "emporter", 1000, False)             # fermé
    assert vd.telephone_valide("06 12 34 56 78") == "0612345678"
    assert vd.telephone_valide("12") is None


# ── Réglages ─────────────────────────────────────────────────────────────────────
def test_reglages_valides_et_page_inactive_en_404():
    h, resto = _patron()
    assert client.get(f"/r/{resto}/vente").status_code == 404        # rien d'activé
    r = client.patch(f"/restaurants/{resto}/vente/config", headers=h,
                     json={"livraison_actif": True})
    assert r.status_code == 422                                      # sans adresse ni rayon
    r = client.patch(f"/restaurants/{resto}/vente/config", headers=h,
                     json={"adresse": "inconnue"})
    assert r.status_code == 422                                      # adresse introuvable
    cfg = _config(h, resto)
    assert cfg["lat"] == RESTO_POS["lat"] and cfg["adresse"] == RESTO_POS["label"]
    assert client.get(f"/r/{resto}/vente").status_code == 200


def test_page_publique_ne_montre_que_le_commandable():
    h, resto, burger, biere = _monde()
    _plat(h, resto, nom="Épuisé", prix_cents=900, stock=0)
    info = client.get(f"/r/{resto}/vente").json()
    assert info["ouvert"] and info["modes"] == {"emporter": True, "livraison": True}
    assert {p["nom"] for p in info["carte"]} == {"Burger", "Bière"}
    assert info["paiement_demo"] is True
    assert info["creneaux"]["livraison"][0] > info["creneaux"]["emporter"][0]   # + trajet


# ── Commande à emporter ──────────────────────────────────────────────────────────
def test_emporter_decompte_stock_route_cuisine_et_bar_et_suivi():
    h, resto, burger, biere = _monde()
    r = _commander(resto, [(burger["id"], 2), (biere["id"], 1)])
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["total_cents"] == 4100 and d["frais_cents"] == 0 and d["demo"] is True
    assert _stock(h, resto, burger["id"]) == 3 and _stock(h, resto, biere["id"]) == 9

    cuisine = client.get(f"/restaurants/{resto}/cuisine", headers=h).json()
    file = cuisine["commandes"] if isinstance(cuisine, dict) else cuisine
    stations = {c["station"] for c in file if c.get("origine") == "emporter"}
    assert stations == {"cuisine", "bar"}                            # scindé par station
    assert all(c["table_numero"].startswith("🥡") for c in file)

    suivi = client.get(f"/r/{resto}/vente/suivi/{d['code_suivi']}").json()
    assert suivi["statut"] == "en_preparation" and "client_tel" not in suivi

    # La cuisine passe SA commande prête : la vente n'est « prête » qu'avec le bar aussi.
    ids = {c["station"]: c["id"] for c in file}
    client.post(f"/restaurants/{resto}/commandes/{ids['cuisine']}/statut", headers=h,
                json={"statut": "prete"})
    assert client.get(f"/r/{resto}/vente/suivi/{d['code_suivi']}").json()["statut"] == "en_preparation"
    client.post(f"/restaurants/{resto}/commandes/{ids['bar']}/statut", headers=h,
                json={"statut": "prete"})
    assert client.get(f"/r/{resto}/vente/suivi/{d['code_suivi']}").json()["statut"] == "prete"


def test_stock_insuffisant_tout_ou_rien():
    h, resto, burger, biere = _monde()
    r = _commander(resto, [(biere["id"], 2), (burger["id"], 9)])     # 9 > 5 en stock
    assert r.status_code == 409
    assert burger["id"] in r.json()["detail"]["ruptures"]
    assert _stock(h, resto, burger["id"]) == 5 and _stock(h, resto, biere["id"]) == 10  # rien d'entamé


def test_dernier_plat_un_seul_acheteur():
    h, resto = _patron()
    _config(h, resto, minimum_cents=0)
    rare = _plat(h, resto, nom="Dernier", prix_cents=1000, stock=1)
    assert _commander(resto, [(rare["id"], 1)]).status_code == 200
    assert _commander(resto, [(rare["id"], 1)]).status_code == 409
    assert _stock(h, resto, rare["id"]) == 0


def test_ferme_ou_en_pause_refuse_sans_toucher_au_stock():
    h, resto, burger, _ = _monde()
    client.patch(f"/restaurants/{resto}/vente/config", headers=h, json={"en_pause": True})
    assert _commander(resto, [(burger["id"], 1)]).status_code == 422
    client.patch(f"/restaurants/{resto}/vente/config", headers=h,
                 json={"en_pause": False, "horaires": {"mar": [["11:00", "14:00"]]}})   # lundi fermé
    assert _commander(resto, [(burger["id"], 1)]).status_code == 422
    assert _stock(h, resto, burger["id"]) == 5


def test_creneau_doit_etre_propose():
    h, resto, burger, _ = _monde()
    ok = client.get(f"/r/{resto}/vente").json()["creneaux"]["emporter"][2]
    r = _commander(resto, [(burger["id"], 1)], creneau=ok)
    assert r.status_code == 200 and r.json()["pret_pour"] == ok
    assert _commander(resto, [(burger["id"], 1)], creneau="2026-12-07T12:05").status_code == 422
    assert _commander(resto, [(burger["id"], 1)], creneau="2026-12-07T12:15").status_code == 422  # < délai


def test_telephone_invalide_et_mode_non_propose():
    h, resto, burger, _ = _monde()
    assert _commander(resto, [(burger["id"], 1)], telephone="12").status_code == 422
    client.patch(f"/restaurants/{resto}/vente/config", headers=h, json={"emporter_actif": False})
    assert _commander(resto, [(burger["id"], 1)]).status_code == 400


# ── Livraison et zone ────────────────────────────────────────────────────────────
def test_livraison_dans_la_zone_avec_frais_et_franco():
    h, resto, burger, _ = _monde()
    r = _commander(resto, [(burger["id"], 1), (burger["id"], 1)], mode="livraison", adresse="proche")
    assert r.status_code == 200, r.text
    assert r.json()["frais_cents"] == 300 and r.json()["total_cents"] == 3900   # 3600 + 300
    r2 = _commander(resto, [(burger["id"], 3)], mode="livraison", adresse="proche")  # 5400 ≥ franco
    assert r2.json()["frais_cents"] == 0
    ventes = client.get(f"/restaurants/{resto}/ventes", headers=h).json()["ventes"]
    liv = next(v for v in ventes if v["mode"] == "livraison")
    assert liv["adresse"] == PROCHE["label"] and liv["distance_km"] < 3


def test_livraison_hors_zone_ou_adresse_inconnue_ou_service_down(monkeypatch):
    h, resto, burger, _ = _monde()
    r = _commander(resto, [(burger["id"], 1)], mode="livraison", adresse="loin")
    assert r.status_code == 422 and "hors de la zone" in r.json()["detail"]
    assert _commander(resto, [(burger["id"], 1)], mode="livraison", adresse="nulle part").status_code == 422

    def panne(_a):
        raise geocodage.GeocodageIndisponible("réseau")
    monkeypatch.setattr(geocodage, "geocoder", panne)
    assert _commander(resto, [(burger["id"], 1)], mode="livraison", adresse="proche").status_code == 503
    assert _stock(h, resto, burger["id"]) == 5                        # rien de réservé


def test_livraison_minimum_non_atteint_annule_la_reservation():
    h, resto, burger, biere = _monde()
    r = _commander(resto, [(biere["id"], 1)], mode="livraison", adresse="proche")   # 500 < 1500
    assert r.status_code == 422
    assert _stock(h, resto, biere["id"]) == 10
    assert client.get(f"/restaurants/{resto}/ventes?toutes=true", headers=h).json()["ventes"] == []


def test_verifier_adresse_publique():
    h, resto, _, _ = _monde()
    ok = client.post(f"/r/{resto}/vente/adresse", json={"adresse": "proche"}).json()
    assert ok["dans_la_zone"] is True and ok["distance_km"] < 3
    assert client.post(f"/r/{resto}/vente/adresse", json={"adresse": "loin"}).json()["dans_la_zone"] is False
    assert client.post(f"/r/{resto}/vente/adresse", json={"adresse": "???????"}).status_code == 422


# ── Paiement ─────────────────────────────────────────────────────────────────────
def test_prod_sans_rail_refuse_au_lieu_de_faux_encaisser(monkeypatch):
    h, resto, burger, _ = _monde()
    monkeypatch.setenv("RESTAURANT_ENV", "prod")
    assert client.get(f"/r/{resto}/vente").json()["paiement"] is None
    assert _commander(resto, [(burger["id"], 1)]).status_code == 503
    assert _stock(h, resto, burger["id"]) == 5


def test_echec_du_rail_rend_le_stock_et_ne_part_pas_en_cuisine(monkeypatch):
    h, resto, burger, _ = _monde()
    monkeypatch.setenv("RESTAURANT_ENV", "prod")
    monkeypatch.setattr(main.rail, "configure", lambda: True)
    monkeypatch.setattr(stockage, "rail_compte_de", lambda rid: "cpt")

    def refuse(*a, **k):
        raise ValueError("refus")
    monkeypatch.setattr(main.rail, "encaisser", refuse)
    r = _commander(resto, [(burger["id"], 2)])
    assert r.status_code == 502
    assert _stock(h, resto, burger["id"]) == 5
    assert client.get(f"/restaurants/{resto}/ventes?toutes=true", headers=h).json()["ventes"] == []
    file = client.get(f"/restaurants/{resto}/cuisine", headers=h).json()
    assert not (file["commandes"] if isinstance(file, dict) else file)


def test_paiement_rail_reussi(monkeypatch):
    h, resto, burger, _ = _monde()
    monkeypatch.setattr(main.rail, "configure", lambda: True)
    monkeypatch.setattr(stockage, "rail_compte_de", lambda rid: "cpt")
    vus = []
    monkeypatch.setattr(main.rail, "encaisser", lambda c, m, d="": vus.append(m) or {"id": "p", "statut": "paye"})
    r = _commander(resto, [(burger["id"], 1)], mode="livraison", adresse="proche")
    assert r.status_code == 200 and r.json()["demo"] is False and vus == [2100]


def test_reservation_abandonnee_expire_et_rend_le_stock():
    h, resto, burger, _ = _monde()
    cfg = stockage.config_vente_publique(resto)["cfg"]
    v = stockage.reserver_vente(resto, cfg, True, "emporter", "Zoé", "0612345678", "", None, None,
                                "2026-12-07T12:30", "", [{"plat_id": burger["id"], "quantite": 2}])
    assert _stock(h, resto, burger["id"]) == 3                        # réservé, pas payé
    file = client.get(f"/restaurants/{resto}/cuisine", headers=h).json()
    assert not (file["commandes"] if isinstance(file, dict) else file)   # invisible en cuisine
    with stockage._conn() as c:
        c.execute("UPDATE ventes SET cree_le='2020-01-01T00:00:00+00:00' WHERE id=?", (v["id"],))
    client.get(f"/restaurants/{resto}/ventes", headers=h)             # déclenche la purge
    assert _stock(h, resto, burger["id"]) == 5
    assert stockage.confirmer_paiement_vente(v["id"], "mock") is None  # trop tard : pas de cuisine


# ── Cycle de vie ─────────────────────────────────────────────────────────────────
def test_cycle_livraison_et_transitions_interdites():
    h, resto, burger, _ = _monde()
    d = _commander(resto, [(burger["id"], 1)], mode="livraison", adresse="proche").json()
    vid = client.get(f"/restaurants/{resto}/ventes", headers=h).json()["ventes"][0]["id"]
    st = lambda s: client.post(f"/restaurants/{resto}/ventes/{vid}/statut", headers=h, json={"statut": s})
    assert st("terminee").status_code == 409                          # pas encore prête
    assert st("prete").status_code == 200
    assert st("en_livraison").status_code == 200
    assert st("terminee").status_code == 200
    assert client.get(f"/r/{resto}/vente/suivi/{d['code_suivi']}").json()["statut"] == "terminee"
    assert st("prete").status_code == 409                             # terminée : figée


def test_emporter_ne_peut_pas_partir_en_livraison():
    h, resto, burger, _ = _monde()
    _commander(resto, [(burger["id"], 1)])
    vid = client.get(f"/restaurants/{resto}/ventes", headers=h).json()["ventes"][0]["id"]
    st = lambda s: client.post(f"/restaurants/{resto}/ventes/{vid}/statut", headers=h, json={"statut": s})
    st("prete")
    assert st("en_livraison").status_code == 409


def test_commande_de_vente_non_supprimable_par_la_voie_table():
    h, resto, burger, _ = _monde()
    _commander(resto, [(burger["id"], 1)])
    file = client.get(f"/restaurants/{resto}/cuisine", headers=h).json()
    cmd = (file["commandes"] if isinstance(file, dict) else file)[0]
    assert client.delete(f"/restaurants/{resto}/commandes/{cmd['id']}", headers=h).status_code == 404


# ── Cloisonnement et rôles ───────────────────────────────────────────────────────
def test_cloisonnement_suivi_et_back_office():
    h1, r1, burger, _ = _monde()
    h2, r2, _, _ = _monde()
    d = _commander(r1, [(burger["id"], 1)]).json()
    assert client.get(f"/r/{r2}/vente/suivi/{d['code_suivi']}").status_code == 404   # autre resto
    assert client.get(f"/r/{r1}/vente/suivi/code-devine").status_code == 404
    assert client.get(f"/restaurants/{r1}/ventes", headers=h2).status_code == 404
    assert client.get(f"/restaurants/{r1}/vente/config", headers=h2).status_code == 404
    assert client.patch(f"/restaurants/{r1}/vente/config", headers=h2, json={"en_pause": True}).status_code == 404
    pub = client.get(f"/r/{r1}/vente/suivi/{d['code_suivi']}").json()
    assert "client_nom" not in pub and "adresse" not in pub and "client_tel" not in pub


def test_roles_equipe_sur_les_ventes():
    h, resto, burger, _ = _monde()
    _commander(resto, [(burger["id"], 1)], mode="livraison", adresse="proche")
    for nom, role in (("Sam", "serveur"), ("Léa", "cuisinier")):
        client.post(f"/restaurants/{resto}/equipe", headers=h, json={"nom": nom, "role": role, "code": "1234"})
    sess = lambda n: {"Authorization": "Bearer " + client.post(
        "/auth/equipe", json={"restaurant_id": resto, "nom": n, "code": "1234"}).json()["session"]}
    serveur, cuisinier = sess("Sam"), sess("Léa")
    vid = client.get(f"/restaurants/{resto}/ventes", headers=serveur).json()["ventes"][0]["id"]
    assert client.post(f"/restaurants/{resto}/ventes/{vid}/statut", headers=serveur,
                       json={"statut": "prete"}).status_code == 200
    assert client.post(f"/restaurants/{resto}/ventes/{vid}/statut", headers=serveur,
                       json={"statut": "annulee"}).status_code == 403   # patron seul
    assert client.get(f"/restaurants/{resto}/ventes", headers=cuisinier).status_code == 403
    assert client.get(f"/restaurants/{resto}/vente/config", headers=serveur).status_code == 403
    assert client.patch(f"/restaurants/{resto}/vente/config", headers=serveur,
                        json={"en_pause": True}).status_code == 403


def test_page_commander_servie():
    h, resto, _, _ = _monde()
    r = client.get(f"/commander/{resto}")
    assert r.status_code == 200 and "commander" in r.text.lower()
