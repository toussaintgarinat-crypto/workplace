"""Tests du client RunPod : transport simulé, aucun réseau, aucun argent."""
import asyncio

import httpx
import pytest

import gpu_runpod as G


class Faux:
    """Faux serveur RunPod : enregistre les appels, rend les réponses programmées."""
    def __init__(self, cout=0.5, statut_creation=201, delete=200, etats=None):
        self.appels, self.cout, self.sc, self.delete, self.etats = [], cout, statut_creation, delete, list(etats or [])

    def transport(self):
        def gerer(req: httpx.Request):
            self.appels.append((req.method, req.url.path, req.headers.get("authorization"), req.content))
            if req.method == "POST":
                if self.sc >= 400:
                    return httpx.Response(self.sc, text="no gpu")
                return httpx.Response(201, json={"id": "pod1", "costPerHr": self.cout, "publicIp": None})
            if req.method == "DELETE":
                return httpx.Response(self.delete, text="x")
            etat = self.etats.pop(0) if self.etats else {"desiredStatus": "RUNNING", "publicIp": "1.2.3.4",
                                                          "portMappings": {"22": 10022}}
            return httpx.Response(200, json=etat)
        return httpx.MockTransport(gerer)

    def deletes(self):
        return [a for a in self.appels if a[0] == "DELETE"]


@pytest.fixture(autouse=True)
def cle(monkeypatch):
    monkeypatch.setenv("RUNPOD_API_KEY", "rp-test")
    for v in ("RUNPOD_PRIX_MAX_HEURE", "RUNPOD_DUREE_MAX_MIN", "RUNPOD_GPU_TYPES"):
        monkeypatch.delenv(v, raising=False)


def run(c):
    return asyncio.run(c)


def test_sans_cle_aucun_appel(monkeypatch):
    monkeypatch.delenv("RUNPOD_API_KEY")
    assert G.RunPod.disponible() is False
    f = Faux()
    with pytest.raises(G.GpuIndisponible, match="RUNPOD_API_KEY"):
        run(G.RunPod(f.transport()).creer("img"))
    assert f.appels == []


def test_creation_envoie_cle_et_corps():
    f = Faux(cout=0.4)
    pod = run(G.RunPod(f.transport()).creer("monimage:1", env={"A": "b"}))
    meth, chemin, auth, corps = f.appels[0]
    assert (meth, chemin, auth) == ("POST", "/v1/pods", "Bearer rp-test")
    import json
    j = json.loads(corps)
    assert j["imageName"] == "monimage:1" and j["gpuTypeIds"] == [G.GPU_DEFAUT] and j["gpuCount"] == 1
    assert pod.id == "pod1" and pod.cout_heure == 0.4 and not f.deletes()


def test_prix_au_dessus_du_plafond_detruit_le_pod():
    f = Faux(cout=2.5)
    with pytest.raises(G.GpuIndisponible, match="plafond"):
        run(G.RunPod(f.transport()).creer("img"))
    assert len(f.deletes()) == 1


def test_prix_inconnu_est_refuse():
    f = Faux(cout=0)
    with pytest.raises(G.GpuIndisponible):
        run(G.RunPod(f.transport()).creer("img"))
    assert len(f.deletes()) == 1


def test_plafond_configurable(monkeypatch):
    monkeypatch.setenv("RUNPOD_PRIX_MAX_HEURE", "3")
    f = Faux(cout=2.5)
    run(G.RunPod(f.transport()).creer("img"))
    assert not f.deletes()


def test_refus_runpod():
    f = Faux(statut_creation=400)
    with pytest.raises(G.GpuIndisponible, match="400"):
        run(G.RunPod(f.transport()).creer("img"))


def test_session_detruit_au_succes_et_a_l_erreur():
    async def ok(f):
        async with G.RunPod(f.transport()).session("img") as pod:
            assert pod.id == "pod1"

    async def boom(f):
        async with G.RunPod(f.transport()).session("img"):
            raise ValueError("calcul planté")
    f1 = Faux(); run(ok(f1)); assert len(f1.deletes()) == 1
    f2 = Faux()
    with pytest.raises(ValueError):
        run(boom(f2))
    assert len(f2.deletes()) == 1                         # détruit MÊME en cas d'erreur


def test_session_detruit_a_l_echeance(monkeypatch):
    monkeypatch.setenv("RUNPOD_DUREE_MAX_MIN", "0.001")  # ≈ 60 ms
    async def lent(f):
        async with G.RunPod(f.transport()).session("img"):
            await asyncio.sleep(5)
    f = Faux()
    with pytest.raises(G.GpuIndisponible, match="Durée maximale"):
        run(lent(f))
    assert len(f.deletes()) == 1


def test_destruction_idempotente_et_echec_bruyant():
    assert run(G.RunPod(Faux(delete=404).transport()).detruire("p")) is True
    f = Faux(delete=500)
    with pytest.raises(G.GpuIndisponible, match="NON DÉTRUIT"):
        run(G.RunPod(f.transport()).detruire("pod1"))
    assert len(f.deletes()) == 3                          # 3 essais, puis alerte explicite


def test_attendre_pret_et_pod_arrete():
    f = Faux(etats=[{"desiredStatus": "RUNNING", "publicIp": None},
                    {"desiredStatus": "RUNNING", "publicIp": "9.9.9.9", "portMappings": {"22": 1}}])
    r = G.RunPod(f.transport()); pod = G.Pod("pod1", 0.5, None, {}, 0)
    run(r.attendre_pret(pod))
    assert pod.ip == "9.9.9.9"
    f2 = Faux(etats=[{"desiredStatus": "EXITED"}])
    with pytest.raises(G.GpuIndisponible, match="arrêté"):
        run(G.RunPod(f2.transport()).attendre_pret(G.Pod("pod1", 0.5, None, {}, 0)))


def test_cout_estime():
    import time
    pod = G.Pod("p", 0.6, None, {}, time.monotonic() - 3600)
    assert 0.59 <= G.RunPod.cout_estime(pod) <= 0.61
