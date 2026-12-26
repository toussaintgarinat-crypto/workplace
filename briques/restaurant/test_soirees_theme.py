"""S292 — soirées à thème entre tables."""
import json
import pathlib
import random
import sqlite3
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

import carte_ia
import main
import soiree_domaine as d
import soiree_stockage as ss
import stockage

client = TestClient(main.app)


def _resto():
    email = f"theme-{uuid.uuid4().hex[:8]}@exemple.fr"
    r = client.post("/auth/inscription", json={
        "email": email, "mot_de_passe": "motdepasse1", "nom_restaurant": "Le Festin"}).json()
    return r["session"], r["restaurant"]["id"]


# ── Domaine et stockage ──────────────────────────────────────────
def test_question_propre():
    ok = {"texte": "Quel film ?", "choix": ["A", "B", "C", "D"], "bonne": 2}
    assert d.question_propre(ok, False)["bonne"] == 2
    assert d.question_propre({**ok, "choix": ["A", "a", "C", "D"]}, False) is None
    assert d.question_propre({**ok, "choix": ["A", "B", "C"]}, False) is None
    assert d.question_propre({**ok, "bonne": 4}, False) is None
    assert d.question_propre(ok, True) is None          # blind test sans référence


def test_classement_ex_aequo():
    p = [{"id": i, "nom": i, "table_numero": "1"} for i in ("a", "b", "c")]
    r = [{"participant_id": "a", "correcte": 1}, {"participant_id": "b", "correcte": 1},
         {"participant_id": "c", "correcte": 0}]
    assert [(x["id"], x["score"], x["rang"]) for x in d.classement(p, r)] == \
        [("a", 1, 1), ("b", 1, 1), ("c", 0, 3)]


def _recule(sid, colonne, **delta):
    quand = (datetime.now(timezone.utc) - timedelta(**delta)).isoformat()
    with ss._conn() as c:
        c.execute(f"UPDATE soirees SET {colonne}=? WHERE id=?", (quand, sid))


def test_soiree_oubliee_et_purge():
    _, rid = _resto()
    s = ss.creer(rid, "Années 80", "années 80", "table", False)
    with ss._conn() as c:
        c.execute("UPDATE soirees SET statut='en_cours', lancee_le=? WHERE id=?",
                  (stockage._maintenant(), s["id"]))
    assert ss.en_cours(rid)["id"] == s["id"]
    _recule(s["id"], "lancee_le", hours=13)
    assert ss.en_cours(rid) is None
    assert ss.lire(rid, s["id"])["statut"] == "terminee"
    _recule(s["id"], "terminee_le", days=366)
    assert ss.lister(rid) == []


# ── Jouer ────────────────────────────────────────────────────────
def _h(s):
    return {"Authorization": f"Bearer {s}"}


def _table(h, rid, numero="1"):
    return client.post(f"/restaurants/{rid}/tables", headers=h, json={"numero": numero}).json()


def _q(texte, bonne, reference="Bande-originale-secrete"):
    return {"texte": texte, "choix": ["Alpha", "Bravo", "Charlie", "Delta"], "bonne": bonne,
            "reference": reference}


def _soiree(mode="table", lancer=True, tables=2):
    """(entêtes patron, restaurant, id soirée, codes des tables, tables)."""
    session, rid = _resto()
    h = _h(session)
    tt = [_table(h, rid, str(n)) for n in range(1, tables + 1)]
    base = f"/restaurants/{rid}/soirees"
    s = client.post(base, headers=h, json={"titre": "Années 80", "theme": "années 80",
                                           "mode": mode, "blindtest": True}).json()
    r = client.put(f"{base}/{s['id']}/questions", headers=h,
                   json={"questions": [_q("Un ?", 1), _q("Deux ?", 2)]})
    assert r.status_code == 200, r.text
    if lancer:
        assert client.post(f"{base}/{s['id']}/lancer", headers=h).status_code == 200
    return h, rid, s["id"], [t["code"] for t in tt], tt


def _anime(h, rid, sid, action, no=None):
    return client.post(f"/restaurants/{rid}/soirees/{sid}/{action}", headers=h,
                       json=None if no is None else {"question_no": no})


def _rep(code, no, choix, **entetes):
    return client.post(f"/t/{code}/soiree/repondre", headers=entetes, json={"question_no": no, "choix": choix})


def _etat(code, **entetes):
    return client.get(f"/t/{code}/soiree", headers=entetes)


def test_partie_mode_table():
    h, rid, sid, (c1, c2), (t1, _) = _soiree()
    client.post(f"/t/{c1}/nommer", json={"nom": "Les Gloutons"})
    assert _anime(h, rid, sid, "suivante", 0).status_code == 200
    assert _rep(c1, 1, 0).status_code == 200
    assert _rep(c1, 1, 1).status_code == 200            # la dernière compte
    assert _rep(c2, 1, 3).status_code == 200
    assert _anime(h, rid, sid, "reveler", 1).status_code == 200
    # La table 1 clôture son addition en pleine soirée.
    plat = client.post(f"/restaurants/{rid}/plats", headers=h, json={"nom": "Eau", "prix_cents": 0}).json()
    client.post(f"/t/{c1}/commander", json={"convive": "Léa", "plats": [{"plat_id": plat["id"], "quantite": 1}]})
    client.post(f"/restaurants/{rid}/tables/{t1['id']}/cloturer", headers=h, json={})
    assert client.get(f"/t/{c1}").json()["nom_session"] == ""
    assert _anime(h, rid, sid, "suivante", 1).status_code == 200
    assert _rep(c1, 2, 2).status_code == 200
    assert _anime(h, rid, sid, "reveler", 2).status_code == 200
    assert _anime(h, rid, sid, "suivante", 2).status_code == 200      # après la dernière
    e = _etat(c1).json()["soiree"]
    assert e["statut"] == "terminee"
    assert [(x["nom"], x["score"], x["moi"]) for x in e["classement"]] == \
        [("Les Gloutons", 2, True), ("Table 2", 0, False)]


def test_rien_ne_fuit_avant_revelation():
    h, rid, sid, (c1, _), _t = _soiree()
    _anime(h, rid, sid, "suivante", 0)
    r = _etat(c1)
    assert r.json()["soiree"]["question"]["choix"][0] == "Alpha"
    for secret in ('"bonne"', "reference", "Bande-originale-secrete"):
        assert secret not in r.text
    _anime(h, rid, sid, "reveler", 1)
    r = _etat(c1)
    assert r.json()["soiree"]["bonne"] == 1
    assert "Bande-originale-secrete" not in r.text and "reference" not in r.text


def test_double_appui_suivante():
    h, rid, sid, *_ = _soiree()
    assert _anime(h, rid, sid, "suivante", 0).status_code == 200
    assert _anime(h, rid, sid, "suivante", 0).status_code == 409
    assert _anime(h, rid, sid, "suivante", 1).status_code == 409      # pas encore révélée
    assert client.get(f"/restaurants/{rid}/soirees/{sid}", headers=h).json()["question_no"] == 1


def test_reponse_apres_revelation_409():
    h, rid, sid, (c1, _), _t = _soiree()
    _anime(h, rid, sid, "suivante", 0)
    assert _rep(c1, 2, 0).status_code == 409
    _anime(h, rid, sid, "reveler", 1)
    assert _rep(c1, 1, 1).status_code == 409


def test_terminer_note_la_question_ouverte():
    h, rid, sid, (c1, _), _t = _soiree()
    _anime(h, rid, sid, "suivante", 0)
    _rep(c1, 1, 1)
    assert _anime(h, rid, sid, "terminer").status_code == 200
    assert _etat(c1).json()["soiree"]["classement"][0]["score"] == 1


def test_individuel_noms_et_jetons(monkeypatch):
    h, rid, sid, (c1, c2), (t1, _) = _soiree("individuel")
    a = client.post(f"/t/{c1}/soiree/rejoindre", json={"nom": "Sam"}).json()
    b = client.post(f"/t/{c2}/soiree/rejoindre", json={"nom": "sam"}).json()
    assert (a["nom"], b["nom"]) == ("Sam", "sam 2")
    again = client.post(f"/t/{c1}/soiree/rejoindre", headers={"X-Joueur": a["joueur"]},
                        json={"nom": "Autre"}).json()
    assert again == a
    _anime(h, rid, sid, "suivante", 0)
    assert _rep(c1, 1, 1).status_code == 401
    assert _rep(c1, 1, 1, **{"X-Joueur": a["joueur"][:-2] + "zz"}).status_code == 401
    assert _rep(c1, 1, 1, **{"X-Joueur": a["joueur"]}).status_code == 200
    assert _etat(c1, **{"X-Joueur": a["joueur"]}).json()["soiree"]["moi"]["choix"] == 1
    assert _etat(c2, **{"X-Joueur": b["joueur"]}).json()["soiree"]["moi"]["choix"] is None
    monkeypatch.setattr(stockage, "convives_badges", lambda _t: (1, {"zoé"}))
    r = client.post(f"/t/{c1}/soiree/rejoindre", json={"nom": "Zoé"})
    assert r.status_code == 409
    cle = main._cle_convive(t1["id"], 1, "Zoé")
    r = client.post(f"/t/{c1}/soiree/rejoindre", headers={"X-Badge-Convive": cle}, json={"nom": "Zoé"})
    assert r.status_code == 200


def test_pin_requis():
    h, rid, sid, (c1, _), (t1, _b) = _soiree("table")
    assert client.patch(f"/restaurants/{rid}", headers=h, json={"pin_requis": True}).status_code == 200
    _anime(h, rid, sid, "suivante", 0)
    assert _rep(c1, 1, 0).status_code == 403

    h, rid, sid, (c1, _), (t1, _b) = _soiree("individuel")
    client.patch(f"/restaurants/{rid}", headers=h, json={"pin_requis": True})
    assert client.post(f"/t/{c1}/soiree/rejoindre", json={"nom": "Sam"}).status_code == 403
    jeton = client.post(f"/t/{c1}/demarrer", json={}).json()["jeton"]
    a = client.post(f"/t/{c1}/soiree/rejoindre", headers={"X-Table-Session": jeton}, json={"nom": "Sam"}).json()
    client.post(f"/restaurants/{rid}/tables/{t1['id']}/cloturer", headers=h, json={})
    _anime(h, rid, sid, "suivante", 0)
    assert _rep(c1, 1, 1, **{"X-Joueur": a["joueur"]}).status_code == 200


def _equipier(h, rid, role):
    nom = f"{role}-{uuid.uuid4().hex[:4]}"
    cree = client.post(f"/restaurants/{rid}/equipe", headers=h,
                       json={"nom": nom, "role": role, "code": "482913"})
    assert cree.status_code in (200, 201), cree.text
    r = client.post("/auth/equipe", json={"restaurant_id": rid, "nom": nom, "code": "482913"}).json()
    assert "session" in r, r
    return _h(r["session"])


def test_droits():
    h, rid, sid, *_ = _soiree(lancer=False)
    serveur, cuisto = _equipier(h, rid, "serveur"), _equipier(h, rid, "cuisinier")
    base = f"/restaurants/{rid}/soirees"
    assert client.get(base, headers=serveur).status_code == 200
    assert _anime(serveur, rid, sid, "lancer").status_code == 200
    assert _anime(serveur, rid, sid, "suivante", 0).status_code == 200
    corps = {"titre": "X", "theme": "x", "mode": "table", "blindtest": False}
    assert client.post(base, headers=serveur, json=corps).status_code == 403
    assert client.get(base, headers=cuisto).status_code == 403
    autre = _h(_resto()[0])
    assert client.get(f"{base}/{sid}", headers=autre).status_code == 404
    assert _anime(autre, rid, sid, "terminer").status_code == 404


def test_une_seule_en_cours():
    h, rid, sid, *_ = _soiree()
    base = f"/restaurants/{rid}/soirees"
    s2 = client.post(base, headers=h, json={"titre": "Deux", "theme": "x", "mode": "table",
                                            "blindtest": False}).json()
    assert client.post(f"{base}/{s2['id']}/lancer", headers=h).status_code == 409   # sans question
    client.put(f"{base}/{s2['id']}/questions", headers=h, json={"questions": [_q("?", 0, "")]})
    assert client.post(f"{base}/{s2['id']}/lancer", headers=h).status_code == 409   # une autre en cours
    assert client.put(f"{base}/{sid}/questions", headers=h,
                      json={"questions": [_q("?", 0)]}).status_code == 409


# ── Questions proposées par l'IA ─────────────────────────────────
def _ia(monkeypatch, reponse):
    async def _f(*_a, **_k):
        if isinstance(reponse, Exception):
            raise reponse
        return reponse
    monkeypatch.setattr(carte_ia, "_completer", _f)


def _proposer(h, rid, sid, nombre=20):
    return client.post(f"/restaurants/{rid}/soirees/{sid}/proposer", headers=h, json={"nombre": nombre})


def test_ia_choix_melanges(monkeypatch):
    h, rid, sid, *_ = _soiree(lancer=False)
    _ia(monkeypatch, json.dumps([{"texte": f"Q{i} ?", "choix": ["vrai", "b", "c", "d"], "bonne": 0,
                                  "reference": "morceau"} for i in range(20)]))
    random.seed(1)
    qs = _proposer(h, rid, sid).json()["questions"]
    assert len(qs) == 20 and all(q["choix"][q["bonne"]] == "vrai" for q in qs)
    assert {q["bonne"] for q in qs} != {0}
    # Rien n'est enregistré : le patron relit d'abord.
    assert client.get(f"/restaurants/{rid}/soirees/{sid}", headers=h).json()["questions"][0]["texte"] == "Un ?"


def test_ia_entrees_invalides_ecartees(monkeypatch):
    h, rid, sid, *_ = _soiree(lancer=False)
    bon = {"texte": "Ok ?", "choix": ["a", "b", "c", "d"], "bonne": 1, "reference": "r"}
    _ia(monkeypatch, "Voici : " + json.dumps([bon, {**bon, "choix": ["a", "a", "c", "d"]},
                                               {**bon, "reference": ""}]))
    assert [q["texte"] for q in _proposer(h, rid, sid).json()["questions"]] == ["Ok ?"]


@pytest.mark.parametrize("reponse", [RuntimeError("gateway down"), "désolé, pas de JSON"])
def test_ia_en_panne(monkeypatch, reponse):
    h, rid, sid, *_ = _soiree(lancer=False)
    _ia(monkeypatch, reponse)
    r = _proposer(h, rid, sid)
    assert r.status_code == 200 and r.json()["questions"] == [] and r.json()["note"]


# ── Les écrans ───────────────────────────────────────────────────
def test_pages_servies():
    _h_, _rid, _sid, (c1, _), _t = _soiree(lancer=False)
    for url, type_ in (("/soirees", "text/html"), (f"/t/{c1}/ecran", "text/html"),
                       (f"/t/{c1}/soiree.js", "application/javascript")):
        r = client.get(url)
        assert r.status_code == 200, url
        assert r.headers["content-type"].startswith(type_), url


# ── Pilotage par l'assistant ─────────────────────────────────────
def test_capacites_soiree(monkeypatch):
    manifeste = json.loads((pathlib.Path(main.__file__).parent / "manifest.json").read_text())
    assert manifeste["version"] == "0.35.0"
    caps = {c["nom"]: c for c in manifeste["capacites"] if c["nom"].startswith("restaurant_soiree_")}
    assert set(caps) == {f"restaurant_soiree_{a}" for a in
                         ("lister", "creer", "proposer", "lancer", "suivante", "reveler", "terminer")}
    routes = {(m, r.path) for r in main.app.routes if isinstance(r, APIRoute) for m in r.methods}
    for nom, c in caps.items():
        assert (c["methode"], c["chemin"]) in routes, nom
        assert c["action"] is (nom != "restaurant_soiree_lister"), nom


def test_assistant_prepare_et_anime(monkeypatch):
    monkeypatch.setenv("RESTAURANT_KEY", "cle-service")
    k = {"X-API-Key": "cle-service"}
    _, rid = _resto()
    base = f"/service/restaurants/{rid}/soirees"
    s = client.post(base, headers=k, json={"titre": "Quiz", "theme": "culture", "mode": "table"}).json()
    _ia(monkeypatch, json.dumps([{"texte": "Q ?", "choix": ["a", "b", "c", "d"], "bonne": 0}]))
    assert client.post(f"{base}/{s['id']}/proposer", headers=k, json={"nombre": 1}).json()["nb_questions"] == 1
    assert client.post(f"{base}/{s['id']}/proposer", headers=k, json={"nombre": 1}).json()["nb_questions"] == 2
    for action, phase in (("lancer", "salle"), ("suivante", "ouverte"), ("reveler", "revelee")):
        assert client.post(f"{base}/{s['id']}/{action}", headers=k).json()["phase"] == phase, action
    assert client.post(f"{base}/{s['id']}/terminer", headers=k).json()["statut"] == "terminee"
    assert client.get(base, headers=k).json()["soirees"][0]["titre"] == "Quiz"
    assert client.get(base).status_code == 401


# ── Relecture finale ─────────────────────────────────────────────
def test_lecture_joueur_ne_rejoue_pas_le_schema(monkeypatch):
    """40 téléphones relisent au même instant : ni schéma ni écriture à chaque lecture."""
    h, rid, sid, (c1, _), _t = _soiree()
    _anime(h, rid, sid, "suivante", 0)
    _etat(c1)
    vues, ouvrir = [], sqlite3.connect

    def _espion(*a, **k):
        c = ouvrir(*a, **k)
        c.set_trace_callback(vues.append)
        return c
    monkeypatch.setattr(sqlite3, "connect", _espion)
    assert _etat(c1).status_code == 200
    mots = {v.split()[0].upper() for v in vues if v.strip()}
    assert not mots & {"CREATE", "ALTER", "DELETE", "UPDATE", "INSERT"}, mots


def test_nom_joueur_borne():
    h, rid, sid, (c1, _), _t = _soiree("individuel")
    a = client.post(f"/t/{c1}/soiree/rejoindre", json={"nom": "x" * 100_000}).json()
    assert len(a["nom"]) == 40


def test_ia_n_efface_pas_une_correction_faite_pendant_qu_elle_ecrit(monkeypatch):
    monkeypatch.setenv("RESTAURANT_KEY", "cle-service")
    h, rid, sid, *_ = _soiree(lancer=False)

    async def _lente(*_a, **_k):
        ss.remplacer_questions(rid, sid, [_q("Corrigée ?", 0)])
        return json.dumps([{**_q("Neuve ?", 0), "reference": "m"}])
    monkeypatch.setattr(carte_ia, "_completer", _lente)
    r = client.post(f"/service/restaurants/{rid}/soirees/{sid}/proposer",
                    headers={"X-API-Key": "cle-service"}, json={"nombre": 1})
    assert [q["texte"] for q in r.json()["questions"]] == ["Corrigée ?", "Neuve ?"]


def test_page_perimee_n_ecrase_pas_les_questions():
    h, rid, sid, *_ = _soiree(lancer=False)
    url = f"/restaurants/{rid}/soirees/{sid}"
    vieille = client.get(url, headers=h).json()["version"]
    assert client.put(url + "/questions", headers=h, json={"version": vieille, "questions": [_q("A ?", 0)]}
                      ).status_code == 200
    r = client.put(url + "/questions", headers=h, json={"version": vieille, "questions": []})
    assert r.status_code == 409
    assert [q["texte"] for q in client.get(url, headers=h).json()["questions"]] == ["A ?"]


def test_soiree_oubliee_note_la_question_ouverte_et_date_sa_fin():
    h, rid, sid, (c1, _), _t = _soiree()
    _anime(h, rid, sid, "suivante", 0)
    _rep(c1, 1, 1)
    _recule(sid, "lancee_le", hours=30)
    assert ss.en_cours(rid) is None
    assert ss.classement(sid)[0]["score"] == 1
    assert ss.derniere_terminee(rid) is None          # pas de « classement d'hier » au premier client


def test_score_retrouve_pendant_la_question_suivante():
    h, rid, sid, (c1, _), _t = _soiree()
    _anime(h, rid, sid, "suivante", 0)
    _rep(c1, 1, 1)
    _anime(h, rid, sid, "reveler", 1)
    _anime(h, rid, sid, "suivante", 1)
    e = _etat(c1).json()["soiree"]                     # téléphone rechargé
    assert e["moi"]["score"] == 1 and e["classement"] == []
