"""Plan de salle depuis la vidéo (images → proposition), repli honnête et cloisonnement."""
import asyncio
import uuid

from fastapi.testclient import TestClient

import main
import plan_ia

client = TestClient(main.app)
IMG = "data:image/jpeg;base64," + "A" * 400


def _patron():
    r = client.post("/auth/inscription", json={
        "email": f"pl-{uuid.uuid4().hex[:8]}@exemple.fr", "mot_de_passe": "motdepasse1",
        "nom_restaurant": "Chez Plan"}).json()
    return {"Authorization": f"Bearer {r['session']}"}, r["restaurant"]["id"]


class _Rep:
    def __init__(self, contenu, code=200):
        self._c, self.status_code = contenu, code

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")

    def json(self):
        return {"choices": [{"message": {"content": self._c}}]}


def _faux_client(contenu, code=200, vus=None):
    class C:
        def __init__(self, **k): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *a): return False
        async def post(self, url, json=None, headers=None):
            if vus is not None:
                vus.append(json)
            return _Rep(contenu, code)
    return C


def test_tables_propres_borne_dedoublonne_et_trie():
    brut = [{"x": 20, "y": 10, "forme": "ronde", "places": 4},
            {"x": 21, "y": 11, "forme": "ronde", "places": 4},          # même table vue 2 fois
            {"x": 150, "y": -5, "forme": "triangle", "places": 99},     # borné / forme par défaut
            {"x": None, "y": 5}, "n'importe quoi",
            {"x": 70, "y": 12, "forme": "rect", "places": "x"}]
    t = plan_ia.tables_propres(brut)
    assert len(t) == 3
    assert {"x": 100.0, "y": 0.0, "forme": "carree", "places": 20} in t
    assert any(x["forme"] == "rect" and x["places"] == 4 for x in t)


def test_verifier_images():
    assert plan_ia.verifier_images([]) == "Aucune image."
    assert plan_ia.verifier_images([IMG] * 17)
    assert plan_ia.verifier_images(["http://x/y.jpg"])                       # pas d'URL distante (SSRF)
    assert plan_ia.verifier_images(["data:image/jpeg;base64," + "A" * 1_000_000])
    assert plan_ia.verifier_images([IMG]) is None


def test_proposer_succes_envoie_les_images(monkeypatch):
    vus = []
    rep = 'Voici :\n```json\n{"tables":[{"x":10,"y":20,"forme":"ronde","places":2}]}\n```'
    monkeypatch.setattr(plan_ia.httpx, "AsyncClient", _faux_client(rep, vus=vus))
    r = asyncio.run(plan_ia.proposer([IMG, IMG]))
    assert r["tables"] == [{"x": 10.0, "y": 20.0, "forme": "ronde", "places": 2}]
    parts = vus[0]["messages"][1]["content"]
    assert sum(1 for p in parts if p["type"] == "image_url") == 2


def test_proposer_repli_honnete(monkeypatch):
    monkeypatch.setattr(plan_ia.httpx, "AsyncClient", _faux_client("pas de json", 200))
    r = asyncio.run(plan_ia.proposer([IMG]))
    assert r["tables"] == [] and "illisible" in r["note"] and r["genere_par"] == "aucun"
    monkeypatch.setattr(plan_ia.httpx, "AsyncClient", _faux_client("", 503))
    r = asyncio.run(plan_ia.proposer([IMG]))
    assert r["tables"] == [] and "indisponible" in r["note"]
    monkeypatch.setattr(plan_ia.httpx, "AsyncClient", _faux_client('{"tables": []}'))
    assert "Aucune table" in asyncio.run(plan_ia.proposer([IMG]))["note"]


def test_endpoint_patron_seul_et_validation(monkeypatch):
    h, rid = _patron()

    async def faux(images):
        return {"tables": [{"x": 1, "y": 2, "forme": "carree", "places": 4}], "genere_par": "t", "note": ""}
    monkeypatch.setattr(plan_ia, "proposer", faux)
    assert client.post(f"/restaurants/{rid}/salle/analyser", headers=h, json={"images": [IMG]}).json()["tables"]
    assert client.post(f"/restaurants/{rid}/salle/analyser", headers=h, json={"images": ["http://x"]}).status_code == 422
    h2, _ = _patron()
    assert client.post(f"/restaurants/{rid}/salle/analyser", headers=h2, json={"images": [IMG]}).status_code == 404
    client.post(f"/restaurants/{rid}/equipe", headers=h, json={"nom": "Sam", "role": "serveur", "code": "1234"})
    s = client.post("/auth/equipe", json={"restaurant_id": rid, "nom": "Sam", "code": "1234"}).json()["session"]
    assert client.post(f"/restaurants/{rid}/salle/analyser", headers={"Authorization": f"Bearer {s}"},
                       json={"images": [IMG]}).status_code == 403
