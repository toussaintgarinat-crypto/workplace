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


def test_en_entreprise_toutes_mes_demandes_et_les_derniers_echanges():
    for i in range(30):
        C.ajouter("telegram-e", "u", "user", f"demande {i}")
        C.ajouter("telegram-e", "u", "assistant", f"reponse {i}")
    note, *recents = C.charger_entreprise("telegram-e", "u")
    assert [m["content"] for m in recents][-2:] == ["demande 29", "reponse 29"] and len(recents) == 6
    assert set(recents[0]) == {"role", "content"} and note["role"] == "system"
    assert "demande 0\n" in note["content"] and "demande 26" in note["content"]
    assert "reponse" not in note["content"]  # mes anciennes réponses ne sont pas recopiées
    assert len(C.charger("telegram-e", "u")) == 40  # les autres surfaces ne changent pas


def test_apres_une_pause_seules_les_demandes_restent(monkeypatch):
    C.ajouter("telegram-p", "u", "user", "le devis de Léa")
    C.ajouter("telegram-p", "u", "assistant", "il n'y a pas de pôle Finance")
    plus_tard = C.time.time() + C.PAUSE_S + 1
    monkeypatch.setattr(C.time, "time", lambda: plus_tard)
    (note,) = C.charger_entreprise("telegram-p", "u")
    assert "le devis de Léa" in note["content"] and "Finance" not in note["content"].split("\n- ")[1]


def test_sans_historique_rien():
    assert C.charger_entreprise("telegram-n", "u") == []
