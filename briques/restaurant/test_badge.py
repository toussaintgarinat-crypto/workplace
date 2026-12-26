"""S291 — badge à la table. La brique badgeuse est simulée (monkeypatch de `badge.*`)."""
import uuid

import pytest
from fastapi.testclient import TestClient

import badge
import main

c = TestClient(main.app)


@pytest.fixture
def badgeuse(monkeypatch):
    """Fausse badgeuse : le jeton « b:<id>:<nom> » désigne le profil."""
    main._LIMITES_VENTE.clear()

    def passage(jeton, lieu, repere):
        if not jeton.startswith("b:"):
            raise badge.BadgeRefus(401, "Badge inconnu.")
        _, pid, nom = jeton.split(":")
        return {"id": pid, "nom": nom, "email": f"{pid}@ex.fr"}
    monkeypatch.setattr(badge, "configure", lambda: True)
    monkeypatch.setattr(badge, "passage", passage)
    monkeypatch.setattr(badge, "verifier", lambda email, code: {"badge": "b:p1:Sam"})
    monkeypatch.setattr(badge, "demander_code", lambda email, nom, accepte: None)
    monkeypatch.setattr(badge, "effacer_badge", lambda jeton: None)
    effaces = []
    monkeypatch.setattr(badge, "moi", lambda jeton: {"profil": {"nom": "Sam", "email": "p1@ex.fr"},
                                                     "passages": [{"lieu": "r", "repere": "1", "le": "x"}]})
    monkeypatch.setattr(badge, "effacer_profil", effaces.append)
    return effaces


def _resto(pin=False):
    j = c.post("/auth/inscription", json={"email": f"{uuid.uuid4().hex}@ex.fr", "mot_de_passe": "motdepasse1",
                                           "nom_restaurant": "Badge"}).json()
    h = {"Authorization": "Bearer " + j["session"]}
    rid = j["restaurant"]["id"]
    if pin:
        c.patch(f"/restaurants/{rid}", json={"pin_requis": True}, headers=h)
    plat = c.post(f"/restaurants/{rid}/plats", json={"nom": "Eau", "prix_cents": 300}, headers=h).json()
    t = c.post(f"/restaurants/{rid}/tables", json={"numero": "1"}, headers=h).json()
    return h, rid, t, plat


def _passer(code, pid, nom="Sam", **corps):
    return c.post(f"/t/{code}/badge/passage", json=corps, headers={"X-Badge": f"b:{pid}:{nom}"})


def _commander(code, plat, convive):
    return c.post(f"/t/{code}/commander", json={"convive": convive,
                                                "plats": [{"plat_id": plat["id"], "quantite": 1}]})


def test_sans_badgeuse_indisponible():
    _, _, t, plat = _resto()
    assert c.get(f"/t/{t['code']}/badge").json()["disponible"] is False
    assert _commander(t["code"], plat, "Sam").status_code == 200
    assert _passer(t["code"], "p1").status_code == 503


def test_badgeuse_en_panne_503(badgeuse, monkeypatch):
    def _ko(*a):
        raise badge.BadgeIndisponible()
    monkeypatch.setattr(badge, "verifier", _ko)
    _, _, t, _ = _resto()
    r = c.post(f"/t/{t['code']}/badge/verifier", json={"email": "a@ex.fr", "code": "123456"})
    assert r.status_code == 503
    assert c.get(f"/t/{t['code']}").status_code == 200


def test_code_et_verification_relayes(badgeuse):
    _, _, t, _ = _resto()
    assert c.post(f"/t/{t['code']}/badge/code",
                  json={"email": "a@ex.fr", "nom": "Sam", "accepte": True}).status_code == 202
    assert c.post(f"/t/{t['code']}/badge/verifier",
                  json={"email": "a@ex.fr", "code": "123456"}).json() == {"badge": "b:p1:Sam"}


def test_passage_rend_le_surnom_et_refuse_un_inconnu(badgeuse):
    _, _, t, _ = _resto()
    r = _passer(t["code"], "p1").json()
    assert r["convive"] == "Sam" and r["fidelite_jeton"] is None and r["cle_convive"]
    r = c.post(f"/t/{t['code']}/badge/passage", json={}, headers={"X-Badge": "perime"})
    assert r.status_code == 401


def test_meme_surnom_suffixe(badgeuse):
    _, _, t, _ = _resto()
    assert _passer(t["code"], "p1").json()["convive"] == "Sam"
    assert _passer(t["code"], "p2").json()["convive"] == "Sam 2"
    assert _passer(t["code"], "p1").json()["convive"] == "Sam"


def test_nom_deja_tape_par_un_autre_et_miens(badgeuse):
    _, _, t, plat = _resto()
    _commander(t["code"], plat, "Sam")
    assert _passer(t["code"], "p1").json()["convive"] == "Sam 2"
    assert _passer(t["code"], "p2", miens=["Sam"]).json()["convive"] == "Sam"


def test_nouvelle_session_repart_de_zero(badgeuse):
    h, rid, t, plat = _resto()
    _passer(t["code"], "p1")
    _commander(t["code"], plat, "Léa")
    assert c.post(f"/restaurants/{rid}/tables/{t['id']}/cloturer", json={"force": True}, headers=h).status_code == 200
    assert _passer(t["code"], "p2").json()["convive"] == "Sam"


def test_passage_exige_adhesion(badgeuse):
    _, _, t, _ = _resto(pin=True)
    c.post(f"/t/{t['code']}/demarrer")
    assert _passer(t["code"], "p1").status_code == 403


def test_fidelite_seulement_avec_accord(badgeuse):
    h, rid, t, _ = _resto()
    c.patch(f"/restaurants/{rid}/fidelite/config", json={"actif": True}, headers=h)
    assert c.get(f"/t/{t['code']}/badge").json() == {"disponible": True, "fidelite": True}
    assert _passer(t["code"], "p1").json()["fidelite_jeton"] is None
    assert c.get(f"/restaurants/{rid}/fidelite/clients", headers=h).json()["clients"] == []
    jeton = _passer(t["code"], "p1", accepte_fidelite=True).json()["fidelite_jeton"]
    assert c.get(f"/r/{rid}/fidelite/moi", headers={"X-Fidelite": jeton}).status_code == 200
    assert _passer(t["code"], "p1").json()["fidelite_jeton"]
    assert len(c.get(f"/restaurants/{rid}/fidelite/clients", headers=h).json()["clients"]) == 1


def test_nom_badge_reserve_a_son_telephone(badgeuse):
    _, _, t, plat = _resto()
    cle = _passer(t["code"], "p1").json()["cle_convive"]
    voisin = _commander(t["code"], plat, "sam")
    assert voisin.status_code == 409
    corps = {"convive": "Sam", "plats": [{"plat_id": plat["id"], "quantite": 1}]}
    assert c.post(f"/t/{t['code']}/commander", json=corps, headers={"X-Badge-Convive": cle}).status_code == 200
    assert _commander(t["code"], plat, "Léa").status_code == 200


def test_voir_et_effacer_ses_donnees(badgeuse):
    _, _, t, _ = _resto()
    _passer(t["code"], "p1")
    h = {"X-Badge": "b:p1:Sam"}
    assert c.get(f"/t/{t['code']}/badge/moi", headers=h).json()["passages"]
    assert c.delete(f"/t/{t['code']}/badge/moi", headers=h).status_code == 200
    assert badgeuse == ["b:p1:Sam"]
    assert c.get(f"/t/{t['code']}/badge/moi").status_code == 401


def test_apostrophe_neutralisee(badgeuse):
    _, _, t, plat = _resto()
    assert _passer(t["code"], "p1", "D'Arcy").json()["convive"] == "D’Arcy"
    _commander(t["code"], plat, "x');alert(1)//")
    noms = [x["convive"] for x in c.get(f"/t/{t['code']}/addition").json()["convives"]]
    assert noms and not any("'" in n for n in noms)


def test_cle_d_application_refusee_n_efface_pas_les_badges(monkeypatch):
    monkeypatch.setenv("BADGEUSE_URL", "http://badgeuse")
    monkeypatch.setenv("BADGEUSE_API_KEY", "mauvaise")
    delais = []

    class Client:
        def __init__(self, timeout): delais.append(timeout)
        def __enter__(self): return self
        def __exit__(self, *a): pass
        def request(self, *a, **k):
            return badge.httpx.Response(401, json={"detail": self.detail}, request=badge.httpx.Request("GET", "http://b"))
    monkeypatch.setattr(badge.httpx, "Client", Client)
    Client.detail = "Clé d'application invalide."
    with pytest.raises(badge.BadgeIndisponible):
        badge.passage("jeton", "r", "1")
    Client.detail = "Badge inconnu."
    with pytest.raises(badge.BadgeRefus):
        badge.passage("jeton", "r", "1")
    Client.detail = "x"
    with pytest.raises(badge.BadgeIndisponible):
        badge.demander_code("a@ex.fr", "Sam", True)
    assert delais[0] == 3.0 and delais[-1] > 10
