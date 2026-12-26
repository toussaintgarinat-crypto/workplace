"""Accès depuis internet (tunnel Cloudflare, en-tête CF-Connecting-IP) : pas de paiement simulé,
anti-abus compté par client réel. Le réseau local garde la démo."""
import uuid

from fastapi.testclient import TestClient

import main

c = TestClient(main.app)
NET = {"CF-Connecting-IP": "203.0.113.7"}


def _table():
    j = c.post("/auth/inscription", json={"email": f"{uuid.uuid4().hex}@ex.fr", "mot_de_passe": "motdepasse1",
                                           "nom_restaurant": "Net"}).json()
    h = {"Authorization": "Bearer " + j["session"]}
    rid = j["restaurant"]["id"]
    plat = c.post(f"/restaurants/{rid}/plats", json={"nom": "Eau", "prix_cents": 300}, headers=h).json()
    code = c.post(f"/restaurants/{rid}/tables", json={"numero": "1"}, headers=h).json()["code"]
    c.post(f"/t/{code}/commander", json={"convive": "Sam", "plats": [{"plat_id": plat["id"], "quantite": 1}]})
    return code


def test_paiement_simule_refuse_depuis_internet():
    code = _table()
    r = c.post(f"/t/{code}/payer", json={"convive": "Sam"}, headers=NET)
    assert r.status_code == 503
    assert c.get(f"/t/{code}/addition").json()["reste_cents"] == 300


def test_paiement_simule_reste_possible_en_local():
    r = c.post(f"/t/{_table()}/payer", json={"convive": "Sam"})
    assert r.status_code == 200 and r.json()["demo"] is True


def test_anti_abus_par_client_reel():
    main._LIMITES_VENTE.clear()
    class R:
        def __init__(self, ip): self.headers = {"cf-connecting-ip": ip}; self.client = None
    main._limiter_vente(R("203.0.113.1"), "x", 1)
    main._limiter_vente(R("203.0.113.2"), "x", 1)
