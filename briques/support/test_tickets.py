import sqlite3

import pytest

from tickets import Tickets, empreinte_erreur


@pytest.fixture
def t(tmp_path):
    return Tickets(str(tmp_path / "support.db"))


def _enr(t, **kw):
    base = dict(app="calendrier-familial", source="glitchtip", source_id="7", titre="Timeout après 31s",
                culprit="api.agenda", niveau="error", occurrences=3, utilisateurs=2,
                premier_vu="2026-11-27T10:00:00Z", dernier_vu="2026-11-27T11:00:00Z")
    base.update(kw)
    return t.enregistrer(**base)


def test_empreinte_regroupe_les_variantes_numeriques():
    a = empreinte_erreur("app", "Timeout après 31s", "api.agenda")
    assert a == empreinte_erreur("app", "Timeout après 45s", "api.agenda")
    assert a != empreinte_erreur("app", "Timeout après 31s", "api.autre")
    assert a != empreinte_erreur("autre", "Timeout après 31s", "api.agenda")
    assert len(a) == 16


def test_empreinte_normalise_les_identifiants_hexa():
    assert empreinte_erreur("a", "user 3f2a9c1d0e4b not found") == empreinte_erreur("a", "user 9a8b7c6d5e4f not found")


def test_creation_puis_mise_a_jour_sans_doublon(t):
    tk, cree = _enr(t)
    assert cree and tk["statut"] == "ouvert" and tk["occurrences"] == 3
    tk2, cree2 = _enr(t, occurrences=10, utilisateurs=37, dernier_vu="2026-11-27T12:00:00Z")
    assert not cree2 and tk2["id"] == tk["id"]
    assert tk2["occurrences"] == 10 and tk2["utilisateurs"] == 37
    assert tk2["premier_vu"] == "2026-11-27T10:00:00Z" and tk2["dernier_vu"] == "2026-11-27T12:00:00Z"
    assert len(t.lister()) == 1


def test_deux_sources_meme_empreinte_se_regroupent(t):
    a, _ = _enr(t, source_id="7")
    b, cree = _enr(t, source="signalement", source_id="s1", titre="Timeout après 99s")
    assert not cree and b["id"] == a["id"]


def test_les_occurrences_ne_diminuent_jamais(t):
    _enr(t, occurrences=10, utilisateurs=5)
    tk, _ = _enr(t, occurrences=4, utilisateurs=2)
    assert tk["occurrences"] == 10 and tk["utilisateurs"] == 5


def test_filtres(t):
    _enr(t)
    _enr(t, app="autre", source_id="9", titre="Boum")
    assert len(t.lister(app="autre")) == 1 and len(t.lister(statut="clos")) == 0
    assert len(t.lister()) == 2


def test_lire_inconnu(t):
    assert t.lire(999) is None


def test_historique_trace_creation_et_mise_a_jour(t):
    tk, _ = _enr(t)
    _enr(t, occurrences=9)
    actions = [h["action"] for h in t.historique(tk["id"])]
    assert actions == ["cree", "mis_a_jour"]


def test_historique_est_append_only(t, tmp_path):
    tk, _ = _enr(t)
    con = sqlite3.connect(str(tmp_path / "support.db"))
    with pytest.raises(sqlite3.DatabaseError):
        con.execute("UPDATE historique SET action='x'")
    with pytest.raises(sqlite3.DatabaseError):
        con.execute("DELETE FROM historique")


def test_titre_et_culprit_sont_bornes(t):
    tk, _ = _enr(t, titre="x" * 5000, culprit="y" * 5000)
    assert len(tk["titre"]) <= 300 and len(tk["culprit"]) <= 300
