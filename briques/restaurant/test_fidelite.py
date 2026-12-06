"""S280 — fidélité : identifiant e-mail/tel vérifié par code, points sur paiement CARTE confirmé
uniquement, idempotence, récompense, export, effacement RGPD, isolation."""
import re

import pytest
from fastapi.testclient import TestClient

import fidelite_domaine as fd
import main
import rappels
import stockage
from test_rail import _resto_avec_table_commandee

client = TestClient(main.app)


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    main._LIMITES_VENTE.clear()
    monkeypatch.setattr(rappels, "mail_configure", lambda: True)
    monkeypatch.setattr(rappels, "sms_configure", lambda: False)
    yield


@pytest.fixture
def mails(monkeypatch):
    boite = []
    monkeypatch.setattr(rappels, "envoyer_mail", lambda v, s, c: boite.append((v, c)) or rappels.ENVOYE)
    return boite


def _resto(**cfg):
    h, code, rid = _resto_avec_table_commandee()
    base = {"actif": True, "points_par_euro": 1, "seuil_recompense": 10, "recompense": "Un café offert"}
    assert client.patch(f"/restaurants/{rid}/fidelite/config", headers=h, json={**base, **cfg}).status_code == 200
    return h, code, rid


def _inscrire(rid, mails, email="lea@example.com", nom="Léa"):
    r = client.post(f"/r/{rid}/fidelite/inscription", json={
        "canal": "email", "identifiant": email, "nom": nom, "accepte_donnees": True})
    assert r.status_code == 202, r.text
    code = re.search(r"\b(\d{6})\b", mails[-1][1]).group(1)
    v = client.post(f"/r/{rid}/fidelite/verifier", json={"canal": "email", "identifiant": email, "code": code})
    assert v.status_code == 200, v.text
    return v.json()["jeton"]


# ── Domaine pur ──────────────────────────────────────────────────────────────
def test_identifiants_et_points():
    assert fd.normaliser_identifiant("email", " Lea@Example.COM ") == "lea@example.com"
    assert fd.normaliser_identifiant("email", "pas-un-mail") is None
    assert fd.normaliser_identifiant("tel", "+33 6 12 34 56 78") == "+33612345678"
    assert fd.normaliser_identifiant("tel", "123") is None
    assert fd.normaliser_identifiant("sms", "x") is None
    assert fd.points_pour(2050, 1) == 20          # euros entiers, hors centimes
    assert fd.points_pour(-5, 3) == 0
    assert fd.normaliser_config({"points_par_euro": 9999})["points_par_euro"] == 100


# ── Inscription / vérification ───────────────────────────────────────────────
def test_consentement_obligatoire():
    _, _, rid = _resto()
    r = client.post(f"/r/{rid}/fidelite/inscription", json={"canal": "email", "identifiant": "a@b.fr"})
    assert r.status_code == 409


def test_programme_ferme():
    _, _, rid = _resto(actif=False)
    r = client.post(f"/r/{rid}/fidelite/inscription", json={
        "canal": "email", "identifiant": "a@b.fr", "accepte_donnees": True})
    assert r.status_code == 409


def test_code_non_envoye_ne_laisse_rien(monkeypatch):
    _, _, rid = _resto()
    monkeypatch.setattr(rappels, "envoyer_mail", lambda *a: rappels.ECHEC)
    r = client.post(f"/r/{rid}/fidelite/inscription", json={
        "canal": "email", "identifiant": "a@b.fr", "accepte_donnees": True})
    assert r.status_code == 503
    with stockage._conn() as c:
        assert c.execute("SELECT COUNT(*) FROM clients_fidelite WHERE restaurant_id=?", (rid,)).fetchone()[0] == 0


def test_canal_tel_indisponible_sans_sms():
    _, _, rid = _resto()
    assert client.get(f"/r/{rid}/fidelite").json()["canaux"] == {"email": True, "tel": False}
    r = client.post(f"/r/{rid}/fidelite/inscription", json={
        "canal": "tel", "identifiant": "0612345678", "accepte_donnees": True})
    assert r.status_code == 503


def test_code_faux_expire_et_usage_unique(mails):
    _, _, rid = _resto()
    client.post(f"/r/{rid}/fidelite/inscription", json={"canal": "email", "identifiant": "a@b.fr", "accepte_donnees": True})
    code = re.search(r"\b(\d{6})\b", mails[-1][1]).group(1)
    mauvais = "000000" if code != "000000" else "111111"
    assert client.post(f"/r/{rid}/fidelite/verifier", json={"canal": "email", "identifiant": "a@b.fr", "code": mauvais}).status_code == 403
    assert client.post(f"/r/{rid}/fidelite/verifier", json={"canal": "email", "identifiant": "a@b.fr", "code": code}).status_code == 200
    assert client.post(f"/r/{rid}/fidelite/verifier", json={"canal": "email", "identifiant": "a@b.fr", "code": code}).status_code == 403


def test_cinq_essais_max(mails):
    _, _, rid = _resto()
    client.post(f"/r/{rid}/fidelite/inscription", json={"canal": "email", "identifiant": "a@b.fr", "accepte_donnees": True})
    code = re.search(r"\b(\d{6})\b", mails[-1][1]).group(1)
    mauvais = "000000" if code != "000000" else "111111"
    for _ in range(5):
        client.post(f"/r/{rid}/fidelite/verifier", json={"canal": "email", "identifiant": "a@b.fr", "code": mauvais})
    # même le BON code est refusé après 5 échecs
    assert client.post(f"/r/{rid}/fidelite/verifier", json={"canal": "email", "identifiant": "a@b.fr", "code": code}).status_code == 403


def test_jeton_requis_et_cloisonne(mails):
    _, _, rid = _resto()
    _, _, autre = _resto()
    jeton = _inscrire(rid, mails)
    assert client.get(f"/r/{rid}/fidelite/moi").status_code == 401
    assert client.get(f"/r/{rid}/fidelite/moi", headers={"X-Fidelite": jeton}).status_code == 200
    assert client.get(f"/r/{autre}/fidelite/moi", headers={"X-Fidelite": jeton}).status_code == 401


# ── Crédit des points : seulement sur paiement CARTE confirmé ────────────────
def test_points_seulement_sur_paiement_carte_et_une_fois(mails):
    h, code, rid = _resto()
    t = stockage.table_par_code(code)
    jeton = _inscrire(rid, mails)
    H = {"X-Fidelite": jeton}
    # Rien de payé : 0 point.
    r = client.post(f"/r/{rid}/fidelite/crediter/table", headers=H, json={"code": code, "convive": "Marc"})
    assert r.status_code == 200 and r.json()["gagnes"] == 0
    # Espèces (non confirmé par le rail) : toujours 0.
    stockage.enregistrer_paiement(rid, t["id"], "Marc", "especes", mode="libre", montant_cents=500)
    assert client.post(f"/r/{rid}/fidelite/crediter/table", headers=H, json={"code": code, "convive": "Marc"}).json()["gagnes"] == 0
    # Carte : 15 € → 15 pts (pourboire exclu), une seule fois.
    stockage.enregistrer_paiement(rid, t["id"], "Marc", "rail", pourboire_cents=300, mode="libre", montant_cents=1500)
    r1 = client.post(f"/r/{rid}/fidelite/crediter/table", headers=H, json={"code": code, "convive": "Marc"}).json()
    assert r1["gagnes"] == 15 and r1["client"]["points"] == 15
    r2 = client.post(f"/r/{rid}/fidelite/crediter/table", headers=H, json={"code": code, "convive": "Marc"}).json()
    assert r2["gagnes"] == 0 and r2["client"]["points"] == 15


def test_credit_vente_non_payee_refuse(mails):
    _, _, rid = _resto()
    jeton = _inscrire(rid, mails)
    r = client.post(f"/r/{rid}/fidelite/crediter/vente", headers={"X-Fidelite": jeton}, json={"code_suivi": "inconnu"})
    assert r.status_code == 409


def test_table_d_un_autre_restaurant_refusee(mails):
    _, _, rid = _resto()
    _, code_autre, _ = _resto()
    jeton = _inscrire(rid, mails)
    r = client.post(f"/r/{rid}/fidelite/crediter/table", headers={"X-Fidelite": jeton},
                    json={"code": code_autre, "convive": "Marc"})
    assert r.status_code == 404


# ── Récompense, export, RGPD ─────────────────────────────────────────────────
def test_recompense_retire_les_points(mails):
    h, code, rid = _resto(seuil_recompense=10)
    t = stockage.table_par_code(code)
    jeton = _inscrire(rid, mails)
    cid = \
        client.get(f"/restaurants/{rid}/fidelite/clients", headers=h).json()["clients"][0]["id"]
    # Pas assez de points.
    assert client.post(f"/restaurants/{rid}/fidelite/clients/{cid}/recompense", headers=h).status_code == 409
    stockage.enregistrer_paiement(rid, t["id"], "Marc", "rail", mode="libre", montant_cents=1500)
    client.post(f"/r/{rid}/fidelite/crediter/table", headers={"X-Fidelite": jeton}, json={"code": code, "convive": "Marc"})
    r = client.post(f"/restaurants/{rid}/fidelite/clients/{cid}/recompense", headers=h)
    assert r.status_code == 200 and r.json()["points_retires"] == 10
    assert client.get(f"/r/{rid}/fidelite/moi", headers={"X-Fidelite": jeton}).json()["points"] == 5


def test_export_csv_neutralise_les_formules(mails):
    h, _, rid = _resto()
    _inscrire(rid, mails, nom="=CMD()")
    r = client.get(f"/restaurants/{rid}/fidelite/export", headers=h)
    assert r.status_code == 200 and "text/csv" in r.headers["content-type"]
    assert "lea@example.com" in r.text and "'=CMD()" in r.text and ",=CMD()" not in r.text


def test_isolation_back_office(mails):
    h, _, rid = _resto()
    h2, _, _ = _resto()
    _inscrire(rid, mails)
    assert client.get(f"/restaurants/{rid}/fidelite/clients", headers=h2).status_code in (403, 404)
    assert client.get(f"/restaurants/{rid}/fidelite/export", headers=h2).status_code in (403, 404)


def test_effacement_rgpd_client_et_pas_de_double_credit(mails):
    h, code, rid = _resto()
    t = stockage.table_par_code(code)
    jeton = _inscrire(rid, mails)
    stockage.enregistrer_paiement(rid, t["id"], "Marc", "rail", mode="libre", montant_cents=1000)
    client.post(f"/r/{rid}/fidelite/crediter/table", headers={"X-Fidelite": jeton}, json={"code": code, "convive": "Marc"})
    assert client.delete(f"/r/{rid}/fidelite/moi", headers={"X-Fidelite": jeton}).json()["efface"] is True
    assert client.get(f"/r/{rid}/fidelite/moi", headers={"X-Fidelite": jeton}).status_code == 401
    assert client.get(f"/restaurants/{rid}/fidelite/clients", headers=h).json()["clients"] == []
    # Ré-inscription : le même paiement NE recrédite PAS (la ref est conservée, sans donnée perso).
    jeton2 = _inscrire(rid, mails)
    r = client.post(f"/r/{rid}/fidelite/crediter/table", headers={"X-Fidelite": jeton2}, json={"code": code, "convive": "Marc"})
    assert r.json()["gagnes"] == 0


def test_effacement_par_le_restaurateur(mails):
    h, _, rid = _resto()
    _inscrire(rid, mails)
    cid = client.get(f"/restaurants/{rid}/fidelite/clients", headers=h).json()["clients"][0]["id"]
    assert client.delete(f"/restaurants/{rid}/fidelite/clients/{cid}", headers=h).status_code == 200
    assert client.get(f"/restaurants/{rid}/fidelite/clients", headers=h).json()["clients"] == []
