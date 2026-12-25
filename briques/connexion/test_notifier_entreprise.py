"""S289 — prévenir sur le bot de l'entreprise, sinon sur le principal."""
import asyncio

import adaptateurs as A
import correspondance as K
import main


class Bot(A.Adaptateur):
    def __init__(self, panne=False):
        self.panne, self.envoyes = panne, []

    def configure(self):
        return True

    async def envoyer(self, id_externe, texte):
        if self.panne:
            raise RuntimeError("chat jamais ouvert")
        self.envoyes.append((id_externe, texte))
        return True


def notifier(monkeypatch, principal, dedie):
    monkeypatch.setattr(A, "bots_entreprises", lambda: {"telegram-vA": dedie} if dedie else {})
    monkeypatch.setattr(A, "obtenir", lambda nom: principal)
    monkeypatch.setattr(K, "approbateurs", lambda _r: ["42"])
    return asyncio.run(main.entreprise_notifier(
        main.NotifEntreprise(entreprise="vA", texte="accepté"), "cle"))


def test_sur_le_bot_de_l_entreprise(monkeypatch):
    principal, dedie = Bot(), Bot()
    assert notifier(monkeypatch, principal, dedie) == {"envoyes": 1}
    assert dedie.envoyes == [("42", "accepté")] and not principal.envoyes


def test_repli_sur_le_principal(monkeypatch):
    for dedie in (None, Bot(panne=True)):
        principal = Bot()
        assert notifier(monkeypatch, principal, dedie) == {"envoyes": 1}
        assert principal.envoyes == [("42", "Espace clients — accepté")]


def test_personne_joignable(monkeypatch):
    assert notifier(monkeypatch, Bot(panne=True), None) == {"envoyes": 0}
