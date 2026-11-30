import json

import pytest
from fastapi.testclient import TestClient

import main
import signalement
from tickets import Tickets

H = {"X-API-Key": "k1"}
CORPS = {"app": "calendrier-familial", "cle": "pub1", "consentement": True, "commentaire": "ça plante",
         "url": "https://a.test/x", "erreur_recente": "Timeout après 31s", "utilisateur": "utilisateur-0000001", "version": "1"}


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("SUPPORT_API_KEYS", "k1")
    monkeypatch.setenv("SUPPORT_APPS", "calendrier-familial")
    monkeypatch.setenv("SUPPORT_SIGNAL_KEYS", "calendrier-familial:pub1")
    for n in ("_par_ip", "_par_app", "_par_ip_lecture"):
        monkeypatch.setattr(main, n, signalement.LimiteDebit(100, 600))
    t = Tickets(str(tmp_path / "s.db"))
    main.app.dependency_overrides[main.obtenir_tickets] = lambda: t
    c = TestClient(main.app)
    c.post("/signaler", content=json.dumps(CORPS), headers={"Content-Type": "application/json"})
    yield c
    main.app.dependency_overrides.clear()


def test_triage_enregistre_masque_et_apparait_balise(client):
    r = client.post("/tickets/1/triage", headers=H, json={"nature": "config", "hypothese": "écrire à jean@x.fr",
                                                          "action_proposee": "redémarrer"})
    assert r.status_code == 200
    d = client.get("/tickets/1/diagnostic", headers=H).json()
    assert d["triage"]["nature"].startswith("<donnee_externe") and "jean@x.fr" not in json.dumps(d)
    assert client.post("/tickets/1/triage", headers=H, json={"nature": "magie"}).status_code == 422
    assert client.post("/tickets/9/triage", headers=H, json={"nature": "code"}).status_code == 404


def test_routes_d_ecriture_fermees_sans_cle(client):
    for chemin, corps in (("triage", {"nature": "code"}), ("repondre", {"texte": "x"}), ("clore", None), ("rouvrir", None)):
        assert client.post(f"/tickets/1/{chemin}", json=corps).status_code == 401


def test_repondre_puis_lecture_publique_par_l_auteur_seulement(client):
    assert client.post("/tickets/1/repondre", headers=H, json={"texte": "C'est corrigé, merci."}).status_code == 200
    ok = client.get("/reponses", params={"app": "calendrier-familial", "cle": "pub1", "utilisateur": "utilisateur-0000001"})
    assert ok.json()["reponses"][0]["texte"] == "C'est corrigé, merci."
    autre = client.get("/reponses", params={"app": "calendrier-familial", "cle": "pub1", "utilisateur": "utilisateur-0000002"})
    assert autre.json()["reponses"] == []
    assert client.get("/reponses", params={"app": "calendrier-familial", "cle": "non", "utilisateur": "utilisateur-0000001"}).status_code == 403


def test_repondre_limites(client):
    assert client.post("/tickets/1/repondre", headers=H, json={"texte": "x" * 301}).status_code == 422
    assert client.post("/tickets/1/repondre", headers=H, json={"texte": ""}).status_code == 422
    assert client.post("/tickets/9/repondre", headers=H, json={"texte": "ok"}).status_code == 404


def test_repondre_sans_signalement_409(tmp_path, client):
    t = main.app.dependency_overrides[main.obtenir_tickets]()
    t.enregistrer(app="calendrier-familial", source="glitchtip", source_id="7", titre="Boom", culprit="x",
                  niveau="error", occurrences=1, utilisateurs=0, premier_vu=None, dernier_vu=None)
    assert client.post("/tickets/2/repondre", headers=H, json={"texte": "ok"}).status_code == 409


def test_clore_et_rouvrir_journalises(client):
    assert client.post("/tickets/1/clore", headers=H).json()["statut"] == "clos"
    assert client.get("/tickets", headers=H, params={"statut": "clos"}).json()["tickets"][0]["id"] == 1
    assert client.post("/tickets/1/rouvrir", headers=H).json()["statut"] == "ouvert"
    actions = [h["action"] for h in main.app.dependency_overrides[main.obtenir_tickets]().historique(1)]
    assert "clos" in "".join(actions) and "rouvert" in actions
    assert client.post("/tickets/9/clore", headers=H).status_code == 404


def test_reponse_non_servie_hors_perimetre_app(client, monkeypatch):
    monkeypatch.setenv("SUPPORT_APPS", "autre")
    assert client.get("/reponses", params={"app": "calendrier-familial", "cle": "pub1", "utilisateur": "utilisateur-0000001"}).status_code == 403


def test_identifiant_court_ne_lit_rien(client):
    client.post("/tickets/1/repondre", headers=H, json={"texte": "ok"})
    c = dict(CORPS, utilisateur="u7")
    client.post("/signaler", content=json.dumps(c), headers={"Content-Type": "application/json"})
    r = client.get("/reponses", params={"app": "calendrier-familial", "cle": "pub1", "utilisateur": "u7"})
    assert r.json()["reponses"] == []  # énumération d'identifiants devinables impossible


def test_signalement_rouvre_un_ticket_clos(client):
    client.post("/tickets/1/clore", headers=H)
    client.post("/signaler", content=json.dumps(CORPS), headers={"Content-Type": "application/json"})
    t = client.get("/tickets", headers=H).json()["tickets"][0]
    assert t["statut"] == "ouvert" and t["occurrences"] == 2


def test_content_length_geant_413_pas_500(client):
    r = client.post("/signaler", content=b"{}", headers={"Content-Length": "9" * 5000,
                                                         "Content-Type": "application/json"})
    assert r.status_code in (400, 413)


def test_essais_de_cle_fausse_sont_limites(client, monkeypatch):
    monkeypatch.setattr(main, "_par_ip", signalement.LimiteDebit(15, 600))
    codes = [client.post("/signaler", content=json.dumps(dict(CORPS, cle="x" + str(i))),
                         headers={"Content-Type": "application/json"}).status_code for i in range(20)]
    assert 429 in codes and codes[0] == 403


def test_xff_ignore_sauf_proxy_confiant(client, monkeypatch):
    monkeypatch.setattr(main, "_par_ip", signalement.LimiteDebit(1, 600))
    h = {"Content-Type": "application/json"}
    a = client.post("/signaler", content=json.dumps(CORPS), headers=dict(h, **{"X-Forwarded-For": "1.1.1.1"}))
    b = client.post("/signaler", content=json.dumps(CORPS), headers=dict(h, **{"X-Forwarded-For": "2.2.2.2"}))
    assert (a.status_code, b.status_code) == (201, 429)  # en-tête forgeable ignoré par défaut
    monkeypatch.setenv("SUPPORT_PROXY_CONFIANT", "1")
    monkeypatch.setattr(main, "_par_ip", signalement.LimiteDebit(1, 600))
    a = client.post("/signaler", content=json.dumps(CORPS), headers=dict(h, **{"X-Forwarded-For": "9.9.9.9, 1.1.1.1"}))
    b = client.post("/signaler", content=json.dumps(CORPS), headers=dict(h, **{"X-Forwarded-For": "9.9.9.9, 2.2.2.2"}))
    assert (a.status_code, b.status_code) == (201, 201)  # seule la dernière entrée (proxy) compte


def test_limiteur_memoire_bornee():
    t = [0.0]
    lim = signalement.LimiteDebit(1, 1000, horloge=lambda: t[0], cles_max=10)
    for i in range(100):
        t[0] += 31
        lim.autoriser(f"k{i}")
    assert len(lim._v) <= 11
