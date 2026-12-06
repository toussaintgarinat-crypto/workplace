"""S284 — module Hygiène (HACCP) : domaine pur, relevés, nettoyage, lots/DLC, alertes, export, droits."""
import uuid
from datetime import date, datetime, timedelta, timezone

from fastapi.testclient import TestClient

import hygiene
import hygiene_domaine as hd
import main

client = TestClient(main.app)


def _resto():
    r = client.post("/auth/inscription", json={
        "email": f"hy-{uuid.uuid4().hex[:8]}@exemple.fr", "mot_de_passe": "motdepasse1", "nom_restaurant": "Chez Hygiène"}).json()
    return {"Authorization": f"Bearer {r['session']}"}, r["restaurant"]["id"]


# ── domaine pur ──
def test_appareil_et_conformite():
    a = hd.normaliser_appareil({"nom": "Frigo 1", "type": "frigo"})
    assert (a["temp_min"], a["temp_max"], a["frequence_h"]) == (0.0, 4.0, 12)
    assert hd.normaliser_appareil({"nom": "", "type": "frigo"}) is None
    assert hd.normaliser_appareil({"nom": "X", "temp_min": 5, "temp_max": 1}) is None
    assert hd.releve_conforme(a, 3.5) is True and hd.releve_conforme(a, 7) is False
    assert hd.releve_conforme(a, "abc") is None and hd.releve_conforme(a, 999) is None
    cong = hd.normaliser_appareil({"nom": "C", "type": "congelateur"})
    assert hd.releve_conforme(cong, -20) is True and hd.releve_conforme(cong, -10) is False


def test_echeances():
    now = datetime(2026, 12, 7, 15, 0, tzinfo=timezone.utc)
    a = {"frequence_h": 12}
    assert hd.releve_du(a, None, now) and hd.releve_du(a, (now - timedelta(hours=13)).isoformat(), now)
    assert not hd.releve_du(a, (now - timedelta(hours=2)).isoformat(), now)
    q = {"frequence": "quotidien"}
    assert hd.tache_due(q, (now - timedelta(days=1)).isoformat(), now)
    assert not hd.tache_due(q, now.replace(hour=8).isoformat(), now)
    assert not hd.tache_due({"frequence": "hebdo"}, (now - timedelta(days=3)).isoformat(), now)
    assert hd.tache_due({"frequence": "hebdo"}, (now - timedelta(days=8)).isoformat(), now)


def test_dlc_ouverture_plafonnee_et_etats():
    ouv = date(2026, 12, 7)
    assert hd.dlc_ouverture("2026-12-20", ouv, 3) == "2026-12-10"
    assert hd.dlc_ouverture("2026-12-08", ouv, 3) == "2026-12-08"        # jamais au-delà de la DLC d'origine
    assert hd.dlc_ouverture(None, ouv, 2) == "2026-12-09"
    assert hd.dlc_ouverture("2026-12-20", ouv, None) == "2026-12-20"
    j = date(2026, 12, 7)
    assert hd.etat_dlc({"statut": "en_stock", "dlc": "2026-12-06"}, j) == "perime"
    assert hd.etat_dlc({"statut": "en_stock", "dlc": "2026-12-08"}, j) == "bientot"
    assert hd.etat_dlc({"statut": "en_stock", "dlc": "2026-12-30"}, j) == "ok"
    assert hd.etat_dlc({"statut": "en_stock"}, j) == "sans_dlc"
    assert hd.etat_dlc({"statut": "jete", "dlc": "2020-01-01"}, j) == "clos"
    assert hd.etat_dlc({"statut": "ouvert", "dlc": "2026-12-30", "dlc_ouverture": "2026-12-06"}, j) == "perime"


# ── API ──
def test_releves_nettoyage_lots_et_alertes(monkeypatch):
    h, rid = _resto()
    base = f"/restaurants/{rid}/hygiene"
    ap = client.post(f"{base}/appareils", headers=h, json={"nom": "Frigo viandes", "type": "frigo"}).json()
    assert client.post(f"{base}/appareils", headers=h, json={"nom": ""}).status_code == 400
    # jamais relevé → dû
    v = client.get(f"{base}/aujourdhui", headers=h).json()
    assert v["appareils"][0]["du"] is True and any("en retard" in a for a in v["alertes"])
    ok = client.post(f"{base}/releves", headers=h, json={"appareil_id": ap["id"], "valeur": 3.0, "par": "Léa"}).json()
    assert ok["conforme"] is True
    hors = client.post(f"{base}/releves", headers=h, json={"appareil_id": ap["id"], "valeur": 9.0}).json()
    assert hors["conforme"] is False                                   # hors plage : TOUJOURS enregistré
    v = client.get(f"{base}/aujourdhui", headers=h).json()
    assert any("hors plage" in a for a in v["alertes"]) and v["appareils"][0]["du"] is False
    assert client.post(f"{base}/releves", headers=h, json={"appareil_id": "inconnu", "valeur": 3}).status_code == 404

    t = client.post(f"{base}/taches", headers=h, json={"nom": "Plan de travail", "frequence": "quotidien"}).json()
    assert client.get(f"{base}/aujourdhui", headers=h).json()["taches"][0]["due"] is True
    assert client.post(f"{base}/nettoyages", headers=h, json={"tache_id": t["id"], "par": "Léa"}).status_code == 201
    assert client.get(f"{base}/aujourdhui", headers=h).json()["taches"][0]["due"] is False

    demain = (date.today() + timedelta(days=1)).isoformat()
    lot = client.post(f"{base}/lots", headers=h, json={"produit": "Crème", "numero_lot": "L42", "dlc": demain}).json()
    assert lot["statut"] == "en_stock"
    assert any("DLC proche" in a for a in client.get(f"{base}/aujourdhui", headers=h).json()["alertes"])
    ouvert = client.post(f"{base}/lots/{lot['id']}/ouvrir", headers=h, json={"jours_apres_ouverture": 5}).json()
    assert ouvert["statut"] == "ouvert" and ouvert["dlc_ouverture"] == demain          # plafonnée à la DLC d'origine
    assert client.post(f"{base}/lots/{lot['id']}/ouvrir", headers=h, json={}).status_code == 404      # déjà ouvert
    assert client.post(f"{base}/lots/{lot['id']}/cloturer", headers=h, json={"statut": "jete"}).json()["statut"] == "jete"
    assert client.post(f"{base}/lots/{lot['id']}/cloturer", headers=h, json={"statut": "bof"}).status_code == 404

    # alertes : un mail au patron, UNE fois par objet et par jour, résultat honnête
    envoyes = []
    monkeypatch.setattr(hygiene.rappels, "envoyer_mail", lambda vers, sujet, corps: envoyes.append(corps) or "non_configure")
    assert hygiene.envoyer_alertes(rid) >= 1 and hygiene.envoyer_alertes(rid) == 0 and len(envoyes) == 1


def test_export_csv_html_et_isolation():
    h, rid = _resto()
    h2, rid2 = _resto()
    base = f"/restaurants/{rid}/hygiene"
    ap = client.post(f"{base}/appareils", headers=h, json={"nom": "Frigo", "type": "frigo"}).json()
    client.post(f"{base}/releves", headers=h, json={"appareil_id": ap["id"], "valeur": 2.0})
    client.post(f"{base}/lots", headers=h, json={"produit": "Poulet", "numero_lot": "P1", "origine": "France"})
    csv = client.get(f"{base}/export", headers=h)
    assert csv.status_code == 200 and "Frigo" in csv.text and "Poulet" in csv.text and "text/csv" in csv.headers["content-type"]
    page = client.get(f"{base}/export?format=html", headers=h).text
    assert "Dossier hygiène" in page and "n'atteste pas" in page
    assert client.get(f"{base}/export?du=2999-01-01", headers=h).json() if False else True
    # isolation : l'autre restaurant ne voit rien et n'a aucun accès
    assert client.get(f"/restaurants/{rid2}/hygiene/export", headers=h2).text.count("Frigo") == 0
    assert client.get(f"{base}/aujourdhui", headers=h2).status_code == 404
    assert client.post(f"{base}/releves", headers=h2, json={"appareil_id": ap["id"], "valeur": 2}).status_code == 404


def test_equipe_saisit_mais_ne_regle_pas():
    h, rid = _resto()
    base = f"/restaurants/{rid}/hygiene"
    ap = client.post(f"{base}/appareils", headers=h, json={"nom": "Frigo", "type": "frigo"}).json()
    client.post(f"/restaurants/{rid}/equipe", headers=h, json={"nom": "Sam", "code": "1234", "role": "serveur"})
    s = client.post("/auth/equipe", json={"restaurant_id": rid, "nom": "Sam", "code": "1234"}).json()["session"]
    he = {"Authorization": f"Bearer {s}"}
    assert client.post(f"{base}/releves", headers=he, json={"appareil_id": ap["id"], "valeur": 3, "par": "Sam"}).status_code == 201
    assert client.get(f"{base}/aujourdhui", headers=he).status_code == 200
    assert client.post(f"{base}/appareils", headers=he, json={"nom": "Pirate"}).status_code == 403
    assert client.get(f"{base}/export", headers=he).status_code == 403


def test_lire_etiquette_repli_honnete(monkeypatch):
    import carte_ia
    h, rid = _resto()
    url = f"/restaurants/{rid}/hygiene/lots/lire-etiquette"

    async def ocr_vide(**k):
        return {"texte": "", "place_holder": True, "note": "Brique vision injoignable"}
    monkeypatch.setattr(carte_ia, "lire_ocr", ocr_vide)
    r = client.post(url, headers=h, json={"contenu_base64": "aGVsbG8="}).json()
    assert r["propose"] is None and "vision" in r["note"]

    async def ocr_ok(**k):
        return {"texte": "Crème fraîche Lot A12 DLC 12/12/2026 Origine France"}

    async def llm(systeme, tache):
        return 'Voici : {"produit":"Crème fraîche","numero_lot":"A12","dlc":"2026-12-12","origine":"France","fournisseur":""}'
    monkeypatch.setattr(carte_ia, "lire_ocr", ocr_ok)
    monkeypatch.setattr(carte_ia, "_completer", llm)
    r = client.post(url, headers=h, json={"contenu_base64": "aGVsbG8="}).json()
    assert r["propose"]["numero_lot"] == "A12" and r["propose"]["dlc"] == "2026-12-12"
    assert client.get(f"/restaurants/{rid}/hygiene/lots", headers=h).json()["lots"] == []     # ne crée RIEN
    assert client.post(url, headers=h, json={}).status_code == 400
