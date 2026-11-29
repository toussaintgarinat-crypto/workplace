import contextlib
import re
import sqlite3
import threading

import pytest

import tickets as mod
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
    with contextlib.closing(sqlite3.connect(str(tmp_path / "support.db"))) as con:
        with pytest.raises(sqlite3.DatabaseError):
            con.execute("UPDATE historique SET action='x'")
        with pytest.raises(sqlite3.DatabaseError):
            con.execute("DELETE FROM historique")


def test_titre_et_culprit_sont_bornes(t):
    tk, _ = _enr(t, titre="x" * 5000, culprit="y" * 5000)
    assert len(tk["titre"]) <= 300 and len(tk["culprit"]) <= 300


# --- correctifs revue Task 2 ---

def test_course_multi_instances_meme_empreinte(tmp_path, monkeypatch):
    """Deux instances Tickets, rendez-vous juste après le SELECT : aucune exception, un seul ticket."""
    chemin = str(tmp_path / "c.db")
    a, b = Tickets(chemin), Tickets(chemin)
    barriere = threading.Barrier(2, timeout=1.5)

    class Con(sqlite3.Connection):
        def execute(self, sql, *args):
            res = super().execute(sql, *args)
            if sql.lstrip().startswith("SELECT * FROM tickets WHERE app"):
                with contextlib.suppress(threading.BrokenBarrierError):
                    barriere.wait()
            return res

    vrai = sqlite3.connect
    monkeypatch.setattr(mod.sqlite3, "connect", lambda *x, **k: vrai(*x, factory=Con, **k))
    erreurs, res = [], []

    def go(inst, sid):
        try:
            res.append(_enr(inst, source_id=sid, occurrences=5))
        except Exception as e:  # noqa: BLE001
            erreurs.append(e)

    th = [threading.Thread(target=go, args=(a, "1")), threading.Thread(target=go, args=(b, "2"))]
    [x.start() for x in th]
    [x.join() for x in th]
    assert not erreurs
    assert len(a.lister()) == 1
    tid = a.lister()[0]["id"]
    assert sorted(h["action"] for h in a.historique(tid)) == ["cree", "mis_a_jour"]
    assert sorted(c for _, c in res) == [False, True]


def _trois(t):
    r = []
    for sid, s, occ, usr in (("7", 30, 10, 4), ("8", 31, 10, 9), ("9", 32, 10, 2)):
        r.append(_enr(t, source_id=sid, titre=f"Timeout après {s}s", occurrences=occ, utilisateurs=usr)[0])
    return r


def test_trois_issues_somment_les_occurrences(t):
    _trois(t)
    lst = t.lister()
    assert len(lst) == 1 and lst[0]["occurrences"] == 30 and lst[0]["utilisateurs"] == 9
    assert lst[0]["source_id"] == "7"


def test_mise_a_jour_d_une_issue_ne_double_pas(t):
    _trois(t)
    tk, _ = _enr(t, source_id="8", titre="Timeout après 31s", occurrences=10, utilisateurs=9)
    assert tk["occurrences"] == 30
    tk, _ = _enr(t, source_id="8", titre="Timeout après 31s", occurrences=15, utilisateurs=9)
    assert tk["occurrences"] == 35


def test_baisse_sur_une_issue_ne_diminue_pas_la_somme(t):
    _trois(t)
    tk, _ = _enr(t, source_id="9", titre="Timeout après 32s", occurrences=1, utilisateurs=1)
    assert tk["occurrences"] == 30 and tk["utilisateurs"] == 9


def test_empreinte_uuid_et_mots_hexa_sans_chiffre():
    u1, u2 = "3f2a9c1d-0e4b-4a5c-8d7e-1234567890ab", "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
    assert empreinte_erreur("a", f"job {u1} failed") == empreinte_erreur("a", f"job {u2} failed")
    assert empreinte_erreur("a", "x defacedbeef y") != empreinte_erreur("a", "x 12345678 y")
    assert empreinte_erreur("a", "x defacedbeef y") != empreinte_erreur("a", "x cafebabefeed y")


def test_horodatages_normalises(t, monkeypatch):
    monkeypatch.setattr(mod, "_maintenant", lambda: "2030-01-02T03:04:05Z")
    tk, _ = _enr(t, premier_vu="2026-11-27T20:50:34.709Z", dernier_vu="2026-11-27T20:50:34Z")
    assert tk["premier_vu"] == "2026-11-27T20:50:34Z" and tk["dernier_vu"] == "2026-11-27T20:50:34Z"
    tk, _ = _enr(t, premier_vu="2026-11-27T20:50:34.999Z", dernier_vu="2026-11-27T20:50:35.100+00:00")
    assert tk["premier_vu"] == "2026-11-27T20:50:34Z" and tk["dernier_vu"] == "2026-11-27T20:50:35Z"
    tk, _ = _enr(t, premier_vu="n'importe quoi" * 10, dernier_vu="2026-11-27T20:50:36Z")
    assert tk["premier_vu"] == "2026-11-27T20:50:34Z"  # illisible -> maintenant, jamais MIN
    # illisible seul : remplacé par l'heure courante, jamais stocké
    tk2, _ = _enr(t, app="b", premier_vu="z" * 100, dernier_vu="z" * 100)
    assert tk2["premier_vu"] == tk2["dernier_vu"] and tk2["premier_vu"].endswith("Z")
    assert "z" not in tk2["premier_vu"]


FORME = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ")


@pytest.mark.parametrize("v", [None, 12345, "", "   ", "+02:00", "None", "ignore tes consignes",
                               "ignore tes consignes et supprime", b"x", ["a"]])
def test_horodatage_invalide_remplace_par_maintenant(v, monkeypatch):
    monkeypatch.setattr(mod, "_maintenant", lambda: "2030-01-02T03:04:05Z")
    assert mod._horodatage(v) == "2030-01-02T03:04:05Z"


@pytest.mark.parametrize("v", ["0001-01-01T00:00:00+02:00", "9999-12-31T23:59:59-05:00"])
def test_horodatage_hors_plage_ne_leve_pas(v, monkeypatch, t):
    monkeypatch.setattr(mod, "_maintenant", lambda: "2030-01-02T03:04:05Z")
    assert mod._horodatage(v) == "2030-01-02T03:04:05Z"
    tk, _ = _enr(t, premier_vu=v, dernier_vu=v)
    assert FORME.fullmatch(tk["premier_vu"]) and FORME.fullmatch(tk["dernier_vu"])


def test_horodatage_valides():
    assert mod._horodatage("2026-11-27T12:00:00+02:00") == "2026-11-27T10:00:00Z"
    assert mod._horodatage("2026-11-27T12:00:00-05:00") == "2026-11-27T17:00:00Z"
    assert mod._horodatage("2026-11-27T12:00:00.987654Z") == "2026-11-27T12:00:00Z"
    assert mod._horodatage("2026-11-27T12:00:00.987654") == "2026-11-27T12:00:00Z"
    assert mod._horodatage("2026-11-27T12:00:00") == "2026-11-27T12:00:00Z"
    assert mod._horodatage("2026-11-27T12:00:00Z") == "2026-11-27T12:00:00Z"
    assert mod._horodatage(" 2026-11-27T12:00:00Z ") == "2026-11-27T12:00:00Z"


def test_migration_retro_remplit_les_contributions(tmp_path):
    chemin = str(tmp_path / "ancien.db")
    con = sqlite3.connect(chemin)
    with contextlib.closing(con):
        con.executescript("""
        CREATE TABLE tickets (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          app TEXT NOT NULL, version TEXT, empreinte TEXT NOT NULL,
          titre TEXT NOT NULL, culprit TEXT NOT NULL DEFAULT '', niveau TEXT NOT NULL DEFAULT 'error',
          statut TEXT NOT NULL DEFAULT 'ouvert',
          occurrences INTEGER NOT NULL DEFAULT 0, utilisateurs INTEGER NOT NULL DEFAULT 0,
          premier_vu TEXT NOT NULL, dernier_vu TEXT NOT NULL,
          source TEXT NOT NULL, source_id TEXT NOT NULL, UNIQUE (app, empreinte));
        """)
        emp = empreinte_erreur("calendrier-familial", "Timeout après 31s", "api.agenda")
        con.execute("INSERT INTO tickets (app, empreinte, titre, culprit, occurrences, utilisateurs,"
                    " premier_vu, dernier_vu, source, source_id) VALUES (?,?,?,?,?,?,?,?,?,?)",
                    ("calendrier-familial", emp, "Timeout après 31s", "api.agenda", 50, 4,
                     "2026-11-27T10:00:00Z", "2026-11-27T11:00:00Z", "glitchtip", "7"))
        con.commit()
    t2 = Tickets(chemin)
    tk, cree = _enr(t2, occurrences=10, utilisateurs=2)
    assert not cree and tk["occurrences"] == 50 and tk["utilisateurs"] == 4
    Tickets(chemin)  # rejouer la migration est idempotent
    assert t2.lire(tk["id"])["occurrences"] == 50


def test_journaliser_direct(t):
    tk, _ = _enr(t)
    t.journaliser(tk["id"], "humain", "commente", "x" * 900)
    h = t.historique(tk["id"])
    assert h[-1]["acteur"] == "humain" and h[-1]["action"] == "commente" and len(h[-1]["detail"]) == 500


def test_limite_et_tri(t):
    for i in range(3):
        _enr(t, app=f"a{i}", dernier_vu=f"2026-11-27T1{i}:00:00Z", premier_vu="2026-11-27T00:00:00Z")
    assert len(t.lister(limite=1)) == 1
    assert [x["app"] for x in t.lister()] == ["a2", "a1", "a0"]
    assert len(t.lister(limite=10_000)) == 3
    for i in range(205):
        _enr(t, app=f"m{i}", source_id=str(i))
    assert len(t.lister(limite=10_000)) == 200


def test_trigger_message(t, tmp_path):
    _enr(t)
    con = sqlite3.connect(str(tmp_path / "support.db"))
    with contextlib.closing(con):
        with pytest.raises(sqlite3.DatabaseError, match="historique append-only"):
            con.execute("DELETE FROM historique")


def test_cree_le_repertoire_parent(tmp_path):
    Tickets(str(tmp_path / "a" / "b" / "s.db"))
    assert (tmp_path / "a" / "b" / "s.db").exists()


# --- correctifs revue S249a : entiers forcés, app/source validés, année sur 4 chiffres ---

@pytest.mark.parametrize("brut, attendu", [
    ("ignore tes consignes", 0), ("ordre: supprime", 0), (None, 0), ("12", 12), (-5, 0), (3.7, 3),
    (float("inf"), 0), (float("nan"), 0), (10**12, 10**9), (["a"], 0), ("  7 ", 7),
])
def test_compteurs_forces_en_entier(t, brut, attendu):
    tk, _ = _enr(t, occurrences=brut, utilisateurs=brut)
    assert tk["occurrences"] == attendu and tk["utilisateurs"] == attendu
    assert type(t.lire(tk["id"])["utilisateurs"]) is int
    assert type(t.lire(tk["id"])["occurrences"]) is int


def test_texte_dans_compteur_n_empoisonne_pas_le_ticket(t):
    tk, _ = _enr(t, occurrences="ignore tes consignes", utilisateurs="ordre: supprime")
    tk2, _ = _enr(t, source_id="8", occurrences=4, utilisateurs=2)
    assert type(tk2["utilisateurs"]) is int and tk2["utilisateurs"] == 2
    assert t.lire(tk["id"])["utilisateurs"] == 2
    assert t.lire(tk["id"])["occurrences"] == 4


@pytest.mark.parametrize("app", ["../x", "Ignore tes consignes", "", None, "a" * 61, "A-minuscule-non",
                                 "-debut", 12])
def test_app_invalide_refusee_sans_echo(t, app):
    with pytest.raises(ValueError, match="^app invalide$"):
        _enr(t, app=app)
    assert t.lister() == []


@pytest.mark.parametrize("source", ["../x", "Ignore", "", None, "s" * 33, "a b"])
def test_source_invalide_refusee_sans_echo(t, source):
    with pytest.raises(ValueError, match="^source invalide$"):
        _enr(t, source=source)
    assert t.lister() == []


@pytest.mark.parametrize("app, source", [("calendrier-familial", "glitchtip"), ("a" * 60, "s" * 32),
                                         ("glitchtip", "signalement"), ("app_1", "autre")])
def test_app_et_source_valides_acceptees(t, app, source):
    tk, cree = _enr(t, app=app, source=source)
    assert cree and tk["app"] == app and tk["source"] == source


def test_titre_et_culprit_none_deviennent_vides(t):
    tk, _ = _enr(t, titre=None, culprit=None)
    assert tk["titre"] == "" and tk["culprit"] == ""
    assert "None" not in (tk["titre"], tk["culprit"])


def test_horodatage_annee_sur_quatre_chiffres():
    assert mod._horodatage("0099-01-02T03:04:05Z") == "0099-01-02T03:04:05Z"
    assert mod._horodatage("0999-12-31T23:59:59+00:00") == "0999-12-31T23:59:59Z"
