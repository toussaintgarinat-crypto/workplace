"""S257 tranche 3a — jeu de piste : validation côté serveur, vie privée, WebSocket."""
import pytest
from fastapi.testclient import TestClient

import main
import piste

CAP = piste.PARCOURS_CAPITOLE["etapes"]


class Horloge:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


@pytest.fixture
def h():
    return Horloge()


@pytest.fixture
def reg(h):
    return piste.Pistes(horloge=h)


def _joueur(reg, code, nom="Ana", equipe="Rouge"):
    _, jid, jeton = reg.rejoindre(code, nom, equipe, True)
    return jid, jeton


def test_distance_connue():
    # Capitole → place Wilson ≈ 400 m
    d = piste.distance_m(CAP[0]["latitude"], CAP[0]["longitude"], CAP[1]["latitude"], CAP[1]["longitude"])
    assert 350 < d < 500


def test_parcours_invalides():
    with pytest.raises(piste.ErreurPiste):
        piste.valider_parcours({"etapes": []})
    with pytest.raises(piste.ErreurPiste, match="rayon"):
        piste.valider_parcours({"etapes": [{"indice": "x", "latitude": 43.6, "longitude": 1.4, "rayon_m": 3}]})
    with pytest.raises(piste.ErreurPiste, match="indice"):
        piste.valider_parcours({"etapes": [{"latitude": 43.6, "longitude": 1.4}]})
    with pytest.raises(piste.ErreurPiste, match="globe"):
        piste.valider_parcours({"etapes": [{"indice": "x", "latitude": 143.6, "longitude": 1.4}]})


def test_consentement_obligatoire(reg):
    p = reg.creer(piste.PARCOURS_CAPITOLE)
    with pytest.raises(piste.ErreurPiste, match="consentement"):
        reg.rejoindre(p.code, "Ana", "Rouge", False)


def test_les_coordonnees_de_letape_ne_fuient_pas(reg):
    p = reg.creer(piste.PARCOURS_CAPITOLE)
    jid, jeton = _joueur(reg, p.code)
    v = reg.position(p.code, jid, jeton, 43.5, 1.3)   # loin
    brut = str(v) + str(p.etat()) + str(p.etape_courante("Rouge"))
    assert str(CAP[0]["latitude"]) not in brut and str(CAP[0]["longitude"]) not in brut
    assert v["validee"] is False and v["etape"]["numero"] == 1 and "indice" in v["etape"]


def test_validation_parcours_complet(reg, h):
    p = reg.creer(piste.PARCOURS_CAPITOLE)
    jid, jeton = _joueur(reg, p.code)
    for i, e in enumerate(CAP):
        h.t += 3600   # laisse le temps de marcher
        v = reg.position(p.code, jid, jeton, e["latitude"], e["longitude"], 8)
        assert v["validee"] is True
    assert v["fini"] is True and p.etat()["equipes"]["Rouge"]["fini"] is True


def test_marge_de_precision_plafonnee(reg):
    p = reg.creer(piste.PARCOURS_CAPITOLE)
    jid, jeton = _joueur(reg, p.code)
    rayon = CAP[0]["rayon_m"]
    # ~ rayon + 20 m au nord de l'étape : accepté si précision 20, refusé si précision 0
    dlat = (rayon + 20) / 111_320
    assert reg.position(p.code, jid, jeton, CAP[0]["latitude"] + dlat, CAP[0]["longitude"], 0)["validee"] is False
    # précision absurde (500 m) ne valide pas un point à 1 km
    assert reg.position(p.code, jid, jeton, CAP[0]["latitude"] + 0.009, CAP[0]["longitude"], 500)["validee"] is False


def test_deplacement_impossible_rejete(reg, h):
    p = reg.creer(piste.PARCOURS_CAPITOLE)
    jid, jeton = _joueur(reg, p.code)
    assert reg.position(p.code, jid, jeton, 43.60, 1.44, 10)["accepte"] is True
    h.t += 2   # 2 s plus tard : 5 km plus loin
    v = reg.position(p.code, jid, jeton, 43.645, 1.44, 10)
    assert v["accepte"] is False and "trop rapide" in v["message"]
    assert v["validee"] is False


def test_equipes_independantes(reg, h):
    p = reg.creer(piste.PARCOURS_CAPITOLE)
    a, ja = _joueur(reg, p.code, "Ana", "Rouge")
    b, jb = _joueur(reg, p.code, "Bob", "Bleu")
    reg.position(p.code, a, ja, CAP[0]["latitude"], CAP[0]["longitude"])
    e = p.etat()["equipes"]
    assert e["Rouge"]["validees"] == ["La place"] and e["Bleu"]["validees"] == []


def test_jeton_requis(reg):
    p = reg.creer(piste.PARCOURS_CAPITOLE)
    jid, _ = _joueur(reg, p.code)
    with pytest.raises(piste.ErreurPiste):
        reg.position(p.code, jid, "faux", 43.6, 1.4)


def test_fin_de_partie_efface_les_positions(reg, h):
    p = reg.creer(piste.PARCOURS_CAPITOLE)
    jid, jeton = _joueur(reg, p.code)
    reg.position(p.code, jid, jeton, 43.6, 1.44)
    assert p.etat()["joueurs"][0]["position"] is not None
    reg.terminer(p.code)
    assert p.etat()["joueurs"][0]["position"] is None
    with pytest.raises(piste.ErreurPiste):
        reg.position(p.code, jid, jeton, 43.6, 1.44)


def test_expiration_apres_inactivite(reg, h):
    p = reg.creer(piste.PARCOURS_CAPITOLE)
    h.t += piste.TTL_S + 1
    with pytest.raises(piste.ErreurPiste, match="introuvable"):
        reg.obtenir(p.code)


def test_code_lisible(reg):
    c = reg.creer(piste.PARCOURS_CAPITOLE).code
    assert len(c) == 5 and set(c) <= set(piste.ALPHABET)


# ---------------- API ----------------
@pytest.fixture
def client():
    main.PISTES = piste.Pistes()
    return TestClient(main.app)


def test_api_creer_rejoindre_position(client):
    r = client.post("/piste", json={"modele": "capitole"})
    assert r.status_code == 200, r.text
    code = r.json()["code"]
    assert "vie_privee" in r.json() and f"jouer?code={code}" in r.json()["lien"]
    assert client.post(f"/piste/{code}/rejoindre", json={"nom": "Ana", "equipe": "R"}).status_code == 422
    j = client.post(f"/piste/{code}/rejoindre", json={"nom": "Ana", "equipe": "R", "consentement": True}).json()
    assert j["etape"]["numero"] == 1
    v = client.post(f"/piste/{code}/position", json={"joueur": j["joueur"], "jeton": j["jeton"],
                                                     "latitude": CAP[0]["latitude"], "longitude": CAP[0]["longitude"]})
    assert v.status_code == 200 and v.json()["validee"] is True
    assert client.get(f"/piste/{code}").json()["equipes"]["R"]["validees"] == ["La place"]


def test_api_parcours_invalide_et_inconnu(client):
    assert client.post("/piste", json={}).status_code == 422
    assert client.post("/piste", json={"parcours": {"etapes": []}}).status_code == 422
    assert client.get("/piste/ZZZZZ").status_code == 404


def test_websocket_verdict_et_diffusion(client):
    code = client.post("/piste", json={"modele": "capitole"}).json()["code"]
    ja = client.post(f"/piste/{code}/rejoindre", json={"nom": "Ana", "equipe": "R", "consentement": True}).json()
    jb = client.post(f"/piste/{code}/rejoindre", json={"nom": "Bob", "equipe": "B", "consentement": True}).json()
    with client.websocket_connect(f"/piste/{code}/ws?joueur={ja['joueur']}&jeton={ja['jeton']}") as wa:
        assert wa.receive_json()["type"] == "etat"
        with client.websocket_connect(f"/piste/{code}/ws?joueur={jb['joueur']}&jeton={jb['jeton']}") as wb:
            wb.receive_json()   # son état initial
            wa.receive_json()   # diffusion de l'arrivée de Bob
            wa.send_json({"latitude": CAP[0]["latitude"], "longitude": CAP[0]["longitude"], "precision_m": 6})
            verdict = wa.receive_json()
            assert verdict["type"] == "verdict" and verdict["validee"] is True
            assert wa.receive_json()["type"] == "etat"
            vu_par_bob = wb.receive_json()
            assert vu_par_bob["etat"]["equipes"]["R"]["validees"] == ["La place"]
            wa.send_json({"latitude": "abc"})
            assert wa.receive_json()["type"] == "erreur"


def test_websocket_refuse_sans_jeton(client):
    code = client.post("/piste", json={"modele": "capitole"}).json()["code"]
    with pytest.raises(Exception):
        with client.websocket_connect(f"/piste/{code}/ws?joueur=x&jeton=y"):
            pass


def test_positions_en_metres_du_jumeau(client, monkeypatch):
    monkeypatch.setattr(main.stockage, "lire", lambda t, i: {"meta": {"centre_lat": 43.60447, "centre_lon": 1.4442, "rayon_m": 250}})
    c = client.post("/piste", json={"modele": "capitole", "jumeau_id": "abc"}).json()
    assert "suivre=" in c["lien_suivi"]
    code = c["code"]
    j = client.post(f"/piste/{code}/rejoindre", json={"nom": "Ana", "equipe": "R", "consentement": True}).json()
    # 50 m au nord et 30 m à l'est du centre
    client.post(f"/piste/{code}/position", json={"joueur": j["joueur"], "jeton": j["jeton"],
                                                 "latitude": 43.60447 + 50 / 111_320, "longitude": 1.4442 + 30 / 80_500})
    pos = client.get(f"/piste/{code}").json()["joueurs"][0]["position"]
    assert abs(pos["x"] - 30) < 3 and abs(pos["z"] + 50) < 3   # est = +x, nord = -z
