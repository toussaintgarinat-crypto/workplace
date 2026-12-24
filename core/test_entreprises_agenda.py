"""S287 — un agenda par entreprise ; ce qu'elle voit des autres est réglable."""
import asyncio
import json
import os
import sys

os.environ.setdefault("VAULT_SECRET", "test-secret-0123456789")
os.environ.setdefault("GATEWAY_KEY", "test")
sys.path.insert(0, os.path.dirname(__file__))

import pytest  # noqa: E402

import entreprises  # noqa: E402
import outils  # noqa: E402
from test_outils_dynamiques import _Registre  # noqa: E402

A = {"id": "vA", "nom": "A"}
SIEN = {"id": "e1", "calendar_id": "calA", "title": "Dupont", "start_at": "2027-04-06T09:00:00",
        "end_at": "2027-04-06T10:00:00", "all_day": False}
AUTRE = {"id": "e2", "calendar_id": "perso", "title": "Médecin", "location": "Cabinet",
         "description": "privé", "calendrier": "Perso", "participants": [{"user_id": "x"}],
         "start_at": "2027-04-06T11:00:00", "end_at": "2027-04-06T12:00:00", "all_day": False}


def registre():
    def cap(nom, methode, chemin):
        return {"nom": nom, "description": nom, "methode": methode, "chemin": chemin, "params": {}}
    return _Registre({"agenda": {"nom": "agenda", "port": 8400, "capacites": [
        cap("agenda_consulter", "GET", "/service/events"),
        cap("agenda_creer_evenement", "POST", "/service/events"),
        cap("agenda_deplacer_evenement", "PATCH", "/service/events/{event_id}")]}})


@pytest.fixture
def agenda(monkeypatch, tmp_path):
    monkeypatch.setattr(entreprises, "CHEMIN", tmp_path / "entreprises.json")
    etat = {"calendriers": [{"id": "perso", "nom": "Perso", "proprietaire": True}],
            "crees": [], "envois": []}

    async def brique(methode, chemin, registre, **kw):
        if (methode, chemin) == ("GET", "/service/calendars"):
            return etat["calendriers"]
        if (methode, chemin) == ("POST", "/service/calendars"):
            nom = kw["json"]["nom"]
            etat["crees"].append(nom)
            c = {"id": "calA" if nom == "A" else nom, "nom": nom, "proprietaire": True}
            etat["calendriers"].append(c)
            return c
        if (methode, chemin) == ("GET", "/service/events"):
            return [dict(SIEN), dict(AUTRE)]
        if methode == "GET" and chemin.startswith("/events/"):
            return {"e1": SIEN, "e2": AUTRE}.get(chemin.rsplit("/", 1)[1])
        raise AssertionError((methode, chemin))

    async def envoi(nom, args, registre):
        etat["envois"].append((nom, args))
        return json.dumps({"ok": True})

    monkeypatch.setattr(entreprises, "_brique_agenda", brique)
    monkeypatch.setattr(outils, "_executer", envoi)
    return etat


def executer(entreprise, nom, args=None):
    async def run():
        jeton = entreprises.ACTIVE.set(entreprise)
        try:
            return await outils.executer(nom, args or {}, registre())
        finally:
            entreprises.ACTIVE.reset(jeton)
    return asyncio.run(run())


def test_occupe_ne_laisse_que_l_horaire(agenda):
    sien, autre = json.loads(executer(A, "agenda_consulter"))
    assert sien["title"] == "Dupont"
    assert autre == {"titre": "Occupé", "start_at": AUTRE["start_at"], "end_at": AUTRE["end_at"],
                     "all_day": False}


def test_detail_lecture_seule_sans_id(agenda):
    entreprises.definir("vA", agenda="detail")
    autre = json.loads(executer(A, "agenda_consulter"))[1]
    assert autre["title"] == "Médecin" and autre["lecture_seule"] is True
    assert "id" not in autre and autre["participants"]


def test_rien(agenda):
    entreprises.definir("vA", agenda="rien")
    assert [e["title"] for e in json.loads(executer(A, "agenda_consulter"))] == ["Dupont"]


def test_creation_dans_le_calendrier_de_l_entreprise(agenda):
    executer(A, "agenda_creer_evenement", {"titre": "t", "calendrier_id": "perso"})
    assert agenda["envois"][-1][1]["calendrier_id"] == "calA"


def test_deplacer_un_evenement_d_un_autre_calendrier_refuse(agenda):
    assert "Tu es dans A" in executer(A, "agenda_deplacer_evenement", {"event_id": "e2"})
    assert agenda["envois"] == []
    executer(A, "agenda_deplacer_evenement", {"event_id": "e1"})
    assert agenda["envois"]


@pytest.mark.parametrize("ident", ["inconnu", "../lists", ""])
def test_evenement_introuvable_refuse(agenda, ident):
    assert "Impossible" in executer(A, "agenda_deplacer_evenement", {"event_id": ident})
    assert agenda["envois"] == []


def test_calendrier_cree_une_seule_fois(agenda):
    executer(A, "agenda_consulter")
    executer(A, "agenda_creer_evenement", {"titre": "t"})
    assert agenda["crees"] == ["A"]


def test_perso_existe_avant_le_calendrier_d_entreprise(agenda):
    """Sinon le calendrier de l'entreprise deviendrait le calendrier par défaut de « Général »."""
    agenda["calendriers"].clear()
    executer(A, "agenda_consulter")
    assert agenda["crees"] == ["Perso", "A"]


def test_agenda_injoignable_refuse(agenda, monkeypatch):
    async def panne(*a, **kw):
        raise entreprises.Indisponible("agenda injoignable")

    monkeypatch.setattr(entreprises, "_brique_agenda", panne)
    assert "Impossible" in executer(A, "agenda_creer_evenement", {"titre": "t"})
    assert agenda["envois"] == []


def test_general_voit_tout(agenda):
    executer(None, "agenda_consulter")
    assert agenda["envois"] == [("agenda_consulter", {})]


def test_occurrence_porte_calendar_id():
    """La forme que le Cœur lit vient d'`EventOut` : sans `calendar_id`, tout serait « autre »."""
    schema = open(os.path.join(os.path.dirname(__file__),
                               "../briques/agenda/backend/models/schemas.py")).read()
    bloc = schema.split("class EventOut(BaseModel):")[1].split("\nclass ")[0]
    assert "calendar_id: str" in bloc
