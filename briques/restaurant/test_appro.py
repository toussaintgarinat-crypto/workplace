"""Stock de produits, recettes, fournisseurs et suggestions de commande (S271)."""
import uuid

from fastapi.testclient import TestClient

import appro_domaine as ad
import main
import stockage

client = TestClient(main.app)


def _patron():
    r = client.post("/auth/inscription", json={
        "email": f"ap-{uuid.uuid4().hex[:8]}@exemple.fr", "mot_de_passe": "motdepasse1",
        "nom_restaurant": "Chez Appro"}).json()
    return {"Authorization": f"Bearer {r['session']}"}, r["restaurant"]["id"]


def _post(h, url, **json):
    r = client.post(url, headers=h, json=json)
    assert r.status_code == 200, r.text
    return r.json()


def _monde():
    h, rid = _patron()
    four = _post(h, f"/restaurants/{rid}/fournisseurs", nom="Metro", telephone="0102030405",
                 delai_jours=2, jours_couverture=7)
    boeuf = _post(h, f"/restaurants/{rid}/produits", nom="Bœuf haché", unite="kg", stock=5, seuil=2,
                  lot=5, fournisseur_id=four["id"])
    plat = _post(h, f"/restaurants/{rid}/plats", nom="Burger", prix_cents=1800)
    client.put(f"/restaurants/{rid}/plats/{plat['id']}/recette", headers=h,
               json={"lignes": [{"produit_id": boeuf["id"], "quantite": 0.2}]})
    table = _post(h, f"/restaurants/{rid}/tables", numero="1")
    return h, rid, four, boeuf, plat, table


def _stock(h, rid, pid):
    return next(p for p in client.get(f"/restaurants/{rid}/produits", headers=h).json()["produits"]
                if p["id"] == pid)


def test_domaine_suggestion_lot_et_csv():
    assert ad.arrondi_lot(7.2, 5) == 10 and ad.arrondi_lot(0, 5) == 0 and ad.arrondi_lot(3.3, 0) == 3.3
    p = {"id": "x", "nom": "Farine", "unite": "kg", "stock": 10, "seuil": 3, "lot": 0}
    assert ad.suggerer(p, 0.0, 7, 2) is None                         # au-dessus du seuil
    assert ad.suggerer({**p, "stock": 3}, 1.0, 7, 2)["quantite"] == 7   # cible 3+7 −3
    s = ad.suggerer({**p, "stock": 5}, 4.0, 7, 2)                    # 5 < 4×2 : manque avant livraison
    assert s and "livraison" in s["raison"]
    assert ad.suggerer({"id": "y", "nom": "Sel", "unite": "kg", "stock": 0, "seuil": 0, "lot": 0}, 0, 7, 2) is None
    assert ad.csv_bon([{"nom": "=CMD()", "quantite": 1, "unite": "kg"}]).splitlines()[1].startswith("'=")


def test_commande_a_table_consomme_la_recette_sans_bloquer_la_vente():
    h, rid, _, boeuf, plat, table = _monde()
    r = client.post(f"/t/{table['code']}/commander",
                    json={"convive": "A", "plats": [{"plat_id": plat["id"], "quantite": 3}]})
    assert r.status_code == 200
    assert _stock(h, rid, boeuf["id"])["stock"] == 4.4
    # Stock produit à zéro : le plat reste commandable (la dispo vient des portions du jour).
    client.post(f"/restaurants/{rid}/produits/{boeuf['id']}/mouvement", headers=h,
                json={"motif": "inventaire", "quantite": 0})
    r2 = client.post(f"/t/{table['code']}/commander",
                     json={"convive": "A", "plats": [{"plat_id": plat["id"], "quantite": 1}]})
    assert r2.status_code == 200
    assert _stock(h, rid, boeuf["id"])["stock"] == -0.2             # on voit l'écart, on ne bloque pas


def test_reservation_abandonnee_restitue_les_produits():
    h, rid, _, boeuf, plat, _ = _monde()
    client.patch(f"/restaurants/{rid}/vente/config", headers=h, json={"emporter_actif": True})
    cfg = stockage.config_vente_publique(rid)["cfg"]
    cfg["horaires"] = {j: [["00:00", "23:59"]] for j in ("lun", "mar", "mer", "jeu", "ven", "sam", "dim")}
    v = stockage.reserver_vente(rid, cfg, True, "emporter", "Zoé", "0612345678", "", None, None, "x", "",
                                [{"plat_id": plat["id"], "quantite": 5}])
    assert _stock(h, rid, boeuf["id"])["stock"] == 4.0
    stockage.abandonner_vente(v["id"])
    assert _stock(h, rid, boeuf["id"])["stock"] == 5.0


def test_mouvements_et_stock_non_modifiable_par_patch():
    h, rid, _, boeuf, _, _ = _monde()
    client.patch(f"/restaurants/{rid}/produits/{boeuf['id']}", headers=h, json={"stock": 999, "seuil": 3})
    p = _stock(h, rid, boeuf["id"])
    assert p["stock"] == 5 and p["seuil"] == 3
    client.post(f"/restaurants/{rid}/produits/{boeuf['id']}/mouvement", headers=h, json={"motif": "perte", "quantite": 1.5})
    assert _stock(h, rid, boeuf["id"])["stock"] == 3.5
    assert client.post(f"/restaurants/{rid}/produits/{boeuf['id']}/mouvement", headers=h,
                       json={"motif": "vente", "quantite": 1}).status_code == 422


def test_suggestion_par_fournisseur_puis_bon_et_reception():
    h, rid, four, boeuf, plat, table = _monde()
    assert client.get(f"/restaurants/{rid}/appro/suggestions", headers=h).json()["fournisseurs"] == []
    for _ in range(10):      # 10 burgers → 2 kg consommés, stock 3 kg ; seuil 2
        client.post(f"/t/{table['code']}/commander",
                    json={"convive": "A", "plats": [{"plat_id": plat["id"], "quantite": 1}]})
    client.post(f"/restaurants/{rid}/produits/{boeuf['id']}/mouvement", headers=h,
                json={"motif": "perte", "quantite": 1.5})            # stock 1,5 ≤ seuil 2
    sug = client.get(f"/restaurants/{rid}/appro/suggestions?jours=7", headers=h).json()
    g = sug["fournisseurs"][0]
    assert g["fournisseur"]["nom"] == "Metro"
    l = g["lignes"][0]
    assert l["quantite"] == 5 and l["raison"] == "sous le seuil" and l["conso_jour"] > 0   # arrondi au lot de 5

    bon = _post(h, f"/restaurants/{rid}/appro/bons", fournisseur_id=four["id"],
                lignes=[{"produit_id": boeuf["id"], "quantite": 10}], note="Livraison avant 10h")
    assert bon["numero"] == 1 and bon["statut"] == "validee"
    assert _stock(h, rid, boeuf["id"])["stock"] == 1.5                # pas encore reçu
    txt = client.get(f"/restaurants/{rid}/appro/bons/{bon['id']}/export", headers=h).text
    assert "Metro" in txt and "Bœuf haché : 10 kg" in txt and "avant 10h" in txt
    assert "Bœuf haché;10;kg" in client.get(f"/restaurants/{rid}/appro/bons/{bon['id']}/export?format=csv", headers=h).text

    _post(h, f"/restaurants/{rid}/appro/bons/{bon['id']}/statut", statut="recue")
    assert _stock(h, rid, boeuf["id"])["stock"] == 11.5
    assert client.post(f"/restaurants/{rid}/appro/bons/{bon['id']}/statut", headers=h,
                       json={"statut": "recue"}).status_code == 422   # pas de double réception
    assert client.get(f"/restaurants/{rid}/appro/suggestions", headers=h).json()["fournisseurs"] == []


def test_produit_sans_fournisseur_et_validations():
    h, rid, four, boeuf, _, _ = _monde()
    _post(h, f"/restaurants/{rid}/produits", nom="Sel", unite="kg", stock=0, seuil=1)
    sug = client.get(f"/restaurants/{rid}/appro/suggestions", headers=h).json()
    assert [s["nom"] for s in sug["sans_fournisseur"]] == ["Sel"]
    assert client.post(f"/restaurants/{rid}/produits", headers=h, json={"nom": " "}).status_code == 422
    assert client.post(f"/restaurants/{rid}/produits", headers=h,
                       json={"nom": "X", "fournisseur_id": "inconnu"}).status_code == 422
    assert client.post(f"/restaurants/{rid}/appro/bons", headers=h,
                       json={"fournisseur_id": four["id"], "lignes": [{"produit_id": boeuf["id"], "quantite": 0}]}).status_code == 422
    client.delete(f"/restaurants/{rid}/fournisseurs/{four['id']}", headers=h)
    assert _stock(h, rid, boeuf["id"])["fournisseur_id"] is None


def test_cloisonnement_et_roles():
    h1, r1, four, boeuf, plat, _ = _monde()
    h2, r2 = _patron()
    for url in ("fournisseurs", "produits", "appro/suggestions", "appro/bons"):
        assert client.get(f"/restaurants/{r1}/{url}", headers=h2).status_code == 404
    assert client.put(f"/restaurants/{r1}/plats/{plat['id']}/recette", headers=h2, json={"lignes": []}).status_code == 404
    # une recette ne peut pas pointer un produit d'un autre resto
    autre = _post(h2, f"/restaurants/{r2}/produits", nom="Autre", unite="kg")
    assert client.put(f"/restaurants/{r1}/plats/{plat['id']}/recette", headers=h1,
                      json={"lignes": [{"produit_id": autre["id"], "quantite": 1}]}).status_code == 422
    # l'équipe n'a aucun accès
    client.post(f"/restaurants/{r1}/equipe", headers=h1, json={"nom": "Léa", "role": "cuisinier", "code": "1234"})
    s = client.post("/auth/equipe", json={"restaurant_id": r1, "nom": "Léa", "code": "1234"}).json()["session"]
    he = {"Authorization": f"Bearer {s}"}
    for url in ("produits", "fournisseurs", "appro/suggestions"):
        assert client.get(f"/restaurants/{r1}/{url}", headers=he).status_code == 403
    assert client.put(f"/restaurants/{r1}/plats/{plat['id']}/recette", headers=he, json={"lignes": []}).status_code == 403


def test_suppression_plat_et_produit_nettoient_les_recettes():
    h, rid, _, boeuf, plat, _ = _monde()
    assert len(client.get(f"/restaurants/{rid}/plats/{plat['id']}/recette", headers=h).json()["lignes"]) == 1
    client.delete(f"/restaurants/{rid}/produits/{boeuf['id']}", headers=h)
    assert client.get(f"/restaurants/{rid}/plats/{plat['id']}/recette", headers=h).json()["lignes"] == []
