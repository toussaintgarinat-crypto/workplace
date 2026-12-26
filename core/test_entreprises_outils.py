"""S287 — porte fermée : dans une entreprise, seuls les outils cloisonnables sont offerts et exécutés."""
import asyncio
import json
import os
import sys

os.environ.setdefault("VAULT_SECRET", "test-secret-0123456789")
os.environ.setdefault("GATEWAY_KEY", "test")
sys.path.insert(0, os.path.dirname(__file__))

import pytest  # noqa: E402

import approbations  # noqa: E402
import approbations_reprise  # noqa: E402
import assistant  # noqa: E402
import entreprises  # noqa: E402
import outils  # noqa: E402
from test_outils_dynamiques import _Registre  # noqa: E402

A = {"id": "vA", "nom": "A"}
REFUS = "Tu es dans A, change d'entreprise."


def registre():
    def cap(nom, chemin="/x", **kw):
        return {"nom": nom, "description": nom, "methode": "GET", "chemin": chemin, "params": {}, **kw}
    return _Registre({
        "forge": {"nom": "forge", "port": 5700, "capacites": [
            cap("forge_factures_lister", "/facturation", entreprise="venture_id"),
            cap("forge_facture_lire", "/facturation/{id}", entreprise=True),
            cap("forge_facture_supprimer", "/facturation/{id}", methode="DELETE", action=True,
                sensibilite="donnees", entreprise=True),
            cap("forge_kb_lister", "/kb")]},
        "mail": {"nom": "mail", "port": 6030, "capacites": [cap("mail_lister")]},
        "recherche": {"nom": "recherche", "port": 6040, "capacites": [cap("recherche_web")]},
    })


@pytest.fixture
def sorties(monkeypatch, tmp_path):
    """Capture ce que le Cœur enverrait aux briques."""
    appels = []

    async def faux(nom, args, registre):
        appels.append({"nom": nom, "args": dict(args), "active": entreprises.ACTIVE.get()})
        return json.dumps({"ok": True})

    monkeypatch.setattr(outils, "_executer", faux)
    monkeypatch.setattr(approbations, "DB", str(tmp_path / "appr.db"))
    approbations.init_db()
    return appels


def dans(entreprise, coro_fn):
    async def run():
        jeton = entreprises.ACTIVE.set(entreprise)
        try:
            return await coro_fn()
        finally:
            entreprises.ACTIVE.reset(jeton)
    return asyncio.run(run())


def executer(entreprise, nom, args=None):
    return dans(entreprise, lambda: outils.executer(nom, args or {}, registre()))


def test_liste_presentee_ne_contient_que_l_autorise():
    noms = {s["function"]["name"] for s in entreprises.filtrer_specs(
        outils.outils_pour(registre()), registre())}
    assert noms == {"forge_factures_lister", "forge_facture_lire", "forge_facture_supprimer", "recherche_web"}


@pytest.mark.parametrize("nom", ["mail_lister", "forge_kb_lister", "memoire_rappeler", "inconnu"])
def test_hors_liste_refuse_dans_une_entreprise(sorties, nom):
    assert REFUS in executer(A, nom)
    assert sorties == []


def test_general_inchange(sorties):
    executer(None, "mail_lister")
    executer(None, "forge_factures_lister")
    assert [a["args"] for a in sorties] == [{}, {}]


def test_venture_id_injecte(sorties):
    executer(A, "forge_factures_lister", {"statut": "payée"})
    assert sorties[0]["args"] == {"statut": "payée", "venture_id": "vA"}


def test_venture_id_different_refuse(sorties):
    assert REFUS in executer(A, "forge_factures_lister", {"venture_id": "vB"})
    assert sorties == []


def test_entreprise_forgee_par_le_modele_ignoree(sorties):
    executer(None, "forge_factures_lister", {"_entreprise": {"id": "vB", "nom": "B"}})
    executer(A, "forge_factures_lister", {"_entreprise": {"id": "vB", "nom": "B"}})
    assert [a["active"] and a["active"]["id"] for a in sorties] == [None, "vA"]
    assert all("_entreprise" not in a["args"] for a in sorties)


def _demander_et_approuver(sorties):
    message = executer(A, "forge_facture_supprimer", {"id": "f1"})
    assert "approbation" in message and sorties == []
    demande = approbations.en_attente()[0]
    assert demande["resume"].startswith("[A] ")
    ok, raison = approbations.approuver(demande["id"], "h", "test", utilisateur=demande["utilisateur"])
    assert ok, raison
    return demande


def test_approbation_rejouee_reste_dans_l_entreprise(sorties):
    demande = _demander_et_approuver(sorties)

    async def rejouer():
        with approbations.avec_reprise(demande["id"]):
            return await outils.executer("forge_facture_supprimer",
                                         approbations.args_de(demande["id"]), registre())

    asyncio.run(rejouer())   # aucun contexte d'entreprise au moment de la reprise
    assert sorties[0]["active"] == A
    assert "_entreprise" not in sorties[0]["args"]


def test_approbation_de_a_ne_sert_pas_en_general(sorties):
    _demander_et_approuver(sorties)
    assert "approbation" in executer(None, "forge_facture_supprimer", {"id": "f1"})
    assert sorties == []


def test_pas_de_souvenirs_en_entreprise():
    assert dans(A, lambda: _aller(assistant.consignes_entreprise())).startswith("Tu travailles dans l'entreprise « A »")
    assert dans(None, lambda: _aller(assistant.consignes_entreprise())) == ""


async def _aller(v):
    return v


def test_une_confirmation_nomme_l_entreprise(sorties, monkeypatch):
    async def demande(nom, args, registre):
        return json.dumps({"confirmation_requise": True, "message": "Pas encore exécutée."})

    monkeypatch.setattr(outils, "_executer", demande)
    assert json.loads(executer(A, "forge_factures_lister"))["message"].startswith("[A] ")
    assert json.loads(executer(None, "forge_factures_lister"))["message"] == "Pas encore exécutée."


def test_consignes_disent_ce_qui_est_ouvert():
    texte = dans(A, lambda: _aller(assistant.consignes_entreprise()))
    assert "rien d'autre" in texte and "ne propose jamais de créer" in texte


def _registre_devis():
    return _Registre({"forge": {"nom": "forge", "port": 5700, "capacites": [
        {"nom": "forge_facture_creer", "description": "d", "methode": "POST", "chemin": "/facturation",
         "params": {}, "action": True, "entreprise": "venture_id"}]}})


def _creer_devis(entreprise, lignes):
    return dans(entreprise, lambda: outils.executer(
        "forge_facture_creer", {"type": "devis", "lignes": lignes}, _registre_devis()))


def test_en_entreprise_une_action_passe_par_un_bouton(sorties):
    reponse = _creer_devis(A, [{"description": "x", "prix": 100}])
    assert "approbation" in reponse and sorties == []
    assert approbations.en_attente()[0]["capacite"] == "forge_facture_creer"


def test_un_devis_sans_ligne_est_refuse_avant_tout_bouton(sorties):
    assert "ligne" in _creer_devis(A, [])
    assert sorties == [] and approbations.en_attente() == []


def test_le_bouton_approuve_cree_vraiment_le_devis(sorties):
    """Essai réel : bouton approuvé, puis « capacité plus sensible/introuvable, abandon »."""
    _creer_devis(A, [{"description": "x", "prix": 100}])
    demande = approbations.en_attente()[0]
    approbations.approuver(demande["id"], "h", "test", utilisateur=demande["utilisateur"])
    assert asyncio.run(approbations_reprise.reprendre(_registre_devis(), demande["id"])) == "executee"
    assert [a["nom"] for a in sorties] == ["forge_facture_creer"]


def test_le_journal_des_actions_precede_la_demande():
    """Placé en tête, le modèle l'ignorait et redemandait un bouton déjà approuvé."""
    historique = [{"role": "system", "content": "s"}, {"role": "user", "content": "1"},
                  {"role": "assistant", "content": "r"}, {"role": "user", "content": "envoie le PDF"}]
    assistant.placer_journal(historique, "journal")
    assert [m["content"] for m in historique[-2:]] == ["journal", "envoie le PDF"]
