"""S281 — intégration caisse : clé API, addition poussée idempotente, paiement → webhook signé,
reprises, SSRF, isolation. Une « caisse simulée » joue le parcours de bout en bout."""
import asyncio
import json

import httpx
import pytest
from fastapi.testclient import TestClient

import caisse as cs
import main
import stockage
from test_rail import _resto_avec_table_commandee

client = TestClient(main.app)


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    main._LIMITES_VENTE.clear()
    monkeypatch.setenv("RESTAURANT_WEBHOOK_PRIVE", "1")      # URL de test locales autorisées
    yield


def _caisse():
    """Resto + table « 1 » + clé API. Renvoie (entêtes patron, id resto, entêtes caisse, code table)."""
    h, code, rid = _resto_avec_table_commandee()
    k = client.post(f"/restaurants/{rid}/caisse/cles", headers=h, json={"nom": "Caisse test"})
    assert k.status_code == 201, k.text
    return h, rid, {"Authorization": "Bearer " + k.json()["cle"]}, code


ADD = {"ref": "T-1", "table": "1", "lignes": [{"nom": "Entrecôte", "prix_cents": 2400, "quantite": 2},
                                              {"nom": "Vin", "prix_cents": 3200}]}


def _payer(rid, code, montant, moyen="rail"):
    t = stockage.table_par_code(code)
    return stockage.enregistrer_paiement(rid, t["id"], "Marc", moyen, mode="libre", montant_cents=montant)


# ── Domaine pur ──────────────────────────────────────────────────────────────
def test_cles_et_signature():
    cle, ident, emp = cs.nouvelle_cle()
    assert cs.identifiant_de(cle) == ident and cs.cle_valide(cle, emp) and not cs.cle_valide(cle + "x", emp)
    assert cs.identifiant_de("n'importe quoi") is None
    sig = cs.signer("whsec_x", '{"a":1}', 1_000_000)
    assert cs.verifier_signature("whsec_x", '{"a":1}', sig, 1_000_100)
    assert not cs.verifier_signature("whsec_x", '{"a":2}', sig, 1_000_100)          # corps altéré
    assert not cs.verifier_signature("autre", '{"a":1}', sig, 1_000_100)            # mauvais secret
    assert not cs.verifier_signature("whsec_x", '{"a":1}', sig, 1_000_000 + 301)    # rejeu trop tardif
    assert not cs.verifier_signature("whsec_x", "x", "n'importe quoi")


def test_validation_charge():
    ok, err = cs.valider_addition(ADD)
    assert err is None and ok["total_cents"] == 8000
    for mauvais in ({**ADD, "ref": ""}, {**ADD, "table": ""}, {**ADD, "lignes": []},
                    {**ADD, "lignes": [{"nom": "x", "prix_cents": -1}]},
                    {**ADD, "lignes": [{"nom": "x", "prix_cents": 0}]},          # total nul
                    {**ADD, "lignes": [{"nom": "x", "prix_cents": 100, "quantite": 0}]},
                    {**ADD, "lignes": [{"nom": "x", "prix_cents": True}]},
                    {**ADD, "lignes": [{"nom": "x", "prix_cents": 10**9}]}):
        assert cs.valider_addition(mauvais)[1], mauvais


def test_ssrf():
    assert cs.url_webhook_valide("ftp://x.fr/h")
    assert cs.url_webhook_valide("https://user:pw@example.com/h")
    assert cs.url_webhook_valide("http://127.0.0.1/h")                                 # local refusé
    assert cs.url_webhook_valide("http://10.0.0.5/h")
    assert cs.url_webhook_valide("http://169.254.169.254/latest")                      # métadonnées cloud
    pub = lambda *a, **k: [(0, 0, 0, "", ("93.184.216.34", 0))]
    assert cs.url_webhook_valide("https://caisse.exemple.fr/h", resoudre=pub) is None
    assert cs.url_webhook_valide("http://127.0.0.1/h", autoriser_prive=True) is None   # labo


# ── Authentification & isolation ─────────────────────────────────────────────
def test_cle_requise_fausse_et_revoquee():
    h, rid, K, _ = _caisse()
    assert client.post("/api/caisse/v1/additions", json=ADD).status_code == 401
    assert client.post("/api/caisse/v1/additions", json=ADD, headers={"Authorization": "Bearer rk_aaaaaaaaaaaa_x"}).status_code == 401
    assert client.post("/api/caisse/v1/additions", json=ADD, headers=K).status_code == 201
    cle_id = client.get(f"/restaurants/{rid}/caisse", headers=h).json()["cles"][0]["id"]
    assert client.delete(f"/restaurants/{rid}/caisse/cles/{cle_id}", headers=h).status_code == 200
    assert client.get("/api/caisse/v1/additions/T-1", headers=K).status_code == 401


def test_cle_jamais_stockee_en_clair():
    h, rid, K, _ = _caisse()
    cle = K["Authorization"].split(" ")[1]
    with stockage._conn() as c:
        assert all(cle not in str(tuple(r)) for r in c.execute("SELECT * FROM caisse_cles").fetchall())


def test_isolation_entre_restaurants():
    _, _, K1, _ = _caisse()
    _, _, K2, _ = _caisse()
    assert client.post("/api/caisse/v1/additions", json=ADD, headers=K1).status_code == 201
    assert client.get("/api/caisse/v1/additions/T-1", headers=K2).status_code == 404     # invisible
    assert client.delete("/api/caisse/v1/additions/T-1", headers=K2).status_code == 404
    assert client.post("/api/caisse/v1/additions", json=ADD, headers=K2).status_code == 201   # même ref, autre resto


def test_back_office_cloisonne():
    h, rid, _, _ = _caisse()
    h2, _, _, _ = _caisse()
    for m, u in (("get", f"/restaurants/{rid}/caisse"), ("post", f"/restaurants/{rid}/caisse/cles"),
                 ("put", f"/restaurants/{rid}/caisse/webhook")):
        r = getattr(client, m)(u, headers=h2, **({"json": {}} if m != "get" else {}))
        assert r.status_code in (403, 404), (m, u, r.status_code)


# ── Idempotence & rejeu ──────────────────────────────────────────────────────
def test_idempotence_rejeu_identique():
    h, rid, K, code = _caisse()
    r1 = client.post("/api/caisse/v1/additions", json=ADD, headers=K)
    assert r1.status_code == 201 and r1.json()["total_cents"] == 8000 and r1.json()["url_paiement"].endswith("/carte/" + code)
    r2 = client.post("/api/caisse/v1/additions", json=ADD, headers=K)
    assert r2.status_code == 200 and r2.json()["rejeu"] is True and r2.json()["id"] == r1.json()["id"]
    etat = stockage.etat_table(rid, stockage.table_par_code(code)["id"])
    assert sum(1 for c in etat["convives"] if c["convive"] == "Addition caisse") == 1       # UNE addition
    caisse_du = next(c for c in etat["convives"] if c["convive"] == "Addition caisse")["du_cents"]
    assert caisse_du == 8000                                                                  # pas 16 000


def test_modification_tant_que_rien_paye_puis_conflit():
    h, rid, K, code = _caisse()
    client.post("/api/caisse/v1/additions", json=ADD, headers=K)
    modif = {**ADD, "lignes": [{"nom": "Entrecôte", "prix_cents": 2400, "quantite": 1}]}
    r = client.post("/api/caisse/v1/additions", json=modif, headers=K)
    assert r.status_code == 200 and r.json()["total_cents"] == 2400
    etat = stockage.etat_table(rid, stockage.table_par_code(code)["id"])
    assert next(c for c in etat["convives"] if c["convive"] == "Addition caisse")["du_cents"] == 2400
    _payer(rid, code, 500)                                    # un paiement partiel : plus modifiable
    assert client.post("/api/caisse/v1/additions", json=ADD, headers=K).status_code == 409
    assert client.delete("/api/caisse/v1/additions/T-1", headers=K).status_code == 409


def test_table_inconnue_et_charge_invalide():
    _, _, K, _ = _caisse()
    assert client.post("/api/caisse/v1/additions", json={**ADD, "table": "99"}, headers=K).status_code == 404
    assert client.post("/api/caisse/v1/additions", json={**ADD, "lignes": []}, headers=K).status_code == 422
    assert client.post("/api/caisse/v1/additions", json={**ADD, "lignes": [{"nom": "x", "prix_cents": -5}]}, headers=K).status_code == 422


def test_annulation_idempotente_et_nettoie_l_addition():
    h, rid, K, code = _caisse()
    client.post("/api/caisse/v1/additions", json=ADD, headers=K)
    assert client.delete("/api/caisse/v1/additions/T-1", headers=K).status_code == 200
    assert client.delete("/api/caisse/v1/additions/T-1", headers=K).status_code == 200      # idempotent
    etat = stockage.etat_table(rid, stockage.table_par_code(code)["id"])
    assert all(c["convive"] != "Addition caisse" for c in etat["convives"])
    assert client.get("/api/caisse/v1/additions/T-1", headers=K).json()["statut"] == "annulee"
    assert client.post("/api/caisse/v1/additions", json=ADD, headers=K).status_code == 409   # ref brûlée


def test_l_addition_n_apparait_pas_en_cuisine():
    h, rid, K, code = _caisse()
    client.post("/api/caisse/v1/additions", json=ADD, headers=K)
    with stockage._conn() as c:
        statuts = [r[0] for r in c.execute("SELECT statut FROM commandes WHERE restaurant_id=? AND convive='Addition caisse'", (rid,))]
    assert statuts == ["servie"]


# ── Paiement → webhook signé ─────────────────────────────────────────────────
def _hook(rid, h, url="https://caisse.exemple.fr/hook"):
    r = client.put(f"/restaurants/{rid}/caisse/webhook", headers=h, json={"url": url})
    assert r.status_code == 200, r.text
    return r.json()["webhook_secret"]


def test_paiement_complet_declenche_un_webhook_signe_une_fois(monkeypatch):
    h, rid, K, code = _caisse()
    secret = _hook(rid, h)
    client.post("/api/caisse/v1/additions", json=ADD, headers=K)
    # La table a aussi la pizza de Marc (20 €) : le webhook ne part que quand TOUT est soldé.
    _payer(rid, code, 2000)
    assert client.get("/api/caisse/v1/additions/T-1", headers=K).json()["statut"] == "ouverte"
    _payer(rid, code, 8000)
    a = client.get("/api/caisse/v1/additions/T-1", headers=K).json()
    assert a["statut"] == "payee" and a["paye_cents"] == 10000
    envoyes = []

    class FauxClient:
        def __init__(self, *a, **k): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *a): pass
        async def post(self, url, content, headers):
            envoyes.append((url, content.decode(), headers))
            return httpx.Response(200)
    monkeypatch.setattr(main.httpx, "AsyncClient", FauxClient)
    assert asyncio.run(main.livrer_webhooks()) == 1
    assert asyncio.run(main.livrer_webhooks()) == 0                      # livré : plus rien à envoyer
    url, corps, ent = envoyes[0]
    assert url == "https://caisse.exemple.fr/hook" and ent["X-Resto-Event-Type"] == "addition.payee"
    assert cs.verifier_signature(secret, corps, ent["X-Resto-Signature"])      # la caisse peut vérifier
    ev = json.loads(corps)
    assert ev["data"]["ref"] == "T-1" and ev["data"]["total_cents"] == 8000 and ev["data"]["moyens"] == ["rail"]
    # Un 2e paiement (pourboire seul impossible) ne redéclenche rien : statut déjà « payee ».
    with stockage._conn() as c:
        assert c.execute("SELECT COUNT(*) FROM caisse_evenements WHERE restaurant_id=?", (rid,)).fetchone()[0] == 1


def test_reprises_puis_abandon(monkeypatch):
    h, rid, K, code = _caisse()
    _hook(rid, h)
    client.post("/api/caisse/v1/additions", json={**ADD, "lignes": [{"nom": "x", "prix_cents": 100}]}, headers=K)
    _payer(rid, code, 2100)

    class Panne:
        def __init__(self, *a, **k): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *a): pass
        async def post(self, *a, **k): return httpx.Response(500)
    monkeypatch.setattr(main.httpx, "AsyncClient", Panne)
    assert asyncio.run(main.livrer_webhooks()) == 1
    ev = client.get(f"/restaurants/{rid}/caisse", headers=h).json()["evenements"][0]
    assert ev["statut"] == "attente" and ev["tentatives"] == 1 and "500" in ev["derniere_erreur"]
    assert asyncio.run(main.livrer_webhooks()) == 0                       # reprise PAS avant le délai (1 min)
    for _ in range(len(cs.BACKOFF_S)):                                    # on force l'écoulement du temps
        with stockage._conn() as c:
            c.execute("UPDATE caisse_evenements SET prochain_essai='2000-01-01' WHERE statut='attente'")
        asyncio.run(main.livrer_webhooks())
    ev = client.get(f"/restaurants/{rid}/caisse", headers=h).json()["evenements"][0]
    assert ev["statut"] == "echoue" and ev["tentatives"] == len(cs.BACKOFF_S) + 1


def test_cloture_sans_paiement_complet_previent_la_caisse():
    h, rid, K, code = _caisse()
    _hook(rid, h)
    client.post("/api/caisse/v1/additions", json=ADD, headers=K)
    t = stockage.table_par_code(code)
    assert stockage.cloturer_table(stockage._conn().execute("SELECT compte_id FROM restaurants WHERE id=?", (rid,)).fetchone()[0],
                                   rid, t["id"], force=True)
    assert client.get("/api/caisse/v1/additions/T-1", headers=K).json()["statut"] == "cloturee"
    assert client.post("/api/caisse/v1/additions", json=ADD, headers=K).status_code == 409
    types = [e["type"] for e in client.get(f"/restaurants/{rid}/caisse", headers=h).json()["evenements"]]
    assert "addition.cloturee" in types


def test_pas_d_evenement_sans_webhook():
    h, rid, K, code = _caisse()
    client.post("/api/caisse/v1/additions", json={**ADD, "lignes": [{"nom": "x", "prix_cents": 100}]}, headers=K)
    _payer(rid, code, 2100)
    assert client.get(f"/restaurants/{rid}/caisse", headers=h).json()["evenements"] == []
    assert client.get("/api/caisse/v1/additions/T-1", headers=K).json()["statut"] == "payee"     # repli par lecture


def test_webhook_ssrf_refuse_en_production(monkeypatch):
    h, rid, _, _ = _caisse()
    monkeypatch.delenv("RESTAURANT_WEBHOOK_PRIVE")
    assert client.put(f"/restaurants/{rid}/caisse/webhook", headers=h, json={"url": "http://127.0.0.1:6010/x"}).status_code == 422
    assert client.put(f"/restaurants/{rid}/caisse/webhook", headers=h, json={"url": "http://169.254.169.254/"}).status_code == 422


def test_ping_et_journal():
    h, rid, K, _ = _caisse()
    assert client.post(f"/restaurants/{rid}/caisse/webhook/test", headers=h).status_code == 409   # pas d'URL
    _hook(rid, h)
    assert client.post(f"/restaurants/{rid}/caisse/webhook/test", headers=h).status_code == 200
    client.post("/api/caisse/v1/additions", json=ADD, headers=K)
    j = client.get(f"/restaurants/{rid}/caisse", headers=h).json()["journal"]
    assert j[0]["methode"] == "POST" and j[0]["http"] == 201 and j[0]["ref"] == "T-1"


def test_openapi_et_doc_publiques():
    spec = client.get("/api/caisse/v1/openapi.json").json()
    assert set(spec["paths"]) == {"/api/caisse/v1/additions", "/api/caisse/v1/additions/{ref}"}
    assert client.get("/api/caisse/v1/docs").status_code == 200
