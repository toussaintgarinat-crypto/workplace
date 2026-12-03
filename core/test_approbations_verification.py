"""S262 — le code d'un destructif est généré/envoyé/vérifié par la brique `verification`."""
import asyncio
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(__file__))

import approbations  # noqa: E402
import approbations_canal as canal  # noqa: E402
import verification_client as vc  # noqa: E402


@pytest.fixture(autouse=True)
def cfg(tmp_path, monkeypatch):
    monkeypatch.setattr(approbations, "DB", str(tmp_path / "a.db"))
    approbations.init_db()
    monkeypatch.setenv("VERIFICATION_URL", "http://v:6300")
    monkeypatch.setenv("APPROBATION_MAIL_DEST", "moi@example.com")

    async def poster(registre, chemin, corps):
        return {}
    monkeypatch.setattr(canal, "_poster", poster)


def _destructive():
    return approbations.creer("c", {}, "Supprimer X", "destructif")


def test_aucun_code_local_et_verif_id_memorise(monkeypatch):
    appels = []

    async def demander(d):
        appels.append(d["id"])
        return "v1"
    monkeypatch.setattr(vc, "demander", demander)
    a = _destructive()
    assert a["code"] is None
    asyncio.run(canal.notifier(object(), a))
    asyncio.run(canal.notifier(object(), a, relance=True))   # relance : pas de 2e code
    assert appels == [a["id"]] and approbations.lire(a["id"])["verif_id"] == "v1"


def test_code_bon_approuve_et_faux_compte_un_essai(monkeypatch):
    async def demander(d):
        return "v1"
    monkeypatch.setattr(vc, "demander", demander)
    monkeypatch.setattr(vc, "verifier", lambda vid, code: code == "123456")
    a = _destructive()
    asyncio.run(canal.notifier(object(), a))
    approbations.armer_saisie_code(a["id"], "tg:1", utilisateur="perso")
    r = approbations.valider_code_saisi("tg:1", "000000", utilisateur="perso")
    assert r["raison"] == "code_faux" and r["restants"] == 2
    r = approbations.valider_code_saisi("tg:1", "123456", utilisateur="perso")
    assert r["ok"] and approbations.lire(a["id"])["statut"] == "approuvee"


def test_brique_indisponible_fail_closed_sans_essai(monkeypatch):
    async def demander(d):
        return "v1"
    monkeypatch.setattr(vc, "demander", demander)
    monkeypatch.setattr(vc, "verifier", lambda vid, code: None)
    a = _destructive()
    asyncio.run(canal.notifier(object(), a))
    approbations.armer_saisie_code(a["id"], "tg:1", utilisateur="perso")
    r = approbations.valider_code_saisi("tg:1", "123456", utilisateur="perso")
    assert r["raison"] == "verification_indisponible" and not r["ok"]
    assert approbations.lire(a["id"])["statut"] == "en_attente"
    assert approbations.lire(a["id"])["essais"] == 0


def test_brique_hors_service_a_la_demande_rien_n_est_validable(monkeypatch):
    async def demander(d):
        return None
    monkeypatch.setattr(vc, "demander", demander)
    a = _destructive()
    asyncio.run(canal.notifier(object(), a))
    approbations.armer_saisie_code(a["id"], "tg:1", utilisateur="perso")
    r = approbations.valider_code_saisi("tg:1", "000000", utilisateur="perso")
    assert not r["ok"] and approbations.lire(a["id"])["statut"] == "en_attente"


def test_sans_url_comportement_historique(monkeypatch):
    monkeypatch.delenv("VERIFICATION_URL")
    assert _destructive()["code"]
