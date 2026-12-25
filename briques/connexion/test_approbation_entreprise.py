"""S289 — approuver sur le bot de l'entreprise, avec les contrôles du bot principal."""
import asyncio

import pytest

import adaptateurs as A
import correspondance as K
import main
import pont
from test_pont import FauxApprob, _Coeur

ID = "b2" * 16


class Bot(FauxApprob):
    def __init__(self, nom, entreprise=None, panne=False):
        super().__init__()
        self.nom, self.entreprise, self.panne = nom, entreprise, panne

    async def envoyer_boutons(self, dest, texte, boutons):
        if self.panne:
            raise RuntimeError("jamais ouvert")
        return await super().envoyer_boutons(dest, texte, boutons)


@pytest.fixture
def bots(monkeypatch):
    tg, dedie = Bot("telegram"), Bot("telegram-vA", "vA")
    monkeypatch.setattr(A, "bots_entreprises", lambda: {"telegram-vA": dedie})
    monkeypatch.setattr(A, "obtenir", lambda n: {"telegram": tg, "telegram-vA": dedie}.get(n))
    monkeypatch.setattr(K, "approbateurs_de", lambda _r, _u: ["42"])
    return tg, dedie


def notifier(sensibilite="donnees", entreprise="vA"):
    corps = main.NotifApprobation(id=ID, utilisateur="u", resume="r", sensibilite=sensibilite,
                                  entreprise=entreprise)
    return asyncio.run(main.approbation_notifier(corps, "cle"))["messages"]


def test_sur_le_bot_de_l_entreprise_puis_edite_par_lui(bots):
    tg, dedie = bots
    messages = notifier()
    assert dedie.boutons and not tg.boutons and messages[0]["bot"] == "telegram-vA"
    asyncio.run(main.approbation_mettre_a_jour(
        main.MajApprobation(messages=messages + [{"chat_id": "42", "message_id": 5}], texte="ok"), "cle"))
    assert len(dedie.editions) == 1 and len(tg.editions) == 1


@pytest.mark.parametrize("options", [{"sensibilite": "destructif"}, {"entreprise": None},
                                     {"entreprise": "vB"}])
def test_reste_sur_le_principal(bots, options):
    tg, dedie = bots
    notifier(**options)
    assert tg.boutons and not dedie.boutons


def test_repli_si_le_bot_dedie_ne_peut_pas_ecrire(bots):
    tg, dedie = bots
    dedie.panne = True
    (m,) = notifier()
    assert tg.boutons and "bot" not in m


def cliquer(from_id="42", chat_id=None, chat_type="private"):
    cb = A.Callback("telegram-vA", from_id, chat_id or from_id, chat_type, 7, "c", f"ap:{ID}:ok")
    return asyncio.run(pont.traiter_callback("telegram-vA", cb))


def test_approbateur_decide(bots, monkeypatch):
    coeur = _Coeur(monkeypatch)
    K.lier("telegram", "42", "moi@wp")
    K.definir_approbateur("telegram", "42", True)
    assert cliquer()["ok"]
    assert coeur.decisions == [(ID, "ok", "telegram:42")] and bots[1].editions


@pytest.mark.parametrize("clic", [{"from_id": "43"}, {"chat_type": "group"}, {"chat_id": "999"}])
def test_clic_refuse_sans_reponse(bots, monkeypatch, clic):
    coeur = _Coeur(monkeypatch)
    K.lier("telegram", "42", "moi@wp")
    K.definir_approbateur("telegram", "42", True)
    assert cliquer(**clic)["raison"] == "ignore"
    assert not coeur.appels and not bots[1].reponses_cb
