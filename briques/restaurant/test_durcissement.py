"""S273 — durcissement : verrou par station, /sante dynamique, audit des routes publiques."""
import json
import pathlib
import uuid

from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

import main

client = TestClient(main.app)


def _patron():
    r = client.post("/auth/inscription", json={
        "email": f"du-{uuid.uuid4().hex[:8]}@exemple.fr", "mot_de_passe": "motdepasse1",
        "nom_restaurant": "Chez Dur"}).json()
    return {"Authorization": f"Bearer {r['session']}"}, r["restaurant"]["id"]


def _membre(h, resto, nom, role):
    assert client.post(f"/restaurants/{resto}/equipe", headers=h,
                       json={"nom": nom, "role": role, "code": "1234"}).status_code == 200
    c = client.post("/auth/equipe", json={"restaurant_id": resto, "nom": nom, "code": "1234"}).json()
    return {"Authorization": f"Bearer {c['session']}"}


def _commande_mixte(h, resto):
    table = client.post(f"/restaurants/{resto}/tables", headers=h, json={"numero": "1"}).json()
    plat = client.post(f"/restaurants/{resto}/plats", headers=h,
                       json={"nom": "Steak", "prix_cents": 2000, "categorie": "Plats"}).json()
    biere = client.post(f"/restaurants/{resto}/plats", headers=h,
                        json={"nom": "Bière", "prix_cents": 500, "categorie": "Boissons"}).json()
    r = client.post(f"/t/{table['code']}/commander", json={"convive": "Sarah", "plats": [
        {"plat_id": plat["id"], "quantite": 1}, {"plat_id": biere["id"], "quantite": 1}]})
    assert r.status_code == 200, r.text
    cmds = client.get(f"/restaurants/{resto}/cuisine", headers=h).json()["commandes"]
    return {c["station"]: c["id"] for c in cmds}


def test_verrou_station_cuisinier_et_barman():
    h, resto = _patron()
    par_station = _commande_mixte(h, resto)
    assert set(par_station) == {"cuisine", "bar"}
    cuisinier = _membre(h, resto, "Cathy", "cuisinier")
    barman = _membre(h, resto, "Bob", "barman")
    url = lambda cid: f"/restaurants/{resto}/commandes/{cid}/statut"
    # Le cuisinier ne touche pas au bar, le barman pas à la cuisine.
    assert client.post(url(par_station["bar"]), headers=cuisinier, json={"statut": "prete"}).status_code == 403
    assert client.post(url(par_station["cuisine"]), headers=barman, json={"statut": "prete"}).status_code == 403
    # Chacun gère sa station.
    assert client.post(url(par_station["cuisine"]), headers=cuisinier, json={"statut": "prete"}).status_code == 200
    assert client.post(url(par_station["bar"]), headers=barman, json={"statut": "prete"}).status_code == 200
    # Le patron garde la main sur tout.
    assert client.post(url(par_station["bar"]), headers=h, json={"statut": "servie"}).status_code == 200


def test_sante_lit_la_version_du_manifeste():
    attendu = json.loads((pathlib.Path(main.__file__).parent / "manifest.json").read_text())["version"]
    assert client.get("/sante").json()["version"] == attendu
    assert main.app.version == attendu


# Routes SANS authentification de compte : chacune est justifiée ici. Toute nouvelle route
# publique non listée fait échouer le test suivant (revue obligatoire).
PUBLIQUES = {
    ("GET", "/sante"): "sonde de santé",
    ("POST", "/auth/inscription"): "création de compte",
    ("POST", "/auth/connexion"): "connexion patron",
    ("POST", "/auth/equipe"): "connexion équipe (nom+code)",
    ("GET", "/t/{code}"): "client : sa table (code secret du QR)",
    ("POST", "/t/{code}/demarrer"): "client : sa table",
    ("POST", "/t/{code}/rejoindre"): "client : sa table",
    ("POST", "/t/{code}/commander"): "client : sa table",
    ("POST", "/t/{code}/appeler"): "client : sa table",
    ("GET", "/t/{code}/addition"): "client : sa table",
    ("POST", "/t/{code}/payer"): "client : sa table",
    ("POST", "/t/{code}/payer/{attente_id}/confirmer"): "client : sa table, relit le rail (S275)",
    ("POST", "/t/{code}/payer/{attente_id}/abandonner"): "client : sa table (S275)",
    ("POST", "/r/{restaurant_id}/vente/suivi/{code}/confirmer"): "client : code secret, relit le rail (S275)",
    ("POST", "/r/{restaurant_id}/vente/suivi/{code}/abandonner"): "client : code secret, annule le paiement ouvert (S277)",
    ("POST", "/t/{code}/nommer"): "client : sa table",
    ("GET", "/t/{code}/resume"): "client : sa table",
    ("POST", "/t/{code}/avis"): "client : sa table",
    ("GET", "/manipulation_directe.js"): "asset statique",
    ("GET", "/hygiene_ui.js"): "asset statique",
    ("GET", "/"): "page statique",
    ("GET", "/r/{restaurant_id}/vente"): "carte publique emporter/livraison",
    ("POST", "/r/{restaurant_id}/vente/adresse"): "vente à distance : vérif zone",
    ("POST", "/r/{restaurant_id}/vente/commander"): "vente à distance : création",
    ("GET", "/r/{restaurant_id}/vente/suivi/{code}"): "suivi par code secret de la vente",
    ("GET", "/commander/{restaurant_id}"): "page statique",
    ("GET", "/reserver/{restaurant_id}"): "page statique de réservation (S279a)",
    ("GET", "/r/{restaurant_id}/reservation"): "réservation publique : infos sans donnée client (S279a)",
    ("GET", "/r/{restaurant_id}/reservation/creneaux"): "réservation publique : créneaux libres (S279a)",
    ("POST", "/r/{restaurant_id}/reservation"): "réservation publique : création, limitée par IP (S279a)",
    ("GET", "/r/{restaurant_id}/reservation/{code}"): "réservation : code secret du client (S279a)",
    ("POST", "/r/{restaurant_id}/reservation/{code}/empreinte/confirmer"): "réservation : code secret, relit le rail (S279b)",
    ("POST", "/r/{restaurant_id}/reservation/{code}/annuler"): "réservation : code secret du client (S279a)",
    ("GET", "/fidelite/{restaurant_id}"): "fidélité : page publique (aucune donnée, tout est vérifié par l'API)",
    ("GET", "/r/{restaurant_id}/fidelite"): "fidélité : infos publiques du programme, aucune donnée client",
    ("POST", "/r/{restaurant_id}/fidelite/inscription"): "fidélité : envoi d'un code, consentement exigé, limité par IP et par identifiant",
    ("POST", "/r/{restaurant_id}/fidelite/verifier"): "fidélité : code à usage unique, 5 essais, limité par IP et par identifiant",
    ("GET", "/r/{restaurant_id}/fidelite/moi"): "fidélité : jeton client signé (X-Fidelite), cloisonné au restaurant",
    ("DELETE", "/r/{restaurant_id}/fidelite/moi"): "fidélité : effacement RGPD par le client, jeton signé",
    ("POST", "/r/{restaurant_id}/fidelite/crediter/vente"): "fidélité : jeton client + code de suivi, paiement carte relu, idempotent",
    ("POST", "/r/{restaurant_id}/fidelite/crediter/table"): "fidélité : jeton client + code de table, paiement carte, idempotent",
    ("POST", "/api/caisse/v1/additions"): "caisse : clé API par restaurant (caisse_garde), idempotent par ref (S281)",
    ("GET", "/api/caisse/v1/additions/{ref}"): "caisse : clé API par restaurant, cloisonné au restaurant de la clé",
    ("DELETE", "/api/caisse/v1/additions/{ref}"): "caisse : clé API par restaurant, refusé si payé",
    ("GET", "/api/caisse/v1/openapi.json"): "caisse : spécification publique (aucune donnée)",
    ("GET", "/api/caisse/v1/docs"): "caisse : documentation statique publique",
    ("GET", "/cuisine"): "page statique (données derrière auth)",
    ("GET", "/salle"): "page statique (données derrière auth)",
    ("GET", "/bar"): "page statique (données derrière auth)",
    ("GET", "/carte/{code}"): "page statique client",
    ("GET", "/hygiene"): "page statique (données derrière auth)",
    ("GET", "/t/{code}/badge"): "badge : dit seulement s'il est disponible (S291)",
    ("POST", "/t/{code}/badge/code"): "badge : envoi d'un code, consentement exigé, limité par IP et par e-mail",
    ("POST", "/t/{code}/badge/verifier"): "badge : code à usage unique, 5 essais, limité par IP",
    ("POST", "/t/{code}/badge/passage"): "badge : jeton du téléphone + adhésion à la table",
    ("DELETE", "/t/{code}/badge"): "badge : le téléphone révoque son propre jeton",
    ("GET", "/t/{code}/badge/moi"): "badge : la personne voit ses données (jeton du téléphone)",
    ("DELETE", "/t/{code}/badge/moi"): "badge : la personne efface son profil (jeton du téléphone)",
    ("GET", "/soirees"): "page HTML (la connexion est demandée dans la page)",
    ("GET", "/t/{code}/ecran"): "page HTML du grand écran",
    ("GET", "/t/{code}/soiree.js"): "script de l'écran de jeu",
    ("GET", "/t/{code}/soiree"): "soirée : question en cours (jamais la réponse avant révélation)",
    ("POST", "/t/{code}/soiree/rejoindre"): "soirée : s'inscrire (code de table, anti-abus)",
    ("POST", "/t/{code}/soiree/repondre"): "soirée : répondre (adhésion de table ou jeton joueur)",
}


def test_aucune_route_publique_non_justifiee():
    trouvees = set()
    for r in main.app.routes:
        if not isinstance(r, APIRoute):
            continue
        deps = [d.call.__name__ for d in r.dependant.dependencies]
        if "compte_actuel" in deps or "service_garde" in deps:
            continue
        for m in r.methods:
            trouvees.add((m, r.path))
    assert trouvees == set(PUBLIQUES), (trouvees ^ set(PUBLIQUES))


# ── Audit clients : un QR ne donne accès qu'à SA table ───────────────────────────
def _resto_avec_tables(nb=2):
    h, resto = _patron()
    plat = client.post(f"/restaurants/{resto}/plats", headers=h,
                       json={"nom": "Plat", "prix_cents": 1000, "categorie": "Plats"}).json()
    tables = [client.post(f"/restaurants/{resto}/tables", headers=h, json={"numero": str(i + 1)}).json()
              for i in range(nb)]
    return h, resto, plat, tables


def test_un_qr_ne_montre_que_sa_table():
    h, resto, plat, (t1, t2) = _resto_avec_tables()
    client.post(f"/t/{t2['code']}/commander", json={"convive": "Voisin-secret", "plats": [
        {"plat_id": plat["id"], "quantite": 3}]})
    for route in (f"/t/{t1['code']}", f"/t/{t1['code']}/addition"):
        corps = client.get(route).text
        assert "Voisin-secret" not in corps
        assert t2["code"] not in corps and t2["id"] not in corps
    add = client.get(f"/t/{t1['code']}/addition").json()
    assert add["total_cents"] == 0
    # Le client ne voit aucun champ interne.
    vue = client.get(f"/t/{t1['code']}").text.lower()
    for interdit in ("compte_id", "mot_de_passe", "jeton_version", "email", "hash"):
        assert interdit not in vue, interdit


def test_codes_inconnus_donnent_404_partout():
    for m, r in (("get", "/t/zzz"), ("get", "/t/zzz/addition"), ("get", "/t/zzz/resume"),
                 ("post", "/t/zzz/commander"), ("post", "/t/zzz/payer"), ("post", "/t/zzz/avis"),
                 ("post", "/t/zzz/appeler"), ("post", "/t/zzz/nommer")):
        rep = getattr(client, m)(r, **({"json": {}} if m == "post" else {}))
        assert rep.status_code in (404, 422), (r, rep.status_code)
        assert rep.status_code != 200


def test_jeton_d_une_table_refuse_sur_une_autre_table_a_code_requis():
    h, resto, plat, (t1, t2) = _resto_avec_tables()
    client.patch(f"/restaurants/{resto}", headers=h, json={"pin_requis": True})
    d1 = client.post(f"/t/{t1['code']}/demarrer", json={}).json()
    client.post(f"/t/{t2['code']}/demarrer", json={})
    jeton1 = main.auth.creer_jeton_table(t1["id"], 1)
    hdr = {"X-Table-Session": jeton1}
    assert client.get(f"/t/{t1['code']}/addition", headers=hdr).status_code == 200
    assert client.get(f"/t/{t2['code']}/addition", headers=hdr).status_code == 403
    assert client.get(f"/t/{t2['code']}/addition").status_code == 403
    assert client.post(f"/t/{t2['code']}/commander", headers=hdr, json={
        "convive": "x", "plats": [{"plat_id": plat["id"], "quantite": 1}]}).status_code == 403


def test_surfaces_staff_refusent_l_anonyme_et_le_jeton_de_table():
    h, resto, plat, (t1, _) = _resto_avec_tables()
    jeton = main.auth.creer_jeton_table(t1["id"], 1)
    for hdr in ({}, {"Authorization": "Bearer " + jeton}):
        for route in (f"/restaurants/{resto}/cuisine", f"/restaurants/{resto}/tables",
                      f"/restaurants/{resto}/ventes", f"/restaurants/{resto}/avis",
                      f"/restaurants/{resto}/tables/{t1['id']}/addition"):
            assert client.get(route, headers=hdr).status_code in (401, 403), route
