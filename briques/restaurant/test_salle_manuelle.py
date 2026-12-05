"""Plan de salle modifiable à la main (S276) : tables créées depuis le plan, formes variées,
NUMÉRO INTERNE fixe (jamais modifié ni réutilisé) en plus du NOM choisi par le restaurateur."""
import uuid

import pytest
from fastapi.testclient import TestClient

import domaine
import main
import stockage

client = TestClient(main.app)


def _patron():
    r = client.post("/auth/inscription", json={
        "email": f"sm-{uuid.uuid4().hex[:8]}@exemple.fr", "mot_de_passe": "motdepasse1",
        "nom_restaurant": "Chez Manuel"}).json()
    return {"Authorization": f"Bearer {r['session']}"}, r["restaurant"]["id"]


def _creer(h, resto, **corps):
    r = client.post(f"/restaurants/{resto}/tables", headers=h, json=corps)
    assert r.status_code in (200, 201), r.text
    return r.json()


def _plan(h, resto):
    return {t["id"]: t for t in client.get(f"/restaurants/{resto}/salle", headers=h).json()["tables"]}


def test_creation_depuis_le_plan_avec_forme_places_et_position():
    h, resto = _patron()
    t = _creer(h, resto, numero="Terrasse 1", forme="ovale", places=8, x=40, y=60)
    p = _plan(h, resto)[t["id"]]
    assert (p["numero"], p["forme"], p["places"], p["x"], p["y"]) == ("Terrasse 1", "ovale", 8, 40.0, 60.0)


def test_numero_interne_attribue_dans_lordre_par_restaurant():
    h1, r1 = _patron()
    h2, r2 = _patron()
    a, b = _creer(h1, r1, numero="A"), _creer(h1, r1, numero="B")
    c = _creer(h2, r2, numero="A")
    assert (a["numero_interne"], b["numero_interne"]) == (1, 2)
    assert c["numero_interne"] == 1                       # compteur propre à chaque restaurant


def test_le_nom_par_defaut_est_le_numero_interne():
    h, resto = _patron()
    t = _creer(h, resto)
    assert t["numero"] == str(t["numero_interne"]) == "1"


def test_le_numero_interne_ne_bouge_jamais():
    h, resto = _patron()
    t = _creer(h, resto, numero="Bar 1")
    # renommer, déplacer, changer de forme : le numéro interne reste.
    r = client.patch(f"/restaurants/{resto}/tables/{t['id']}", headers=h,
                     json={"numero": "Comptoir", "x": 10, "y": 10, "forme": "comptoir",
                           "numero_interne": 99})                # tentative de forçage ignorée
    assert r.status_code == 200
    p = _plan(h, resto)[t["id"]]
    assert p["numero"] == "Comptoir" and p["numero_interne"] == 1


def test_un_numero_interne_nest_jamais_reutilise_apres_suppression():
    h, resto = _patron()
    a = _creer(h, resto, numero="A")
    b = _creer(h, resto, numero="B")
    assert client.delete(f"/restaurants/{resto}/tables/{b['id']}", headers=h).status_code in (200, 204)
    c = _creer(h, resto, numero="C")
    assert (a["numero_interne"], b["numero_interne"], c["numero_interne"]) == (1, 2, 3)


def test_la_liste_des_tables_expose_aussi_le_numero_interne():
    h, resto = _patron()
    _creer(h, resto, numero="X")
    lst = client.get(f"/restaurants/{resto}/tables", headers=h).json()["tables"]
    assert lst[0]["numero_interne"] == 1


@pytest.mark.parametrize("forme", ["carree", "ronde", "rect", "ovale", "longue", "comptoir"])
def test_formes_acceptees(forme):
    assert forme in domaine.FORMES_TABLE
    assert domaine.normaliser_forme(forme) == forme


def test_forme_inconnue_retombe_sur_carree_et_places_bornees():
    h, resto = _patron()
    t = _creer(h, resto, numero="Z", forme="triangle", places=999)
    p = _plan(h, resto)[t["id"]]
    assert p["forme"] == "carree" and p["places"] == 30
    t0 = _creer(h, resto, numero="Y", places=0)
    assert _plan(h, resto)[t0["id"]]["places"] == 1


def test_places_par_defaut_selon_la_forme():
    h, resto = _patron()
    t = _creer(h, resto, numero="L", forme="longue")
    assert _plan(h, resto)[t["id"]]["places"] == domaine.PLACES_PAR_DEFAUT["longue"]


def test_position_hors_plan_est_bornee_et_sans_position_la_table_reste_non_placee():
    h, resto = _patron()
    a = _creer(h, resto, numero="A", x=150, y=-5)
    b = _creer(h, resto, numero="B")
    plan = _plan(h, resto)
    assert (plan[a["id"]]["x"], plan[a["id"]]["y"]) == (100.0, 0.0)
    assert plan[b["id"]]["x"] is None


def test_un_autre_restaurateur_ne_peut_pas_creer_dans_mon_restaurant():
    _, resto = _patron()
    h_autre, _ = _patron()
    r = client.post(f"/restaurants/{resto}/tables", headers=h_autre, json={"numero": "Intrus"})
    assert r.status_code in (403, 404)


def test_migration_numerote_les_anciennes_tables_dans_lordre_de_creation():
    h, resto = _patron()
    with stockage._conn() as c:
        for i, nom in enumerate(("vieille-1", "vieille-2", "vieille-3")):
            c.execute("INSERT INTO tables (id, restaurant_id, numero, code, cree_le) VALUES (?,?,?,?,?)",
                      (f"old{i}{resto[:6]}", resto, nom, f"code{i}{resto[:8]}", f"2020-01-0{i+1}T00:00:00"))
        stockage._numeroter_tables(c)
    plan = {t["numero"]: t["numero_interne"] for t in
            client.get(f"/restaurants/{resto}/salle", headers=h).json()["tables"]}
    assert (plan["vieille-1"], plan["vieille-2"], plan["vieille-3"]) == (1, 2, 3)
    assert _creer(h, resto, numero="neuve")["numero_interne"] == 4     # le compteur suit
