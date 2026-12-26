"""Tests de l'historique persisté par interlocuteur (séparation + fenêtre bornée)."""
import conversations as C


def test_vide_au_depart():
    assert C.charger("telegram", "neuf") == []


def test_ajouter_et_charger():
    C.ajouter("telegram", "u1", "user", "salut")
    C.ajouter("telegram", "u1", "assistant", "bonjour")
    fil = C.charger("telegram", "u1")
    assert [m["role"] for m in fil] == ["user", "assistant"]
    assert fil[0]["content"] == "salut"


def test_separation_par_interlocuteur():
    C.ajouter("telegram", "a", "user", "A")
    C.ajouter("telegram", "b", "user", "B")
    assert C.charger("telegram", "a")[-1]["content"] == "A"
    assert C.charger("telegram", "b")[-1]["content"] == "B"


def test_fenetre_bornee(monkeypatch):
    monkeypatch.setenv("CONNEXION_HISTORIQUE_MAX", "4")
    for i in range(10):
        C.ajouter("telegram", "borne", "user", str(i))
    fil = C.charger("telegram", "borne")
    assert len(fil) == 4
    assert [m["content"] for m in fil] == ["6", "7", "8", "9"]


def test_effacer():
    C.ajouter("telegram", "z", "user", "x")
    C.effacer("telegram", "z")
    assert C.charger("telegram", "z") == []


def test_dans_une_entreprise_seuls_les_derniers_echanges_sont_relus(monkeypatch):
    for i in range(10):
        C.ajouter("telegram-e", "u", "user", str(i))
    fil = C.charger_recent("telegram-e", "u")
    assert [m["content"] for m in fil] == ["4", "5", "6", "7", "8", "9"]
    assert set(fil[0]) == {"role", "content"} == set(C.charger("telegram-e", "u")[0])


def test_apres_une_pause_rien_n_est_relu(monkeypatch):
    C.ajouter("telegram-p", "u", "assistant", "il n'y a pas de pôle Finance")
    plus_tard = C.time.time() + C.PAUSE_S + 1
    monkeypatch.setattr(C.time, "time", lambda: plus_tard)
    assert C.charger_recent("telegram-p", "u") == []
    assert len(C.charger("telegram-p", "u")) == 1  # conservé, seulement plus relu


def test_les_anciens_messages_sans_date_ne_sont_plus_relus():
    C.stockage.ecrire_json(C._nom("telegram-v", "u"), {"messages": [{"role": "user", "content": "vieux"}]})
    assert C.charger_recent("telegram-v", "u") == []
