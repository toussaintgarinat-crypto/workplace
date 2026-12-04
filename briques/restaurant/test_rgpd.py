"""S273 — RGPD : anonymisation des ventes terminées après N jours (nom, téléphone, adresse)."""
from datetime import datetime, timedelta, timezone

import stockage
import vente_distance as vd
from test_livraison import _commander, _config, _monde, client  # noqa: F401  (fixtures autouse)
from test_livraison import _geocodage  # noqa: F401


def _vieillir(vente_code, jours):
    ancien = (datetime.now(timezone.utc) - timedelta(days=jours)).isoformat()
    with stockage._conn() as c:
        c.execute("UPDATE ventes SET maj_le=? WHERE code_suivi=?", (ancien, vente_code))


def _vente(h, resto, burger, statut_final="terminee"):
    d = _commander(resto, [(burger["id"], 1)], mode="livraison", adresse="proche",
                   nom="Camille Secret", notes="code 4521").json()
    vid = client.get(f"/restaurants/{resto}/ventes", headers=h).json()["ventes"][0]["id"]
    for st in ("prete", "en_livraison", statut_final):
        client.post(f"/restaurants/{resto}/ventes/{vid}/statut", headers=h, json={"statut": st})
    return d["code_suivi"]


def _ligne(code):
    with stockage._conn() as c:
        v = c.execute("SELECT * FROM ventes WHERE code_suivi=?", (code,)).fetchone()
        cmds = c.execute("SELECT convive FROM commandes WHERE vente_id=?", (v["id"],)).fetchall()
    return v, [x["convive"] for x in cmds]


def test_normalisation_retention():
    assert vd.normaliser_config({})["retention_jours"] == 30
    assert vd.normaliser_config({"retention_jours": 7})["retention_jours"] == 7
    assert vd.normaliser_config({"retention_jours": 0})["retention_jours"] == 1      # borne basse
    assert vd.normaliser_config({"retention_jours": 99999})["retention_jours"] == 3650
    assert vd.normaliser_config({"retention_jours": "x"})["retention_jours"] == 30


def test_vente_terminee_ancienne_est_anonymisee_mais_garde_les_montants():
    h, resto, burger, _ = _monde()
    code = _vente(h, resto, burger)
    v0, _ = _ligne(code)
    assert v0["client_tel"] and v0["adresse"]
    _vieillir(code, 31)
    client.get(f"/restaurants/{resto}/ventes?toutes=true", headers=h)       # déclenche la purge
    v, convives = _ligne(code)
    assert v["client_nom"] == "" and v["client_tel"] == "" and v["adresse"] == ""
    assert v["notes"] == "" and v["lat"] is None and v["lon"] is None
    assert convives and all("Camille" not in c for c in convives)
    assert v["total_cents"] == v0["total_cents"] and v["statut"] == "terminee"   # compta intacte


def test_vente_recente_ou_en_cours_n_est_pas_touchee():
    h, resto, burger, _ = _monde()
    recente = _vente(h, resto, burger)
    en_cours = _commander(resto, [(burger["id"], 1)], nom="Pierre Actif").json()["code_suivi"]
    _vieillir(en_cours, 90)                                    # vieille mais pas terminée
    client.get(f"/restaurants/{resto}/ventes?toutes=true", headers=h)
    assert _ligne(recente)[0]["client_tel"] != ""
    assert _ligne(en_cours)[0]["client_nom"] == "Pierre Actif"


def test_retention_reglable_et_cloisonnee():
    h1, r1, burger1, _ = _monde()
    h2, r2, burger2, _ = _monde()
    _config(h1, r1, retention_jours=5)
    c1, c2 = _vente(h1, r1, burger1), _vente(h2, r2, burger2)
    _vieillir(c1, 6)
    _vieillir(c2, 6)                                            # r2 : défaut 30 j → conservée
    client.get(f"/restaurants/{r1}/ventes?toutes=true", headers=h1)
    client.get(f"/restaurants/{r2}/ventes?toutes=true", headers=h2)
    assert _ligne(c1)[0]["client_tel"] == ""
    assert _ligne(c2)[0]["client_tel"] != ""
