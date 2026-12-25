import asyncio
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))

import approbations  # noqa: E402
import approbations_canal as canal  # noqa: E402


def _d(**kw):
    base = {"id": "a" * 32, "capacite": "app_reset", "resume": "app_reset(app='crm')",
            "sensibilite": "destructif", "statut": "en_attente", "code": "424242",
            "prerequis": {}, "expire_a": 1.0, "decide_par": None, "utilisateur": "perso"}
    base.update(kw)
    return base


def test_la_charge_ne_contient_jamais_le_code():
    charge = canal.charge_notification(_d())
    assert "code" not in charge and "424242" not in str(charge)


def test_prerequis_non_reunis_pas_de_bouton():
    assert canal.charge_notification(_d(prerequis={"sauvegarde": False}))["prerequis_ok"] is False
    assert canal.charge_notification(_d(prerequis={"sauvegarde": True}))["prerequis_ok"] is True
    assert canal.charge_notification(_d(prerequis={}))["prerequis_ok"] is True


def test_texte_final_par_statut():
    assert "✅" in canal.texte_final(_d(statut="approuvee"))
    assert "❌" in canal.texte_final(_d(statut="refusee"))
    assert "⌛" in canal.texte_final(_d(statut="expiree"))
    assert "424242" not in canal.texte_final(_d(statut="approuvee"))


def test_notifier_ne_leve_jamais_et_stocke_les_messages(monkeypatch, tmp_path):
    monkeypatch.setattr(approbations, "DB", str(tmp_path / "a.db"))
    approbations.init_db()
    a = approbations.creer("c", {}, "r", "reversible")
    # injecter un faux transport : voir approbations_canal._poster (à rendre monkeypatchable)
    async def faux_poster(registre, chemin, corps):
        return {"messages": [{"chat_id": "42", "message_id": 9}]}
    monkeypatch.setattr(canal, "_poster", faux_poster)
    asyncio.run(canal.notifier(object(), a))
    assert approbations.lire(a["id"])["messages"] == [{"chat_id": "42", "message_id": 9}]


def test_brique_injoignable_ne_leve_pas(monkeypatch):
    async def casse(registre, chemin, corps):
        raise RuntimeError("down")
    monkeypatch.setattr(canal, "_poster", casse)
    asyncio.run(canal.notifier(object(), _d()))          # ne doit pas lever
    asyncio.run(canal.mettre_a_jour(
        object(), _d(statut="approuvee", messages=[{"chat_id": "1", "message_id": 2}])))


_M = [{"chat_id": "1", "message_id": 2}]


def test_mettre_a_jour_poste_le_texte_final(monkeypatch):
    appels = []

    async def faux(registre, chemin, corps):
        appels.append((chemin, corps))
        return {}
    monkeypatch.setattr(canal, "_poster", faux)
    asyncio.run(canal.mettre_a_jour(object(), _d(statut="approuvee", messages=_M)))
    assert len(appels) == 1
    chemin, corps = appels[0]
    assert chemin == "/approbation/mettre_a_jour"
    assert corps["messages"] == _M and "✅" in corps["texte"]


def test_mettre_a_jour_ne_leve_pas_si_poster_echoue(monkeypatch):
    async def casse(registre, chemin, corps):
        raise RuntimeError("down")
    monkeypatch.setattr(canal, "_poster", casse)
    asyncio.run(canal.mettre_a_jour(object(), _d(statut="approuvee", messages=_M)))


def test_mettre_a_jour_rien_si_en_attente_ou_sans_messages(monkeypatch):
    appels = []

    async def faux(registre, chemin, corps):
        appels.append(1)
        return {}
    monkeypatch.setattr(canal, "_poster", faux)
    asyncio.run(canal.mettre_a_jour(object(), _d(statut="en_attente", messages=_M)))
    asyncio.run(canal.mettre_a_jour(object(), _d(statut="approuvee", messages=[])))
    asyncio.run(canal.mettre_a_jour(object(), _d(statut="approuvee")))
    assert appels == []


def test_charge_relance():
    assert canal.charge_notification(_d(), relance=True)["relance"] is True
    assert canal.charge_notification(_d())["relance"] is False


def _notif_avec(monkeypatch, tmp_path, rep, a=None):
    monkeypatch.setattr(approbations, "DB", str(tmp_path / "a.db"))
    approbations.init_db()
    a = a or approbations.creer("c", {}, "r", "reversible")

    async def faux(registre, chemin, corps):
        return rep
    monkeypatch.setattr(canal, "_poster", faux)
    return a


def test_notifier_formes_bizarres_ne_stocke_rien(monkeypatch, tmp_path):
    for rep in (None, [], ["x"], {"messages": "x"}, {"messages": [1, "a"]},
                {"messages": [{"chat_id": "1"}]}, {"messages": [{"message_id": 3}]}):
        a = _notif_avec(monkeypatch, tmp_path, rep)
        asyncio.run(canal.notifier(object(), a))
        assert not approbations.lire(a["id"])["messages"], rep


def test_notifier_ne_garde_que_les_messages_valides(monkeypatch, tmp_path):
    rep = {"messages": [{"chat_id": "1", "message_id": 2, "x": 1}, {"chat_id": "1"}, "z"]}
    a = _notif_avec(monkeypatch, tmp_path, rep)
    asyncio.run(canal.notifier(object(), a))
    assert approbations.lire(a["id"])["messages"] == [{"chat_id": "1", "message_id": 2}]


def test_relance_fusionne_sans_doublon(monkeypatch, tmp_path):
    a = _notif_avec(monkeypatch, tmp_path, {"messages": [{"chat_id": "1", "message_id": 2}]})
    asyncio.run(canal.notifier(object(), a))
    a = approbations.lire(a["id"])
    _notif_avec(monkeypatch, tmp_path, {"messages": [
        {"chat_id": "1", "message_id": 2}, {"chat_id": "1", "message_id": 7}]}, a)
    asyncio.run(canal.notifier(object(), a, relance=True))
    assert approbations.lire(a["id"])["messages"] == [
        {"chat_id": "1", "message_id": 2}, {"chat_id": "1", "message_id": 7}]


def test_charge_notification_porte_l_utilisateur():
    demande = {"id": "a" * 32, "resume": "r", "sensibilite": "reversible", "prerequis": {},
               "expire_a": 1.0, "utilisateur": "alice"}
    assert canal.charge_notification(demande)["utilisateur"] == "alice"


def _charges(monkeypatch, tmp_path, sensibilite):
    monkeypatch.setattr(approbations, "DB", str(tmp_path / "a.db"))
    approbations.init_db()
    a = approbations.creer("c", {}, "r", sensibilite)
    charges, mails = [], []

    async def faux(registre, chemin, corps):
        charges.append(corps)
        return {}

    async def faux_mail(demande, code):
        mails.append(code)
        return True
    monkeypatch.setattr(canal, "_poster", faux)
    monkeypatch.setattr(canal.approbations_mail, "envoyer_code", faux_mail)
    return a, charges, mails


def test_destructif_envoie_le_code_par_mail_et_le_signale_sans_le_poster(monkeypatch, tmp_path):
    a, charges, mails = _charges(monkeypatch, tmp_path, "destructif")
    asyncio.run(canal.notifier(object(), a))
    assert mails == [approbations.lire(a["id"])["code"]]
    assert charges[0]["code_par_mail"] is True
    assert mails[0] not in str(charges[0])


def test_non_destructif_n_envoie_pas_de_mail(monkeypatch, tmp_path):
    a, charges, mails = _charges(monkeypatch, tmp_path, "donnees")
    asyncio.run(canal.notifier(object(), a))
    assert mails == [] and charges[0]["code_par_mail"] is False


def test_entreprise_et_bot_conserves(monkeypatch, tmp_path):
    """S289 — la demande d'une entreprise part avec son id ; le bot du message est retenu."""
    monkeypatch.setattr(approbations, "DB", str(tmp_path / "a.db"))
    approbations.init_db()
    a = approbations.creer("c", {"_entreprise": {"id": "vA", "nom": "A"}}, "r", "donnees")
    recus = []

    async def faux_poster(registre, chemin, corps):
        recus.append(corps)
        return {"messages": [{"chat_id": "42", "message_id": 9, "bot": "telegram-vA"}]}
    monkeypatch.setattr(canal, "_poster", faux_poster)
    asyncio.run(canal.notifier(object(), a))
    assert recus[0]["entreprise"] == "vA"
    assert approbations.lire(a["id"])["messages"][0]["bot"] == "telegram-vA"
