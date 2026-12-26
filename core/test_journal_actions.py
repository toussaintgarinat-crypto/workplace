"""S289 — ce qui a réellement été fait : relu par l'assistant, et annoncé après le bouton."""
import asyncio
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(__file__))

import approbations  # noqa: E402
import approbations_canal  # noqa: E402
import approbations_reprise  # noqa: E402
import outils  # noqa: E402

A = {"id": "vA", "nom": "YOPⁿ"}
RESUME = "[YOPⁿ] forge_budget_ajouter(label='Boulangerie', montant=12, pôle=Finance)"


@pytest.fixture(autouse=True)
def base_isolee(tmp_path, monkeypatch):
    monkeypatch.setattr(approbations, "DB", str(tmp_path / "a.db"))
    approbations.init_db()


def _demande(resume=RESUME, n=1, approuver=True):
    args = {"n": n, "_entreprise": A}
    d = approbations.creer("forge_budget_ajouter", args, resume, "reversible",
                           origine="conversation", utilisateur="alice")
    if approuver:
        assert approbations.approuver(d["id"], "tg:1", "telegram", utilisateur="alice")[0]
    return d["id"], args


def test_le_journal_ne_montre_que_cette_entreprise_et_dit_le_resultat():
    fait, args = _demande()
    approbations.consommer_id(fait, "forge_budget_ajouter", args, "reversible", "alice")
    _demande(n=2, approuver=False)
    _demande(resume="[Autre] forge_budget_ajouter(label='secret')", n=3)
    texte = approbations.journal_entreprise("YOPⁿ")
    assert "secret" not in texte and "[YOPⁿ]" not in texte
    assert "budget ajouter : label='Boulangerie', montant=12, pôle=Finance — exécutée" in texte
    assert "en attente du bouton" in texte
    assert approbations.journal_entreprise("Vide") == ""


@pytest.mark.parametrize("ok,resultat,debut", [
    (True, '{"ok": true}', "✅ Fait — budget ajouter"),
    (False, '{"ok": false, "message": "refusé par Forge"}', "❌ Échec — budget ajouter"),
])
def test_apres_le_bouton_le_resultat_est_annonce(monkeypatch, ok, resultat, debut):
    id_, _ = _demande()
    envois = []

    async def poster(registre, chemin, corps):
        envois.append((chemin, corps))
        return {}

    async def executer(nom, args, registre):
        approbations.consommer_id(id_, nom, dict(args), "reversible", "alice")
        args.pop("_entreprise", None)  # comme le vrai `executer`
        approbations.conclure(id_, ok, resultat)

    monkeypatch.setattr(approbations_canal, "_poster", poster)
    monkeypatch.setattr(outils, "executer", executer)
    monkeypatch.setattr(outils, "est_sensible", lambda nom, registre: "reversible")
    asyncio.run(approbations_reprise.reprendre(None, id_))
    ((chemin, corps),) = envois
    assert chemin == "/entreprise/notifier" and corps["entreprise"] == "vA"
    assert corps["texte"].startswith(debut)
    assert ok or "refusé par Forge" in corps["texte"]


def test_l_assistant_d_entreprise_recoit_le_journal():
    import assistant

    _demande(approuver=False)
    assert "en attente du bouton" in assistant.consignes_journal(A)
    assert assistant.consignes_journal({"id": "vB", "nom": "Vide"}) == ""
