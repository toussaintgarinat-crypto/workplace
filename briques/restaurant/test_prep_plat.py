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


def test_temps_portion_pur():
    import attente_domaine as at
    cfg = at.normaliser_config({"actif": True, "min_par_plat": 4, "min_par_ingredient": 1})
    assert at.temps_portion(cfg, nb_ingredients=6) == 10                   # base + 6 ingrédients
    assert at.temps_portion(cfg, prep_plat=7, nb_ingredients=6) == 7       # temps propre du plat
    assert at.temps_portion(cfg, prep_plat=7, prep_format=15, nb_ingredients=6) == 15   # taille


def test_prep_plat_valide_et_defaut():
    h, resto = _resto()
    p = client.post(f"/restaurants/{resto}/plats", headers=h, json={"nom": "Côte de bœuf", "prix_cents": 3000, "prep_min": 25}).json()
    assert p["prep_min"] == 25
    assert client.patch(f"/restaurants/{resto}/plats/{p['id']}", headers=h, json={"prep_min": 999}).json()["prep_min"] is None
    assert client.patch(f"/restaurants/{resto}/plats/{p['id']}", headers=h, json={"prep_min": 12}).json()["prep_min"] == 12
    assert client.patch(f"/restaurants/{resto}/plats/{p['id']}", headers=h, json={"prep_min": None}).json()["prep_min"] is None


def test_delai_annonce_suit_taille_et_ingredients():
    import attente_domaine as at
    import stockage
    h, resto = _resto()
    pizza = client.post(f"/restaurants/{resto}/plats", headers=h, json={
        "nom": "Pizza", "prix_cents": 1000,
        "formats": [{"taille": "Petite", "prix_cents": 900}, {"taille": "Grande", "prix_cents": 1400, "prep_min": 20}]}).json()
    assert pizza["formats"][1]["prep_min"] == 20 and "prep_min" not in pizza["formats"][0]
    cfg = at.normaliser_config({"actif": True, "min_par_plat": 4, "min_par_ingredient": 1})
    it = lambda fmt: [{"plat_id": pizza["id"], "quantite": 2, "format": fmt}]
    # sans recette : Petite = base 4 min ; Grande = 20 min (temps de la taille)
    assert stockage.portions_par_poste(resto, it("Petite"), cfg) == {"cuisine": 8}
    assert stockage.portions_par_poste(resto, it("Grande"), cfg) == {"cuisine": 40}
    # avec 3 ingrédients en recette : Petite = 4 + 3 = 7 min
    with stockage._conn() as c:
        for i in range(3):
            c.execute("INSERT INTO recettes (plat_id, produit_id, quantite) VALUES (?,?,1)", (pizza["id"], f"prod{i}"))
    assert stockage.portions_par_poste(resto, it("Petite"), cfg) == {"cuisine": 14}


def test_option_desactivee_et_config_de_base():
    import stockage
    h, resto = _resto()
    assert client.get(f"/restaurants/{resto}/attente/config", headers=h).json()["config"]["actif"] is False
    assert client.get(f"/restaurants/{resto}/attente", headers=h).json() == {"actif": False, "postes": {}}
    cfg = vd.normaliser_config({"prep_min": 10})
    assert main._delai_min(cfg, "emporter", {}, {"cuisine": 600}, {"actif": False}) == 10   # délai fixe
    att = {"actif": True, "min_par_plat": 3, "min_par_ingredient": 0, "cuisiniers": 1}
    assert main._delai_min(cfg, "emporter", {}, {"cuisine": 60}, att) == 60
    assert main._delai_min(cfg, "emporter", {}, {"cuisine": 6}, att) == 10                  # plancher
    client.patch(f"/restaurants/{resto}/attente/config", headers=h, json={"actif": True, "cuisiniers": 2})
    assert client.get(f"/restaurants/{resto}/attente", headers=h).json()["actif"] is True
