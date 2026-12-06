"""S282b — temps de préparation PAR PLAT dans le délai d'attente emporter/livraison."""
import uuid

from fastapi.testclient import TestClient

import main
import vente_distance as vd

client = TestClient(main.app)


def _resto():
    r = client.post("/auth/inscription", json={
        "email": f"pp-{uuid.uuid4().hex[:8]}@exemple.fr", "mot_de_passe": "motdepasse1",
        "nom_restaurant": "Chez Prep"}).json()
    return {"Authorization": f"Bearer {r['session']}"}, r["restaurant"]["id"]


def test_delai_en_minutes_pur():
    cfg = vd.normaliser_config({"cuisiniers": 2, "min_par_plat": 3})
    assert vd.delai_cuisine_min(cfg, {"cuisine": 30}, {"cuisine": 10}, en_minutes=True) == 20
    assert vd.delai_cuisine_min(cfg, {"cuisine": 4}) == 6      # ancien mode : portions × 3 ÷ 2


def test_prep_plat_valide_et_defaut():
    h, resto = _resto()
    p = client.post(f"/restaurants/{resto}/plats", headers=h, json={"nom": "Côte de bœuf", "prix_cents": 3000, "prep_min": 25}).json()
    assert p["prep_min"] == 25
    assert client.patch(f"/restaurants/{resto}/plats/{p['id']}", headers=h, json={"prep_min": 999}).json()["prep_min"] is None
    assert client.patch(f"/restaurants/{resto}/plats/{p['id']}", headers=h, json={"prep_min": 12}).json()["prep_min"] == 12
    assert client.patch(f"/restaurants/{resto}/plats/{p['id']}", headers=h, json={"prep_min": None}).json()["prep_min"] is None


def test_delai_annonce_suit_le_temps_du_plat():
    import stockage
    h, resto = _resto()
    lent = client.post(f"/restaurants/{resto}/plats", headers=h, json={"nom": "Gigot", "prix_cents": 2000, "prep_min": 30}).json()
    vite = client.post(f"/restaurants/{resto}/plats", headers=h, json={"nom": "Salade", "prix_cents": 900}).json()
    items = lambda *l: [{"plat_id": i, "quantite": q} for i, q in l]
    assert stockage.portions_par_poste(resto, items((lent["id"], 2)), 3) == {"cuisine": 60}
    assert stockage.portions_par_poste(resto, items((vite["id"], 2)), 3) == {"cuisine": 6}   # défaut 3 min
    assert stockage.portions_par_poste(resto, items((vite["id"], 2))) == {"cuisine": 2}      # mode portions
    cfg = vd.normaliser_config({"prep_min": 10, "min_par_plat": 3, "cuisiniers": 1})
    assert main._delai_min(cfg, "emporter", {}, {"cuisine": 60}) == 10      # option désactivée : délai fixe
    cfg = vd.normaliser_config({"prep_min": 10, "attente_dynamique": True, "min_par_plat": 3, "cuisiniers": 1})
    assert main._delai_min(cfg, "emporter", {}, {"cuisine": 60}) == 60
    assert main._delai_min(cfg, "emporter", {}, {"cuisine": 6}) == 10      # plancher prep_min
