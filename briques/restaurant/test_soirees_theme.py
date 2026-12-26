"""S292 — soirées à thème entre tables."""
import uuid
from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient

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
